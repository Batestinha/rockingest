ALTER TABLE codex_jobs ADD COLUMN workflow_run_id uuid REFERENCES workflow_runs(id);
ALTER TABLE codex_jobs ADD COLUMN workflow_task_id uuid UNIQUE REFERENCES workflow_tasks(id);

CREATE FUNCTION register_codex_workflow() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  ingestion uuid; document uuid; page uuid; page_number integer;
  workflow uuid; extraction uuid; dependencies jsonb := '[]'; task jsonb; standalone boolean := false;
BEGIN
  CASE NEW.resource_type
    WHEN 'ingestion_run' THEN ingestion:=NEW.resource_id;
    WHEN 'source_page' THEN
      SELECT p.ingestion_run_id,p.source_document_id,p.id,p.page_number INTO STRICT ingestion,document,page,page_number
        FROM source_pages p WHERE p.id=NEW.resource_id;
    WHEN 'candidate' THEN SELECT ingestion_run_id INTO STRICT ingestion FROM candidate_entities WHERE id=NEW.resource_id;
    WHEN 'fact_feedback' THEN SELECT ingestion_run_id INTO STRICT ingestion FROM fact_feedback_batches WHERE id=NEW.resource_id;
    WHEN 'source_page_decision' THEN SELECT cycle_id INTO STRICT ingestion FROM source_page_decisions WHERE id=NEW.resource_id;
    ELSE NULL;
  END CASE;
  IF ingestion IS NOT NULL THEN
    SELECT r.workflow_run_id,r.workflow_task_id,r.source_document_id INTO STRICT workflow,extraction,document
      FROM ingestion_runs r WHERE r.id=ingestion;
    IF workflow IS NULL THEN RAISE EXCEPTION 'historical ingestion requires explicit workflow cutover'; END IF;
    IF NOT EXISTS(SELECT 1 FROM workflow_runs WHERE id=workflow AND state IN ('active','suspended')) THEN workflow:=NULL; END IF;
  END IF;
  IF workflow IS NULL THEN
    standalone:=true; workflow:=gen_random_uuid();
    PERFORM rockingest_workflow('start',jsonb_build_object('id',workflow,'subjectKind','repair',
      'subjectId',NEW.id,'inputKey',NEW.workload||':'||NEW.resource_id,'acceptedAt',NEW.created_at));
  END IF;
  IF extraction IS NOT NULL THEN
    dependencies:=jsonb_build_array(jsonb_build_object('taskId',extraction,
      'resultKey',CASE WHEN page IS NOT NULL THEN 'page:'||page_number ELSE '$complete' END));
  END IF;
  IF NEW.workload IN ('candidate_review','targeted_repair') AND ingestion IS NOT NULL THEN
    dependencies:=dependencies||(SELECT COALESCE(jsonb_agg(jsonb_build_object('taskId',t.id)),'[]')
      FROM workflow_tasks t WHERE t.kind='page.finalize' AND t.input->>'ingestionRunId'=ingestion::text);
  END IF;
  IF NEW.workload='runtime_review' AND page IS NOT NULL THEN
    dependencies:=dependencies||(SELECT COALESCE(jsonb_agg(jsonb_build_object('taskId',t.id)),'[]')
      FROM workflow_tasks t WHERE t.run_id=workflow AND t.kind='page.ocr_retry'
        AND t.input->>'sourcePageId'=page::text);
  END IF;
  task:=rockingest_workflow('enqueue',jsonb_build_object('runId',workflow,'key','codex:'||NEW.id,
    'kind','codex.'||NEW.workload,'executor',CASE NEW.workload WHEN 'runtime_review' THEN 'rockingest-runtime-review'
      WHEN 'parser_patch' THEN 'rockingest-automation' ELSE 'rockingest-candidate-review' END,
    'serviceClass','background','dependencies',dependencies,
    'input',jsonb_build_object('jobId',NEW.id,'resourceType',NEW.resource_type,'resourceId',NEW.resource_id,
      'ingestionRunId',ingestion,'sourceDocumentId',document,'sourcePageId',page,'request',NEW.input_json))
    ||CASE WHEN NEW.available_at>clock_timestamp() THEN jsonb_build_object('retryAt',NEW.available_at,
      'reason','scheduled_availability','interruptionClass','working') ELSE '{}'::jsonb END);
  NEW.workflow_run_id:=workflow; NEW.workflow_task_id:=(task->>'id')::uuid;
  IF standalone THEN PERFORM rockingest_workflow('seal',jsonb_build_object('runId',workflow,'evidence',jsonb_build_object('jobId',NEW.id))); END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER codex_job_workflow BEFORE INSERT ON codex_jobs FOR EACH ROW EXECUTE FUNCTION register_codex_workflow();
CREATE TRIGGER codex_workflow_binding BEFORE UPDATE ON codex_jobs FOR EACH ROW EXECUTE FUNCTION protect_workflow_binding();

-- The page completion obligation exists before downstream source review is
-- registered. The coordinator validates its output only after all page work
-- has completed, including OCR follow-ups registered by earlier reviews.
CREATE FUNCTION register_page_completion_workflow() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE source record;
BEGIN
  SELECT p.ingestion_run_id,p.source_document_id,r.workflow_run_id INTO STRICT source
    FROM source_pages p JOIN ingestion_runs r ON r.id=p.ingestion_run_id WHERE p.id=NEW.source_page_id;
  PERFORM rockingest_workflow('enqueue',jsonb_build_object('runId',source.workflow_run_id,'key','page-complete:'||NEW.source_page_id,
    'kind','page.finalize','executor','rockingest-coordinator','serviceClass','background',
    'input',jsonb_build_object('sourcePageId',NEW.source_page_id,'ingestionRunId',source.ingestion_run_id,'sourceDocumentId',source.source_document_id),
    'dependencies',jsonb_build_array(NEW.workflow_task_id)));
  RETURN NEW;
END $$;
CREATE TRIGGER page_completion_workflow AFTER INSERT ON source_page_presentation_jobs FOR EACH ROW EXECUTE FUNCTION register_page_completion_workflow();
REVOKE ALL ON FUNCTION register_codex_workflow(),register_page_completion_workflow() FROM PUBLIC;
