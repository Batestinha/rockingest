CREATE TABLE IF NOT EXISTS training_campaigns (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  name text NOT NULL,
  status text NOT NULL DEFAULT 'draft' CHECK (status IN (
    'draft',
    'running',
    'passed',
    'failed',
    'blocked',
    'cancelled'
  )),
  max_iterations integer NOT NULL DEFAULT 5 CHECK (max_iterations > 0),
  acceptance_criteria_json jsonb NOT NULL DEFAULT '{}'::jsonb,
  current_iteration_id uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS training_campaign_documents (
  campaign_id uuid NOT NULL REFERENCES training_campaigns(id) ON DELETE CASCADE,
  source_document_id uuid NOT NULL REFERENCES source_documents(id) ON DELETE CASCADE,
  status text NOT NULL DEFAULT 'pending' CHECK (status IN (
    'pending',
    'queued',
    'processing',
    'passed',
    'failed',
    'blocked'
  )),
  latest_ingestion_run_id uuid REFERENCES ingestion_runs(id) ON DELETE SET NULL,
  latest_metrics_json jsonb NOT NULL DEFAULT '{}'::jsonb,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (campaign_id, source_document_id)
);

CREATE TABLE IF NOT EXISTS training_campaign_iterations (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  campaign_id uuid NOT NULL REFERENCES training_campaigns(id) ON DELETE CASCADE,
  iteration_number integer NOT NULL CHECK (iteration_number > 0),
  status text NOT NULL DEFAULT 'queued' CHECK (status IN (
    'queued',
    'processing',
    'passed',
    'failed',
    'blocked'
  )),
  parser_version text,
  started_at timestamptz NOT NULL DEFAULT now(),
  completed_at timestamptz,
  summary_json jsonb NOT NULL DEFAULT '{}'::jsonb,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (campaign_id, iteration_number)
);

ALTER TABLE training_campaigns
  ADD CONSTRAINT training_campaigns_current_iteration_fkey
  FOREIGN KEY (current_iteration_id)
  REFERENCES training_campaign_iterations(id)
  ON DELETE SET NULL;

CREATE TABLE IF NOT EXISTS training_campaign_metrics (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  campaign_id uuid NOT NULL REFERENCES training_campaigns(id) ON DELETE CASCADE,
  iteration_id uuid NOT NULL REFERENCES training_campaign_iterations(id) ON DELETE CASCADE,
  source_document_id uuid NOT NULL REFERENCES source_documents(id) ON DELETE CASCADE,
  ingestion_run_id uuid REFERENCES ingestion_runs(id) ON DELETE SET NULL,
  status text NOT NULL DEFAULT 'pending' CHECK (status IN (
    'pending',
    'queued',
    'processing',
    'passed',
    'failed',
    'blocked'
  )),
  pages_total integer NOT NULL DEFAULT 0,
  pages_reviewed integer NOT NULL DEFAULT 0,
  review_failures integer NOT NULL DEFAULT 0,
  high_findings integer NOT NULL DEFAULT 0,
  medium_critical_findings integer NOT NULL DEFAULT 0,
  total_candidate_count integer NOT NULL DEFAULT 0,
  route_candidate_count integer NOT NULL DEFAULT 0,
  duplicate_candidate_count integer NOT NULL DEFAULT 0,
  route_table_pages_without_routes integer NOT NULL DEFAULT 0,
  passed boolean NOT NULL DEFAULT false,
  metrics_json jsonb NOT NULL DEFAULT '{}'::jsonb,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (iteration_id, source_document_id)
);

CREATE INDEX IF NOT EXISTS training_campaigns_status_idx
  ON training_campaigns (status, updated_at DESC);

CREATE INDEX IF NOT EXISTS training_campaign_documents_document_idx
  ON training_campaign_documents (source_document_id, updated_at DESC);

CREATE INDEX IF NOT EXISTS training_campaign_iterations_campaign_idx
  ON training_campaign_iterations (campaign_id, iteration_number DESC);

CREATE INDEX IF NOT EXISTS training_campaign_metrics_campaign_idx
  ON training_campaign_metrics (campaign_id, iteration_id);
