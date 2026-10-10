ALTER TABLE source_page_presentation_jobs ADD COLUMN workflow_task_id uuid UNIQUE REFERENCES workflow_tasks(id);
-- Attempts live in workflow_attempts. A display computation may need another
-- attempt after a repaired release; three historical failures cannot strand it.
ALTER TABLE source_page_presentation_jobs DROP CONSTRAINT source_page_presentation_jobs_attempt_count_check;
ALTER TABLE source_page_presentation_jobs ADD CHECK(attempt_count>=0);

CREATE FUNCTION register_presentation_workflow() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  source record;
  task jsonb;
BEGIN
  SELECT p.page_number,r.workflow_run_id,r.workflow_task_id INTO STRICT source
    FROM source_pages p JOIN ingestion_runs r ON r.id=p.ingestion_run_id WHERE p.id=NEW.source_page_id;
  IF source.workflow_run_id IS NULL THEN RAISE EXCEPTION 'historical page requires an explicit new processing run'; END IF;
  task := rockingest_workflow('enqueue',jsonb_build_object('runId',source.workflow_run_id,'key','present:'||NEW.id,
    'kind','page.present','executor','rockingest-evidence','serviceClass','background',
    'input',jsonb_build_object('jobId',NEW.id,'sourcePageId',NEW.source_page_id,'sourceSha256',NEW.source_sha256,'recipe',NEW.recipe_version),
    'dependencies',jsonb_build_array(jsonb_build_object('taskId',source.workflow_task_id,'resultKey','page:'||source.page_number))));
  NEW.workflow_task_id := (task->>'id')::uuid;
  RETURN NEW;
END $$;
CREATE TRIGGER page_presentation_workflow BEFORE INSERT ON source_page_presentation_jobs FOR EACH ROW EXECUTE FUNCTION register_presentation_workflow();

CREATE FUNCTION protect_workflow_binding() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF (to_jsonb(NEW)->'workflow_run_id',to_jsonb(NEW)->'workflow_task_id',to_jsonb(NEW)->'workflow_finalizer_id') IS DISTINCT FROM
     (to_jsonb(OLD)->'workflow_run_id',to_jsonb(OLD)->'workflow_task_id',to_jsonb(OLD)->'workflow_finalizer_id') THEN
    RAISE EXCEPTION 'workflow domain binding is immutable';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER capture_workflow_binding BEFORE UPDATE ON source_captures FOR EACH ROW EXECUTE FUNCTION protect_workflow_binding();
CREATE TRIGGER preparation_workflow_binding BEFORE UPDATE ON capture_preparation_jobs FOR EACH ROW EXECUTE FUNCTION protect_workflow_binding();
CREATE TRIGGER ingestion_workflow_binding BEFORE UPDATE ON ingestion_runs FOR EACH ROW EXECUTE FUNCTION protect_workflow_binding();
CREATE TRIGGER presentation_workflow_binding BEFORE UPDATE ON source_page_presentation_jobs FOR EACH ROW EXECUTE FUNCTION protect_workflow_binding();

CREATE FUNCTION synchronize_cycle_workflow() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE workflow uuid; workflow_state text;
BEGIN
  SELECT r.workflow_run_id,w.state INTO workflow,workflow_state
    FROM ingestion_runs r JOIN workflow_runs w ON w.id=r.workflow_run_id WHERE r.id=NEW.id;
  IF workflow IS NOT NULL THEN
    IF NEW.state='suspended' AND workflow_state='active' THEN
      PERFORM rockingest_workflow('suspend',jsonb_build_object('runId',workflow,'reason','source_cycle_suspended'));
    ELSIF NEW.state='active' AND workflow_state='suspended' THEN
      PERFORM rockingest_workflow('resume',jsonb_build_object('runId',workflow,'reason','source_cycle_resumed'));
    ELSIF NEW.state='ended' AND workflow_state IN ('active','suspended') THEN
      PERFORM rockingest_workflow('supersede',jsonb_build_object('runId',workflow,'reason','source_cycle_ended'));
    END IF;
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER source_cycle_workflow AFTER UPDATE OF state ON source_cycles FOR EACH ROW
  WHEN (OLD.state IS DISTINCT FROM NEW.state) EXECUTE FUNCTION synchronize_cycle_workflow();

REVOKE ALL ON FUNCTION register_presentation_workflow(),protect_workflow_binding(),synchronize_cycle_workflow() FROM PUBLIC;
