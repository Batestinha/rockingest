ALTER TABLE ingestion_runs
  ADD COLUMN service_class text NOT NULL DEFAULT 'foreground',
  ADD COLUMN next_page_number integer NOT NULL DEFAULT 1,
  ADD COLUMN page_count integer,
  ADD COLUMN checkpoint_at timestamptz,
  ADD COLUMN lease_expires_at timestamptz;

UPDATE ingestion_runs run
SET service_class = 'background'
FROM source_documents document
WHERE document.id = run.source_document_id
  AND document.source_kind = 'web_snapshot';

ALTER TABLE ingestion_runs
  ADD CONSTRAINT ingestion_runs_service_class_check
    CHECK (service_class IN ('foreground', 'background')),
  ADD CONSTRAINT ingestion_runs_page_checkpoint_check
    CHECK (next_page_number >= 1 AND (page_count IS NULL OR page_count >= 0));

CREATE INDEX ingestion_runs_schedulable_idx
  ON ingestion_runs (service_class, created_at, id)
  WHERE status IN ('queued', 'processing');
