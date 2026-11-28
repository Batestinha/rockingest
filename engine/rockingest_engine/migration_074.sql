-- Durable operational intent is separate from semantic proof and its budget.
CREATE TABLE IF NOT EXISTS recovery_intents (
 id uuid PRIMARY KEY, version_id uuid NOT NULL REFERENCES versions(id),
 root_id uuid NOT NULL REFERENCES interpretation_units(id), request_id text NOT NULL,
 targets jsonb NOT NULL, reason text NOT NULL, climb_id text, escalation boolean NOT NULL DEFAULT false,
 state text NOT NULL DEFAULT 'waiting' CHECK(state IN ('waiting','dispatched','completed','held','obsolete')),
 native_work_id uuid REFERENCES units(id), dependency_revision uuid,
 wait_code text, next_at timestamptz NOT NULL DEFAULT now(),
 created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(root_id,request_id)
);
CREATE INDEX IF NOT EXISTS recovery_intents_due ON recovery_intents(next_at,id) WHERE state IN ('waiting','dispatched','held');
CREATE INDEX IF NOT EXISTS recovery_intents_root ON recovery_intents(root_id);
CREATE TABLE IF NOT EXISTS requirement_continuations (
 requirement_id uuid PRIMARY KEY REFERENCES climb_requirements(id),
 fingerprint text NOT NULL, state text NOT NULL DEFAULT 'waiting',
 next_action text NOT NULL DEFAULT 'inspect_native_work', next_at timestamptz NOT NULL DEFAULT now(),
 reassessments integer NOT NULL DEFAULT 0, detail text,
 updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS requirement_continuations_due ON requirement_continuations(next_at,requirement_id) WHERE state='waiting';
CREATE TABLE IF NOT EXISTS recovery_backfill (
 id integer PRIMARY KEY CHECK(id=1), cursor_id uuid NOT NULL DEFAULT '00000000-0000-0000-0000-000000000000',
 complete boolean NOT NULL DEFAULT false
);
INSERT INTO recovery_backfill(id) VALUES(1) ON CONFLICT DO NOTHING;
CREATE TABLE IF NOT EXISTS provider_spend_accounts (
 account_key text PRIMARY KEY, monthly_limit_microusd bigint NOT NULL DEFAULT 75000000 CHECK(monthly_limit_microusd>=0),
 bootstrap_complete boolean NOT NULL DEFAULT false, updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS provider_spend_connections (
 connection_id uuid PRIMARY KEY, account_key text NOT NULL REFERENCES provider_spend_accounts(account_key),
 bootstrap_complete boolean NOT NULL DEFAULT false
);
ALTER TABLE provider_spend_connections ADD COLUMN IF NOT EXISTS bootstrap_complete boolean NOT NULL DEFAULT false;
CREATE TABLE IF NOT EXISTS provider_spend_identities (
 identity_key text PRIMARY KEY, account_key text NOT NULL REFERENCES provider_spend_accounts(account_key)
);
CREATE TABLE IF NOT EXISTS provider_spend_entries (
 id text PRIMARY KEY, account_key text NOT NULL REFERENCES provider_spend_accounts(account_key),
 attempt_id uuid, period date NOT NULL, reserved_microusd bigint NOT NULL CHECK(reserved_microusd>=0),
 settled_microusd bigint CHECK(settled_microusd>=0),
 state text NOT NULL CHECK(state IN ('reserved','unknown','settled','nonbillable')),
 price jsonb NOT NULL, usage jsonb, created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS provider_spend_period ON provider_spend_entries(account_key,period);
CREATE INDEX IF NOT EXISTS provider_spend_unsettled ON provider_spend_entries(account_key) WHERE settled_microusd IS NULL;
CREATE INDEX IF NOT EXISTS provider_spend_attempt ON provider_spend_entries(attempt_id);
CREATE TABLE IF NOT EXISTS provider_circuits (
 connection_id uuid PRIMARY KEY, failures integer NOT NULL DEFAULT 0,
 next_probe_at timestamptz NOT NULL DEFAULT now(), probe_work_id uuid,
 reason text, updated_at timestamptz NOT NULL DEFAULT now()
);
-- Old unprofiled observations remain history. New evidence cannot promote a
-- rapid-task result into a reasoning assignment.
ALTER TABLE model_routing_evidence ADD COLUMN IF NOT EXISTS task_profile text NOT NULL DEFAULT 'legacy';
ALTER TABLE model_routing_decisions ADD COLUMN IF NOT EXISTS task_profile text NOT NULL DEFAULT 'legacy';
ALTER TABLE model_routing_plans ADD COLUMN IF NOT EXISTS task_profile text NOT NULL DEFAULT 'legacy';
ALTER TABLE model_routing_changes ADD COLUMN IF NOT EXISTS task_profile text NOT NULL DEFAULT 'legacy';
ALTER TABLE model_routing_trials ADD COLUMN IF NOT EXISTS task_profile text NOT NULL DEFAULT 'legacy';
ALTER TABLE model_routing_trials DROP CONSTRAINT IF EXISTS model_routing_trials_task_incumbent_challenger_evidence_sha_key;
-- The migration runner builds indexes on existing ledgers CONCURRENTLY after
-- this transaction, holding the schema session lock through both phases.
ALTER TABLE model_routing_plans DROP CONSTRAINT IF EXISTS model_routing_plans_pkey;
ALTER TABLE model_routing_plans ADD PRIMARY KEY(task,task_profile);
ALTER TABLE model_routing_changes DROP CONSTRAINT IF EXISTS model_routing_changes_pkey;
ALTER TABLE model_routing_changes ADD PRIMARY KEY(task,task_profile,revision);
DROP INDEX IF EXISTS model_routing_one_canary;
INSERT INTO engine_schema(version) VALUES(74) ON CONFLICT DO NOTHING;
