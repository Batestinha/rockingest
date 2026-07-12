ALTER TABLE llm_runtime_reviews
  ADD COLUMN IF NOT EXISTS deterministic_parser_version text NOT NULL DEFAULT 'worker-heuristic-v1';

CREATE TABLE IF NOT EXISTS parser_gap_clusters (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  status text NOT NULL DEFAULT 'collecting' CHECK (status IN (
    'collecting',
    'eligible',
    'patching',
    'pr_opened',
    'merged',
    'rejected',
    'superseded'
  )),
  component text NOT NULL,
  gap_key text NOT NULL,
  summary text NOT NULL,
  parser_version text NOT NULL,
  severity text NOT NULL DEFAULT 'medium' CHECK (severity IN ('low', 'medium', 'high')),
  accepted_count integer NOT NULL DEFAULT 0,
  rejected_count integer NOT NULL DEFAULT 0,
  source_document_count integer NOT NULL DEFAULT 0,
  finding_count integer NOT NULL DEFAULT 0,
  feedback_count integer NOT NULL DEFAULT 0,
  eligibility_json jsonb NOT NULL DEFAULT '{}'::jsonb,
  branch_name text,
  pr_url text,
  first_seen_at timestamptz,
  last_seen_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (parser_version, gap_key)
);

CREATE TABLE IF NOT EXISTS parser_gap_evidence (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  cluster_id uuid NOT NULL REFERENCES parser_gap_clusters(id) ON DELETE CASCADE,
  source_kind text NOT NULL CHECK (source_kind IN ('runtime_review_finding', 'deterministic_feedback')),
  source_id uuid NOT NULL,
  source_document_id uuid NOT NULL REFERENCES source_documents(id) ON DELETE CASCADE,
  source_page_id uuid REFERENCES source_pages(id) ON DELETE SET NULL,
  review_id uuid REFERENCES llm_runtime_reviews(id) ON DELETE CASCADE,
  parser_version text NOT NULL,
  component text NOT NULL,
  gap_key text NOT NULL,
  human_status text NOT NULL,
  severity text NOT NULL DEFAULT 'medium' CHECK (severity IN ('low', 'medium', 'high')),
  finding_type text,
  entity_type candidate_entity_type,
  evidence_text text,
  problem text,
  suggested_rule text,
  current_value_json jsonb,
  suggested_value_json jsonb,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (source_kind, source_id, parser_version)
);

CREATE TABLE IF NOT EXISTS auto_patch_runs (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  cluster_id uuid NOT NULL REFERENCES parser_gap_clusters(id) ON DELETE CASCADE,
  base_branch text NOT NULL DEFAULT 'main',
  branch_name text NOT NULL,
  base_sha text,
  commit_sha text,
  status text NOT NULL DEFAULT 'queued' CHECK (status IN (
    'queued',
    'branch_created',
    'tests_generated',
    'patched',
    'pr_opened',
    'failed',
    'cancelled'
  )),
  test_report_json jsonb NOT NULL DEFAULT '{}'::jsonb,
  eval_report_json jsonb NOT NULL DEFAULT '{}'::jsonb,
  pr_url text,
  error_message text,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS parser_gap_clusters_status_idx ON parser_gap_clusters (status, updated_at DESC);
CREATE INDEX IF NOT EXISTS parser_gap_clusters_parser_version_idx ON parser_gap_clusters (parser_version, status);
CREATE INDEX IF NOT EXISTS parser_gap_evidence_cluster_idx ON parser_gap_evidence (cluster_id, human_status);
CREATE INDEX IF NOT EXISTS parser_gap_evidence_source_document_idx ON parser_gap_evidence (source_document_id);
CREATE INDEX IF NOT EXISTS auto_patch_runs_cluster_idx ON auto_patch_runs (cluster_id, created_at DESC);
