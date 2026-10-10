CREATE UNIQUE INDEX workflow_one_finalization ON workflow_tasks(run_id) WHERE kind='source.finalize';
CREATE FUNCTION register_workflow_completion() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  PERFORM rockingest_workflow('enqueue',jsonb_build_object('runId',NEW.id,'key','source-complete',
    'kind','source.finalize','executor','rockingest-coordinator','serviceClass','background',
    'input',jsonb_build_object('subjectKind',NEW.subject_kind,'subjectId',NEW.subject_id)));
  RETURN NEW;
END $$;
CREATE TRIGGER workflow_completion_obligation AFTER INSERT ON workflow_runs FOR EACH ROW EXECUTE FUNCTION register_workflow_completion();
REVOKE ALL ON FUNCTION register_workflow_completion() FROM PUBLIC;
