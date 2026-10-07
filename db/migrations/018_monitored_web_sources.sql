CREATE TABLE IF NOT EXISTS web_sources (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  display_name text NOT NULL,
  start_url text NOT NULL,
  normalized_url text NOT NULL UNIQUE,
  monitoring_status text NOT NULL DEFAULT 'active' CHECK (monitoring_status IN (
    'active',
    'paused',
    'archived'
  )),
  check_interval_minutes integer NOT NULL DEFAULT 1440 CHECK (
    check_interval_minutes BETWEEN 5 AND 525600
  ),
  crawl_config_json jsonb NOT NULL DEFAULT '{}'::jsonb,
  source_rights text NOT NULL DEFAULT 'unknown',
  last_checked_at timestamptz,
  next_check_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS web_source_checks (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  web_source_id uuid NOT NULL REFERENCES web_sources(id) ON DELETE CASCADE,
  trigger_kind text NOT NULL CHECK (trigger_kind IN (
    'initial',
    'manual',
    'scheduled'
  )),
  status text NOT NULL DEFAULT 'queued' CHECK (status IN (
    'queued',
    'processing',
    'completed',
    'failed',
    'cancelled'
  )),
  settings_snapshot_json jsonb NOT NULL DEFAULT '{}'::jsonb,
  result_summary_json jsonb NOT NULL DEFAULT '{}'::jsonb,
  error_message text,
  requested_at timestamptz NOT NULL DEFAULT now(),
  started_at timestamptz,
  completed_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS web_page_versions (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  web_source_id uuid NOT NULL REFERENCES web_sources(id) ON DELETE RESTRICT,
  requested_url text NOT NULL,
  normalized_url text NOT NULL,
  final_url text NOT NULL,
  canonical_url text,
  title text,
  media_type text NOT NULL DEFAULT 'text/html',
  http_status integer NOT NULL CHECK (http_status BETWEEN 100 AND 599),
  content_sha256 text NOT NULL CHECK (content_sha256 ~ '^[0-9a-f]{64}$'),
  semantic_sha256 text NOT NULL CHECK (semantic_sha256 ~ '^[0-9a-f]{64}$'),
  relevant_asset_sha256s text[] NOT NULL DEFAULT '{}'::text[],
  change_fingerprint_sha256 text NOT NULL CHECK (change_fingerprint_sha256 ~ '^[0-9a-f]{64}$'),
  content_storage_path text NOT NULL,
  screenshot_sha256 text CHECK (
    screenshot_sha256 IS NULL OR screenshot_sha256 ~ '^[0-9a-f]{64}$'
  ),
  screenshot_storage_path text,
  response_headers_json jsonb NOT NULL DEFAULT '{}'::jsonb,
  capture_metadata_json jsonb NOT NULL DEFAULT '{}'::jsonb,
  captured_at timestamptz NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (web_source_id, normalized_url, content_sha256, change_fingerprint_sha256),
  CHECK (
    (screenshot_sha256 IS NULL AND screenshot_storage_path IS NULL)
    OR (screenshot_sha256 IS NOT NULL AND screenshot_storage_path IS NOT NULL)
  )
);

CREATE TABLE IF NOT EXISTS web_snapshots (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  web_source_id uuid NOT NULL REFERENCES web_sources(id) ON DELETE RESTRICT,
  web_source_check_id uuid NOT NULL UNIQUE REFERENCES web_source_checks(id) ON DELETE CASCADE,
  source_document_id uuid UNIQUE REFERENCES source_documents(id) ON DELETE SET NULL,
  status text NOT NULL CHECK (status IN ('completed', 'partial')),
  manifest_sha256 text NOT NULL CHECK (manifest_sha256 ~ '^[0-9a-f]{64}$'),
  manifest_storage_path text NOT NULL,
  page_count integer NOT NULL DEFAULT 0 CHECK (page_count >= 0),
  change_count integer NOT NULL DEFAULT 0 CHECK (change_count >= 0),
  captured_at timestamptz NOT NULL,
  metadata_json jsonb NOT NULL DEFAULT '{}'::jsonb,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS web_snapshot_pages (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  web_snapshot_id uuid NOT NULL REFERENCES web_snapshots(id) ON DELETE CASCADE,
  web_page_version_id uuid NOT NULL REFERENCES web_page_versions(id) ON DELETE RESTRICT,
  page_number integer NOT NULL CHECK (page_number > 0),
  page_key text NOT NULL,
  source_url text NOT NULL,
  source_title text,
  metadata_json jsonb NOT NULL DEFAULT '{}'::jsonb,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (web_snapshot_id, page_number),
  UNIQUE (web_snapshot_id, page_key),
  UNIQUE (web_snapshot_id, web_page_version_id)
);

CREATE TABLE IF NOT EXISTS web_source_changes (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  web_source_id uuid NOT NULL REFERENCES web_sources(id) ON DELETE RESTRICT,
  web_source_check_id uuid NOT NULL REFERENCES web_source_checks(id) ON DELETE CASCADE,
  previous_snapshot_id uuid REFERENCES web_snapshots(id) ON DELETE SET NULL,
  current_snapshot_id uuid NOT NULL REFERENCES web_snapshots(id) ON DELETE CASCADE,
  normalized_url text NOT NULL,
  change_type text NOT NULL CHECK (change_type IN ('added', 'modified', 'removed')),
  previous_page_version_id uuid REFERENCES web_page_versions(id) ON DELETE SET NULL,
  current_page_version_id uuid REFERENCES web_page_versions(id) ON DELETE SET NULL,
  risk_class text NOT NULL DEFAULT 'low' CHECK (risk_class IN ('low', 'medium', 'high')),
  review_status text NOT NULL DEFAULT 'pending' CHECK (review_status IN (
    'pending',
    'approved',
    'rejected',
    'needs_context'
  )),
  safety_sensitive boolean NOT NULL DEFAULT false,
  reviewer_id uuid REFERENCES reviewers(id) ON DELETE SET NULL,
  reviewed_at timestamptz,
  review_notes text,
  change_summary_json jsonb NOT NULL DEFAULT '{}'::jsonb,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (web_source_check_id, normalized_url),
  CHECK (
    (change_type = 'added' AND current_page_version_id IS NOT NULL)
    OR (change_type = 'removed' AND previous_page_version_id IS NOT NULL)
    OR (
      change_type = 'modified'
      AND previous_page_version_id IS NOT NULL
      AND current_page_version_id IS NOT NULL
    )
  )
);

CREATE TABLE IF NOT EXISTS web_source_change_reviews (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  web_source_change_id uuid NOT NULL REFERENCES web_source_changes(id) ON DELETE CASCADE,
  reviewer_id uuid REFERENCES reviewers(id) ON DELETE SET NULL,
  decision text NOT NULL CHECK (decision IN ('approved', 'rejected', 'needs_context')),
  notes text,
  created_at timestamptz NOT NULL DEFAULT now()
);

ALTER TABLE source_pages
  ADD COLUMN IF NOT EXISTS web_snapshot_page_id uuid REFERENCES web_snapshot_pages(id) ON DELETE SET NULL,
  ADD COLUMN IF NOT EXISTS source_url text,
  ADD COLUMN IF NOT EXISTS source_title text;

CREATE UNIQUE INDEX IF NOT EXISTS web_source_checks_one_active_idx
  ON web_source_checks (web_source_id)
  WHERE status IN ('queued', 'processing');

CREATE INDEX IF NOT EXISTS web_sources_monitoring_due_idx
  ON web_sources (monitoring_status, next_check_at)
  WHERE monitoring_status = 'active';

CREATE INDEX IF NOT EXISTS web_sources_display_name_trgm_idx
  ON web_sources USING gin (display_name gin_trgm_ops);

CREATE INDEX IF NOT EXISTS web_sources_start_url_trgm_idx
  ON web_sources USING gin (start_url gin_trgm_ops);

CREATE INDEX IF NOT EXISTS web_source_checks_source_requested_idx
  ON web_source_checks (web_source_id, requested_at DESC);

CREATE INDEX IF NOT EXISTS web_source_checks_queue_idx
  ON web_source_checks (status, requested_at ASC)
  WHERE status = 'queued';

CREATE INDEX IF NOT EXISTS web_page_versions_source_url_captured_idx
  ON web_page_versions (web_source_id, normalized_url, captured_at DESC);

CREATE INDEX IF NOT EXISTS web_page_versions_content_sha_idx
  ON web_page_versions (content_sha256);

CREATE INDEX IF NOT EXISTS web_page_versions_change_fingerprint_idx
  ON web_page_versions (web_source_id, normalized_url, change_fingerprint_sha256);

CREATE INDEX IF NOT EXISTS web_snapshots_source_captured_idx
  ON web_snapshots (web_source_id, captured_at DESC);

CREATE INDEX IF NOT EXISTS web_snapshot_pages_version_idx
  ON web_snapshot_pages (web_page_version_id);

CREATE INDEX IF NOT EXISTS web_source_changes_source_created_idx
  ON web_source_changes (web_source_id, created_at DESC);

CREATE INDEX IF NOT EXISTS web_source_changes_snapshot_idx
  ON web_source_changes (current_snapshot_id, change_type);

CREATE INDEX IF NOT EXISTS web_source_changes_review_queue_idx
  ON web_source_changes (review_status, safety_sensitive DESC, risk_class, created_at ASC);

CREATE INDEX IF NOT EXISTS web_source_change_reviews_change_idx
  ON web_source_change_reviews (web_source_change_id, created_at DESC);

CREATE INDEX IF NOT EXISTS source_pages_web_snapshot_page_idx
  ON source_pages (web_snapshot_page_id)
  WHERE web_snapshot_page_id IS NOT NULL;
