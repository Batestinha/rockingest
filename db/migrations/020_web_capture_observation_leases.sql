ALTER TABLE web_source_checks
  ADD COLUMN IF NOT EXISTS attempt_count integer NOT NULL DEFAULT 0,
  ADD COLUMN IF NOT EXISTS lease_token uuid,
  ADD COLUMN IF NOT EXISTS lease_expires_at timestamptz,
  ADD COLUMN IF NOT EXISTS heartbeat_at timestamptz;

UPDATE web_source_checks
SET attempt_count = GREATEST(attempt_count, 1),
    lease_token = COALESCE(lease_token, uuid_generate_v4()),
    lease_expires_at = COALESCE(lease_expires_at, now()),
    heartbeat_at = COALESCE(heartbeat_at, updated_at, started_at, now())
WHERE status = 'processing';

ALTER TABLE web_source_checks
  DROP CONSTRAINT IF EXISTS web_source_checks_attempt_count_check,
  ADD CONSTRAINT web_source_checks_attempt_count_check CHECK (attempt_count >= 0),
  DROP CONSTRAINT IF EXISTS web_source_checks_lease_tuple_check,
  ADD CONSTRAINT web_source_checks_lease_tuple_check CHECK (
    (
      status <> 'processing'
      AND lease_token IS NULL
      AND lease_expires_at IS NULL
      AND heartbeat_at IS NULL
    )
    OR (
      status = 'processing'
      AND lease_token IS NOT NULL
      AND lease_expires_at IS NOT NULL
      AND heartbeat_at IS NOT NULL
    )
  );

CREATE INDEX IF NOT EXISTS web_source_checks_processing_lease_idx
  ON web_source_checks (status, lease_expires_at, requested_at)
  WHERE status = 'processing';

ALTER TABLE web_snapshots
  ADD COLUMN IF NOT EXISTS archive_sha256 text,
  ADD COLUMN IF NOT EXISTS archive_storage_path text;

UPDATE web_snapshots snapshot
SET archive_sha256 = document.sha256,
    archive_storage_path = document.storage_path
FROM source_documents document
WHERE document.id = snapshot.source_document_id
  AND snapshot.archive_sha256 IS NULL
  AND snapshot.archive_storage_path IS NULL;

ALTER TABLE web_snapshots
  DROP CONSTRAINT IF EXISTS web_snapshots_archive_sha256_check,
  ADD CONSTRAINT web_snapshots_archive_sha256_check CHECK (
    archive_sha256 IS NULL OR archive_sha256 ~ '^[0-9a-f]{64}$'
  ),
  DROP CONSTRAINT IF EXISTS web_snapshots_archive_tuple_check,
  ADD CONSTRAINT web_snapshots_archive_tuple_check CHECK (
    (archive_sha256 IS NULL AND archive_storage_path IS NULL)
    OR (archive_sha256 IS NOT NULL AND archive_storage_path IS NOT NULL)
  );

CREATE INDEX IF NOT EXISTS web_snapshots_archive_sha_idx
  ON web_snapshots (archive_sha256)
  WHERE archive_sha256 IS NOT NULL;
