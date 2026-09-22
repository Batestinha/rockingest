-- Received bytes are mutable preparation inputs, never publication sources.
CREATE TABLE ingest_batches (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  owner_user_id uuid NOT NULL,
  label text NOT NULL CHECK (length(label) BETWEEN 1 AND 255),
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE workspace_documents (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE source_captures (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  batch_id uuid REFERENCES ingest_batches(id),
  owner_user_id uuid,
  upload_id uuid UNIQUE REFERENCES source_upload_sessions(id),
  parent_capture_id uuid REFERENCES source_captures(id),
  workspace_document_id uuid REFERENCES workspace_documents(id),
  filename text NOT NULL,
  media_type text NOT NULL,
  input_sha256 text NOT NULL CHECK (input_sha256 ~ '^[a-f0-9]{64}$'),
  size_bytes bigint NOT NULL CHECK (size_bytes BETWEEN 1 AND 10000000000),
  received_path text NOT NULL UNIQUE,
  origin jsonb NOT NULL DEFAULT '{}'::jsonb,
  content_hint text NOT NULL DEFAULT 'auto' CHECK (content_hint IN ('auto','guidebook','topo','general')),
  state text NOT NULL DEFAULT 'queued' CHECK (state IN ('queued','preparing','failed','promoted','expanded','cancelled')),
  source_document_id uuid REFERENCES source_documents(id),
  deletion_state text NOT NULL DEFAULT 'retained' CHECK (deletion_state IN ('retained','pending','deleted')),
  deletion_receipt jsonb,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  CHECK ((deletion_state='deleted') = (deletion_receipt IS NOT NULL)),
  CHECK (deletion_state='retained' OR (state='promoted' AND media_type='application/pdf')),
  CHECK (state<>'promoted' OR source_document_id IS NOT NULL)
);
CREATE TABLE capture_preparation_jobs (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  capture_id uuid NOT NULL REFERENCES source_captures(id),
  attempt integer NOT NULL CHECK (attempt>0),
  state text NOT NULL DEFAULT 'queued' CHECK (state IN ('queued','running','succeeded','failed','cancelled')),
  phase text NOT NULL DEFAULT 'inspection',
  recipe_version text NOT NULL,
  checkpoint jsonb NOT NULL DEFAULT '{}'::jsonb,
  error_code text,
  lease_token uuid,
  lease_expires_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  completed_at timestamptz,
  UNIQUE(capture_id,attempt)
);
CREATE UNIQUE INDEX capture_preparation_one_live ON capture_preparation_jobs(capture_id) WHERE state IN ('queued','running');
CREATE TABLE source_cleanup_receipts (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  capture_id uuid NOT NULL REFERENCES source_captures(id),
  job_id uuid NOT NULL UNIQUE REFERENCES capture_preparation_jobs(id),
  source_document_id uuid NOT NULL REFERENCES source_documents(id),
  input_sha256 text NOT NULL CHECK (input_sha256 ~ '^[a-f0-9]{64}$'),
  output_sha256 text NOT NULL CHECK (output_sha256 ~ '^[a-f0-9]{64}$'),
  recipe_version text NOT NULL,
  tool_versions jsonb NOT NULL,
  page_mapping jsonb NOT NULL,
  validation jsonb NOT NULL CHECK (validation->>'passed'='true'),
  conversion jsonb,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE source_versions (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  workspace_document_id uuid NOT NULL REFERENCES workspace_documents(id),
  source_document_id uuid NOT NULL REFERENCES source_documents(id),
  predecessor_id uuid REFERENCES source_versions(id),
  cleanup_receipt_id uuid REFERENCES source_cleanup_receipts(id),
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE(workspace_document_id,source_document_id)
);
CREATE TABLE archive_entries (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  archive_capture_id uuid NOT NULL REFERENCES source_captures(id),
  normalized_path text NOT NULL,
  entry_sha256 text NOT NULL CHECK (entry_sha256 ~ '^[a-f0-9]{64}$'),
  size_bytes bigint NOT NULL CHECK(size_bytes>=0),
  capture_id uuid REFERENCES source_captures(id),
  skipped_reason text,
  UNIQUE(archive_capture_id,normalized_path),
  CHECK ((capture_id IS NOT NULL) <> (skipped_reason IS NOT NULL))
);
CREATE TABLE processing_checkpoints (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  resource_type text NOT NULL,
  resource_id uuid NOT NULL,
  phase text NOT NULL,
  state text NOT NULL,
  evidence jsonb NOT NULL DEFAULT '{}'::jsonb,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE FUNCTION protect_preparation_history() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN RAISE EXCEPTION 'preparation history is immutable'; END; $$;
DO $$ DECLARE relation text; BEGIN
  FOREACH relation IN ARRAY ARRAY['source_cleanup_receipts','source_versions','archive_entries','processing_checkpoints'] LOOP
    EXECUTE format('CREATE TRIGGER immutable_preparation_history BEFORE UPDATE OR DELETE ON %I FOR EACH ROW EXECUTE FUNCTION protect_preparation_history()', relation);
  END LOOP;
END $$;
CREATE FUNCTION protect_capture_identity() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP='DELETE' THEN RAISE EXCEPTION 'capture receipts are retained'; END IF;
  IF (to_jsonb(OLD)-ARRAY['state','source_document_id','workspace_document_id','deletion_state','deletion_receipt','updated_at']) IS DISTINCT FROM
     (to_jsonb(NEW)-ARRAY['state','source_document_id','workspace_document_id','deletion_state','deletion_receipt','updated_at']) OR
     (OLD.state IN ('promoted','expanded','cancelled') AND (OLD.state,OLD.source_document_id,OLD.workspace_document_id) IS DISTINCT FROM (NEW.state,NEW.source_document_id,NEW.workspace_document_id)) OR
     (OLD.deletion_receipt IS NOT NULL AND OLD.deletion_receipt IS DISTINCT FROM NEW.deletion_receipt) THEN
    RAISE EXCEPTION 'capture identity and terminal receipts are immutable';
  END IF;
  RETURN NEW;
END; $$;
CREATE TRIGGER source_captures_protected BEFORE UPDATE OR DELETE ON source_captures FOR EACH ROW EXECUTE FUNCTION protect_capture_identity();
ALTER TABLE source_upload_sessions ADD COLUMN batch_id uuid REFERENCES ingest_batches(id);
ALTER TABLE source_upload_sessions ADD COLUMN content_hint text NOT NULL DEFAULT 'auto' CHECK(content_hint IN ('auto','guidebook','topo','general'));
ALTER TABLE source_upload_sessions ADD COLUMN capture_id uuid REFERENCES source_captures(id);
-- Discover the named check without depending on Postgres' generated numbering.
DO $$ DECLARE item record; BEGIN
  FOR item IN SELECT conname FROM pg_constraint WHERE conrelid='source_upload_sessions'::regclass
    AND contype='c' AND pg_get_constraintdef(oid) LIKE '%completion_result%source_document_id%' LOOP
    EXECUTE format('ALTER TABLE source_upload_sessions DROP CONSTRAINT %I',item.conname);
  END LOOP;
END $$;
ALTER TABLE source_upload_sessions ADD CONSTRAINT completed_capture_receipt CHECK
  ((status='completed') = (completion_result IS NOT NULL AND (source_document_id IS NOT NULL OR capture_id IS NOT NULL)));
