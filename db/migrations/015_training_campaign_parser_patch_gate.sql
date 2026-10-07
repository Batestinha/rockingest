ALTER TABLE training_campaign_documents
  DROP CONSTRAINT IF EXISTS training_campaign_documents_status_check,
  ADD CONSTRAINT training_campaign_documents_status_check CHECK (status IN (
    'pending',
    'queued',
    'processing',
    'awaiting_codex',
    'awaiting_parser_patch',
    'passed',
    'failed',
    'blocked'
  ));

ALTER TABLE training_campaign_iterations
  DROP CONSTRAINT IF EXISTS training_campaign_iterations_status_check,
  ADD CONSTRAINT training_campaign_iterations_status_check CHECK (status IN (
    'queued',
    'processing',
    'awaiting_codex',
    'awaiting_parser_patch',
    'passed',
    'failed',
    'blocked'
  ));

ALTER TABLE training_campaign_metrics
  DROP CONSTRAINT IF EXISTS training_campaign_metrics_status_check,
  ADD CONSTRAINT training_campaign_metrics_status_check CHECK (status IN (
    'pending',
    'queued',
    'processing',
    'awaiting_codex',
    'awaiting_parser_patch',
    'passed',
    'failed',
    'blocked'
  ));
