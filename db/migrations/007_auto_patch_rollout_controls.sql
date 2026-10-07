ALTER TABLE auto_patch_runs
  DROP CONSTRAINT IF EXISTS auto_patch_runs_status_check;

ALTER TABLE auto_patch_runs
  ADD CONSTRAINT auto_patch_runs_status_check CHECK (status IN (
    'queued',
    'claimed',
    'fixtures_generated',
    'verifying',
    'patch_required',
    'patched',
    'verified',
    'pr_opened',
    'merged',
    'auto_merge_queued',
    'rollback_queued',
    'rolled_back',
    'failed',
    'cancelled'
  ));

ALTER TABLE auto_patch_runs
  ADD COLUMN IF NOT EXISTS shadow_report_json jsonb NOT NULL DEFAULT '{}'::jsonb,
  ADD COLUMN IF NOT EXISTS rollback_report_json jsonb NOT NULL DEFAULT '{}'::jsonb,
  ADD COLUMN IF NOT EXISTS rollback_requested_at timestamptz;

CREATE INDEX IF NOT EXISTS auto_patch_runs_rollback_idx ON auto_patch_runs (status, rollback_requested_at);
