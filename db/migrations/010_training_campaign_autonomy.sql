ALTER TABLE training_campaigns
  ADD COLUMN IF NOT EXISTS auto_run_enabled boolean NOT NULL DEFAULT false,
  ADD COLUMN IF NOT EXISTS auto_accept_findings boolean NOT NULL DEFAULT false,
  ADD COLUMN IF NOT EXISTS poll_interval_seconds integer NOT NULL DEFAULT 60 CHECK (poll_interval_seconds > 0),
  ADD COLUMN IF NOT EXISTS next_action_at timestamptz NOT NULL DEFAULT now(),
  ADD COLUMN IF NOT EXISTS last_autonomous_run_at timestamptz,
  ADD COLUMN IF NOT EXISTS autonomous_error text,
  ADD COLUMN IF NOT EXISTS autonomous_state_json jsonb NOT NULL DEFAULT '{}'::jsonb;

CREATE INDEX IF NOT EXISTS training_campaigns_autonomy_idx
  ON training_campaigns (auto_run_enabled, status, next_action_at ASC)
  WHERE auto_run_enabled = true;
