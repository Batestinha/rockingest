ALTER TABLE source_citations
  ADD COLUMN IF NOT EXISTS source_url text,
  ADD COLUMN IF NOT EXISTS captured_at timestamptz,
  ADD COLUMN IF NOT EXISTS snapshot_sha256 text,
  ADD COLUMN IF NOT EXISTS content_sha256 text,
  ADD COLUMN IF NOT EXISTS semantic_sha256 text,
  ADD COLUMN IF NOT EXISTS source_locator jsonb;

ALTER TABLE source_citations
  DROP CONSTRAINT IF EXISTS source_citations_snapshot_sha256_check,
  ADD CONSTRAINT source_citations_snapshot_sha256_check CHECK (
    snapshot_sha256 IS NULL OR snapshot_sha256 ~ '^[0-9a-f]{64}$'
  ),
  DROP CONSTRAINT IF EXISTS source_citations_content_sha256_check,
  ADD CONSTRAINT source_citations_content_sha256_check CHECK (
    content_sha256 IS NULL OR content_sha256 ~ '^[0-9a-f]{64}$'
  ),
  DROP CONSTRAINT IF EXISTS source_citations_semantic_sha256_check,
  ADD CONSTRAINT source_citations_semantic_sha256_check CHECK (
    semantic_sha256 IS NULL OR semantic_sha256 ~ '^[0-9a-f]{64}$'
  ),
  DROP CONSTRAINT IF EXISTS source_citations_source_locator_check,
  ADD CONSTRAINT source_citations_source_locator_check CHECK (
    source_locator IS NULL OR jsonb_typeof(source_locator) = 'object'
  );

CREATE INDEX IF NOT EXISTS source_citations_source_url_idx
  ON source_citations (source_url)
  WHERE source_url IS NOT NULL;
