ALTER TABLE web_source_checks ADD COLUMN workflow_run_id uuid UNIQUE REFERENCES workflow_runs(id);
ALTER TABLE web_source_checks ADD COLUMN workflow_task_id uuid UNIQUE REFERENCES workflow_tasks(id);

CREATE FUNCTION register_web_workflow() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE workflow uuid := gen_random_uuid(); previous uuid; accepted timestamptz; task jsonb;
BEGIN
  SELECT created_at INTO STRICT accepted FROM web_sources WHERE id=NEW.web_source_id FOR UPDATE;
  SELECT id INTO previous FROM workflow_runs WHERE subject_kind='web_source' AND subject_id=NEW.web_source_id
    ORDER BY started_at DESC,id DESC LIMIT 1;
  IF previous IS NOT NULL AND EXISTS(SELECT 1 FROM workflow_runs WHERE id=previous AND state IN ('active','suspended')) THEN
    RAISE EXCEPTION 'web source already has an unfinished workflow';
  END IF;
  PERFORM rockingest_workflow('start',jsonb_build_object('id',workflow,'subjectKind','web_source',
    'subjectId',NEW.web_source_id,'inputKey',NEW.id::text,'acceptedAt',accepted,'predecessorId',previous));
  task := rockingest_workflow('enqueue',jsonb_build_object('runId',workflow,'key','capture:'||NEW.id,
    'kind','capture.web','executor','rockingest-capture',
    'serviceClass',CASE WHEN NEW.trigger_kind IN ('initial','manual') THEN 'foreground' ELSE 'background' END,
    'input',jsonb_build_object('checkId',NEW.id,'webSourceId',NEW.web_source_id,'settings',NEW.settings_snapshot_json)));
  NEW.workflow_run_id := workflow;
  NEW.workflow_task_id := (task->>'id')::uuid;
  RETURN NEW;
END $$;
CREATE TRIGGER web_check_workflow BEFORE INSERT ON web_source_checks FOR EACH ROW EXECUTE FUNCTION register_web_workflow();
CREATE TRIGGER web_check_workflow_binding BEFORE UPDATE ON web_source_checks FOR EACH ROW EXECUTE FUNCTION protect_workflow_binding();

CREATE FUNCTION link_web_child_workflow() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE parent uuid;
BEGIN
  IF NEW.origin->>'kind'='web_attachment' THEN
    SELECT c.workflow_run_id INTO STRICT parent FROM web_snapshots s
      JOIN web_source_checks c ON c.id=s.web_source_check_id
      WHERE s.id=(NEW.origin->>'webSnapshotId')::uuid AND s.web_source_id=(NEW.origin->>'webSourceId')::uuid;
    IF parent IS NULL THEN RAISE EXCEPTION 'historical web observation requires an explicit new processing run'; END IF;
    PERFORM rockingest_workflow('child',jsonb_build_object('runId',parent,'childId',NEW.workflow_run_id));
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER web_attachment_workflow AFTER INSERT ON source_captures FOR EACH ROW EXECUTE FUNCTION link_web_child_workflow();

REVOKE ALL ON FUNCTION register_web_workflow(),link_web_child_workflow() FROM PUBLIC;
