ALTER TABLE auto_patch_runs
  ADD COLUMN IF NOT EXISTS deployment_status text NOT NULL DEFAULT 'not_requested',
  ADD COLUMN IF NOT EXISTS deployment_requested_at timestamptz,
  ADD COLUMN IF NOT EXISTS deployment_started_at timestamptz,
  ADD COLUMN IF NOT EXISTS deployment_completed_at timestamptz,
  ADD COLUMN IF NOT EXISTS deployment_commit_sha text,
  ADD COLUMN IF NOT EXISTS deployment_report_json jsonb NOT NULL DEFAULT '{}'::jsonb;

ALTER TABLE auto_patch_runs
  DROP CONSTRAINT IF EXISTS auto_patch_runs_deployment_status_check;

ALTER TABLE auto_patch_runs
  ADD CONSTRAINT auto_patch_runs_deployment_status_check CHECK (deployment_status IN (
    'not_requested',
    'queued',
    'running',
    'deployed',
    'failed'
  ));

CREATE INDEX IF NOT EXISTS auto_patch_runs_deployment_idx
  ON auto_patch_runs (deployment_status, deployment_requested_at ASC);
