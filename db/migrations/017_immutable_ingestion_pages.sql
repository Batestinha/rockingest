ALTER TABLE source_documents
  ADD COLUMN IF NOT EXISTS source_kind text NOT NULL DEFAULT 'file_upload';

ALTER TABLE source_documents
  DROP CONSTRAINT IF EXISTS source_documents_source_kind_check,
  ADD CONSTRAINT source_documents_source_kind_check CHECK (source_kind IN (
    'file_upload',
    'web_snapshot'
  ));

ALTER TABLE source_documents
  ADD COLUMN IF NOT EXISTS captured_at timestamptz;

UPDATE source_documents
SET captured_at = created_at
WHERE captured_at IS NULL;

ALTER TABLE source_documents
  ALTER COLUMN captured_at SET DEFAULT now(),
  ALTER COLUMN captured_at SET NOT NULL;

ALTER TABLE ingestion_runs
  ADD CONSTRAINT ingestion_runs_id_source_document_key UNIQUE (id, source_document_id);

ALTER TABLE source_pages
  ADD COLUMN IF NOT EXISTS ingestion_run_id uuid;

UPDATE source_pages p
SET ingestion_run_id = COALESCE(
  (
    SELECT a.ingestion_run_id
    FROM extraction_artifacts a
    JOIN ingestion_runs artifact_run ON artifact_run.id = a.ingestion_run_id
    WHERE a.source_page_id = p.id
      AND artifact_run.source_document_id = p.source_document_id
    ORDER BY a.created_at DESC, a.id DESC
    LIMIT 1
  ),
  (
    SELECT r.id
    FROM ingestion_runs r
    WHERE r.source_document_id = p.source_document_id
    ORDER BY
      CASE WHEN r.status = 'queued' THEN 1 ELSE 0 END,
      r.created_at DESC,
      r.id DESC
    LIMIT 1
  )
)
WHERE p.ingestion_run_id IS NULL;

DO $$
BEGIN
  IF EXISTS (
    SELECT 1
    FROM source_pages
    WHERE ingestion_run_id IS NULL
  ) THEN
    RAISE EXCEPTION 'Cannot make source pages run-scoped: one or more existing pages have no ingestion run';
  END IF;
END
$$;

ALTER TABLE source_pages
  ALTER COLUMN ingestion_run_id SET NOT NULL,
  DROP CONSTRAINT IF EXISTS source_pages_source_document_id_page_number_key,
  ADD CONSTRAINT source_pages_ingestion_run_page_number_key UNIQUE (ingestion_run_id, page_number),
  ADD CONSTRAINT source_pages_run_document_fkey
    FOREIGN KEY (ingestion_run_id, source_document_id)
    REFERENCES ingestion_runs (id, source_document_id)
    ON DELETE CASCADE;

CREATE INDEX IF NOT EXISTS source_pages_document_run_page_idx
  ON source_pages (source_document_id, ingestion_run_id, page_number);

CREATE UNIQUE INDEX IF NOT EXISTS ingestion_runs_one_active_per_document_idx
  ON ingestion_runs (source_document_id)
  WHERE status IN ('queued', 'processing');

CREATE INDEX IF NOT EXISTS candidate_entities_run_review_state_idx
  ON candidate_entities (ingestion_run_id, review_state, created_at);

CREATE UNIQUE INDEX IF NOT EXISTS candidate_entities_run_fingerprint_idx
  ON candidate_entities (
    ingestion_run_id,
    ((normalized_payload->>'candidateFingerprint'))
  )
  WHERE NULLIF(normalized_payload->>'candidateFingerprint', '') IS NOT NULL;
