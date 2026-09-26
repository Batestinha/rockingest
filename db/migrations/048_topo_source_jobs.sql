-- Operational leases are mutable; every model observation and correction is immutable.
ALTER TABLE heavy_job_attempts DROP CONSTRAINT heavy_job_attempts_workload_check;
ALTER TABLE heavy_job_attempts ADD CONSTRAINT heavy_job_attempts_workload_check
  CHECK (workload IN ('ingestion','web_capture','runtime_review','candidate_review',
    'targeted_repair','parser_patch','backup','restore_rehearsal','topo_records'));
CREATE TABLE topo_record_jobs (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  source_document_id uuid NOT NULL REFERENCES source_documents(id) ON DELETE RESTRICT,
  ingestion_run_id uuid NOT NULL REFERENCES ingestion_runs(id) ON DELETE RESTRICT,
  source_sha256 text NOT NULL CHECK (source_sha256 ~ '^[a-f0-9]{64}$'),
  source_evidence_sha256 text NOT NULL CHECK (source_evidence_sha256 ~ '^[a-f0-9]{64}$'),
  run_sha256 text NOT NULL CHECK (run_sha256 ~ '^[a-f0-9]{64}$'),
  inventory_sha256 text NOT NULL CHECK (inventory_sha256 ~ '^[a-f0-9]{64}$'),
  input_json jsonb NOT NULL CHECK (jsonb_typeof(input_json)='object'),
  state text NOT NULL DEFAULT 'queued' CHECK (state IN ('queued','running','passes_complete','finalizing','succeeded','failed')),
  attempt_count integer NOT NULL DEFAULT 0 CHECK (attempt_count BETWEEN 0 AND 4),
  discrepancy_retry_count integer NOT NULL DEFAULT 0 CHECK (discrepancy_retry_count BETWEEN 0 AND 1),
  completed_pages integer NOT NULL DEFAULT 0 CHECK (completed_pages >= 0),
  total_pages integer NOT NULL CHECK (total_pages > 0),
  lease_expires_at timestamptz,
  next_retry_at timestamptz NOT NULL DEFAULT now(),
  error_code text,
  revision_id uuid REFERENCES topo_record_revisions(id) ON DELETE RESTRICT,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX topo_record_jobs_claim ON topo_record_jobs(state,next_retry_at,created_at,id);
CREATE INDEX topo_record_jobs_document ON topo_record_jobs(source_document_id,created_at DESC,id DESC);
ALTER TABLE topo_record_revisions ADD COLUMN topo_job_id uuid REFERENCES topo_record_jobs(id) ON DELETE RESTRICT;
ALTER TABLE topo_record_revisions ADD COLUMN independent_receipt jsonb CHECK
  (independent_receipt IS NULL OR jsonb_typeof(independent_receipt)='object');
ALTER TABLE topo_record_revisions ADD COLUMN image_assessments jsonb CHECK
  (image_assessments IS NULL OR jsonb_typeof(image_assessments)='array');

CREATE TABLE topo_model_passes (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  job_id uuid NOT NULL REFERENCES topo_record_jobs(id) ON DELETE RESTRICT,
  source_page_id uuid NOT NULL REFERENCES source_pages(id) ON DELETE RESTRICT,
  pass_kind text NOT NULL CHECK (pass_kind IN ('extraction','source_census','discrepancy_retry')),
  pass_number integer NOT NULL DEFAULT 1 CHECK (pass_number BETWEEN 1 AND 2),
  source_evidence_sha256 text NOT NULL CHECK (source_evidence_sha256 ~ '^[a-f0-9]{64}$'),
  source_sha256 text NOT NULL CHECK (source_sha256 ~ '^[a-f0-9]{64}$'),
  run_sha256 text NOT NULL CHECK (run_sha256 ~ '^[a-f0-9]{64}$'),
  inventory_sha256 text NOT NULL CHECK (inventory_sha256 ~ '^[a-f0-9]{64}$'),
  image_sha256 text NOT NULL CHECK (image_sha256 ~ '^[a-f0-9]{64}$'),
  raw_sha256 text CHECK (raw_sha256 IS NULL OR raw_sha256 ~ '^[a-f0-9]{64}$'),
  model text NOT NULL CHECK (model='gpt-5.6-sol'),
  reasoning_effort text NOT NULL CHECK (reasoning_effort='high'),
  prompt_sha256 text NOT NULL CHECK (prompt_sha256 ~ '^[a-f0-9]{64}$'),
  output_json jsonb NOT NULL CHECK (jsonb_typeof(output_json)='object'),
  output_sha256 text NOT NULL CHECK (output_sha256 ~ '^[a-f0-9]{64}$'),
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE(job_id,source_page_id,pass_kind,pass_number)
);
CREATE INDEX topo_model_passes_job ON topo_model_passes(job_id,source_page_id,pass_kind);

CREATE TABLE topo_source_checks (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  job_id uuid NOT NULL UNIQUE REFERENCES topo_record_jobs(id) ON DELETE RESTRICT,
  source_evidence_sha256 text NOT NULL CHECK (source_evidence_sha256 ~ '^[a-f0-9]{64}$'),
  source_sha256 text NOT NULL CHECK (source_sha256 ~ '^[a-f0-9]{64}$'),
  run_sha256 text NOT NULL CHECK (run_sha256 ~ '^[a-f0-9]{64}$'),
  inventory_sha256 text NOT NULL CHECK (inventory_sha256 ~ '^[a-f0-9]{64}$'),
  records_sha256 text NOT NULL CHECK (records_sha256 ~ '^[a-f0-9]{64}$'),
  census_sha256 text NOT NULL CHECK (census_sha256 ~ '^[a-f0-9]{64}$'),
  issues jsonb NOT NULL CHECK (jsonb_typeof(issues)='array'),
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE topo_image_assessments (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  job_id uuid NOT NULL REFERENCES topo_record_jobs(id) ON DELETE RESTRICT,
  source_page_id uuid NOT NULL REFERENCES source_pages(id) ON DELETE RESTRICT,
  image_sha256 text NOT NULL CHECK (image_sha256 ~ '^[a-f0-9]{64}$'),
  region_key text NOT NULL,
  decision text NOT NULL CHECK (decision IN ('cited_labels','no_route_labels','unresolved')),
  labels jsonb NOT NULL CHECK (jsonb_typeof(labels)='array'),
  source_pass_id uuid REFERENCES topo_model_passes(id) ON DELETE RESTRICT,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE(job_id,source_page_id,region_key)
);

CREATE TABLE topo_record_corrections (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  from_revision_id uuid NOT NULL REFERENCES topo_record_revisions(id) ON DELETE RESTRICT,
  to_revision_id uuid NOT NULL UNIQUE REFERENCES topo_record_revisions(id) ON DELETE RESTRICT,
  source_evidence_sha256 text NOT NULL CHECK (source_evidence_sha256 ~ '^[a-f0-9]{64}$'),
  issue_sha256 text NOT NULL CHECK (issue_sha256 ~ '^[a-f0-9]{64}$'),
  record_key text NOT NULL CHECK (record_key ~ '^[a-f0-9]{64}$'),
  source_page_id uuid NOT NULL REFERENCES source_pages(id) ON DELETE RESTRICT,
  field_name text NOT NULL,
  previous_value jsonb,
  corrected_value jsonb NOT NULL,
  cited_source_unit_key text NOT NULL CHECK (cited_source_unit_key ~ '^[a-f0-9]{64}$'),
  reason text NOT NULL CHECK (length(btrim(reason)) BETWEEN 1 AND 4000),
  reviewer_user_id uuid NOT NULL,
  request_id uuid NOT NULL UNIQUE,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE topo_image_corrections (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  from_revision_id uuid NOT NULL REFERENCES topo_record_revisions(id) ON DELETE RESTRICT,
  to_revision_id uuid NOT NULL UNIQUE REFERENCES topo_record_revisions(id) ON DELETE RESTRICT,
  source_evidence_sha256 text NOT NULL CHECK (source_evidence_sha256 ~ '^[a-f0-9]{64}$'),
  issue_sha256 text NOT NULL CHECK (issue_sha256 ~ '^[a-f0-9]{64}$'),
  source_page_id uuid NOT NULL REFERENCES source_pages(id) ON DELETE RESTRICT,
  image_sha256 text NOT NULL CHECK (image_sha256 ~ '^[a-f0-9]{64}$'),
  region_key text NOT NULL,
  decision text NOT NULL CHECK (decision IN ('cited_labels','no_route_labels')),
  labels jsonb NOT NULL CHECK (jsonb_typeof(labels)='array'),
  reason text NOT NULL CHECK (length(btrim(reason)) BETWEEN 1 AND 4000),
  reviewer_user_id uuid NOT NULL,
  request_id uuid NOT NULL UNIQUE,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TRIGGER topo_model_passes_append_only BEFORE UPDATE OR DELETE ON topo_model_passes
  FOR EACH ROW EXECUTE FUNCTION rockingest_reject_topo_revision_mutation();
CREATE TRIGGER topo_source_checks_append_only BEFORE UPDATE OR DELETE ON topo_source_checks
  FOR EACH ROW EXECUTE FUNCTION rockingest_reject_topo_revision_mutation();
CREATE TRIGGER topo_image_assessments_append_only BEFORE UPDATE OR DELETE ON topo_image_assessments
  FOR EACH ROW EXECUTE FUNCTION rockingest_reject_topo_revision_mutation();
CREATE TRIGGER topo_record_corrections_append_only BEFORE UPDATE OR DELETE ON topo_record_corrections
  FOR EACH ROW EXECUTE FUNCTION rockingest_reject_topo_revision_mutation();
CREATE TRIGGER topo_image_corrections_append_only BEFORE UPDATE OR DELETE ON topo_image_corrections
  FOR EACH ROW EXECUTE FUNCTION rockingest_reject_topo_revision_mutation();
