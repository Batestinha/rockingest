-- Every automatically discovered obligation belongs to the source graph.
ALTER TABLE qr_capture_requests ADD COLUMN workflow_task_id uuid UNIQUE REFERENCES workflow_tasks(id);
ALTER TABLE fact_correction_jobs ADD COLUMN workflow_task_id uuid UNIQUE REFERENCES workflow_tasks(id);
ALTER TABLE qr_capture_requests DROP CONSTRAINT qr_capture_requests_attempt_count_check;
ALTER TABLE qr_capture_requests ADD CHECK(attempt_count>=0);
ALTER TABLE qr_capture_attempts DROP CONSTRAINT IF EXISTS qr_capture_attempts_attempt_number_check;
ALTER TABLE qr_capture_attempts ADD CHECK(attempt_number>=1);

CREATE FUNCTION register_auxiliary_workflow() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE source record; workflow uuid; task jsonb; dependencies jsonb; kind text; executor text;
BEGIN
  IF TG_TABLE_NAME='qr_capture_requests' THEN
    SELECT r.workflow_run_id,r.workflow_task_id,r.id AS ingestion_run_id,r.source_document_id,
      p.id AS source_page_id,p.page_number INTO STRICT source
      FROM ingestion_runs r JOIN source_pages p ON p.ingestion_run_id=r.id WHERE p.id=NEW.source_page_id;
    kind:='page.qr_capture';executor:='rockingest-capture';
  ELSIF TG_TABLE_NAME='fact_correction_jobs' THEN
    SELECT r.workflow_run_id,r.workflow_task_id,r.id AS ingestion_run_id,r.source_document_id,
      p.id AS source_page_id,p.page_number INTO STRICT source FROM fact_decisions d
      JOIN ingestion_runs r ON r.id=d.ingestion_run_id LEFT JOIN source_pages p
        ON p.id=(NEW.input_json->'citation'->>'pageId')::uuid AND p.ingestion_run_id=r.id
      WHERE d.id=NEW.decision_id;
    kind:='fact.verify_correction';executor:='rockingest-runtime-review';
  ELSE RAISE EXCEPTION 'unsupported auxiliary workflow'; END IF;
  workflow:=source.workflow_run_id;
  IF workflow IS NULL THEN RAISE EXCEPTION 'historical source requires explicit workflow cutover'; END IF;
  IF NOT EXISTS(SELECT 1 FROM workflow_runs WHERE id=workflow AND state IN ('active','suspended')) THEN
    workflow:=gen_random_uuid();
    PERFORM rockingest_workflow('start',jsonb_build_object('id',workflow,'subjectKind','repair',
      'subjectId',NEW.id,'inputKey',kind,'acceptedAt',NEW.created_at));
    PERFORM rockingest_workflow('seal',jsonb_build_object('runId',workflow,'evidence',jsonb_build_object('jobId',NEW.id)));
  END IF;
  dependencies:=jsonb_build_array(jsonb_build_object('taskId',source.workflow_task_id,
    'resultKey',CASE WHEN source.page_number IS NULL THEN '$complete' ELSE 'page:'||source.page_number END));
  task:=rockingest_workflow('enqueue',jsonb_build_object('runId',workflow,'key',kind||':'||NEW.id,
    'kind',kind,'executor',executor,'serviceClass','background','dependencies',dependencies,
    'input',jsonb_build_object('jobId',NEW.id,'sourceDocumentId',source.source_document_id,
      'sourcePageId',source.source_page_id,'ingestionRunId',source.ingestion_run_id)));
  NEW.workflow_task_id:=(task->>'id')::uuid;
  RETURN NEW;
END $$;
CREATE TRIGGER qr_capture_workflow BEFORE INSERT ON qr_capture_requests FOR EACH ROW EXECUTE FUNCTION register_auxiliary_workflow();
CREATE TRIGGER fact_correction_workflow BEFORE INSERT ON fact_correction_jobs FOR EACH ROW EXECUTE FUNCTION register_auxiliary_workflow();
CREATE TRIGGER qr_workflow_binding BEFORE UPDATE ON qr_capture_requests FOR EACH ROW EXECUTE FUNCTION protect_workflow_binding();
CREATE TRIGGER fact_correction_workflow_binding BEFORE UPDATE ON fact_correction_jobs FOR EACH ROW EXECUTE FUNCTION protect_workflow_binding();

CREATE FUNCTION register_visual_locations_workflow() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE source record;
BEGIN
  IF NEW.artifact->'webSnapshot'->'visualEvidence'->>'renderer'='captured-html-print-v1'
    AND NEW.artifact->'webSnapshot'->'visualEvidence'->'locations'->>'version'
      IS DISTINCT FROM 'captured-html-print-locations-v1' THEN
    SELECT workflow_run_id,workflow_task_id INTO STRICT source FROM ingestion_runs WHERE id=NEW.ingestion_run_id;
    IF source.workflow_run_id IS NULL THEN RAISE EXCEPTION 'historical source requires explicit workflow cutover'; END IF;
    PERFORM rockingest_workflow('enqueue',jsonb_build_object('runId',source.workflow_run_id,
      'key','page:'||NEW.id||':locations','kind','page.visual_locations','executor','rockingest-capture','serviceClass','background',
      'dependencies',jsonb_build_array(jsonb_build_object('taskId',source.workflow_task_id,'resultKey','page:'||NEW.page_number)),
      'input',jsonb_build_object('sourcePageId',NEW.id,'sourceDocumentId',NEW.source_document_id,'ingestionRunId',NEW.ingestion_run_id)));
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER page_visual_locations_workflow AFTER INSERT ON source_pages FOR EACH ROW EXECUTE FUNCTION register_visual_locations_workflow();
REVOKE ALL ON FUNCTION register_auxiliary_workflow(),register_visual_locations_workflow() FROM PUBLIC;
