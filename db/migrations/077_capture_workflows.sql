-- New intakes use durable workflows. Old capture records keep their original
-- state and evidence; the cutover explicitly reprocesses retained originals.
ALTER TABLE source_captures ADD COLUMN workflow_run_id uuid UNIQUE REFERENCES workflow_runs(id);
ALTER TABLE capture_preparation_jobs ADD COLUMN workflow_task_id uuid UNIQUE REFERENCES workflow_tasks(id);
ALTER TABLE ingestion_runs ADD COLUMN workflow_run_id uuid REFERENCES workflow_runs(id);
ALTER TABLE ingestion_runs ADD COLUMN workflow_task_id uuid UNIQUE REFERENCES workflow_tasks(id);
CREATE INDEX ingestion_workflow_run ON ingestion_runs(workflow_run_id);

CREATE FUNCTION register_capture_workflow() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  parent uuid;
  original source_captures;
  logical_source uuid;
  accepted timestamptz;
  predecessor uuid;
BEGIN
  IF NEW.workflow_run_id IS NOT NULL THEN RAISE EXCEPTION 'capture workflow identity is assigned by intake'; END IF;
  logical_source:=NEW.id; accepted:=NEW.created_at;
  IF NEW.origin ? 'originalCaptureId' THEN
    SELECT * INTO STRICT original FROM source_captures WHERE id=(NEW.origin->>'originalCaptureId')::uuid;
    IF original.input_sha256<>NEW.input_sha256 OR original.media_type<>NEW.media_type THEN
      RAISE EXCEPTION 'reprocessing must retain the exact original source';
    END IF;
    logical_source:=COALESCE((SELECT subject_id FROM workflow_runs WHERE id=original.workflow_run_id),original.id);
    accepted:=COALESCE((SELECT accepted_at FROM workflow_runs WHERE id=original.workflow_run_id),original.created_at);
    SELECT id INTO predecessor FROM workflow_runs WHERE subject_kind='capture' AND subject_id=logical_source
      ORDER BY started_at DESC,id DESC LIMIT 1;
  END IF;
  NEW.workflow_run_id := gen_random_uuid();
  PERFORM rockingest_workflow('start',jsonb_build_object('id',NEW.workflow_run_id,'subjectKind','capture',
    'subjectId',logical_source,'inputKey',NEW.input_sha256,'acceptedAt',accepted,'predecessorId',predecessor));
  IF NEW.parent_capture_id IS NOT NULL THEN
    SELECT workflow_run_id INTO STRICT parent FROM source_captures WHERE id=NEW.parent_capture_id;
    IF parent IS NOT NULL THEN
      PERFORM rockingest_workflow('child',jsonb_build_object('runId',parent,'childId',NEW.workflow_run_id));
    END IF;
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER source_capture_workflow BEFORE INSERT ON source_captures FOR EACH ROW EXECUTE FUNCTION register_capture_workflow();

CREATE FUNCTION register_preparation_workflow() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  workflow uuid;
  task jsonb;
BEGIN
  SELECT workflow_run_id INTO STRICT workflow FROM source_captures WHERE id=NEW.capture_id;
  IF workflow IS NULL THEN RAISE EXCEPTION 'historical capture requires an explicit new processing run'; END IF;
  IF EXISTS(SELECT 1 FROM capture_preparation_jobs WHERE capture_id=NEW.capture_id) THEN
    RAISE EXCEPTION 'preparation retries use the durable task, not another domain queue row';
  END IF;
  task := rockingest_workflow('enqueue',jsonb_build_object('runId',workflow,'key','prepare:'||NEW.id,
    'kind','capture.prepare','executor','rockingest-preparation','serviceClass','foreground',
    'input',jsonb_build_object('jobId',NEW.id,'captureId',NEW.capture_id,'recipe',NEW.recipe_version)));
  NEW.workflow_task_id := (task->>'id')::uuid;
  RETURN NEW;
END $$;
CREATE TRIGGER capture_preparation_workflow BEFORE INSERT ON capture_preparation_jobs FOR EACH ROW EXECUTE FUNCTION register_preparation_workflow();

CREATE FUNCTION register_ingestion_workflow() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  workflow uuid;
  source source_documents;
  task jsonb;
  predecessor uuid;
  accepted timestamptz;
  subject_kind text;
  subject_id uuid;
  ended_cycle record;
BEGIN
  SELECT * INTO STRICT source FROM source_documents WHERE id=NEW.source_document_id FOR UPDATE;
  workflow := NEW.workflow_run_id;
  IF workflow IS NULL THEN
    SELECT c.workflow_run_id INTO workflow FROM source_captures c JOIN workflow_runs w ON w.id=c.workflow_run_id
      WHERE c.source_document_id=NEW.source_document_id AND w.state='active'
        AND NOT EXISTS(SELECT 1 FROM ingestion_runs prior WHERE prior.workflow_run_id=w.id)
      ORDER BY c.created_at DESC,c.id DESC LIMIT 1;
  END IF;
  IF workflow IS NULL THEN
    -- The existing source-cycle trigger ends earlier cycles AFTER insertion.
    -- Fence them here before starting a fresh workflow, in the same transaction,
    -- so explicit reprocessing cannot collide with its still-active predecessor.
    FOR ended_cycle IN UPDATE source_cycles SET state='ended',
      ended_at=GREATEST(clock_timestamp(),created_at + interval '1 microsecond')
      WHERE source_document_id=NEW.source_document_id AND state<>'ended' RETURNING id,ended_at LOOP
      UPDATE ingestion_runs SET status='failed',error_message='superseded_by_new_cycle',completed_at=ended_cycle.ended_at
        WHERE id=ended_cycle.id AND status IN ('queued','processing');
      INSERT INTO source_cycle_events(cycle_id,event_kind,details,created_at)
        VALUES(ended_cycle.id,'ended',jsonb_build_object('reason','superseded_by_later_run','nextCycleId',NEW.id),ended_cycle.ended_at);
    END LOOP;
    SELECT w.id,w.accepted_at,w.subject_kind,w.subject_id INTO predecessor,accepted,subject_kind,subject_id FROM workflow_runs w
      JOIN ingestion_runs r ON r.workflow_run_id=w.id WHERE r.source_document_id=NEW.source_document_id
      ORDER BY w.started_at DESC,w.id DESC LIMIT 1;
    workflow := gen_random_uuid();
    PERFORM rockingest_workflow('start',jsonb_build_object('id',workflow,'subjectKind',COALESCE(subject_kind,'document'),
      'subjectId',COALESCE(subject_id,NEW.source_document_id),'inputKey',source.sha256,
      'acceptedAt',COALESCE(accepted,source.created_at),'predecessorId',predecessor));
    PERFORM rockingest_workflow('seal',jsonb_build_object('runId',workflow,'evidence',jsonb_build_object('sourceDocumentId',NEW.source_document_id)));
  END IF;
  IF EXISTS(SELECT 1 FROM ingestion_runs prior WHERE prior.workflow_run_id=workflow) THEN
    RAISE EXCEPTION 'a fresh extraction requires a fresh processing workflow';
  END IF;
  task := rockingest_workflow('enqueue',jsonb_build_object('runId',workflow,'key','extract:'||NEW.id,
    'kind','source.extract','executor',CASE WHEN source.source_kind='web_snapshot' THEN 'rockingest-web-extraction' ELSE 'rockingest-ingestion' END,
    'serviceClass',NEW.service_class,'input',jsonb_build_object('ingestionRunId',NEW.id,'sourceDocumentId',NEW.source_document_id,'sourceSha256',source.sha256)));
  NEW.workflow_run_id := workflow;
  NEW.workflow_task_id := (task->>'id')::uuid;
  RETURN NEW;
END $$;
CREATE TRIGGER ingestion_workflow BEFORE INSERT ON ingestion_runs FOR EACH ROW EXECUTE FUNCTION register_ingestion_workflow();

REVOKE ALL ON FUNCTION register_capture_workflow(),register_preparation_workflow(),register_ingestion_workflow() FROM PUBLIC;
