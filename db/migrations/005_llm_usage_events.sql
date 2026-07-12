CREATE TABLE IF NOT EXISTS llm_usage_events (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  ingestion_run_id uuid REFERENCES ingestion_runs(id) ON DELETE CASCADE,
  source_document_id uuid REFERENCES source_documents(id) ON DELETE CASCADE,
  source_page_id uuid REFERENCES source_pages(id) ON DELETE SET NULL,
  extraction_artifact_id uuid REFERENCES extraction_artifacts(id) ON DELETE SET NULL,
  runtime_review_id uuid REFERENCES llm_runtime_reviews(id) ON DELETE SET NULL,
  provider text NOT NULL,
  model text,
  task text NOT NULL,
  prompt_version text,
  response_id text,
  service_tier text,
  input_tokens integer,
  cached_input_tokens integer,
  output_tokens integer,
  reasoning_tokens integer,
  total_tokens integer,
  estimated_cost_amount numeric,
  estimated_cost_currency text,
  pricing_snapshot_json jsonb NOT NULL DEFAULT '{}'::jsonb,
  raw_usage_json jsonb NOT NULL DEFAULT '{}'::jsonb,
  metadata_json jsonb NOT NULL DEFAULT '{}'::jsonb,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS llm_usage_events_run_idx ON llm_usage_events (ingestion_run_id, created_at DESC);
CREATE INDEX IF NOT EXISTS llm_usage_events_document_idx ON llm_usage_events (source_document_id, created_at DESC);
CREATE INDEX IF NOT EXISTS llm_usage_events_page_idx ON llm_usage_events (source_page_id, created_at DESC);
CREATE INDEX IF NOT EXISTS llm_usage_events_task_idx ON llm_usage_events (task, created_at DESC);
CREATE INDEX IF NOT EXISTS llm_usage_events_response_idx ON llm_usage_events (response_id) WHERE response_id IS NOT NULL;
