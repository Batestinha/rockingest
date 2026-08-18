-- A SHA-256 identifies immutable bytes, not a single logical acquisition.
-- File uploads remain idempotent by hash, while independently captured web
-- snapshots may refer to the same bytes without sharing or mutating a row.
ALTER TABLE source_documents
  DROP CONSTRAINT IF EXISTS source_documents_sha256_key;

DROP INDEX IF EXISTS source_documents_sha256_key;

CREATE UNIQUE INDEX IF NOT EXISTS source_documents_file_upload_sha256_idx
  ON source_documents (sha256)
  WHERE source_kind = 'file_upload';
