CREATE TABLE codex_auth_sessions (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  status text NOT NULL DEFAULT 'queued' CHECK (status IN (
    'queued', 'running', 'awaiting_user', 'succeeded', 'failed', 'expired', 'cancelled'
  )),
  verification_uri text CHECK (
    verification_uri IS NULL OR verification_uri = 'https://auth.openai.com/codex/device'
  ),
  user_code text CHECK (user_code IS NULL OR user_code ~ '^[A-Z0-9]{4}-[A-Z0-9]{5}$'),
  account_fingerprint text CHECK (
    account_fingerprint IS NULL OR account_fingerprint ~ '^[a-f0-9]{16}$'
  ),
  error_code text CHECK (error_code IS NULL OR error_code ~ '^[a-z][a-z0-9_.-]{1,95}$'),
  requested_at timestamptz NOT NULL DEFAULT now(),
  started_at timestamptz,
  expires_at timestamptz,
  lease_expires_at timestamptz,
  completed_at timestamptz,
  updated_at timestamptz NOT NULL DEFAULT now(),
  CHECK (
    (status = 'queued' AND started_at IS NULL AND completed_at IS NULL)
    OR (status IN ('running', 'awaiting_user') AND started_at IS NOT NULL AND completed_at IS NULL)
    OR (status IN ('succeeded', 'failed', 'expired', 'cancelled') AND completed_at IS NOT NULL)
  ),
  CHECK ((status = 'awaiting_user') = (verification_uri IS NOT NULL AND user_code IS NOT NULL)),
  CHECK ((status IN ('running', 'awaiting_user')) = (lease_expires_at IS NOT NULL))
);

CREATE UNIQUE INDEX codex_auth_sessions_one_live_idx
  ON codex_auth_sessions ((true))
  WHERE status IN ('queued', 'running', 'awaiting_user');
CREATE INDEX codex_auth_sessions_time_idx
  ON codex_auth_sessions (requested_at DESC, id DESC);
