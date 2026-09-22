-- Inbox can cheaply identify approvals invalidated by a new fact, issue,
-- mapping, dependency or extraction. Exact approval still binds the full hash.
CREATE TABLE document_review_epochs (
  source_document_id uuid PRIMARY KEY REFERENCES source_documents(id),
  epoch bigint NOT NULL DEFAULT 0 CHECK(epoch>=0)
);
INSERT INTO document_review_epochs(source_document_id) SELECT id FROM source_documents;
ALTER TABLE document_final_stamps ADD COLUMN approved_review_epoch bigint NOT NULL DEFAULT 0;
ALTER TABLE document_issue_resolutions ADD COLUMN issue_snapshot jsonb NOT NULL DEFAULT '{}'::jsonb;
CREATE TABLE submission_batch_seals (
  batch_id uuid PRIMARY KEY REFERENCES submission_batches(id),
  document_stamp_id uuid NOT NULL REFERENCES document_final_stamps(id),
  envelopes jsonb NOT NULL CHECK(jsonb_typeof(envelopes)='array'),
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TRIGGER immutable_batch_seal BEFORE UPDATE OR DELETE ON submission_batch_seals
  FOR EACH ROW EXECUTE FUNCTION protect_preparation_history();
ALTER TABLE parser_gap_evidence DROP CONSTRAINT parser_gap_evidence_source_kind_check;
ALTER TABLE parser_gap_evidence ADD CONSTRAINT parser_gap_evidence_source_kind_check CHECK
  (source_kind IN('runtime_review_finding','deterministic_feedback','document_feedback'));

CREATE FUNCTION advance_document_review_epoch() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE row_value jsonb; ids uuid[]; document_id uuid;
BEGIN
  row_value := CASE WHEN TG_OP='DELETE' THEN to_jsonb(OLD) ELSE to_jsonb(NEW) END;
  IF TG_TABLE_NAME='source_documents' THEN ids:=ARRAY[(row_value->>'id')::uuid];
  ELSIF row_value ? 'source_document_id' THEN ids:=ARRAY[(row_value->>'source_document_id')::uuid];
  ELSIF row_value ? 'source_document_ids' THEN
    SELECT array_agg(value::uuid) INTO ids FROM jsonb_array_elements_text(row_value->'source_document_ids');
  ELSIF TG_TABLE_NAME='codex_candidate_decision_proposals' THEN
    SELECT ARRAY[source_document_id] INTO ids FROM candidate_entities WHERE id=(row_value->>'candidate_entity_id')::uuid;
  ELSIF TG_TABLE_NAME='llm_runtime_review_findings' THEN
    SELECT ARRAY[source_document_id] INTO ids FROM llm_runtime_reviews WHERE id=(row_value->>'review_id')::uuid;
  ELSIF TG_TABLE_NAME='ocr_retry_jobs' THEN
    SELECT ARRAY[source_document_id] INTO ids FROM ocr_adjudications WHERE id=(row_value->>'adjudication_id')::uuid;
  ELSIF TG_TABLE_NAME='review_subject_stamps' THEN
    SELECT source_document_ids INTO ids FROM review_subject_revisions
      WHERE subject_id=(row_value->>'subject_id')::uuid ORDER BY revision DESC LIMIT 1;
  ELSIF TG_TABLE_NAME='codex_jobs' THEN
    SELECT array_agg(DISTINCT source_document_id) INTO ids FROM ingestion_runs WHERE
      id::text=row_value->'input_json'->>'ingestionRunId' OR
      (row_value->>'resource_type'='ingestion_run' AND id=(row_value->>'resource_id')::uuid) OR
      id IN(SELECT ingestion_run_id FROM source_pages WHERE id=(row_value->>'resource_id')::uuid);
  END IF;
  FOR document_id IN SELECT DISTINCT unnest(ids) ORDER BY 1 LOOP
    IF document_id IS NOT NULL THEN
      INSERT INTO document_review_epochs(source_document_id,epoch) VALUES(document_id,1)
        ON CONFLICT(source_document_id) DO UPDATE SET epoch=document_review_epochs.epoch+1;
    END IF;
  END LOOP;
  RETURN NULL;
END $$;
DO $$ DECLARE relation text; BEGIN
  FOREACH relation IN ARRAY ARRAY['source_documents','ingestion_runs','candidate_entities',
    'codex_candidate_decision_proposals','llm_runtime_reviews','llm_runtime_review_findings',
    'ocr_adjudications','ocr_retry_jobs','codex_jobs','source_versions','document_issue_resolutions',
    'document_mapping_revisions','review_subject_revisions','review_subject_stamps'] LOOP
    EXECUTE format('CREATE TRIGGER document_review_changed AFTER INSERT OR UPDATE ON %I
      FOR EACH ROW EXECUTE FUNCTION advance_document_review_epoch()',relation);
  END LOOP;
END $$;

CREATE FUNCTION protect_upload_capture_membership() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF (OLD.batch_id,OLD.content_hint) IS DISTINCT FROM (NEW.batch_id,NEW.content_hint) OR
    (OLD.capture_id IS NOT NULL AND OLD.capture_id IS DISTINCT FROM NEW.capture_id) THEN
    RAISE EXCEPTION 'upload capture membership is immutable';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER immutable_upload_capture_membership BEFORE UPDATE ON source_upload_sessions
  FOR EACH ROW EXECUTE FUNCTION protect_upload_capture_membership();
CREATE INDEX capture_preparation_pending ON capture_preparation_jobs(state,created_at);
CREATE INDEX source_versions_current ON source_versions(workspace_document_id,created_at DESC,id DESC);
CREATE INDEX document_issues_by_run ON document_issue_resolutions(ingestion_run_id,issue_id,created_at DESC);
CREATE INDEX document_stamps_current ON document_final_stamps(ingestion_run_id,approved_review_epoch);
