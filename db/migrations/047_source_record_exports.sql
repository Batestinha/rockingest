-- Source-to-record revisions are independent of parser candidates and patch campaigns.
-- Reprocessing appends a new revision; historical source evidence is never changed.
CREATE TABLE topo_record_revisions (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  source_document_id uuid NOT NULL REFERENCES source_documents(id) ON DELETE RESTRICT,
  ingestion_run_id uuid NOT NULL REFERENCES ingestion_runs(id) ON DELETE RESTRICT,
  source_sha256 text NOT NULL CHECK (source_sha256 ~ '^[a-f0-9]{64}$'),
  run_sha256 text NOT NULL CHECK (run_sha256 ~ '^[a-f0-9]{64}$'),
  source_evidence_sha256 text NOT NULL CHECK (source_evidence_sha256 ~ '^[a-f0-9]{64}$'),
  inventory_sha256 text NOT NULL CHECK (inventory_sha256 ~ '^[a-f0-9]{64}$'),
  records_sha256 text NOT NULL CHECK (records_sha256 ~ '^[a-f0-9]{64}$'),
  source_units jsonb NOT NULL CHECK (jsonb_typeof(source_units)='array'),
  records jsonb NOT NULL CHECK (jsonb_typeof(records)='array'),
  verification_receipt jsonb NOT NULL CHECK (jsonb_typeof(verification_receipt)='object'),
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX topo_record_revisions_latest ON topo_record_revisions(source_document_id,created_at DESC,id DESC);

CREATE TABLE topo_page_visual_checks (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  revision_id uuid NOT NULL REFERENCES topo_record_revisions(id) ON DELETE RESTRICT,
  source_document_id uuid NOT NULL REFERENCES source_documents(id) ON DELETE RESTRICT,
  source_page_id uuid NOT NULL REFERENCES source_pages(id) ON DELETE RESTRICT,
  source_evidence_sha256 text NOT NULL CHECK (source_evidence_sha256 ~ '^[a-f0-9]{64}$'),
  page_records_sha256 text NOT NULL CHECK (page_records_sha256 ~ '^[a-f0-9]{64}$'),
  decision text NOT NULL CHECK (decision IN ('verified','needs_correction')),
  note text NOT NULL CHECK(length(btrim(note)) BETWEEN 1 AND 4000),
  reviewer_user_id uuid NOT NULL,
  request_id uuid NOT NULL UNIQUE,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX topo_page_visual_checks_latest ON topo_page_visual_checks(source_document_id,source_page_id,created_at DESC,id DESC);

CREATE TABLE topo_export_approvals (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  revision_id uuid NOT NULL UNIQUE REFERENCES topo_record_revisions(id) ON DELETE RESTRICT,
  source_document_id uuid NOT NULL REFERENCES source_documents(id) ON DELETE RESTRICT,
  review_set_sha256 text NOT NULL CHECK (review_set_sha256 ~ '^[a-f0-9]{64}$'),
  approved_by_user_id uuid NOT NULL,
  request_id uuid NOT NULL UNIQUE,
  artifact jsonb NOT NULL CHECK (jsonb_typeof(artifact)='object'),
  artifact_sha256 text NOT NULL CHECK (artifact_sha256 ~ '^[a-f0-9]{64}$'),
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX topo_export_approvals_document ON topo_export_approvals(source_document_id,created_at DESC,id DESC);

CREATE FUNCTION rockingest_reject_topo_revision_mutation() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'Topo evidence and approved exports are append-only';
END $$;
CREATE TRIGGER topo_record_revisions_append_only BEFORE UPDATE OR DELETE ON topo_record_revisions
  FOR EACH ROW EXECUTE FUNCTION rockingest_reject_topo_revision_mutation();
CREATE TRIGGER topo_page_visual_checks_append_only BEFORE UPDATE OR DELETE ON topo_page_visual_checks
  FOR EACH ROW EXECUTE FUNCTION rockingest_reject_topo_revision_mutation();
CREATE TRIGGER topo_export_approvals_append_only BEFORE UPDATE OR DELETE ON topo_export_approvals
  FOR EACH ROW EXECUTE FUNCTION rockingest_reject_topo_revision_mutation();
