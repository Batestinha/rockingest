-- Idempotent (19b, 2026-11-22): every statement can run again on a database that already has it, e.g. one built from
-- a schema.sql that already carries these tables (interpretation_v2 errored three times on the second CREATE).
-- Adaptive model routing retains observations, plans and exact dispatch choices.
-- No paid responses, human decisions, manual routes or credentials are rewritten.
CREATE TABLE IF NOT EXISTS model_routing_evidence (
  id text PRIMARY KEY, task text NOT NULL, configuration_key text NOT NULL,
  configuration jsonb NOT NULL, case_key text NOT NULL, source_key text,
  attempt_id uuid NOT NULL, kind text NOT NULL CHECK(kind IN ('execution','independent_review','validator','human_review')),
  passed boolean, observed_at timestamptz NOT NULL, details jsonb NOT NULL,
  recorded_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX IF NOT EXISTS model_routing_evidence_task ON model_routing_evidence(task,observed_at);
CREATE TABLE IF NOT EXISTS model_routing_plans (
  task text PRIMARY KEY, revision integer NOT NULL, configuration_sha256 text NOT NULL,
  evidence_sha256 text NOT NULL, ordering jsonb NOT NULL, statistics jsonb NOT NULL,
  updated_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TABLE IF NOT EXISTS model_routing_changes (
  task text NOT NULL, revision integer NOT NULL, previous_order jsonb NOT NULL,
  ordering jsonb NOT NULL, reasons jsonb NOT NULL, evidence_sha256 text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT clock_timestamp(), PRIMARY KEY(task,revision)
);
CREATE TABLE IF NOT EXISTS model_routing_decisions (
  work_id uuid NOT NULL, attempt integer NOT NULL, task text NOT NULL,
  plan_revision integer NOT NULL, configuration_key text NOT NULL, choice jsonb NOT NULL,
  mode text NOT NULL CHECK(mode IN ('explore','prefer','fallback')),
  reason text NOT NULL, created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  PRIMARY KEY(work_id,attempt,task)
);
CREATE INDEX IF NOT EXISTS model_routing_decisions_daily ON model_routing_decisions(task,created_at) WHERE mode='explore';
CREATE TABLE IF NOT EXISTS model_routing_refresh (
  id integer PRIMARY KEY CHECK(id=1), next_at timestamptz NOT NULL,
  cursor_finished_at timestamptz NOT NULL DEFAULT '1970-01-01', cursor_id uuid NOT NULL DEFAULT '00000000-0000-0000-0000-000000000000'
);
INSERT INTO model_routing_refresh(id,next_at) VALUES(1,now()) ON CONFLICT (id) DO NOTHING;

ALTER TABLE climb_reconciliation ADD COLUMN IF NOT EXISTS source_record_revisions jsonb NOT NULL DEFAULT '{}';
CREATE TABLE IF NOT EXISTS source_projection_observations (
  version_id uuid NOT NULL REFERENCES versions(id),
  record_id text NOT NULL,
  application text NOT NULL CHECK(application IN ('rockdev','rockdb')),
  revision bigint CHECK(revision>0),
  available boolean NOT NULL CHECK(NOT available OR revision IS NOT NULL),
  through bigint NOT NULL CHECK(through>=0),
  build_sha256 text NOT NULL CHECK(build_sha256~'^[a-f0-9]{64}$'),
  observed_at timestamptz NOT NULL,
  PRIMARY KEY(version_id,record_id,application)
);
CREATE TABLE IF NOT EXISTS source_scope_records (
  version_id uuid NOT NULL REFERENCES versions(id),record_id text NOT NULL,owner_revision bigint NOT NULL CHECK(owner_revision>0),
  PRIMARY KEY(version_id,record_id)
);
CREATE TABLE IF NOT EXISTS source_visual_expectations (
  version_id uuid NOT NULL REFERENCES versions(id), record_id text NOT NULL, visual_key text NOT NULL,
  owner_revision bigint NOT NULL CHECK(owner_revision>0), definition jsonb NOT NULL,
  PRIMARY KEY(version_id,record_id,visual_key)
);
CREATE TABLE IF NOT EXISTS source_supervision_cursors (
  version_id uuid PRIMARY KEY REFERENCES versions(id),
  cursor jsonb NOT NULL,
  observed_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TABLE IF NOT EXISTS source_visual_reviews (
  version_id uuid NOT NULL REFERENCES versions(id),
  record_id text NOT NULL,
  visual_key text NOT NULL,
  basis_sha256 text NOT NULL CHECK(basis_sha256~'^[a-f0-9]{64}$'),
  evidence_sha256 text NOT NULL CHECK(evidence_sha256~'^[a-f0-9]{64}$'),
  verdict text NOT NULL CHECK(verdict IN ('passed','discrepancy')),
  reviewed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  evidence jsonb NOT NULL,
  PRIMARY KEY(version_id,record_id,visual_key,basis_sha256,evidence_sha256)
);

CREATE TABLE IF NOT EXISTS model_trial_sources (
  version_id uuid PRIMARY KEY REFERENCES versions(id),
  source_sha256 text NOT NULL,
  enabled boolean NOT NULL DEFAULT true,
  updated_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
ALTER TABLE model_routing_decisions DROP CONSTRAINT IF EXISTS model_routing_decisions_mode_check;
ALTER TABLE model_routing_decisions ADD CHECK(mode IN ('explore','canary','prefer','fallback'));
CREATE TABLE IF NOT EXISTS model_routing_trials (
  id uuid PRIMARY KEY, task text NOT NULL,
  incumbent text NOT NULL, challenger text NOT NULL, evidence_sha256 text NOT NULL,
  baseline_lower double precision NOT NULL,
  state text NOT NULL CHECK(state IN ('canary','promoted','rejected','reverted')),
  started_at timestamptz NOT NULL DEFAULT clock_timestamp(), decided_at timestamptz,
  verdict jsonb, UNIQUE(task,incumbent,challenger,evidence_sha256)
);
CREATE UNIQUE INDEX IF NOT EXISTS model_routing_one_canary ON model_routing_trials(task) WHERE state='canary';
ALTER TABLE model_routing_decisions ADD COLUMN IF NOT EXISTS trial_id uuid REFERENCES model_routing_trials(id);
ALTER TABLE model_routing_decisions ADD COLUMN IF NOT EXISTS case_key text;
CREATE UNIQUE INDEX IF NOT EXISTS model_routing_trial_case ON model_routing_decisions(trial_id,case_key) WHERE mode='canary';
CREATE INDEX IF NOT EXISTS model_routing_daily_trials ON model_routing_decisions(created_at) WHERE mode IN ('explore','canary');
ALTER TABLE model_routing_refresh ADD COLUMN IF NOT EXISTS execution_history_complete boolean NOT NULL DEFAULT false;
ALTER TABLE model_routing_refresh ADD COLUMN IF NOT EXISTS human_cursor uuid NOT NULL DEFAULT '00000000-0000-0000-0000-000000000000';
ALTER TABLE model_routing_refresh ADD COLUMN IF NOT EXISTS human_history_complete boolean NOT NULL DEFAULT false;
ALTER TABLE model_routing_refresh ADD COLUMN IF NOT EXISTS review_cursor uuid NOT NULL DEFAULT '00000000-0000-0000-0000-000000000000';
ALTER TABLE model_routing_refresh ADD COLUMN IF NOT EXISTS review_history_complete boolean NOT NULL DEFAULT false;

CREATE TABLE IF NOT EXISTS source_import_supervision (
  version_id uuid PRIMARY KEY REFERENCES versions(id), source_sha256 text NOT NULL,
  enabled boolean NOT NULL, sector_id uuid, entry_offset integer NOT NULL DEFAULT 0,
  next_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS source_inventory_recovery (
  version_id uuid NOT NULL, sector_id uuid NOT NULL, entry_id text NOT NULL, inventory_sha256 text NOT NULL,
  observation jsonb NOT NULL, updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY(version_id,sector_id,entry_id),
  FOREIGN KEY(version_id,sector_id) REFERENCES climb_inventories(version_id,sector_subject_id)
);

INSERT INTO engine_schema(version) SELECT 58 WHERE NOT EXISTS(SELECT 1 FROM engine_schema WHERE version=58);
