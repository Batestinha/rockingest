CREATE TABLE IF NOT EXISTS runtime_settings (
  key text PRIMARY KEY,
  value_json jsonb NOT NULL,
  sensitivity text NOT NULL DEFAULT 'plain' CHECK (sensitivity IN ('plain', 'secret')),
  description text,
  imported_from_env_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS runtime_settings_sensitivity_idx ON runtime_settings (sensitivity);
