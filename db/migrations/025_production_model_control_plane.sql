-- Production model access is mediated by Rockingest's model-budget proxy.
-- Credential plaintext never enters PostgreSQL: only an authenticated X25519
-- envelope and a one-way display fingerprint are persisted here.

DELETE FROM runtime_settings
WHERE key IN ('llm.openai.apiKey', 'llm.gemini.apiKey', 'llm.anthropic.apiKey');

CREATE OR REPLACE FUNCTION reject_runtime_provider_secret()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
  IF NEW.key IN ('llm.openai.apiKey', 'llm.gemini.apiKey', 'llm.anthropic.apiKey') THEN
    RAISE EXCEPTION 'provider credentials belong only in versioned ciphertext envelopes';
  END IF;
  RETURN NEW;
END;
$$;

CREATE TRIGGER runtime_settings_reject_provider_secrets
BEFORE INSERT OR UPDATE OF key, value_json ON runtime_settings
FOR EACH ROW EXECUTE FUNCTION reject_runtime_provider_secret();

CREATE TABLE model_provider_state (
  provider text PRIMARY KEY CHECK (provider = 'openai'),
  paused boolean NOT NULL DEFAULT true,
  pause_reason text,
  active_credential_version_id uuid,
  mutation_generation bigint NOT NULL DEFAULT 0 CHECK (mutation_generation >= 0),
  updated_at timestamptz NOT NULL DEFAULT now(),
  CHECK ((NOT paused) OR pause_reason IS NOT NULL)
);

CREATE TABLE model_credential_versions (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  provider text NOT NULL REFERENCES model_provider_state(provider),
  version bigint GENERATED ALWAYS AS IDENTITY,
  ciphertext_envelope_json jsonb NOT NULL,
  recipient_key_fingerprint text NOT NULL CHECK (
    recipient_key_fingerprint ~ '^sha256:[a-f0-9]{64}$'
  ),
  credential_fingerprint text NOT NULL CHECK (
    credential_fingerprint ~ '^sha256:[a-f0-9]{16}$'
  ),
  status text NOT NULL CHECK (status IN (
    'pending_validation', 'active', 'invalid', 'superseded', 'revoked'
  )),
  validation_status text NOT NULL CHECK (validation_status IN (
    'pending', 'valid', 'invalid', 'unavailable'
  )),
  validation_code text,
  request_generation bigint NOT NULL CHECK (request_generation > 0),
  created_by_user_id uuid NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  validated_at timestamptz,
  activated_at timestamptz,
  revoked_at timestamptz,
  UNIQUE (provider, version),
  CONSTRAINT model_credential_envelope_v1 CHECK (
    jsonb_typeof(ciphertext_envelope_json) = 'object'
    AND ciphertext_envelope_json ?& ARRAY[
      'schemaVersion', 'algorithm', 'ephemeralPublicKey', 'salt', 'iv',
      'ciphertext', 'authenticationTag', 'recipientKeyFingerprint'
    ]
    AND (
      ciphertext_envelope_json - ARRAY[
        'schemaVersion', 'algorithm', 'ephemeralPublicKey', 'salt', 'iv',
        'ciphertext', 'authenticationTag', 'recipientKeyFingerprint'
      ]
    ) = '{}'::jsonb
    AND ciphertext_envelope_json -> 'schemaVersion' = '1'::jsonb
    AND ciphertext_envelope_json ->> 'algorithm' = 'X25519-HKDF-SHA256-AES-256-GCM'
    AND jsonb_typeof(ciphertext_envelope_json -> 'ephemeralPublicKey') = 'string'
    AND jsonb_typeof(ciphertext_envelope_json -> 'salt') = 'string'
    AND jsonb_typeof(ciphertext_envelope_json -> 'iv') = 'string'
    AND jsonb_typeof(ciphertext_envelope_json -> 'ciphertext') = 'string'
    AND jsonb_typeof(ciphertext_envelope_json -> 'authenticationTag') = 'string'
    AND jsonb_typeof(ciphertext_envelope_json -> 'recipientKeyFingerprint') = 'string'
    AND ciphertext_envelope_json ->> 'ephemeralPublicKey' ~ '^[A-Za-z0-9+/]+={0,2}$'
    AND ciphertext_envelope_json ->> 'salt' ~ '^[A-Za-z0-9+/]+={0,2}$'
    AND ciphertext_envelope_json ->> 'iv' ~ '^[A-Za-z0-9+/]+={0,2}$'
    AND ciphertext_envelope_json ->> 'ciphertext' ~ '^[A-Za-z0-9+/]+={0,2}$'
    AND ciphertext_envelope_json ->> 'authenticationTag' ~ '^[A-Za-z0-9+/]+={0,2}$'
    AND length(ciphertext_envelope_json ->> 'ephemeralPublicKey') % 4 = 0
    AND length(ciphertext_envelope_json ->> 'salt') % 4 = 0
    AND length(ciphertext_envelope_json ->> 'iv') % 4 = 0
    AND length(ciphertext_envelope_json ->> 'ciphertext') % 4 = 0
    AND length(ciphertext_envelope_json ->> 'authenticationTag') % 4 = 0
    AND ciphertext_envelope_json ->> 'recipientKeyFingerprint'
      = recipient_key_fingerprint
  ),
  CHECK ((status = 'active') = (activated_at IS NOT NULL AND revoked_at IS NULL)),
  CHECK ((validation_status = 'pending') = (validated_at IS NULL))
);

CREATE OR REPLACE FUNCTION preserve_model_credential_version_immutable_fields()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
  IF ROW(
    NEW.id, NEW.provider, NEW.version, NEW.ciphertext_envelope_json,
    NEW.recipient_key_fingerprint, NEW.credential_fingerprint,
    NEW.request_generation, NEW.created_by_user_id, NEW.created_at
  ) IS DISTINCT FROM ROW(
    OLD.id, OLD.provider, OLD.version, OLD.ciphertext_envelope_json,
    OLD.recipient_key_fingerprint, OLD.credential_fingerprint,
    OLD.request_generation, OLD.created_by_user_id, OLD.created_at
  ) THEN
    RAISE EXCEPTION 'model credential version immutable fields cannot be changed';
  END IF;
  RETURN NEW;
END;
$$;

CREATE TRIGGER model_credential_versions_preserve_immutable_fields
BEFORE UPDATE OF
  id, provider, version, ciphertext_envelope_json, recipient_key_fingerprint,
  credential_fingerprint, request_generation, created_by_user_id, created_at
ON model_credential_versions
FOR EACH ROW EXECUTE FUNCTION preserve_model_credential_version_immutable_fields();

CREATE UNIQUE INDEX model_credential_one_active_provider_idx
  ON model_credential_versions (provider)
  WHERE status = 'active';

ALTER TABLE model_provider_state
  ADD CONSTRAINT model_provider_state_active_credential_fk
  FOREIGN KEY (active_credential_version_id)
  REFERENCES model_credential_versions(id)
  DEFERRABLE INITIALLY DEFERRED;

INSERT INTO model_provider_state (provider, paused, pause_reason)
VALUES ('openai', true, 'No validated OpenAI credential is active.')
ON CONFLICT (provider) DO NOTHING;

CREATE TABLE model_credential_audit_events (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  provider text NOT NULL CHECK (provider = 'openai'),
  credential_version_id uuid REFERENCES model_credential_versions(id),
  actor_user_id uuid NOT NULL,
  action text NOT NULL CHECK (action IN (
    'rotation_requested', 'validation_succeeded', 'validation_failed',
    'credential_activated', 'rotation_superseded', 'credential_revoked'
  )),
  credential_fingerprint text CHECK (
    credential_fingerprint IS NULL OR credential_fingerprint ~ '^sha256:[a-f0-9]{16}$'
  ),
  occurred_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX model_credential_audit_provider_time_idx
  ON model_credential_audit_events (provider, occurred_at DESC);

CREATE TABLE model_workload_assignments (
  workload text PRIMARY KEY CHECK (workload IN (
    'runtime_review', 'candidate_review', 'parser_patch'
  )),
  model text NOT NULL CHECK (model IN ('gpt-5.6-luna', 'gpt-5.6-sol')),
  max_output_tokens integer NOT NULL CHECK (max_output_tokens > 0),
  updated_at timestamptz NOT NULL DEFAULT now(),
  CHECK (
    (workload IN ('runtime_review', 'candidate_review')
      AND model = 'gpt-5.6-luna' AND max_output_tokens = 8000)
    OR
    (workload = 'parser_patch'
      AND model = 'gpt-5.6-sol' AND max_output_tokens = 16000)
  )
);

INSERT INTO model_workload_assignments (workload, model, max_output_tokens)
VALUES
  ('runtime_review', 'gpt-5.6-luna', 8000),
  ('candidate_review', 'gpt-5.6-luna', 8000),
  ('parser_patch', 'gpt-5.6-sol', 16000)
ON CONFLICT (workload) DO NOTHING;

CREATE TABLE model_budget_ledgers (
  period_kind text NOT NULL CHECK (period_kind IN ('day', 'month')),
  period_start date NOT NULL,
  timezone text NOT NULL DEFAULT 'Europe/Lisbon' CHECK (timezone = 'Europe/Lisbon'),
  ceiling_micro_eur bigint NOT NULL CHECK (ceiling_micro_eur > 0),
  reserved_micro_eur bigint NOT NULL DEFAULT 0 CHECK (reserved_micro_eur >= 0),
  spent_micro_eur bigint NOT NULL DEFAULT 0 CHECK (spent_micro_eur >= 0),
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (period_kind, period_start),
  CHECK (reserved_micro_eur + spent_micro_eur <= ceiling_micro_eur),
  CHECK (
    (period_kind = 'day' AND ceiling_micro_eur = 20000000)
    OR (period_kind = 'month' AND ceiling_micro_eur = 200000000)
  )
);

CREATE TABLE model_usage_reservations (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  request_id uuid NOT NULL UNIQUE,
  workload text NOT NULL REFERENCES model_workload_assignments(workload),
  run_id text NOT NULL CHECK (length(run_id) BETWEEN 1 AND 200),
  model text NOT NULL,
  response_id text,
  credential_version_id uuid NOT NULL REFERENCES model_credential_versions(id),
  price_catalog_version text NOT NULL,
  price_catalog_sha256 text NOT NULL CHECK (price_catalog_sha256 ~ '^[a-f0-9]{64}$'),
  reserved_input_tokens integer NOT NULL CHECK (reserved_input_tokens >= 0),
  reserved_output_tokens integer NOT NULL CHECK (reserved_output_tokens > 0),
  input_tokens integer CHECK (input_tokens IS NULL OR input_tokens >= 0),
  cached_input_tokens integer CHECK (cached_input_tokens IS NULL OR cached_input_tokens >= 0),
  cache_write_tokens integer CHECK (cache_write_tokens IS NULL OR cache_write_tokens >= 0),
  output_tokens integer CHECK (output_tokens IS NULL OR output_tokens >= 0),
  reasoning_tokens integer CHECK (reasoning_tokens IS NULL OR reasoning_tokens >= 0),
  reserved_cost_micro_eur bigint NOT NULL CHECK (reserved_cost_micro_eur > 0),
  settled_cost_micro_eur bigint CHECK (settled_cost_micro_eur >= 0),
  status text NOT NULL DEFAULT 'reserved' CHECK (status IN ('reserved', 'settled', 'uncertain')),
  raw_usage_sha256 text CHECK (
    raw_usage_sha256 IS NULL OR raw_usage_sha256 ~ '^[a-f0-9]{64}$'
  ),
  day_period_start date NOT NULL,
  month_period_start date NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  settled_at timestamptz,
  CHECK ((status = 'reserved') = (settled_at IS NULL)),
  CHECK (
    status <> 'reserved'
    OR (
      response_id IS NULL
      AND input_tokens IS NULL
      AND cached_input_tokens IS NULL
      AND cache_write_tokens IS NULL
      AND output_tokens IS NULL
      AND reasoning_tokens IS NULL
      AND settled_cost_micro_eur IS NULL
      AND raw_usage_sha256 IS NULL
    )
  ),
  CHECK (
    status <> 'settled'
    OR (
      input_tokens IS NOT NULL
      AND cached_input_tokens IS NOT NULL
      AND cache_write_tokens IS NOT NULL
      AND output_tokens IS NOT NULL
      AND reasoning_tokens IS NOT NULL
    )
  ),
  CHECK (
    input_tokens IS NULL
    OR COALESCE(cached_input_tokens, 0) + COALESCE(cache_write_tokens, 0) <= input_tokens
  ),
  CHECK (
    status = 'reserved'
    OR (settled_cost_micro_eur IS NOT NULL AND raw_usage_sha256 IS NOT NULL)
  ),
  CHECK (settled_cost_micro_eur IS NULL OR settled_cost_micro_eur <= reserved_cost_micro_eur)
);

CREATE INDEX model_usage_reservations_period_idx
  ON model_usage_reservations (day_period_start, month_period_start, created_at DESC);
CREATE INDEX model_usage_reservations_workload_idx
  ON model_usage_reservations (workload, model, created_at DESC);

CREATE TABLE codex_usage_cross_checks (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  workload text NOT NULL REFERENCES model_workload_assignments(workload),
  run_id text NOT NULL CHECK (length(run_id) BETWEEN 1 AND 200),
  model text NOT NULL CHECK (model IN ('gpt-5.6-luna', 'gpt-5.6-sol')),
  codex_cli_version text NOT NULL CHECK (codex_cli_version = '0.152.1'),
  codex_input_tokens bigint,
  codex_cached_input_tokens bigint,
  codex_output_tokens bigint,
  proxy_input_tokens bigint,
  proxy_cached_input_tokens bigint,
  proxy_output_tokens bigint,
  proxy_request_count integer NOT NULL CHECK (proxy_request_count >= 0),
  comparison_status text NOT NULL CHECK (comparison_status IN (
    'matched', 'mismatch', 'codex_usage_missing',
    'proxy_usage_missing', 'proxy_usage_uncertain'
  )),
  jsonl_sha256 text NOT NULL CHECK (jsonl_sha256 ~ '^[a-f0-9]{64}$'),
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (workload, run_id)
);

CREATE INDEX codex_usage_cross_checks_time_idx
  ON codex_usage_cross_checks (created_at DESC);

CREATE TABLE heavy_job_attempts (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  workload text NOT NULL CHECK (workload IN (
    'ingestion', 'web_capture', 'runtime_review', 'candidate_review',
    'parser_patch', 'backup', 'restore_rehearsal'
  )),
  run_id text NOT NULL CHECK (length(run_id) BETWEEN 1 AND 200),
  state text NOT NULL CHECK (state IN (
    'started', 'completed', 'failed', 'pressure_paused', 'lease_busy', 'oom_retry'
  )),
  reason_code text,
  load_one numeric,
  memory_available_mb integer,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX heavy_job_attempts_time_idx ON heavy_job_attempts (created_at DESC);

CREATE TABLE backup_recovery_sets (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  database_snapshot text,
  status text NOT NULL CHECK (status IN ('capturing', 'completed', 'failed')),
  database_dump_sha256 text CHECK (
    database_dump_sha256 IS NULL OR database_dump_sha256 ~ '^[a-f0-9]{64}$'
  ),
  evidence_manifest_sha256 text CHECK (
    evidence_manifest_sha256 IS NULL OR evidence_manifest_sha256 ~ '^[a-f0-9]{64}$'
  ),
  evidence_object_count integer CHECK (evidence_object_count IS NULL OR evidence_object_count >= 0),
  restic_snapshot_id text,
  error_code text,
  started_at timestamptz NOT NULL DEFAULT now(),
  completed_at timestamptz,
  CHECK (
    (status = 'capturing' AND completed_at IS NULL)
    OR (status <> 'capturing' AND completed_at IS NOT NULL)
  ),
  CHECK (
    status <> 'completed'
    OR (
      database_snapshot IS NOT NULL
      AND database_dump_sha256 IS NOT NULL
      AND evidence_manifest_sha256 IS NOT NULL
      AND evidence_object_count IS NOT NULL
      AND restic_snapshot_id IS NOT NULL
    )
  )
);

CREATE UNIQUE INDEX backup_one_active_capture_idx
  ON backup_recovery_sets ((status)) WHERE status = 'capturing';

CREATE TABLE restore_rehearsal_receipts (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  backup_recovery_set_id uuid NOT NULL REFERENCES backup_recovery_sets(id),
  restic_snapshot_id text NOT NULL,
  database_invariants_valid boolean NOT NULL,
  runtime_acls_valid boolean NOT NULL,
  migration_ledger_valid boolean NOT NULL,
  evidence_hashes_valid boolean NOT NULL,
  sealed_proposals_valid boolean NOT NULL,
  submission_receipts_valid boolean NOT NULL,
  completed_at timestamptz NOT NULL,
  receipt_sha256 text NOT NULL UNIQUE CHECK (receipt_sha256 ~ '^[a-f0-9]{64}$'),
  CHECK (
    database_invariants_valid AND runtime_acls_valid AND migration_ledger_valid
    AND evidence_hashes_valid AND sealed_proposals_valid AND submission_receipts_valid
  )
);

CREATE INDEX restore_rehearsal_receipts_time_idx
  ON restore_rehearsal_receipts (completed_at DESC);

CREATE TABLE deployment_receipts (
  id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
  release_inventory_sha256 text NOT NULL CHECK (release_inventory_sha256 ~ '^[a-f0-9]{64}$'),
  source_commit text NOT NULL CHECK (source_commit ~ '^[a-f0-9]{40}$'),
  parser_version text NOT NULL,
  image_digests_json jsonb NOT NULL,
  compose_sha256 text NOT NULL CHECK (compose_sha256 ~ '^[a-f0-9]{64}$'),
  deployed_at timestamptz NOT NULL,
  health_gate_completed_at timestamptz NOT NULL,
  status text NOT NULL CHECK (status = 'successful'),
  receipt_sha256 text NOT NULL UNIQUE CHECK (receipt_sha256 ~ '^[a-f0-9]{64}$'),
  created_at timestamptz NOT NULL DEFAULT now(),
  CHECK (jsonb_typeof(image_digests_json) = 'object'),
  CHECK (health_gate_completed_at >= deployed_at)
);

ALTER TABLE auto_patch_runs
  ADD COLUMN deployment_receipt_id uuid REFERENCES deployment_receipts(id);

CREATE OR REPLACE FUNCTION require_auto_patch_deployment_receipt()
RETURNS trigger
LANGUAGE plpgsql
AS $$
DECLARE
  receipt_source_commit text;
BEGIN
  IF TG_OP = 'UPDATE'
     AND OLD.deployment_status = 'deployed'
     AND ROW(
       NEW.status, NEW.commit_sha, NEW.deployment_status,
       NEW.deployment_commit_sha, NEW.deployment_receipt_id
     ) IS DISTINCT FROM ROW(
       OLD.status, OLD.commit_sha, OLD.deployment_status,
       OLD.deployment_commit_sha, OLD.deployment_receipt_id
     ) THEN
    RAISE EXCEPTION 'Deployed parser patch receipt binding is immutable';
  END IF;
  IF NEW.deployment_status = 'deployed' THEN
    IF NEW.status <> 'merged' OR NEW.deployment_receipt_id IS NULL THEN
      RAISE EXCEPTION 'A merged parser patch is deployed only after a digest-bound deployment receipt';
    END IF;
    SELECT source_commit
      INTO receipt_source_commit
      FROM deployment_receipts
     WHERE id = NEW.deployment_receipt_id
       AND status = 'successful';
    IF receipt_source_commit IS NULL
       OR NEW.commit_sha IS DISTINCT FROM receipt_source_commit
       OR NEW.deployment_commit_sha IS DISTINCT FROM receipt_source_commit THEN
      RAISE EXCEPTION 'Parser patch and deployment receipt source commits must match exactly';
    END IF;
  END IF;
  RETURN NEW;
END;
$$;

CREATE TRIGGER auto_patch_runs_require_deployment_receipt
BEFORE INSERT OR UPDATE OF
  status, commit_sha, deployment_status, deployment_commit_sha, deployment_receipt_id
ON auto_patch_runs
FOR EACH ROW EXECUTE FUNCTION require_auto_patch_deployment_receipt();

CREATE OR REPLACE FUNCTION reject_immutable_control_plane_mutation()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
  RAISE EXCEPTION 'model audit, usage, and deployment receipt records are append-only';
END;
$$;

CREATE TRIGGER model_credential_audit_events_immutable
BEFORE UPDATE OR DELETE ON model_credential_audit_events
FOR EACH ROW EXECUTE FUNCTION reject_immutable_control_plane_mutation();

CREATE TRIGGER codex_usage_cross_checks_immutable
BEFORE UPDATE OR DELETE ON codex_usage_cross_checks
FOR EACH ROW EXECUTE FUNCTION reject_immutable_control_plane_mutation();

CREATE OR REPLACE FUNCTION enforce_model_usage_settlement_transition()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'model usage records cannot be deleted';
  END IF;
  IF OLD.status <> 'reserved' THEN
    RAISE EXCEPTION 'terminal model usage records are immutable';
  END IF;
  IF NEW.status NOT IN ('settled', 'uncertain') THEN
    RAISE EXCEPTION 'model usage must transition directly to a terminal state';
  END IF;
  IF ROW(
    NEW.id,
    NEW.request_id,
    NEW.workload,
    NEW.run_id,
    NEW.model,
    NEW.credential_version_id,
    NEW.price_catalog_version,
    NEW.price_catalog_sha256,
    NEW.reserved_input_tokens,
    NEW.reserved_output_tokens,
    NEW.reserved_cost_micro_eur,
    NEW.day_period_start,
    NEW.month_period_start,
    NEW.created_at
  ) IS DISTINCT FROM ROW(
    OLD.id,
    OLD.request_id,
    OLD.workload,
    OLD.run_id,
    OLD.model,
    OLD.credential_version_id,
    OLD.price_catalog_version,
    OLD.price_catalog_sha256,
    OLD.reserved_input_tokens,
    OLD.reserved_output_tokens,
    OLD.reserved_cost_micro_eur,
    OLD.day_period_start,
    OLD.month_period_start,
    OLD.created_at
  ) THEN
    RAISE EXCEPTION 'model usage reservation fields are immutable';
  END IF;
  RETURN NEW;
END;
$$;

CREATE TRIGGER model_usage_reservations_settlement_once
BEFORE UPDATE OR DELETE ON model_usage_reservations
FOR EACH ROW EXECUTE FUNCTION enforce_model_usage_settlement_transition();

CREATE TRIGGER deployment_receipts_immutable
BEFORE UPDATE OR DELETE ON deployment_receipts
FOR EACH ROW EXECUTE FUNCTION reject_immutable_control_plane_mutation();

CREATE TRIGGER restore_rehearsal_receipts_immutable
BEFORE UPDATE OR DELETE ON restore_rehearsal_receipts
FOR EACH ROW EXECUTE FUNCTION reject_immutable_control_plane_mutation();

CREATE OR REPLACE FUNCTION reject_completed_backup_mutation()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'backup recovery sets cannot be deleted';
  END IF;
  IF OLD.status <> 'capturing'
     OR NEW.status NOT IN ('completed', 'failed')
     OR NEW.id IS DISTINCT FROM OLD.id
     OR NEW.started_at IS DISTINCT FROM OLD.started_at THEN
    RAISE EXCEPTION 'backup recovery sets allow exactly one stable-identity terminal transition';
  END IF;
  RETURN NEW;
END;
$$;

CREATE TRIGGER backup_recovery_sets_complete_once
BEFORE UPDATE OR DELETE ON backup_recovery_sets
FOR EACH ROW EXECUTE FUNCTION reject_completed_backup_mutation();

CREATE OR REPLACE FUNCTION reject_model_workload_assignment_mutation()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
  RAISE EXCEPTION 'production model workload assignments are release-owned';
END;
$$;

CREATE TRIGGER model_workload_assignments_release_owned
BEFORE INSERT OR UPDATE OR DELETE ON model_workload_assignments
FOR EACH ROW EXECUTE FUNCTION reject_model_workload_assignment_mutation();

COMMENT ON TABLE model_credential_versions IS
  'Versioned X25519 envelopes only. Plaintext provider credentials are forbidden.';
COMMENT ON TABLE model_budget_ledgers IS
  'Locked calendar budgets in Europe/Lisbon; values are integer millionths of one euro.';
COMMENT ON TABLE deployment_receipts IS
  'Digest-bound successful deployments; parser promotion must reference one of these receipts.';
