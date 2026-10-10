-- An obligation must name a shipped executor and a validated input shape.
-- Unknown kinds must fail at registration, rather than wait forever in a queue.
CREATE TABLE workflow_task_types(
  kind text PRIMARY KEY,
  executors text[] NOT NULL,
  uuid_inputs text[] NOT NULL,
  stage text NOT NULL
);
INSERT INTO workflow_task_types VALUES
 ('capture.prepare',ARRAY['rockingest-preparation'],ARRAY['jobId','captureId'],'Preparation'),
 ('capture.web',ARRAY['rockingest-capture'],ARRAY['checkId','webSourceId'],'Capture'),
 ('source.extract',ARRAY['rockingest-ingestion','rockingest-web-extraction'],ARRAY['ingestionRunId','sourceDocumentId'],'Extraction'),
 ('page.present',ARRAY['rockingest-evidence'],ARRAY['jobId','sourcePageId'],'Evidence presentation'),
 ('page.ocr_retry',ARRAY['rockingest-evidence'],ARRAY['jobId','sourcePageId'],'Text recovery'),
 ('page.affine_georeference',ARRAY['rockingest-evidence'],ARRAY['jobId'],'Evidence computation'),
 ('page.qr_capture',ARRAY['rockingest-capture'],ARRAY['jobId','sourcePageId'],'Linked evidence'),
 ('page.visual_locations',ARRAY['rockingest-capture'],ARRAY['sourcePageId'],'Source highlights'),
 ('fact.verify_correction',ARRAY['rockingest-runtime-review'],ARRAY['jobId'],'Fact corrections'),
 ('codex.runtime_review',ARRAY['rockingest-runtime-review'],ARRAY['jobId','resourceId'],'Page checks'),
 ('codex.candidate_review',ARRAY['rockingest-candidate-review'],ARRAY['jobId','resourceId'],'Fact checks'),
 ('codex.targeted_repair',ARRAY['rockingest-candidate-review'],ARRAY['jobId','resourceId'],'Source matching and repair'),
 ('codex.parser_patch',ARRAY['rockingest-automation'],ARRAY['jobId','resourceId'],'Parser repair'),
 ('source.topo_plan',ARRAY['rockingest-candidate-review'],ARRAY['ingestionRunId','sourceDocumentId'],'Source verification planning'),
 ('topo.passes',ARRAY['rockingest-topo-records'],ARRAY['jobId','ingestionRunId','sourceDocumentId'],'Source verification'),
 ('topo.finalize',ARRAY['rockingest-candidate-review'],ARRAY['jobId','ingestionRunId','sourceDocumentId'],'Source verification finalization'),
 ('page.finalize',ARRAY['rockingest-coordinator'],ARRAY['sourcePageId','ingestionRunId'],'Page completion audit'),
 ('source.copy',ARRAY['rockingest-coordinator'],ARRAY['sourceDocumentId'],'Prepared source transfer'),
 ('source.finalize',ARRAY['rockingest-coordinator'],ARRAY['subjectId'],'Source completion audit');
CREATE FUNCTION validate_workflow_task() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE spec workflow_task_types; field text;
BEGIN
  IF TG_OP='UPDATE' THEN
    IF (NEW.run_id,NEW.task_key,NEW.kind,NEW.executor,NEW.service_class,NEW.input)
      IS DISTINCT FROM (OLD.run_id,OLD.task_key,OLD.kind,OLD.executor,OLD.service_class,OLD.input) THEN
      RAISE EXCEPTION 'workflow task identity is immutable';
    END IF;
    RETURN NEW;
  END IF;
  SELECT * INTO spec FROM workflow_task_types WHERE kind=NEW.kind;
  IF NOT FOUND OR NOT NEW.executor=ANY(spec.executors) THEN RAISE EXCEPTION 'unsupported workflow task executor'; END IF;
  FOREACH field IN ARRAY spec.uuid_inputs LOOP
    IF NEW.input->>field IS NULL OR NEW.input->>field !~* '^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$' THEN
      RAISE EXCEPTION 'workflow task input % requires a UUID',field;
    END IF;
  END LOOP;
  IF NEW.kind IN('topo.passes','topo.finalize') AND (NEW.input->>'phase' IS NULL OR NEW.input->>'phase' !~ '^(0|[1-9][0-9]{0,8})$') THEN
    RAISE EXCEPTION 'invalid topo workflow phase';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER workflow_task_contract BEFORE INSERT OR UPDATE ON workflow_tasks FOR EACH ROW EXECUTE FUNCTION validate_workflow_task();
REVOKE ALL ON FUNCTION validate_workflow_task() FROM PUBLIC;

CREATE VIEW workflow_task_progress AS
SELECT t.*,types.stage,r.state AS run_state,runnable.id IS NOT NULL AS runnable,
  CASE WHEN r.state='suspended' THEN 'automation_paused'
    WHEN t.state IN('retrying','external','defective') THEN t.reason
    WHEN t.state='waiting' OR (t.state='ready' AND runnable.id IS NULL) THEN 'prerequisites_pending'
    ELSE NULL END AS blocked_reason
FROM workflow_tasks t JOIN workflow_runs r ON r.id=t.run_id JOIN workflow_task_types types ON types.kind=t.kind
LEFT JOIN workflow_runnable runnable ON runnable.id=t.id;
