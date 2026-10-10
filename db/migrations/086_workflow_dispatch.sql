-- Provider availability is evaluated once per required role, then shared by
-- claim, admission and the UI. No document/evidence scans in the host probe.
CREATE VIEW workflow_provider_requirements AS
SELECT t.id,role FROM workflow_tasks t JOIN workflow_runs r ON r.id=t.run_id,
LATERAL unnest(CASE t.kind
  WHEN 'codex.runtime_review' THEN ARRAY['runtime_review']
  WHEN 'codex.candidate_review' THEN ARRAY['candidate_review']
  WHEN 'codex.parser_patch' THEN ARRAY['parser_repair']
  WHEN 'fact.verify_correction' THEN ARRAY['fact_correction']
  WHEN 'topo.passes' THEN ARRAY['topo_extraction','topo_verification']
  WHEN 'codex.targeted_repair' THEN CASE
    WHEN t.input->'request'->>'task' IN('match_topo_labels','diagnose_refusal') THEN ARRAY[]::text[]
    WHEN t.input->'request'->>'task'='repair_fact_feedback' THEN ARRAY['targeted_repair','fact_correction']
    ELSE ARRAY['targeted_repair'] END
  ELSE ARRAY[]::text[] END) role
WHERE r.state='active' AND t.state<>'completed';

CREATE VIEW workflow_provider_gate AS
WITH roles AS MATERIALIZED(SELECT DISTINCT role FROM workflow_provider_requirements),
readiness AS MATERIALIZED(SELECT role,rockingest_task_readiness(role) AS value FROM roles)
SELECT required.id,bool_and((value->>'ready')::boolean) AS ready,
  min(value->>'reason') FILTER(WHERE NOT (value->>'ready')::boolean) AS reason,
  min((value->>'retryAt')::timestamptz) FILTER(WHERE NOT (value->>'ready')::boolean) AS retry_at
FROM workflow_provider_requirements required JOIN readiness USING(role) GROUP BY required.id;

ALTER VIEW workflow_runnable RENAME TO workflow_prerequisites;
CREATE VIEW workflow_source_controls AS
SELECT task.id,CASE
  WHEN source.monitoring_status='archived' THEN 'source_archived'
  WHEN source.monitoring_status='paused' AND check_row.trigger_kind<>'manual' THEN 'web_monitor_paused'
  ELSE NULL END AS reason
FROM workflow_tasks task JOIN web_source_checks check_row ON check_row.workflow_task_id=task.id
JOIN web_sources source ON source.id=check_row.web_source_id;
CREATE VIEW workflow_runnable AS
SELECT prerequisite.id FROM workflow_prerequisites prerequisite LEFT JOIN workflow_provider_gate gate USING(id)
LEFT JOIN workflow_source_controls control USING(id)
WHERE rockingest_automation_allowed() AND COALESCE(gate.ready,true) AND control.reason IS NULL;

CREATE OR REPLACE VIEW workflow_task_progress AS
SELECT t.*,types.stage,r.state AS run_state,runnable.id IS NOT NULL AS runnable,
  CASE WHEN r.state='suspended' OR NOT rockingest_automation_allowed() THEN 'automation_paused'
    WHEN control.reason IS NOT NULL THEN control.reason
    WHEN t.state IN('retrying','external','defective') THEN t.reason
    WHEN NOT COALESCE(gate.ready,true) THEN gate.reason
    WHEN t.state='waiting' OR (t.state='ready' AND runnable.id IS NULL) THEN 'prerequisites_pending'
    ELSE NULL END AS blocked_reason,
  gate.retry_at AS provider_retry_at
FROM workflow_tasks t JOIN workflow_runs r ON r.id=t.run_id JOIN workflow_task_types types ON types.kind=t.kind
LEFT JOIN workflow_runnable runnable ON runnable.id=t.id LEFT JOIN workflow_provider_gate gate ON gate.id=t.id
LEFT JOIN workflow_source_controls control ON control.id=t.id;

CREATE OR REPLACE VIEW workflow_pending AS
SELECT executor,service_class,
  count(*) FILTER(WHERE runnable)::integer AS queued,
  count(*) FILTER(WHERE state='running')::integer AS active,
  count(*) FILTER(WHERE state NOT IN('running','completed') AND NOT runnable)::integer AS blocked,
  min(created_at) FILTER(WHERE state NOT IN('running','completed')) AS oldest_queued_at,
  min(CASE WHEN state IN('retrying','external','defective') THEN available_at ELSE provider_retry_at END) AS retry_at,
  min(blocked_reason) FILTER(WHERE state<>'completed') AS blocked_reason
FROM workflow_task_progress WHERE run_state IN('active','suspended') GROUP BY executor,service_class;

CREATE OR REPLACE VIEW workflow_progress AS
SELECT r.id AS run_id,r.subject_kind,r.subject_id,r.state,r.accepted_at,r.started_at,r.last_progress_at,
  r.discovery_closed_at,r.completed_at,
  count(t.id)::integer AS total_tasks,
  count(t.id) FILTER(WHERE t.state='completed')::integer AS completed_tasks,
  count(t.id) FILTER(WHERE t.state<>'completed')::integer AS remaining_tasks,
  count(t.id) FILTER(WHERE t.runnable)::integer AS ready_tasks,
  count(t.id) FILTER(WHERE t.state='running')::integer AS running_tasks,
  count(t.id) FILTER(WHERE t.state='external' OR (t.state<>'completed' AND t.blocked_reason IN('agent_assignment_unavailable','agent_auth_unavailable')))::integer AS external_blocks,
  count(t.id) FILTER(WHERE t.state='defective')::integer AS defects,
  min(CASE WHEN t.state IN('retrying','external','defective') THEN t.available_at ELSE t.provider_retry_at END) AS next_action_at,
  (SELECT count(*)::integer FROM workflow_children c JOIN workflow_runs child ON child.id=c.child_id
    WHERE c.parent_id=r.id AND child.state<>'completed') AS remaining_children
FROM workflow_runs r LEFT JOIN workflow_task_progress t ON t.run_id=r.id GROUP BY r.id;

-- Periodic website monitoring is intake. It registers work before the host
-- scheduler polls; it never requires launching an empty capture worker.
CREATE FUNCTION rockingest_register_due_web_work() RETURNS integer LANGUAGE plpgsql AS $$
DECLARE source web_sources; added integer:=0;
BEGIN
  IF NOT rockingest_automation_allowed() THEN RETURN 0; END IF;
  FOR source IN SELECT s.* FROM web_sources s WHERE monitoring_status='active' AND next_check_at<=now()
    AND NOT EXISTS(SELECT 1 FROM workflow_runs r WHERE r.subject_kind='web_source' AND r.subject_id=s.id AND r.state IN('active','suspended'))
    ORDER BY next_check_at,id FOR UPDATE OF s SKIP LOCKED LIMIT 16 LOOP
    IF EXISTS(SELECT 1 FROM workflow_runs r WHERE r.subject_kind='web_source' AND r.subject_id=source.id AND r.state IN('active','suspended')) THEN CONTINUE; END IF;
    INSERT INTO web_source_checks(web_source_id,trigger_kind,status,settings_snapshot_json)
      VALUES(source.id,'scheduled','queued',jsonb_build_object('startUrl',source.start_url,'normalizedUrl',source.normalized_url,
        'crawlConfig',source.crawl_config_json,'sourceRights',source.source_rights));
    added:=added+1;
  END LOOP;
  RETURN added;
END $$;
REVOKE ALL ON FUNCTION rockingest_register_due_web_work() FROM PUBLIC;

-- Explicit cancellation fences the shared owner immediately. The old domain
-- status remains a projection; it cannot leave an invisible runnable task.
CREATE FUNCTION cancel_source_workflow() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE item record;
BEGIN
  FOR item IN WITH RECURSIVE tree(id) AS(SELECT NEW.workflow_run_id UNION
      SELECT child.child_id FROM workflow_children child JOIN tree ON tree.id=child.parent_id)
    SELECT run.id FROM workflow_runs run JOIN tree ON tree.id=run.id
      WHERE run.state IN ('active','suspended') ORDER BY run.id LOOP
    PERFORM rockingest_workflow('supersede',jsonb_build_object('runId',item.id,'reason','source_cancelled'));
  END LOOP;
  RETURN NEW;
END $$;
CREATE TRIGGER capture_workflow_cancelled AFTER UPDATE OF state ON source_captures FOR EACH ROW
  WHEN (NEW.state='cancelled' AND OLD.state IS DISTINCT FROM NEW.state) EXECUTE FUNCTION cancel_source_workflow();
CREATE TRIGGER web_workflow_cancelled AFTER UPDATE OF status ON web_source_checks FOR EACH ROW
  WHEN (NEW.status='cancelled' AND OLD.status IS DISTINCT FROM NEW.status) EXECUTE FUNCTION cancel_source_workflow();
REVOKE ALL ON FUNCTION cancel_source_workflow() FROM PUBLIC;

CREATE FUNCTION fence_workflows_on_global_pause() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.state='suspended' THEN
    UPDATE workflow_runs SET claim_epoch=claim_epoch+1 WHERE state='active';
  END IF;
  INSERT INTO workflow_events(run_id,event,reason,interruption_class)
    SELECT id,CASE WHEN NEW.state='suspended' THEN 'automation_paused' ELSE 'automation_resumed' END,
      'global_automation_control',CASE WHEN NEW.state='suspended' THEN 'working' END
    FROM workflow_runs WHERE state IN('active','suspended');
  RETURN NEW;
END $$;
CREATE TRIGGER global_workflow_pause AFTER UPDATE OF state ON source_automation_controls
  FOR EACH ROW WHEN(OLD.state IS DISTINCT FROM NEW.state) EXECUTE FUNCTION fence_workflows_on_global_pause();
REVOKE ALL ON FUNCTION fence_workflows_on_global_pause() FROM PUBLIC;

CREATE FUNCTION record_workflow_initial_pause() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF EXISTS(SELECT 1 FROM source_automation_controls WHERE singleton AND state='suspended') THEN
    INSERT INTO workflow_events(run_id,event,reason,interruption_class,created_at)
      VALUES(NEW.id,'automation_paused','global_automation_control','working',NEW.started_at);
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER workflow_initial_pause AFTER INSERT ON workflow_runs FOR EACH ROW EXECUTE FUNCTION record_workflow_initial_pause();
REVOKE ALL ON FUNCTION record_workflow_initial_pause() FROM PUBLIC;
