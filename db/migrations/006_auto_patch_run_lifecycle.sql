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
    'failed',
    'cancelled'
  ));

ALTER TABLE auto_patch_runs
  ADD COLUMN IF NOT EXISTS risk_level text NOT NULL DEFAULT 'medium',
  ADD COLUMN IF NOT EXISTS trigger_reason text,
  ADD COLUMN IF NOT EXISTS generated_test_paths jsonb NOT NULL DEFAULT '[]'::jsonb,
  ADD COLUMN IF NOT EXISTS changed_file_paths jsonb NOT NULL DEFAULT '[]'::jsonb,
  ADD COLUMN IF NOT EXISTS verification_report_json jsonb NOT NULL DEFAULT '{}'::jsonb,
  ADD COLUMN IF NOT EXISTS rollback_commit_sha text,
  ADD COLUMN IF NOT EXISTS parser_version_before text,
  ADD COLUMN IF NOT EXISTS parser_version_after text,
  ADD COLUMN IF NOT EXISTS approved_for_auto_merge boolean NOT NULL DEFAULT false,
  ADD COLUMN IF NOT EXISTS started_at timestamptz,
  ADD COLUMN IF NOT EXISTS completed_at timestamptz;

ALTER TABLE auto_patch_runs
  DROP CONSTRAINT IF EXISTS auto_patch_runs_risk_level_check;

ALTER TABLE auto_patch_runs
  ADD CONSTRAINT auto_patch_runs_risk_level_check CHECK (risk_level IN ('low', 'medium', 'high'));

CREATE INDEX IF NOT EXISTS auto_patch_runs_status_idx ON auto_patch_runs (status, created_at ASC);
CREATE INDEX IF NOT EXISTS auto_patch_runs_risk_idx ON auto_patch_runs (risk_level, status);
