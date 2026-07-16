CREATE TABLE IF NOT EXISTS rendered_page_tables (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  ingestion_run_id uuid NOT NULL REFERENCES ingestion_runs(id) ON DELETE CASCADE,
  source_document_id uuid NOT NULL REFERENCES source_documents(id) ON DELETE CASCADE,
  source_page_id uuid NOT NULL REFERENCES source_pages(id) ON DELETE CASCADE,
  page_number integer NOT NULL,
  rendered_table_key text NOT NULL,
  extractor_name text NOT NULL,
  extractor_version text,
  orientation_degrees integer NOT NULL DEFAULT 0,
  table_index integer NOT NULL,
  bbox_json jsonb NOT NULL DEFAULT '{}'::jsonb,
  rows_json jsonb NOT NULL DEFAULT '[]'::jsonb,
  payload_json jsonb NOT NULL DEFAULT '{}'::jsonb,
  warnings jsonb NOT NULL DEFAULT '[]'::jsonb,
  confidence numeric,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (ingestion_run_id, source_page_id, rendered_table_key)
);

CREATE INDEX IF NOT EXISTS rendered_page_tables_page_idx
  ON rendered_page_tables (source_page_id, created_at DESC);

CREATE INDEX IF NOT EXISTS rendered_page_tables_run_idx
  ON rendered_page_tables (ingestion_run_id, source_page_id, table_index);

INSERT INTO runtime_settings (key, value_json, description)
VALUES
  ('worker.renderedTableExtractionEnabled', 'true'::jsonb, 'Whether the worker should run local rendered-page table extraction for sparse or rotated PDF pages.'),
  ('worker.renderedTableMaxPagesPerRun', '8'::jsonb, 'Maximum pages per ingestion run that may invoke rendered-page table OCR.'),
  ('worker.renderedTableMaxRotationsPerPage', '4'::jsonb, 'Maximum page orientations to try during rendered-page table extraction.'),
  ('worker.renderedTableSparseTextLineThreshold', '24'::jsonb, 'Line-count threshold used to identify sparse rendered pages for table extraction.')
ON CONFLICT (key) DO NOTHING;
