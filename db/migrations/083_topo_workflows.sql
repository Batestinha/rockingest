ALTER TABLE topo_record_jobs ADD COLUMN workflow_run_id uuid REFERENCES workflow_runs(id);
ALTER TABLE topo_record_jobs ADD COLUMN workflow_task_id uuid UNIQUE REFERENCES workflow_tasks(id);
ALTER TABLE topo_record_jobs ADD COLUMN workflow_finalizer_id uuid UNIQUE REFERENCES workflow_tasks(id);
ALTER TABLE topo_record_jobs DROP CONSTRAINT topo_record_jobs_attempt_count_check;
ALTER TABLE topo_record_jobs ADD CHECK(attempt_count>=0);
ALTER TABLE topo_record_jobs DROP CONSTRAINT topo_record_jobs_discrepancy_retry_count_check;
ALTER TABLE topo_record_jobs ADD CHECK(discrepancy_retry_count>=0);
ALTER TABLE topo_model_passes DROP CONSTRAINT topo_model_passes_pass_number_check;
ALTER TABLE topo_model_passes ADD CHECK(pass_number>=1);

CREATE TABLE topo_workflow_phases(
  job_id uuid NOT NULL REFERENCES topo_record_jobs(id),
  phase integer NOT NULL CHECK(phase>=0),
  pass_task_id uuid NOT NULL UNIQUE REFERENCES workflow_tasks(id),
  finalize_task_id uuid NOT NULL UNIQUE REFERENCES workflow_tasks(id),
  PRIMARY KEY(job_id,phase)
);
CREATE TRIGGER topo_workflow_phases_immutable BEFORE UPDATE OR DELETE ON topo_workflow_phases
  FOR EACH ROW EXECUTE FUNCTION protect_workflow_evidence();

CREATE FUNCTION register_topo_workflow() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE workflow uuid; extraction uuid; dependencies jsonb; passes jsonb; finalization jsonb; input jsonb;
BEGIN
  SELECT r.workflow_run_id,r.workflow_task_id INTO STRICT workflow,extraction FROM ingestion_runs r WHERE r.id=NEW.ingestion_run_id;
  IF workflow IS NULL THEN RAISE EXCEPTION 'historical topo source requires workflow cutover'; END IF;
  IF NOT EXISTS(SELECT 1 FROM workflow_runs WHERE id=workflow AND state IN ('active','suspended')) THEN
    workflow:=gen_random_uuid();
    PERFORM rockingest_workflow('start',jsonb_build_object('id',workflow,'subjectKind','repair','subjectId',NEW.id,
      'inputKey',NEW.source_evidence_sha256,'acceptedAt',NEW.created_at));
    PERFORM rockingest_workflow('seal',jsonb_build_object('runId',workflow,'evidence',jsonb_build_object('jobId',NEW.id)));
  END IF;
  dependencies:=jsonb_build_array(extraction)||(SELECT COALESCE(jsonb_agg(t.id),'[]') FROM workflow_tasks t
    WHERE t.kind='page.finalize' AND t.input->>'ingestionRunId'=NEW.ingestion_run_id::text);
  input:=jsonb_build_object('jobId',NEW.id,'phase',0,'sourceDocumentId',NEW.source_document_id,
    'ingestionRunId',NEW.ingestion_run_id,'sourceEvidenceSha256',NEW.source_evidence_sha256);
  passes:=rockingest_workflow('enqueue',jsonb_build_object('runId',workflow,'key','topo:'||NEW.id||':0:passes',
    'kind','topo.passes','executor','rockingest-topo-records','serviceClass','background','input',input,'dependencies',dependencies));
  finalization:=rockingest_workflow('enqueue',jsonb_build_object('runId',workflow,'key','topo:'||NEW.id||':0:finalize',
    'kind','topo.finalize','executor','rockingest-candidate-review','serviceClass','background','input',input,
    'dependencies',jsonb_build_array(passes->>'id')));
  NEW.workflow_run_id:=workflow;NEW.workflow_task_id:=(passes->>'id')::uuid;
  NEW.workflow_finalizer_id:=(finalization->>'id')::uuid;
  RETURN NEW;
END $$;
CREATE FUNCTION register_initial_topo_phase() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  INSERT INTO topo_workflow_phases VALUES(NEW.id,0,NEW.workflow_task_id,NEW.workflow_finalizer_id);
  RETURN NEW;
END $$;
CREATE TRIGGER topo_job_workflow BEFORE INSERT ON topo_record_jobs FOR EACH ROW EXECUTE FUNCTION register_topo_workflow();
CREATE TRIGGER topo_initial_phase AFTER INSERT ON topo_record_jobs FOR EACH ROW EXECUTE FUNCTION register_initial_topo_phase();
CREATE TRIGGER topo_workflow_binding BEFORE UPDATE ON topo_record_jobs FOR EACH ROW EXECUTE FUNCTION protect_workflow_binding();
REVOKE ALL ON FUNCTION register_topo_workflow(),register_initial_topo_phase() FROM PUBLIC;

CREATE FUNCTION fence_native_topo_materialization() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE job uuid;
BEGIN
  IF current_user<>'climbing_runtime' THEN RETURN NEW; END IF;
  IF TG_TABLE_NAME='topo_record_revisions' THEN job:=NEW.topo_job_id; ELSE job:=NEW.job_id; END IF;
  IF NOT EXISTS(SELECT 1 FROM topo_workflow_phases phase JOIN workflow_tasks task ON task.id=phase.finalize_task_id
    JOIN workflow_runs run ON run.id=task.run_id
    WHERE phase.job_id=job AND run.state='active' AND task.state='running'
      AND task.claim_epoch=run.claim_epoch AND rockingest_workflow_claim_live(task.claim_token,task.lease_expires_at)) THEN
    RAISE EXCEPTION 'native topo output requires a live finalization claim';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER native_topo_revision_fence BEFORE INSERT ON topo_record_revisions FOR EACH ROW EXECUTE FUNCTION fence_native_topo_materialization();
CREATE TRIGGER native_topo_check_fence BEFORE INSERT ON topo_source_checks FOR EACH ROW EXECUTE FUNCTION fence_native_topo_materialization();
CREATE TRIGGER native_topo_assessment_fence BEFORE INSERT ON topo_image_assessments FOR EACH ROW EXECUTE FUNCTION fence_native_topo_materialization();
REVOKE ALL ON FUNCTION fence_native_topo_materialization() FROM PUBLIC;
