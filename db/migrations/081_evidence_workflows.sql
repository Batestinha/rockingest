ALTER TABLE ocr_retry_jobs ADD COLUMN workflow_task_id uuid UNIQUE REFERENCES workflow_tasks(id);
ALTER TABLE evidence_computation_jobs ADD COLUMN workflow_task_id uuid UNIQUE REFERENCES workflow_tasks(id);
ALTER TABLE ocr_retry_jobs DROP CONSTRAINT ocr_retry_jobs_attempt_count_check;
ALTER TABLE ocr_retry_jobs ADD CHECK(attempt_count>=0);
ALTER TABLE evidence_computation_jobs DROP CONSTRAINT evidence_computation_jobs_attempt_count_check;
ALTER TABLE evidence_computation_jobs ADD CHECK(attempt_count>=0);

CREATE FUNCTION register_computation_workflow() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE source record; task jsonb; workflow uuid; kind text; dependencies jsonb;
BEGIN
  IF TG_TABLE_NAME='ocr_retry_jobs' THEN
    SELECT a.ingestion_run_id,a.source_document_id,a.source_page_id,p.page_number,r.workflow_run_id,r.workflow_task_id
      INTO STRICT source FROM ocr_adjudications a JOIN source_pages p ON p.id=a.source_page_id
      JOIN ingestion_runs r ON r.id=a.ingestion_run_id WHERE a.id=NEW.adjudication_id;
    kind:='page.ocr_retry';
  ELSIF TG_TABLE_NAME='evidence_computation_jobs' THEN
    SELECT a.ingestion_run_id,a.source_document_id,a.source_page_id,p.page_number,r.workflow_run_id,r.workflow_task_id
      INTO STRICT source FROM source_asset_evidence a LEFT JOIN source_pages p ON p.id=a.source_page_id
      JOIN ingestion_runs r ON r.id=a.ingestion_run_id WHERE a.source_asset_id=(NEW.request_json->>'assetId')::uuid;
    kind:='page.affine_georeference';
  ELSE RAISE EXCEPTION 'unsupported workflow computation table'; END IF;
  IF source.workflow_run_id IS NULL THEN RAISE EXCEPTION 'historical evidence requires explicit workflow cutover'; END IF;
  workflow:=source.workflow_run_id;
  IF NOT EXISTS(SELECT 1 FROM workflow_runs WHERE id=workflow AND state IN ('active','suspended')) THEN
    workflow:=gen_random_uuid();
    PERFORM rockingest_workflow('start',jsonb_build_object('id',workflow,'subjectKind','repair',
      'subjectId',NEW.id,'inputKey',kind,'acceptedAt',NEW.created_at));
    PERFORM rockingest_workflow('seal',jsonb_build_object('runId',workflow,'evidence',jsonb_build_object('jobId',NEW.id)));
  END IF;
  dependencies:=jsonb_build_array(jsonb_build_object('taskId',source.workflow_task_id,
    'resultKey',CASE WHEN source.page_number IS NULL THEN '$complete' ELSE 'page:'||source.page_number END));
  task:=rockingest_workflow('enqueue',jsonb_build_object('runId',workflow,'key','computation:'||NEW.id,
    'kind',kind,'executor','rockingest-evidence','serviceClass','background','dependencies',dependencies,
    'input',jsonb_build_object('jobId',NEW.id,'sourcePageId',source.source_page_id,
      'sourceDocumentId',source.source_document_id,'ingestionRunId',source.ingestion_run_id)));
  NEW.workflow_task_id:=(task->>'id')::uuid;
  RETURN NEW;
END $$;
CREATE TRIGGER ocr_retry_workflow BEFORE INSERT ON ocr_retry_jobs FOR EACH ROW EXECUTE FUNCTION register_computation_workflow();
CREATE TRIGGER evidence_computation_workflow BEFORE INSERT ON evidence_computation_jobs FOR EACH ROW EXECUTE FUNCTION register_computation_workflow();
CREATE TRIGGER ocr_retry_workflow_binding BEFORE UPDATE ON ocr_retry_jobs FOR EACH ROW EXECUTE FUNCTION protect_workflow_binding();
CREATE TRIGGER evidence_computation_workflow_binding BEFORE UPDATE ON evidence_computation_jobs FOR EACH ROW EXECUTE FUNCTION protect_workflow_binding();
REVOKE ALL ON FUNCTION register_computation_workflow() FROM PUBLIC;

-- A later final decision resolves only the exact original crop. Both the
-- lightweight coordinator and an admitted OCR worker consume this same proof,
-- under the task's normal fenced claim, without rewriting the failed attempt.
CREATE VIEW workflow_resolved_ocr_retries AS
SELECT job.id AS job_id,job.workflow_task_id AS task_id,decision.id AS adjudication_id,
  initial.source_page_id,initial.source_document_id,initial.ingestion_run_id
FROM ocr_retry_jobs job JOIN ocr_adjudications initial ON initial.id=job.adjudication_id
JOIN LATERAL(SELECT latest.* FROM ocr_adjudications latest
  WHERE latest.ingestion_run_id=initial.ingestion_run_id AND latest.source_page_id=initial.source_page_id
    AND latest.region_id=initial.region_id
  ORDER BY latest.sequence DESC LIMIT 1) decision ON true
WHERE decision.sequence>initial.sequence AND decision.action<>'retry_with_recipe'
  AND decision.crop_sha256=initial.crop_sha256;
