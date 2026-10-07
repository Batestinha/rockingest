-- Human feedback and AI candidate revisions have separate authority.
CREATE TABLE fact_feedback_batches (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  source_id uuid NOT NULL,
  source_document_id uuid NOT NULL REFERENCES source_documents(id),
  ingestion_run_id uuid NOT NULL REFERENCES ingestion_runs(id),
  reviewer_user_id uuid NOT NULL,
  request_id uuid NOT NULL UNIQUE,
  review_revision text NOT NULL,
  prompt text NOT NULL DEFAULT '' CHECK(length(prompt)<=4000),
  targets jsonb NOT NULL CHECK(jsonb_typeof(targets)='array'),
  mentions jsonb NOT NULL CHECK(jsonb_typeof(mentions)='array'),
  legacy_decision_id uuid UNIQUE REFERENCES source_page_decisions(id),
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TRIGGER immutable_fact_feedback BEFORE UPDATE OR DELETE ON fact_feedback_batches
  FOR EACH ROW EXECUTE FUNCTION protect_preparation_history();
CREATE TABLE fact_repair_revisions (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  batch_id uuid NOT NULL REFERENCES fact_feedback_batches(id),
  subject_key text NOT NULL,
  field_name text NOT NULL,
  parent_fact_sha256 text NOT NULL CHECK(parent_fact_sha256 ~ '^[a-f0-9]{64}$'),
  value_json jsonb,
  supported boolean NOT NULL,
  rationale text NOT NULL,
  call_id uuid NOT NULL REFERENCES agent_calls(id),
  verification_call_id uuid NOT NULL REFERENCES agent_calls(id),
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE(batch_id,subject_key,field_name)
);
CREATE TRIGGER immutable_fact_repair BEFORE UPDATE OR DELETE ON fact_repair_revisions
  FOR EACH ROW EXECUTE FUNCTION protect_preparation_history();
CREATE FUNCTION validate_fact_repair_receipts() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NOT EXISTS(SELECT 1 FROM agent_calls c JOIN agent_attempt_receipts r ON r.call_id=c.id
    JOIN codex_jobs j ON j.id=c.job_id WHERE c.id=NEW.call_id AND c.state='succeeded'
    AND c.task='targeted_repair' AND j.resource_id=NEW.batch_id AND j.resource_type='fact_feedback')
    OR NOT EXISTS(SELECT 1 FROM agent_calls c JOIN agent_attempt_receipts r ON r.call_id=c.id
    JOIN codex_jobs j ON j.id=c.job_id WHERE c.id=NEW.verification_call_id AND c.state='succeeded'
    AND c.task='fact_correction' AND j.resource_id=NEW.batch_id AND j.resource_type='fact_feedback') THEN
    RAISE EXCEPTION 'Fact repair requires independent controller receipts';
  END IF;
  IF NOT EXISTS(SELECT 1 FROM fact_feedback_batches b,jsonb_array_elements(b.targets) t
    WHERE b.id=NEW.batch_id AND t->>'subjectKey'=NEW.subject_key AND t->>'field'=NEW.field_name
      AND t->>'factSha256'=NEW.parent_fact_sha256) THEN
    RAISE EXCEPTION 'Fact repair is outside the human feedback targets';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER fact_repair_receipts BEFORE INSERT ON fact_repair_revisions
  FOR EACH ROW EXECUTE FUNCTION validate_fact_repair_receipts();
CREATE INDEX fact_feedback_run ON fact_feedback_batches(ingestion_run_id,created_at);
CREATE TABLE fact_feedback_patches (
  batch_id uuid PRIMARY KEY REFERENCES fact_feedback_batches(id),
  parser_gap_cluster_id uuid NOT NULL REFERENCES parser_gap_clusters(id),
  rationale text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TRIGGER immutable_fact_feedback_patch BEFORE UPDATE OR DELETE ON fact_feedback_patches
  FOR EACH ROW EXECUTE FUNCTION protect_preparation_history();
ALTER TABLE codex_jobs DROP CONSTRAINT codex_jobs_resource_type_check;
ALTER TABLE codex_jobs ADD CONSTRAINT codex_jobs_resource_type_check CHECK(resource_type IN
  ('source_page','source_page_decision','candidate','ingestion_run','parser_gap','training_campaign','fact_feedback'));
GRANT SELECT,INSERT ON fact_feedback_batches TO climbing_api;
GRANT SELECT ON fact_feedback_batches TO climbing_runtime;
GRANT SELECT ON fact_repair_revisions,fact_feedback_patches TO climbing_api;
GRANT SELECT,INSERT ON fact_repair_revisions,fact_feedback_patches TO climbing_runtime;
