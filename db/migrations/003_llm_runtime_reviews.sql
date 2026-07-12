CREATE TABLE IF NOT EXISTS llm_runtime_reviews (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  ingestion_run_id uuid REFERENCES ingestion_runs(id) ON DELETE CASCADE,
  source_document_id uuid NOT NULL REFERENCES source_documents(id) ON DELETE CASCADE,
  source_page_id uuid REFERENCES source_pages(id) ON DELETE CASCADE,
  provider text NOT NULL,
  model text,
  prompt_version text NOT NULL,
  status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'reviewed', 'failed')),
  summary_json jsonb NOT NULL DEFAULT '{}'::jsonb,
  deterministic_candidate_count integer NOT NULL DEFAULT 0,
  confidence numeric,
  warnings jsonb NOT NULL DEFAULT '[]'::jsonb,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS llm_runtime_review_findings (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  review_id uuid NOT NULL REFERENCES llm_runtime_reviews(id) ON DELETE CASCADE,
  severity text NOT NULL CHECK (severity IN ('low', 'medium', 'high')),
  finding_type text NOT NULL CHECK (finding_type IN (
    'missing_candidate',
    'normalization_error',
    'wrong_candidate',
    'citation_error',
    'duplicate_candidate',
    'context_gap',
    'low_confidence',
    'other'
  )),
  entity_type candidate_entity_type,
  current_value_json jsonb,
  suggested_value_json jsonb,
  evidence_text text NOT NULL,
  citation_json jsonb NOT NULL DEFAULT '{}'::jsonb,
  reason text,
  status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'accepted', 'rejected')),
  created_candidate_id uuid REFERENCES candidate_entities(id) ON DELETE SET NULL,
  accepted_at timestamptz,
  rejected_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS deterministic_feedback_items (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  review_id uuid REFERENCES llm_runtime_reviews(id) ON DELETE CASCADE,
  component text NOT NULL,
  problem text NOT NULL,
  suggested_rule text NOT NULL,
  evidence_text text,
  severity text NOT NULL DEFAULT 'medium' CHECK (severity IN ('low', 'medium', 'high')),
  evidence_count integer NOT NULL DEFAULT 1,
  status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'useful', 'ignored', 'implemented')),
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS llm_runtime_reviews_page_idx ON llm_runtime_reviews (source_page_id, created_at DESC);
CREATE INDEX IF NOT EXISTS llm_runtime_reviews_status_idx ON llm_runtime_reviews (status, created_at DESC);
CREATE INDEX IF NOT EXISTS llm_runtime_review_findings_review_idx ON llm_runtime_review_findings (review_id, status);
CREATE INDEX IF NOT EXISTS llm_runtime_review_findings_status_idx ON llm_runtime_review_findings (status, severity);
CREATE INDEX IF NOT EXISTS deterministic_feedback_items_status_idx ON deterministic_feedback_items (status, severity);
