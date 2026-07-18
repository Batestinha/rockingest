CREATE TABLE IF NOT EXISTS training_campaign_events (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  campaign_id uuid NOT NULL REFERENCES training_campaigns(id) ON DELETE CASCADE,
  iteration_id uuid REFERENCES training_campaign_iterations(id) ON DELETE SET NULL,
  source_document_id uuid REFERENCES source_documents(id) ON DELETE SET NULL,
  ingestion_run_id uuid REFERENCES ingestion_runs(id) ON DELETE SET NULL,
  source_page_id uuid REFERENCES source_pages(id) ON DELETE SET NULL,
  event_type text NOT NULL,
  phase text NOT NULL,
  status text NOT NULL,
  message text NOT NULL DEFAULT '',
  payload_json jsonb NOT NULL DEFAULT '{}'::jsonb,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS training_campaign_events_campaign_idx
  ON training_campaign_events (campaign_id, created_at DESC, id DESC);

CREATE INDEX IF NOT EXISTS training_campaign_events_run_idx
  ON training_campaign_events (ingestion_run_id, created_at DESC)
  WHERE ingestion_run_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS training_campaign_events_page_idx
  ON training_campaign_events (source_page_id, created_at DESC)
  WHERE source_page_id IS NOT NULL;
