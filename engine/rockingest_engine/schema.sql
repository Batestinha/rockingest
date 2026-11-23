CREATE TABLE IF NOT EXISTS engine_schema (version integer PRIMARY KEY, installed_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS sources (
  id uuid PRIMARY KEY, identity text UNIQUE NOT NULL, kind text NOT NULL CHECK(kind IN ('web','file')),
  display_name text NOT NULL, edition text, url text, scope text NOT NULL DEFAULT 'page',
  parent_id uuid REFERENCES sources(id), origin_url text, monitor_minutes integer,
  actor_id uuid, created_at timestamptz NOT NULL DEFAULT now(), retired_at timestamptz,
  next_check_at timestamptz,
  CHECK (monitor_minutes IS NULL OR monitor_minutes >= 5)
);
CREATE TABLE IF NOT EXISTS versions (
  id uuid PRIMARY KEY, source_id uuid NOT NULL REFERENCES sources(id), number integer NOT NULL,
  sha256 text, original_blob text, media_type text, captured_at timestamptz NOT NULL DEFAULT now(),
  capture_closed boolean NOT NULL DEFAULT false, complete_at timestamptz,
  current boolean NOT NULL DEFAULT true, updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE(source_id,number)
);
CREATE UNIQUE INDEX IF NOT EXISTS versions_current ON versions(source_id) WHERE current;
-- Manifests describe immutable inputs and receipts. Only DBOS owns scheduling,
-- execution, recovery and delays; there are no domain claim/lease columns.
CREATE TABLE IF NOT EXISTS units (
  id uuid PRIMARY KEY, version_id uuid NOT NULL REFERENCES versions(id), kind text NOT NULL,
  input_key text NOT NULL, input jsonb NOT NULL, ordinal bigserial NOT NULL,
  receipt jsonb, completed_at timestamptz, attempt integer NOT NULL DEFAULT 0,
  workflow_id text, error_code text, retry_at timestamptz,
  UNIQUE(version_id,kind,input_key)
);
CREATE TABLE IF NOT EXISTS pages (
  id uuid PRIMARY KEY, version_id uuid NOT NULL REFERENCES versions(id), unit_id uuid NOT NULL REFERENCES units(id),
  number integer NOT NULL, url text, title text NOT NULL, text text NOT NULL,
  blob text NOT NULL, sha256 text NOT NULL, image_blob text, width integer, height integer,
  captured_at timestamptz NOT NULL DEFAULT now(), UNIQUE(version_id,number), UNIQUE(unit_id)
);
CREATE INDEX IF NOT EXISTS pages_search ON pages USING gin(to_tsvector('simple',text));
CREATE TABLE IF NOT EXISTS discovered_pdfs (
  id uuid PRIMARY KEY, source_id uuid NOT NULL REFERENCES sources(id), url text NOT NULL,
  label text NOT NULL, decision text NOT NULL DEFAULT 'pending' CHECK(decision IN ('pending','ingest','ignore')),
  actor_id uuid, decided_at timestamptz, child_id uuid REFERENCES sources(id),
  monitor_minutes integer, discovered_at timestamptz NOT NULL DEFAULT now(), UNIQUE(source_id,url)
);
CREATE TABLE IF NOT EXISTS pdf_referrers (
  pdf_id uuid NOT NULL REFERENCES discovered_pdfs(id), version_id uuid NOT NULL REFERENCES versions(id),
  page_url text NOT NULL, label text NOT NULL, PRIMARY KEY(pdf_id,version_id,page_url,label)
);
CREATE TABLE IF NOT EXISTS facts (
  id uuid PRIMARY KEY, version_id uuid NOT NULL REFERENCES versions(id), page_id uuid NOT NULL REFERENCES pages(id),
  unit_id uuid NOT NULL REFERENCES units(id), subject_key text NOT NULL, subject_kind text NOT NULL,
  subject_name text NOT NULL, field text NOT NULL, value jsonb NOT NULL, citation jsonb NOT NULL,
  fact_sha256 text NOT NULL, evidence_sha256 text NOT NULL, uncertain boolean NOT NULL DEFAULT false,
  verification_note text, ready boolean NOT NULL, superseded boolean NOT NULL DEFAULT false,
  removed boolean NOT NULL DEFAULT false, inherited_decision_id uuid,
  created_at timestamptz NOT NULL DEFAULT now(), UNIQUE(unit_id,subject_key,field)
);
-- Fresh installs gain the source-map decision index without a separate operator
-- window. A populated/restored heap is never indexed during engine startup:
-- use ops/engine/source-map-decision-facts-index.sql under the guarded maintenance
-- lane instead. An existing name must be the exact valid production definition.
DO $$ BEGIN
  IF to_regclass('public.facts_source_map_decision_scope') IS NOT NULL THEN
    IF (SELECT i.indisvalid AND i.indisready AND i.indislive
             AND pg_get_indexdef(i.indexrelid) =
                 'CREATE INDEX facts_source_map_decision_scope ON public.facts USING btree (version_id, id) WHERE (subject_kind = ANY (ARRAY[''region''::text, ''area''::text, ''sector''::text]))'
        FROM pg_index i WHERE i.indexrelid=to_regclass('public.facts_source_map_decision_scope')) IS DISTINCT FROM TRUE THEN
      RAISE EXCEPTION 'facts_source_map_decision_scope differs or is invalid; use the operator index path';
    END IF;
  ELSIF pg_relation_size('public.facts'::regclass)=0 THEN
    CREATE INDEX facts_source_map_decision_scope ON public.facts (version_id, id)
      WHERE subject_kind IN ('region','area','sector');
  END IF;
END $$;
CREATE TABLE IF NOT EXISTS decisions (
  id uuid PRIMARY KEY, request_id uuid NOT NULL, fact_id uuid NOT NULL REFERENCES facts(id),
  actor_id uuid NOT NULL, decision text NOT NULL CHECK(decision IN ('approved','rejected','corrected')),
  fact_sha256 text NOT NULL, evidence_sha256 text NOT NULL, value jsonb NOT NULL, note text NOT NULL DEFAULT '',
  created_at timestamptz NOT NULL DEFAULT now(), UNIQUE(request_id,fact_id)
);
CREATE TABLE IF NOT EXISTS decision_requests (
  id uuid PRIMARY KEY, source_id uuid NOT NULL REFERENCES sources(id), actor_id uuid NOT NULL,
  input_sha256 text NOT NULL, input jsonb NOT NULL, payload jsonb,
  payload_sha256 text, authorization_id uuid, state text NOT NULL DEFAULT 'prepared',
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS deliveries (
  id uuid PRIMARY KEY REFERENCES decision_requests(id), version_id uuid NOT NULL REFERENCES versions(id),
  payload jsonb NOT NULL, payload_sha256 text NOT NULL, authorization_id uuid NOT NULL,
  state text NOT NULL DEFAULT 'pending', receipt jsonb, error_code text, delivered_at timestamptz
  ,workflow_id text, attempt integer NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS source_copy_receipts (
  version_id uuid PRIMARY KEY REFERENCES versions(id), receipt jsonb NOT NULL, copied_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS feedback (
  id uuid PRIMARY KEY, version_id uuid NOT NULL REFERENCES versions(id), actor_id uuid NOT NULL,
  prompt text NOT NULL, targets jsonb NOT NULL, state text NOT NULL DEFAULT 'processing',
  summary text, created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS settings (
  id integer PRIMARY KEY CHECK(id=1), revision integer NOT NULL DEFAULT 1,
  configuration jsonb NOT NULL, updated_at timestamptz NOT NULL DEFAULT now()
  ,paused boolean NOT NULL DEFAULT false
);
CREATE TABLE IF NOT EXISTS agent_attempts (
  id uuid PRIMARY KEY, unit_id uuid NOT NULL, attempt integer NOT NULL, task text NOT NULL,
  connection_id uuid NOT NULL, provider text NOT NULL, model text NOT NULL, settings_revision integer NOT NULL,
  reasoning_settings jsonb NOT NULL, prompt_sha256 text NOT NULL, state text NOT NULL,
  selection jsonb,
  output_blob text, usage jsonb, error_code text, created_at timestamptz NOT NULL DEFAULT now(), finished_at timestamptz,
  UNIQUE(unit_id,attempt)
);
CREATE TABLE IF NOT EXISTS cooldowns (key text PRIMARY KEY, until_at timestamptz NOT NULL, reason text NOT NULL);
CREATE TABLE IF NOT EXISTS control_receipts (workflow_id text PRIMARY KEY, completed_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS account_tasks (id uuid PRIMARY KEY, connection_id uuid NOT NULL, kind text NOT NULL,
    input jsonb NOT NULL, state text NOT NULL DEFAULT 'queued', error_code text, public jsonb NOT NULL DEFAULT '{}',
    login_code text, created_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS audit (
  id bigserial PRIMARY KEY, actor_id uuid, action text NOT NULL, resource_id uuid,
  details jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS upload_sessions (
  id uuid PRIMARY KEY, request_id uuid UNIQUE NOT NULL, actor_id uuid NOT NULL,
  manifest jsonb NOT NULL, manifest_sha256 text NOT NULL, committed_bytes bigint NOT NULL DEFAULT 0,
  state text NOT NULL DEFAULT 'active', source_id uuid REFERENCES sources(id),
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS upload_chunks (
  upload_id uuid NOT NULL REFERENCES upload_sessions(id), offset_bytes bigint NOT NULL,
  sha256 text NOT NULL, size_bytes integer NOT NULL, PRIMARY KEY(upload_id,offset_bytes)
);
INSERT INTO engine_schema(version) VALUES(1) ON CONFLICT DO NOTHING;
ALTER TABLE sources ADD COLUMN IF NOT EXISTS next_check_at timestamptz;
ALTER TABLE versions ADD COLUMN IF NOT EXISTS reused_version_id uuid REFERENCES versions(id);
ALTER TABLE sources ADD COLUMN IF NOT EXISTS monitor_workflow_id text;
ALTER TABLE sources ALTER COLUMN actor_id DROP NOT NULL;
ALTER TABLE facts ADD COLUMN IF NOT EXISTS removed boolean NOT NULL DEFAULT false;
ALTER TABLE facts ADD COLUMN IF NOT EXISTS inherited_decision_id uuid;
ALTER TABLE deliveries ADD COLUMN IF NOT EXISTS workflow_id text;
ALTER TABLE deliveries ADD COLUMN IF NOT EXISTS attempt integer NOT NULL DEFAULT 0;
ALTER TABLE settings ADD COLUMN IF NOT EXISTS paused boolean NOT NULL DEFAULT false;
ALTER TABLE agent_attempts ADD COLUMN IF NOT EXISTS selection jsonb;

CREATE TABLE IF NOT EXISTS engine_backups (id text PRIMARY KEY,receipt jsonb NOT NULL,completed_at timestamptz NOT NULL DEFAULT now());
ALTER TABLE pages ADD COLUMN IF NOT EXISTS geometry jsonb;

-- Interpretation is separate from transcription. Old candidates and decisions
-- remain immutable audit records when a new recipe supersedes them.
ALTER TABLE pages ADD COLUMN IF NOT EXISTS interpretation_recipe text;
ALTER TABLE facts ADD COLUMN IF NOT EXISTS recipe text NOT NULL DEFAULT 'legacy';
CREATE TABLE IF NOT EXISTS entities (
  key text PRIMARY KEY, version_id uuid NOT NULL REFERENCES versions(id),
  kind text NOT NULL, name text NOT NULL, source_label text NOT NULL,
  parent_key text REFERENCES entities(key) DEFERRABLE INITIALLY DEFERRED,
  identity_path jsonb NOT NULL, citation jsonb NOT NULL,
  CHECK(parent_key IS DISTINCT FROM key)
);
CREATE INDEX IF NOT EXISTS entities_version ON entities(version_id);
INSERT INTO engine_schema(version) VALUES(2) ON CONFLICT DO NOTHING;

-- A field can have several independently cited values (e.g. separate hazards
-- or source coordinate formats). Each exact fact remains independently reviewed.
ALTER TABLE facts DROP CONSTRAINT IF EXISTS facts_unit_id_subject_key_field_key;
CREATE UNIQUE INDEX IF NOT EXISTS facts_unit_fingerprint ON facts(unit_id,fact_sha256);
INSERT INTO engine_schema(version) VALUES(3) ON CONFLICT DO NOTHING;

-- Derived website evidence augments a capture; original HTML, image bytes,
-- previous citations and source manifest hashes are never overwritten.
ALTER TABLE pages ADD COLUMN IF NOT EXISTS web_evidence jsonb;
ALTER TABLE pages ADD COLUMN IF NOT EXISTS container_page_id uuid REFERENCES pages(id);
CREATE INDEX IF NOT EXISTS pages_container ON pages(container_page_id);
INSERT INTO engine_schema(version) VALUES(4) ON CONFLICT DO NOTHING;

-- Worker heartbeats bound active time across interruption and durable recovery.
-- These are execution records, not leases or a second scheduler.
CREATE TABLE IF NOT EXISTS execution_spans (
  id uuid PRIMARY KEY, unit_id uuid NOT NULL REFERENCES units(id), version_id uuid NOT NULL REFERENCES versions(id),
  attempt integer NOT NULL, stage text NOT NULL CHECK(stage IN ('capture','ocr','conversion','extraction','verification','correction')),
  revision text, started_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  heartbeat_at timestamptz NOT NULL DEFAULT clock_timestamp(), finished_at timestamptz,
  outcome text NOT NULL DEFAULT 'running' CHECK(outcome IN ('running','completed','failed'))
);
CREATE INDEX IF NOT EXISTS execution_spans_version ON execution_spans(version_id,started_at);
CREATE INDEX IF NOT EXISTS execution_spans_unit ON execution_spans(unit_id,attempt);
INSERT INTO engine_schema(version) VALUES(5) ON CONFLICT DO NOTHING;

-- Website originals and generated document pages have separate identities.
ALTER TABLE versions ADD COLUMN IF NOT EXISTS web_recipe text;
ALTER TABLE sources ADD COLUMN IF NOT EXISTS url_aliases jsonb NOT NULL DEFAULT '[]';
CREATE TABLE IF NOT EXISTS captured_documents (
  id uuid PRIMARY KEY REFERENCES pages(id), version_id uuid NOT NULL REFERENCES versions(id),
  language text NOT NULL, inventory_blob text NOT NULL, coverage jsonb NOT NULL,
  metadata jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS review_documents (
  id uuid PRIMARY KEY, version_id uuid NOT NULL REFERENCES versions(id), language text NOT NULL,
  recipe text NOT NULL, revision text NOT NULL, outline jsonb NOT NULL, coverage jsonb NOT NULL,
  complete boolean NOT NULL DEFAULT false, created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE(version_id,language,revision)
);
CREATE TABLE IF NOT EXISTS review_document_pages (
  document_id uuid NOT NULL REFERENCES review_documents(id), page_id uuid UNIQUE NOT NULL REFERENCES pages(id),
  ordinal integer NOT NULL, section jsonb NOT NULL, source_blocks jsonb NOT NULL,
  PRIMARY KEY(document_id,ordinal)
);
CREATE TABLE IF NOT EXISTS web_blocks (
  id uuid PRIMARY KEY, document_id uuid NOT NULL REFERENCES captured_documents(id),
  ordinal integer NOT NULL, block jsonb NOT NULL, UNIQUE(document_id,ordinal)
);
CREATE INDEX IF NOT EXISTS captured_documents_version ON captured_documents(version_id);
INSERT INTO engine_schema(version) VALUES(6) ON CONFLICT DO NOTHING;

-- Additional independently verified evidence never changes the exact primary
-- payload already reviewed by a person. Identical facts can serve both editions.
CREATE TABLE IF NOT EXISTS fact_evidence (
  fact_id uuid NOT NULL REFERENCES facts(id), page_id uuid NOT NULL REFERENCES pages(id),
  unit_id uuid NOT NULL REFERENCES units(id), citation jsonb NOT NULL,
  evidence_sha256 text NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY(fact_id,evidence_sha256)
);
CREATE INDEX IF NOT EXISTS fact_evidence_page ON fact_evidence(page_id);
INSERT INTO engine_schema(version) VALUES(7) ON CONFLICT DO NOTHING;

-- Preserve paid native responses before parsing, independently of candidate validity.
ALTER TABLE agent_attempts ADD COLUMN IF NOT EXISTS request_blob text;
ALTER TABLE agent_attempts ADD COLUMN IF NOT EXISTS request_fingerprint text;
ALTER TABLE agent_attempts ADD COLUMN IF NOT EXISTS raw_output_blob text;
ALTER TABLE agent_attempts ADD COLUMN IF NOT EXISTS reused_from_id uuid REFERENCES agent_attempts(id);
CREATE INDEX IF NOT EXISTS agent_attempts_request ON agent_attempts(request_fingerprint)
  WHERE raw_output_blob IS NOT NULL;
CREATE TABLE IF NOT EXISTS inference_events (
  attempt_id uuid NOT NULL REFERENCES agent_attempts(id), ordinal integer NOT NULL,
  blob text NOT NULL, created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  PRIMARY KEY(attempt_id,ordinal)
);

-- Interpretation work is source-bound, not a side effect of document pagination.
-- DBOS remains the sole executor; these tables describe evidence and progress.
CREATE TABLE IF NOT EXISTS interpretation_runs (
  version_id uuid PRIMARY KEY REFERENCES versions(id), recipe text NOT NULL,
  state text NOT NULL DEFAULT 'preparing' CHECK(state IN ('preparing','active','complete')),
  inventory_sha256 text, created_at timestamptz NOT NULL DEFAULT now(), completed_at timestamptz
);
CREATE TABLE IF NOT EXISTS interpretation_units (
  id uuid PRIMARY KEY, version_id uuid NOT NULL REFERENCES interpretation_runs(version_id),
  source_key text NOT NULL, evidence_blob text NOT NULL, page_ids jsonb NOT NULL,
  ordinal integer NOT NULL, state text NOT NULL DEFAULT 'pending', revision_id uuid,
  strategy integer NOT NULL DEFAULT 0, stagnant_rounds integer NOT NULL DEFAULT 0,
  created_at timestamptz NOT NULL DEFAULT now(), completed_at timestamptz,
  UNIQUE(version_id,source_key)
);
CREATE TABLE IF NOT EXISTS evidence_anchors (
  id text NOT NULL, interpretation_id uuid NOT NULL REFERENCES interpretation_units(id),
  page_id uuid NOT NULL REFERENCES pages(id), content_sha256 text NOT NULL,
  kind text NOT NULL, data jsonb NOT NULL, PRIMARY KEY(interpretation_id,id)
);
CREATE TABLE IF NOT EXISTS interpretation_revisions (
  id uuid PRIMARY KEY, interpretation_id uuid NOT NULL REFERENCES interpretation_units(id),
  parent_id uuid REFERENCES interpretation_revisions(id), work_id uuid NOT NULL REFERENCES units(id),
  graph_blob text NOT NULL, validation jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE(interpretation_id,work_id)
);
CREATE TABLE IF NOT EXISTS interpretation_findings (
  id uuid PRIMARY KEY, interpretation_id uuid NOT NULL REFERENCES interpretation_units(id),
  target text NOT NULL, property text NOT NULL, code text NOT NULL,
  details jsonb NOT NULL, state text NOT NULL CHECK(state IN ('open','resolved','not_applicable')),
  first_revision_id uuid NOT NULL REFERENCES interpretation_revisions(id),
  last_revision_id uuid NOT NULL REFERENCES interpretation_revisions(id),
  resolved_revision_id uuid REFERENCES interpretation_revisions(id),
  UNIQUE(interpretation_id,target,property,code)
);
CREATE TABLE IF NOT EXISTS interpretation_checks (
  interpretation_id uuid NOT NULL REFERENCES interpretation_units(id), target text NOT NULL,
  dependency_sha256 text NOT NULL, revision_id uuid NOT NULL REFERENCES interpretation_revisions(id),
  work_id uuid NOT NULL REFERENCES units(id), status text NOT NULL,
  evidence jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY(interpretation_id,target,dependency_sha256)
);
CREATE TABLE IF NOT EXISTS topo_features (
  id uuid PRIMARY KEY, interpretation_id uuid NOT NULL REFERENCES interpretation_units(id),
  revision_id uuid NOT NULL REFERENCES interpretation_revisions(id), feature_key text NOT NULL,
  image_sha256 text NOT NULL, kind text NOT NULL, label text NOT NULL,
  geometry jsonb NOT NULL, relationships jsonb NOT NULL, citation jsonb NOT NULL,
  ready boolean NOT NULL DEFAULT false, superseded boolean NOT NULL DEFAULT false,
  UNIQUE(interpretation_id,revision_id,feature_key)
);
CREATE INDEX IF NOT EXISTS interpretation_units_version ON interpretation_units(version_id,state,ordinal);
CREATE INDEX IF NOT EXISTS interpretation_findings_open ON interpretation_findings(interpretation_id) WHERE state='open';
INSERT INTO engine_schema(version) VALUES(8) ON CONFLICT DO NOTHING;

-- V2 rollout state is independent of account/routing settings edited in the UI.
ALTER TABLE settings ADD COLUMN IF NOT EXISTS interpretation_recipe text;
ALTER TABLE interpretation_units ADD COLUMN IF NOT EXISTS activated_at timestamptz;
CREATE TABLE IF NOT EXISTS interpretation_publications (
  interpretation_id uuid NOT NULL REFERENCES interpretation_units(id),
  target text NOT NULL, dependency_sha256 text NOT NULL, fact_id uuid NOT NULL REFERENCES facts(id),
  revision_id uuid NOT NULL REFERENCES interpretation_revisions(id),
  PRIMARY KEY(interpretation_id,target,dependency_sha256,fact_id)
);
CREATE TABLE IF NOT EXISTS interpretation_recipes (
  id uuid PRIMARY KEY, version_id uuid NOT NULL REFERENCES versions(id),
  interpretation_id uuid NOT NULL REFERENCES interpretation_units(id),
  work_id uuid NOT NULL REFERENCES units(id), evidence_sha256 text NOT NULL,
  instructions jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now()
);
INSERT INTO engine_schema(version) VALUES(9) ON CONFLICT DO NOTHING;

CREATE TABLE IF NOT EXISTS interpretation_reconciliations (
  interpretation_id uuid PRIMARY KEY REFERENCES interpretation_units(id),
  version_id uuid NOT NULL REFERENCES versions(id), subject_key text NOT NULL, field text NOT NULL,
  input_sha256 text NOT NULL, input_fact_ids jsonb NOT NULL, output_sha256 text,
  created_at timestamptz NOT NULL DEFAULT now(), resolved_at timestamptz,
  UNIQUE(version_id,input_sha256)
);
INSERT INTO engine_schema(version) VALUES(10) ON CONFLICT DO NOTHING;

ALTER TABLE settings ADD COLUMN IF NOT EXISTS interpretation_limits jsonb NOT NULL
  DEFAULT '{"callSeconds":1200,"outputTokens":32768}';
INSERT INTO engine_schema(version) VALUES(11) ON CONFLICT DO NOTHING;

-- A checked semantic revision can have more than one immutable projection
-- when a publication bug is fixed. Feature IDs identify exact projections;
-- retain the old bindings rather than overwriting or deleting their history.
ALTER TABLE topo_features DROP CONSTRAINT IF EXISTS topo_features_interpretation_id_revision_id_feature_key_key;
CREATE INDEX IF NOT EXISTS topo_features_revision_key ON topo_features(interpretation_id,revision_id,feature_key);
INSERT INTO engine_schema(version) VALUES(12) ON CONFLICT DO NOTHING;

-- Stable identities belong to this source, not a particular capture or display
-- name. Candidate revisions are immutable and become shared facts only through
-- an exact human decision and sealed delivery.
CREATE TABLE IF NOT EXISTS source_subject_identities (
  id uuid PRIMARY KEY, source_id uuid NOT NULL REFERENCES sources(id),
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS source_entity_bindings (
  entity_key text PRIMARY KEY REFERENCES entities(key),
  source_subject_id uuid NOT NULL REFERENCES source_subject_identities(id)
);
CREATE INDEX IF NOT EXISTS source_entity_bindings_subject ON source_entity_bindings(source_subject_id);
CREATE TABLE IF NOT EXISTS source_observation_identities (
  id uuid PRIMARY KEY, source_id uuid NOT NULL REFERENCES sources(id),
  source_subject_id uuid NOT NULL REFERENCES source_subject_identities(id),
  origin_key text NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE(source_id,source_subject_id,origin_key)
);
CREATE TABLE IF NOT EXISTS source_fact_revisions (
  id uuid PRIMARY KEY, fact_id uuid NOT NULL REFERENCES facts(id),
  observation_id uuid NOT NULL REFERENCES source_observation_identities(id),
  revision integer NOT NULL CHECK(revision>0), previous_revision_id uuid REFERENCES source_fact_revisions(id),
  payload jsonb NOT NULL, sha256 text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  CHECK((revision=1)=(previous_revision_id IS NULL))
);
CREATE INDEX IF NOT EXISTS source_fact_revisions_fact ON source_fact_revisions(fact_id);
CREATE INDEX IF NOT EXISTS source_fact_revisions_observation ON source_fact_revisions(observation_id,revision);
-- The BRIN index is also built only on a zero-byte fresh heap. Existing
-- populated databases enroll it concurrently in the separately admitted lane.
DO $$ BEGIN
  IF to_regclass('public.source_fact_revisions_created_at_brin') IS NOT NULL THEN
    IF (SELECT i.indisvalid AND i.indisready AND i.indislive
             AND pg_get_indexdef(i.indexrelid) =
                 'CREATE INDEX source_fact_revisions_created_at_brin ON public.source_fact_revisions USING brin (created_at) WITH (pages_per_range=''32'')'
        FROM pg_index i WHERE i.indexrelid=to_regclass('public.source_fact_revisions_created_at_brin')) IS DISTINCT FROM TRUE THEN
      RAISE EXCEPTION 'source_fact_revisions_created_at_brin differs or is invalid; use the operator index path';
    END IF;
  ELSIF pg_relation_size('public.source_fact_revisions'::regclass)=0 THEN
    CREATE INDEX source_fact_revisions_created_at_brin ON public.source_fact_revisions USING brin (created_at)
      WITH (pages_per_range=32);
  END IF;
END $$;
ALTER TABLE facts ADD COLUMN IF NOT EXISTS delivery_revision_id uuid REFERENCES source_fact_revisions(id);
ALTER TABLE sources ADD COLUMN IF NOT EXISTS fact_visibility text NOT NULL DEFAULT 'PRIVATE'
  CHECK(fact_visibility IN ('PRIVATE','MEMBERS','PUBLIC'));
INSERT INTO engine_schema(version) VALUES(13) ON CONFLICT DO NOTHING;

-- Observation only: DBOS retains exclusive execution/recovery ownership.
ALTER TABLE units ADD COLUMN IF NOT EXISTS eligible_at timestamptz NOT NULL DEFAULT now();
ALTER TABLE execution_spans ADD COLUMN IF NOT EXISTS executor_id text;
CREATE TABLE IF NOT EXISTS inference_workers (
  executor_id text PRIMARY KEY,revision text NOT NULL,heartbeat_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS review_page_progress (
  page_id uuid PRIMARY KEY REFERENCES pages(id),version_id uuid NOT NULL REFERENCES versions(id),
  extracted boolean NOT NULL,verified boolean NOT NULL,updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS review_page_events (
  id bigserial PRIMARY KEY,page_id uuid NOT NULL REFERENCES pages(id),version_id uuid NOT NULL REFERENCES versions(id),
  stage text NOT NULL CHECK(stage IN ('extraction','verification')),complete boolean NOT NULL,
  baseline boolean NOT NULL DEFAULT false,recorded_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS review_page_events_version_time ON review_page_events(version_id,recorded_at);
CREATE INDEX IF NOT EXISTS units_native_pending ON units(version_id,ordinal) WHERE receipt IS NULL;
CREATE INDEX IF NOT EXISTS units_version ON units(version_id);
CREATE INDEX IF NOT EXISTS units_interpretation ON units((input->>'interpretationId'));
-- Pending-work probes compare every interpretation of a source with the pending
-- units' JSON keys; without these the planner re-read large TOASTed inputs per
-- row (4.7 s per probe on the largest source, 2026-11-08). Created live with
-- CREATE INDEX CONCURRENTLY first; schema version unchanged (no live effect).
CREATE INDEX IF NOT EXISTS units_root_pending ON units((input->>'rootId')) WHERE receipt IS NULL;
CREATE INDEX IF NOT EXISTS units_interpretation_pending ON units((input->>'interpretationId')) WHERE receipt IS NULL;
CREATE INDEX IF NOT EXISTS interpretation_units_page_ids ON interpretation_units USING gin(page_ids);
INSERT INTO engine_schema(version) VALUES(14) ON CONFLICT DO NOTHING;
-- Per-root call budget window and budget settlement (interpretation_budget.py).
ALTER TABLE interpretation_units ADD COLUMN IF NOT EXISTS budget_from timestamptz;
ALTER TABLE interpretation_units ADD COLUMN IF NOT EXISTS settled_revision_id uuid;
INSERT INTO engine_schema(version) VALUES(15) ON CONFLICT DO NOTHING;

-- Authentication is a credential-generation state, never an expiring quota.
CREATE TABLE IF NOT EXISTS connection_health (
  connection_id uuid PRIMARY KEY, credential_generation text NOT NULL,
  state text NOT NULL CHECK(state IN ('available','reauth_required','verifying')),
  revision bigint NOT NULL DEFAULT 0, reason text,
  checked_at timestamptz, updated_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE agent_attempts ADD COLUMN IF NOT EXISTS credential_generation text;
INSERT INTO connection_health(connection_id,credential_generation,state,reason)
  SELECT (a->>'id')::uuid,
    coalesce(a->'capabilities'->>'credentialGeneration',
      'legacy:'||coalesce(a->'capabilities'->>'credentialFingerprintSuffix',a->>'credential_file','uncommissioned')),
    'reauth_required',c.reason
  FROM settings s CROSS JOIN LATERAL jsonb_array_elements(coalesce(s.configuration->'connections','[]')) a
  JOIN cooldowns c ON c.key='provider:'||(a->>'id')
  WHERE s.id=1 AND c.reason IN ('agent_auth_revoked','agent_auth_refresh_reused','agent_auth_expired',
    'agent_auth_invalid','agent_auth_unavailable','agent_auth_required','provider_authentication_required')
  ON CONFLICT(connection_id) DO NOTHING;
ALTER TABLE interpretation_runs ADD COLUMN IF NOT EXISTS behavior_revision text NOT NULL DEFAULT 'legacy-v3';
ALTER TABLE interpretation_units ADD COLUMN IF NOT EXISTS technical_blocker text;
ALTER TABLE interpretation_units ADD COLUMN IF NOT EXISTS blocked_at timestamptz;
CREATE TABLE IF NOT EXISTS interpretation_recovery_plans (
  interpretation_id uuid NOT NULL REFERENCES interpretation_units(id), dependency_sha256 text NOT NULL,
  strategy_sha256 text NOT NULL, work_id uuid NOT NULL REFERENCES units(id),
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY(interpretation_id,dependency_sha256,strategy_sha256)
);
ALTER TABLE interpretation_reconciliations ADD COLUMN IF NOT EXISTS protocol text NOT NULL DEFAULT 'legacy';
ALTER TABLE interpretation_reconciliations ADD COLUMN IF NOT EXISTS status text NOT NULL DEFAULT 'pending';
ALTER TABLE interpretation_reconciliations ADD COLUMN IF NOT EXISTS input_snapshot jsonb NOT NULL DEFAULT '[]';
ALTER TABLE interpretation_reconciliations ADD COLUMN IF NOT EXISTS output_fact_ids jsonb NOT NULL DEFAULT '[]';
ALTER TABLE interpretation_reconciliations ADD COLUMN IF NOT EXISTS active_proposal_id uuid;
ALTER TABLE interpretation_reconciliations ADD COLUMN IF NOT EXISTS generation integer NOT NULL DEFAULT 0;
ALTER TABLE interpretation_reconciliations ADD COLUMN IF NOT EXISTS outcome text;
CREATE TABLE IF NOT EXISTS reconciliation_proposals (
  id uuid PRIMARY KEY, interpretation_id uuid NOT NULL REFERENCES interpretation_units(id),
  work_id uuid NOT NULL REFERENCES units(id), payload_blob text NOT NULL,
  graph_blob text NOT NULL, dependencies jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE(interpretation_id,work_id)
);
CREATE INDEX IF NOT EXISTS audit_resource_action_time ON audit(resource_id,action,created_at);
INSERT INTO engine_schema(version) VALUES(16) ON CONFLICT DO NOTHING;

-- V4c reconnects deterministic candidates to verified parser improvement.
-- Existing v3 runs remain opt-out until an exact parser release is commissioned.
ALTER TABLE settings ADD COLUMN IF NOT EXISTS parser_improvement_enabled boolean NOT NULL DEFAULT false;
CREATE TABLE IF NOT EXISTS parser_extractions (
  id uuid PRIMARY KEY, interpretation_id uuid NOT NULL REFERENCES interpretation_units(id),
  version_id uuid NOT NULL REFERENCES versions(id), parser_version text NOT NULL,
  parser_code_sha256 text NOT NULL, input_blob text NOT NULL, output_blob text NOT NULL,
  candidate_count integer NOT NULL CHECK(candidate_count>=0),
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE(interpretation_id,parser_code_sha256,input_blob)
);
CREATE TABLE IF NOT EXISTS parser_assessments (
  extraction_id uuid NOT NULL REFERENCES parser_extractions(id),
  revision_id uuid NOT NULL REFERENCES interpretation_revisions(id),
  assessment_blob text NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
  counts jsonb NOT NULL DEFAULT '{}',
  PRIMARY KEY(extraction_id,revision_id)
);
CREATE TABLE IF NOT EXISTS parser_improvement_jobs (
  id uuid PRIMARY KEY, extraction_id uuid NOT NULL REFERENCES parser_extractions(id),
  revision_id uuid NOT NULL REFERENCES interpretation_revisions(id),
  fixture_blob text NOT NULL, protected_fixtures jsonb NOT NULL DEFAULT '[]',
  state text NOT NULL DEFAULT 'needs_baseline' CHECK(state IN (
    'needs_baseline','preparing','not_reproducible','waiting_evidence','ready_for_repair',
    'repairing','needs_verification','verifying','promotion_queued','promoted','failed','superseded')),
  base_commit text, parser_version_before text NOT NULL, parser_code_before text NOT NULL,
  request_blob text, patch_blob text, baseline_blob text, verification_blob text,
  promotion_blob text, work_id uuid REFERENCES units(id), attempts integer NOT NULL DEFAULT 0,
  lease_owner text, lease_until timestamptz, retry_at timestamptz, error_code text,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE(extraction_id,fixture_blob)
);
CREATE INDEX IF NOT EXISTS parser_improvement_due ON parser_improvement_jobs(state,retry_at);
CREATE TABLE IF NOT EXISTS parser_regressions (
  fixture_blob text PRIMARY KEY, extraction_id uuid REFERENCES parser_extractions(id),
  revision_id uuid REFERENCES interpretation_revisions(id),
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS parser_releases (
  id uuid PRIMARY KEY, job_id uuid UNIQUE REFERENCES parser_improvement_jobs(id),
  parser_version text NOT NULL, code_sha256 text NOT NULL, commit_sha text NOT NULL,
  image_id text NOT NULL, receipt_blob text NOT NULL,
  activated_at timestamptz NOT NULL DEFAULT now(), retired_at timestamptz
);
CREATE UNIQUE INDEX IF NOT EXISTS parser_release_active ON parser_releases((true)) WHERE retired_at IS NULL;
INSERT INTO engine_schema(version) VALUES(17) ON CONFLICT DO NOTHING;

-- Freeze qualification holdouts before their first interpretation. This policy
-- survives a fresh AI-state reset and cannot turn into parser training data.
CREATE TABLE IF NOT EXISTS parser_holdouts (
  source_id uuid PRIMARY KEY REFERENCES sources(id), reason text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);
INSERT INTO engine_schema(version) VALUES(18) ON CONFLICT DO NOTHING;

-- Visual runs are immutable derived layers; original captures and reviews stay intact.
ALTER TABLE settings ADD COLUMN IF NOT EXISTS parser_visual_enabled boolean NOT NULL DEFAULT false;
ALTER TABLE parser_extractions ADD COLUMN IF NOT EXISTS component text NOT NULL DEFAULT 'text_candidates';
ALTER TABLE parser_extractions ADD COLUMN IF NOT EXISTS measurement_mode text NOT NULL DEFAULT 'forward';
ALTER TABLE parser_extractions ADD COLUMN IF NOT EXISTS deterministic_seconds double precision NOT NULL DEFAULT 0;
ALTER TABLE parser_assessments ADD COLUMN IF NOT EXISTS policy text NOT NULL DEFAULT 'literal-route-grades-v1';
ALTER TABLE parser_assessments DROP CONSTRAINT IF EXISTS parser_assessments_pkey;
ALTER TABLE parser_assessments ADD PRIMARY KEY(extraction_id,revision_id,policy);
ALTER TABLE parser_improvement_jobs ADD COLUMN IF NOT EXISTS component text NOT NULL DEFAULT 'text_candidates';
CREATE TABLE IF NOT EXISTS parser_visual_runs (
  id uuid PRIMARY KEY, interpretation_id uuid NOT NULL REFERENCES interpretation_units(id),
  version_id uuid NOT NULL REFERENCES versions(id), page_id uuid NOT NULL REFERENCES pages(id),
  unit_id uuid NOT NULL UNIQUE REFERENCES units(id), release_id uuid NOT NULL REFERENCES parser_releases(id),
  input_blob text NOT NULL, output_blob text, state text NOT NULL DEFAULT 'queued'
    CHECK(state IN ('queued','running','complete','failed')),
  measurement_mode text NOT NULL DEFAULT 'forward', error_code text,
  lease_owner text, lease_until timestamptz, created_at timestamptz NOT NULL DEFAULT now(),
  completed_at timestamptz, UNIQUE(interpretation_id,release_id,input_blob)
);
CREATE TABLE IF NOT EXISTS parser_source_bindings (
  version_id uuid PRIMARY KEY REFERENCES versions(id), source_work_id text NOT NULL,
  edition_assertion_id text NOT NULL, evidence_blob text NOT NULL, receipt_blob text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS parser_component_observations (
  id uuid PRIMARY KEY, extraction_id uuid NOT NULL REFERENCES parser_extractions(id),
  revision_id uuid NOT NULL REFERENCES interpretation_revisions(id), policy text NOT NULL,
  state text NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','observing','reviewing','verified','uncertain','failed')),
  request_blob text NOT NULL, observation_blob text, review_blob text, fixture_blob text,
  work_id uuid REFERENCES units(id), attempts integer NOT NULL DEFAULT 0,
  created_at timestamptz NOT NULL DEFAULT now(), UNIQUE(extraction_id,revision_id,policy)
);
CREATE INDEX IF NOT EXISTS parser_visual_due ON parser_visual_runs(state,created_at);
INSERT INTO engine_schema(version) VALUES(19) ON CONFLICT DO NOTHING;

-- An administrative pause is not evidence that the visual executor failed.
-- Preserve immutable creation time and start a fresh wait window on resumption.
ALTER TABLE parser_visual_runs ADD COLUMN IF NOT EXISTS executor_wait_started_at timestamptz;
INSERT INTO engine_schema(version) VALUES(20) ON CONFLICT DO NOTHING;

-- Parser work uses the same execution wrapper as all other native work.
-- Its stage must be admitted before that wrapper can reach a provider.
ALTER TABLE execution_spans DROP CONSTRAINT IF EXISTS execution_spans_stage_check;
ALTER TABLE execution_spans ADD CONSTRAINT execution_spans_stage_check CHECK(stage IN (
  'capture','ocr','conversion','extraction','verification','correction','parser_improvement'));
ALTER TABLE parser_component_observations ADD COLUMN IF NOT EXISTS execution_stage_recovered boolean NOT NULL DEFAULT false;
ALTER TABLE parser_improvement_jobs ADD COLUMN IF NOT EXISTS execution_stage_recovered boolean NOT NULL DEFAULT false;

-- Recover only the old setup failure: every spent attempt has its failure
-- receipt, and none ever opened an execution span or invoked a provider.
-- The old units/receipts remain immutable. Recovered dispatch uses a new key
-- and has its own normal three-attempt bound. Replay cannot grant more retries.
DO $parser_execution_recovery$
BEGIN
  IF NOT EXISTS(SELECT 1 FROM engine_schema WHERE version=21) THEN
    WITH eligible AS (
      SELECT o.id,o.attempts,o.work_id,
        (SELECT jsonb_agg(u.id ORDER BY u.ordinal) FROM units u
         WHERE u.kind IN ('parser_observe','parser_verify_observation') AND u.input->>'observationId'=o.id::text) failed_units
      FROM parser_component_observations o
      JOIN parser_extractions e ON e.id=o.extraction_id
      JOIN versions v ON v.id=e.version_id JOIN sources s ON s.id=v.source_id
      WHERE o.state IN ('pending','failed') AND o.attempts BETWEEN 1 AND 3
        AND NOT o.execution_stage_recovered AND o.observation_blob IS NULL
        AND o.review_blob IS NULL AND o.fixture_blob IS NULL AND v.current AND s.retired_at IS NULL
        AND NOT EXISTS(SELECT 1 FROM parser_holdouts h WHERE h.source_id=s.id)
        AND (SELECT count(*) FROM units u WHERE u.kind IN ('parser_observe','parser_verify_observation')
             AND u.input->>'observationId'=o.id::text)=o.attempts
        AND NOT EXISTS(SELECT 1 FROM units u
          WHERE u.kind IN ('parser_observe','parser_verify_observation') AND u.input->>'observationId'=o.id::text
          AND (u.receipt IS DISTINCT FROM '{"componentObservationFailed":"processing_error"}'::jsonb
            OR u.error_code IS DISTINCT FROM 'processing_error' OR u.completed_at IS NULL
            OR EXISTS(SELECT 1 FROM execution_spans x WHERE x.unit_id=u.id)
            OR EXISTS(SELECT 1 FROM agent_attempts a WHERE a.unit_id=u.id)))
    ), recovered AS (
      UPDATE parser_component_observations o SET state='pending',attempts=0,work_id=NULL,execution_stage_recovered=true
      FROM eligible e WHERE o.id=e.id
      RETURNING o.id,e.attempts,e.work_id,e.failed_units
    )
    INSERT INTO audit(actor_id,action,resource_id,details)
      SELECT NULL,'parser.execution_stage_recovered',id,jsonb_build_object('schemaVersion',21,
        'kind','observation','previousAttempts',attempts,'previousWorkId',work_id,'failedUnitIds',failed_units,
        'reason','execution_stage_constraint_before_provider') FROM recovered;

    WITH eligible AS (
      SELECT j.id,j.attempts,j.work_id,
        (SELECT jsonb_agg(u.id ORDER BY u.ordinal) FROM units u
         WHERE u.kind='parser_repair' AND u.input->>'parserJobId'=j.id::text) failed_units
      FROM parser_improvement_jobs j
      JOIN parser_extractions e ON e.id=j.extraction_id
      JOIN versions v ON v.id=e.version_id JOIN sources s ON s.id=v.source_id
      WHERE j.state IN ('ready_for_repair','failed') AND j.attempts BETWEEN 1 AND 3
        AND NOT j.execution_stage_recovered AND j.patch_blob IS NULL AND j.promotion_blob IS NULL
        AND j.error_code='processing_error' AND v.current AND s.retired_at IS NULL
        AND NOT EXISTS(SELECT 1 FROM parser_holdouts h WHERE h.source_id=s.id)
        AND (SELECT count(*) FROM units u WHERE u.kind='parser_repair' AND u.input->>'parserJobId'=j.id::text)=j.attempts
        AND NOT EXISTS(SELECT 1 FROM units u WHERE u.kind='parser_repair' AND u.input->>'parserJobId'=j.id::text
          AND (u.receipt->>'parserRepairFailed' IS DISTINCT FROM 'processing_error'
            OR u.error_code IS DISTINCT FROM 'processing_error' OR u.completed_at IS NULL
            OR EXISTS(SELECT 1 FROM execution_spans x WHERE x.unit_id=u.id)
            OR EXISTS(SELECT 1 FROM agent_attempts a WHERE a.unit_id=u.id)))
    ), recovered AS (
      UPDATE parser_improvement_jobs j SET state='needs_baseline',attempts=0,work_id=NULL,
        execution_stage_recovered=true,error_code=NULL,retry_at=NULL,lease_owner=NULL,lease_until=NULL,updated_at=now()
      FROM eligible e WHERE j.id=e.id
      RETURNING j.id,e.attempts,e.work_id,e.failed_units
    )
    INSERT INTO audit(actor_id,action,resource_id,details)
      SELECT NULL,'parser.execution_stage_recovered',id,jsonb_build_object('schemaVersion',21,
        'kind','repair','previousAttempts',attempts,'previousWorkId',work_id,'failedUnitIds',failed_units,
        'reason','execution_stage_constraint_before_provider') FROM recovered;
  END IF;
END
$parser_execution_recovery$;
INSERT INTO engine_schema(version) VALUES(21) ON CONFLICT DO NOTHING;

-- Engine-level account selection waits are not failed learning attempts.
-- Refund only durable pre-invocation wait receipts, preserving paid outputs,
-- independent review decisions and genuine parser failures.
ALTER TABLE parser_component_observations ADD COLUMN IF NOT EXISTS provider_wait_recovered boolean NOT NULL DEFAULT false;
ALTER TABLE parser_improvement_jobs ADD COLUMN IF NOT EXISTS provider_wait_recovered boolean NOT NULL DEFAULT false;
DO $parser_provider_wait_recovery$
BEGIN
  IF NOT EXISTS(SELECT 1 FROM engine_schema WHERE version=22) THEN
    WITH waits AS (
      SELECT o.id,count(*)::int waited,jsonb_agg(u.id ORDER BY u.ordinal) wait_units
      FROM parser_component_observations o
      JOIN units u ON u.input->>'observationId'=o.id::text AND u.kind IN ('parser_observe','parser_verify_observation')
      JOIN parser_extractions e ON e.id=o.extraction_id
      JOIN versions v ON v.id=e.version_id JOIN sources s ON s.id=v.source_id
      WHERE NOT o.provider_wait_recovered AND v.current AND s.retired_at IS NULL
        AND NOT EXISTS(SELECT 1 FROM parser_holdouts h WHERE h.source_id=s.id)
        AND u.error_code IN ('provider_authentication_required','provider_account_unavailable')
        AND u.receipt->>'componentObservationFailed'=u.error_code AND u.completed_at IS NOT NULL
        AND NOT EXISTS(SELECT 1 FROM agent_attempts a WHERE a.unit_id=u.id)
      GROUP BY o.id
    ), recovered AS (
      UPDATE parser_component_observations o SET attempts=o.attempts-w.waited,provider_wait_recovered=true,
        state=CASE WHEN o.state='failed' AND o.attempts>=3 AND o.attempts-w.waited<3 AND o.review_blob IS NULL THEN 'pending' ELSE o.state END,
        work_id=CASE WHEN o.state='failed' AND o.attempts>=3 AND o.attempts-w.waited<3 AND o.review_blob IS NULL THEN NULL ELSE o.work_id END
      FROM waits w WHERE o.id=w.id AND o.attempts>=w.waited
      RETURNING o.id,w.waited,w.wait_units
    )
    INSERT INTO audit(actor_id,action,resource_id,details)
      SELECT NULL,'parser.provider_waits_recovered',id,jsonb_build_object('schemaVersion',22,
        'kind','observation','refundedAttempts',waited,'waitUnitIds',wait_units) FROM recovered;

    WITH waits AS (
      SELECT j.id,count(*)::int waited,jsonb_agg(u.id ORDER BY u.ordinal) wait_units
      FROM parser_improvement_jobs j
      JOIN units u ON u.input->>'parserJobId'=j.id::text AND u.kind='parser_repair'
      JOIN parser_extractions e ON e.id=j.extraction_id
      JOIN versions v ON v.id=e.version_id JOIN sources s ON s.id=v.source_id
      WHERE NOT j.provider_wait_recovered AND v.current AND s.retired_at IS NULL
        AND NOT EXISTS(SELECT 1 FROM parser_holdouts h WHERE h.source_id=s.id)
        AND u.error_code IN ('provider_authentication_required','provider_account_unavailable')
        AND u.receipt->>'parserRepairFailed'=u.error_code AND u.completed_at IS NOT NULL
        AND NOT EXISTS(SELECT 1 FROM agent_attempts a WHERE a.unit_id=u.id)
      GROUP BY j.id
    ), recovered AS (
      UPDATE parser_improvement_jobs j SET attempts=j.attempts-w.waited,provider_wait_recovered=true,
        state=CASE WHEN j.state IN ('failed','ready_for_repair') AND j.attempts-w.waited<3 THEN 'needs_baseline' ELSE j.state END,
        work_id=CASE WHEN j.state IN ('failed','ready_for_repair') AND j.attempts-w.waited<3 THEN NULL ELSE j.work_id END,
        retry_at=NULL,updated_at=now()
      FROM waits w WHERE j.id=w.id AND j.attempts>=w.waited
      RETURNING j.id,w.waited,w.wait_units
    )
    INSERT INTO audit(actor_id,action,resource_id,details)
      SELECT NULL,'parser.provider_waits_recovered',id,jsonb_build_object('schemaVersion',22,
        'kind','repair','refundedAttempts',waited,'waitUnitIds',wait_units) FROM recovered;
  END IF;
END
$parser_provider_wait_recovery$;
INSERT INTO engine_schema(version) VALUES(22) ON CONFLICT DO NOTHING;

-- Central native admission is distinct from an attempted model execution.
-- Rows retain queue order across DBOS retries and record the selected route;
-- session/file leases, not expiring timestamps, fence live callers.
CREATE TABLE IF NOT EXISTS provider_admissions (
  work_id uuid PRIMARY KEY, attempt integer NOT NULL, unit_attempt_at_request integer,
  task text NOT NULL, needs_vision boolean NOT NULL, quality_first boolean NOT NULL,
  route_offset integer NOT NULL, health_probe jsonb, pinned jsonb,
  state text NOT NULL DEFAULT 'waiting' CHECK(state IN ('waiting','running','finished','cancelled')),
  requested_at timestamptz NOT NULL DEFAULT clock_timestamp(), admitted_at timestamptz,
  finished_at timestamptz, connection_id uuid, exclusive_key text, choice jsonb,
  settings_revision integer, wait_code text
);
CREATE INDEX IF NOT EXISTS provider_admissions_waiting ON provider_admissions(requested_at,work_id)
  WHERE state='waiting';
CREATE UNIQUE INDEX IF NOT EXISTS provider_admissions_exclusive ON provider_admissions(exclusive_key)
  WHERE state='running' AND exclusive_key IS NOT NULL;
ALTER TABLE execution_spans DROP CONSTRAINT execution_spans_outcome_check;
ALTER TABLE execution_spans ADD CONSTRAINT execution_spans_outcome_check
  CHECK(outcome IN ('running','completed','failed','waiting'));
-- Busy-account waits never quarantine an account. Keep the original attempt
-- history while removing only cooldowns created by this former classification.
DELETE FROM cooldowns WHERE reason='agent_credential_busy';
INSERT INTO engine_schema(version) VALUES(23) ON CONFLICT DO NOTHING;

-- Visible account/host waits must not erase the last real execution failure.
ALTER TABLE units ADD COLUMN IF NOT EXISTS last_execution_error text;
-- A malformed legacy observation gets one bounded contract-repair allowance.
-- Its spent attempts and immutable native/unit receipts are retained.
ALTER TABLE parser_component_observations ADD COLUMN IF NOT EXISTS observation_contract_recovered boolean NOT NULL DEFAULT false;
INSERT INTO engine_schema(version) VALUES(24) ON CONFLICT DO NOTHING;

-- Actual review scope and independently observed progress fund bounded work.
-- Epochs are retained across technical retries; explicit human feedback may
-- start a new epoch without erasing the earlier allowance or paid attempts.
CREATE TABLE IF NOT EXISTS interpretation_budgets (
  interpretation_id uuid NOT NULL REFERENCES interpretation_units(id), epoch text NOT NULL,
  policy text NOT NULL, target_count integer NOT NULL CHECK(target_count>=0),
  initial_limit integer NOT NULL CHECK(initial_limit BETWEEN 16 AND 40),
  call_limit integer NOT NULL CHECK(call_limit BETWEEN 16 AND 56),
  extensions integer NOT NULL DEFAULT 0 CHECK(extensions BETWEEN 0 AND 2),
  progress jsonb NOT NULL, recovered boolean NOT NULL DEFAULT false,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY(interpretation_id,epoch), CHECK(call_limit=initial_limit+extensions*8)
);
INSERT INTO engine_schema(version) VALUES(25) ON CONFLICT DO NOTHING;

-- Bounded work never ends in a state that waits for a person (completion_policy.settle_blocked).
-- A settled unit is complete without full verification; its facts carry the open findings.
ALTER TABLE interpretation_units ADD COLUMN IF NOT EXISTS settled_reason text;
CREATE OR REPLACE FUNCTION interpretation_units_reopen_clears_settlement() RETURNS trigger AS $$
BEGIN
  IF NEW.state<>'complete' THEN NEW.settled_reason:=NULL; END IF;
  RETURN NEW;
END $$ LANGUAGE plpgsql;
DROP TRIGGER IF EXISTS interpretation_units_reopen_clears_settlement ON interpretation_units;
CREATE TRIGGER interpretation_units_reopen_clears_settlement BEFORE UPDATE OF state ON interpretation_units
  FOR EACH ROW WHEN (NEW.state IS DISTINCT FROM OLD.state) EXECUTE FUNCTION interpretation_units_reopen_clears_settlement();
INSERT INTO engine_schema(version) VALUES(26) ON CONFLICT DO NOTHING;
-- v27: a sign-in or routing change reopens work settled for lack of a route.
CREATE TABLE IF NOT EXISTS routing_epoch(id int PRIMARY KEY CHECK(id=1), digest text NOT NULL,
  updated_at timestamptz NOT NULL DEFAULT now());
INSERT INTO engine_schema(version) VALUES(27) ON CONFLICT DO NOTHING;
-- v28: per-user sign-in notices for provider accounts (contacts stay in the platform).
CREATE TABLE IF NOT EXISTS connection_notification_preferences(connection_id uuid NOT NULL, user_id uuid NOT NULL,
  email boolean NOT NULL DEFAULT false, whatsapp boolean NOT NULL DEFAULT false,
  updated_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY(connection_id,user_id));
CREATE TABLE IF NOT EXISTS connection_notifications(id uuid PRIMARY KEY, connection_id uuid NOT NULL, user_id uuid NOT NULL,
  channels text[] NOT NULL, reason text NOT NULL, credential_generation text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(), next_attempt_at timestamptz NOT NULL DEFAULT now(),
  attempts int NOT NULL DEFAULT 0, last_error text, outcome jsonb, sent_at timestamptz, cancelled_at timestamptz,
  UNIQUE(connection_id,user_id,credential_generation));
CREATE INDEX IF NOT EXISTS connection_notifications_due ON connection_notifications(next_attempt_at)
  WHERE sent_at IS NULL AND cancelled_at IS NULL;
INSERT INTO engine_schema(version) VALUES(28) ON CONFLICT DO NOTHING;
-- v29: notices when no configured AI route can take a task (per-user opt-in).
CREATE TABLE IF NOT EXISTS workspace_notification_preferences(user_id uuid NOT NULL,
  topic text NOT NULL CHECK (topic IN ('ai_agent_unavailable')),
  email boolean NOT NULL DEFAULT false, whatsapp boolean NOT NULL DEFAULT false,
  updated_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY(user_id,topic));
CREATE TABLE IF NOT EXISTS route_gaps(task text NOT NULL, routing_digest text NOT NULL,
  first_seen_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY(task,routing_digest));
CREATE TABLE IF NOT EXISTS agent_unavailable_notices(id uuid PRIMARY KEY, user_id uuid NOT NULL, task text NOT NULL,
  routing_digest text NOT NULL, channels text[] NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
  next_attempt_at timestamptz NOT NULL DEFAULT now(), attempts int NOT NULL DEFAULT 0, last_error text,
  outcome jsonb, sent_at timestamptz, cancelled_at timestamptz, UNIQUE(user_id,task,routing_digest));
CREATE INDEX IF NOT EXISTS agent_unavailable_notices_due ON agent_unavailable_notices(next_attempt_at)
  WHERE sent_at IS NULL AND cancelled_at IS NULL;
INSERT INTO engine_schema(version) VALUES(29) ON CONFLICT DO NOTHING;
-- v30: facts are visible to members or the public. A map page's scale, north and coordinates.
ALTER TABLE sources DROP CONSTRAINT IF EXISTS sources_fact_visibility_check;
UPDATE sources SET fact_visibility='MEMBERS' WHERE fact_visibility='PRIVATE';
ALTER TABLE sources ALTER COLUMN fact_visibility SET DEFAULT 'MEMBERS';
ALTER TABLE sources ADD CONSTRAINT sources_fact_visibility_check CHECK(fact_visibility IN ('MEMBERS','PUBLIC'));
CREATE TABLE IF NOT EXISTS source_map_calibrations(page_id uuid PRIMARY KEY REFERENCES pages(id), version_id uuid NOT NULL REFERENCES versions(id),
  work_id uuid NOT NULL REFERENCES units(id), calibration jsonb NOT NULL, status text NOT NULL CHECK(status IN ('fitted','unusable')),
  detail jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now());
INSERT INTO engine_schema(version) VALUES(30) ON CONFLICT DO NOTHING;

-- One past duplicate loop left about 17,000 identical audit rows per interpretation,
-- and the "already checked?" tests scanned them all on every maintenance pass.
CREATE INDEX IF NOT EXISTS audit_identity_checks ON audit(resource_id,action,(details->>'policy'),(details->>'revisionId'))
  WHERE action IN ('interpretation.identity_citations_checked','interpretation.identity_support_checked');
INSERT INTO engine_schema(version) VALUES(31) ON CONFLICT DO NOTHING;

-- NULL follows the source's kind: a guidebook PDF publishes clean facts, a website waits.
ALTER TABLE sources ADD COLUMN IF NOT EXISTS auto_publish boolean;
INSERT INTO engine_schema(version) VALUES(32) ON CONFLICT DO NOTHING;

-- Clean guidebook photos with their vector problem lines, on their way to Rockdev.
CREATE TABLE IF NOT EXISTS source_topos (
    id uuid PRIMARY KEY,
    version_id uuid NOT NULL REFERENCES versions(id),
    image_sha256 text NOT NULL,
    image_blob text NOT NULL,
    payload jsonb NOT NULL,
    state text NOT NULL DEFAULT 'pending' CHECK (state IN ('pending','delivered','failed')),
    error_code text,
    attempts integer NOT NULL DEFAULT 0,
    retry_at timestamptz,
    delivered_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (version_id, image_sha256)
);
CREATE TABLE IF NOT EXISTS source_topo_scans (
    version_id uuid PRIMARY KEY REFERENCES versions(id),
    detail jsonb NOT NULL,
    scanned_at timestamptz NOT NULL DEFAULT now()
);
INSERT INTO engine_schema(version) VALUES(33) ON CONFLICT DO NOTHING;

-- Separate files that are parts of one guidebook.
CREATE TABLE IF NOT EXISTS source_guides (
    id uuid PRIMARY KEY,
    name text NOT NULL UNIQUE,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS source_guide_parts (
    source_id uuid PRIMARY KEY REFERENCES sources(id),
    guide_id uuid NOT NULL REFERENCES source_guides(id),
    ordinal integer NOT NULL,
    area_name text NOT NULL,
    edition text NOT NULL DEFAULT 'current' CHECK (edition IN ('current','earlier')),
    UNIQUE (guide_id, ordinal)
);
INSERT INTO engine_schema(version) VALUES(34) ON CONFLICT DO NOTHING;

-- What climbing region a source's book is about, as read from the book.
CREATE TABLE IF NOT EXISTS source_regions (
    source_id uuid PRIMARY KEY REFERENCES sources(id),
    reading_version integer NOT NULL,
    work_id uuid NOT NULL,
    name text NOT NULL CHECK (char_length(name) BETWEEN 1 AND 240),
    kind text NOT NULL,
    stated boolean NOT NULL,
    evidence text NOT NULL DEFAULT '',
    book text,
    agent_name text,
    read_at timestamptz NOT NULL DEFAULT now()
);
INSERT INTO engine_schema(version) VALUES(35) ON CONFLICT DO NOTHING;

-- Initial review readiness is a durable milestone. Refinement/recheck schedulers
-- may clear complete_at; that cannot take away existing facts and decisions.
ALTER TABLE versions ADD COLUMN IF NOT EXISTS review_ready_at timestamptz;
UPDATE versions SET review_ready_at=complete_at WHERE review_ready_at IS NULL AND complete_at IS NOT NULL;
CREATE OR REPLACE FUNCTION retain_review_readiness() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP='UPDATE' THEN NEW.review_ready_at:=coalesce(OLD.review_ready_at,NEW.review_ready_at,NEW.complete_at);
    ELSE NEW.review_ready_at:=coalesce(NEW.review_ready_at,NEW.complete_at); END IF;
    RETURN NEW;
END $$;


DROP TRIGGER IF EXISTS versions_review_readiness ON versions;
CREATE TRIGGER versions_review_readiness BEFORE INSERT OR UPDATE ON versions
    FOR EACH ROW EXECUTE FUNCTION retain_review_readiness();
INSERT INTO engine_schema(version) VALUES(36) ON CONFLICT DO NOTHING;

-- Source overview and review lookups must not scan all review history once per
-- fact. Inherited decisions still use their immutable primary-key identity.
CREATE INDEX IF NOT EXISTS decisions_fact_recent ON decisions(fact_id,created_at DESC,id DESC);
CREATE INDEX IF NOT EXISTS facts_version ON facts(version_id);
CREATE INDEX IF NOT EXISTS deliveries_version ON deliveries(version_id);
INSERT INTO engine_schema(version) VALUES(37) ON CONFLICT DO NOTHING;

-- Guide context and label checks repeatedly resolve active fields by subject.
-- Without this index each correlated lookup scans every historical fact and
-- consumes the CPU headroom needed to admit new file captures.
CREATE INDEX IF NOT EXISTS facts_active_subject_field ON facts(subject_key,field)
    WHERE NOT superseded AND NOT removed;
INSERT INTO engine_schema(version) VALUES(38) ON CONFLICT DO NOTHING;

-- Maintenance walks one version's facts by field and subject kind on every pass
-- (map positions, spatial observations, parent claims). The version index alone
-- returns every historical fact of the version; this one answers the active rows.
CREATE INDEX IF NOT EXISTS facts_version_field_active ON facts(version_id,field,subject_kind)
    WHERE NOT superseded AND NOT removed;
-- Three copies of the same audit index were kept by earlier schema passes; every
-- audit row paid for all of them.
DROP INDEX IF EXISTS audit_resource_id_action_created_at_idx;
DROP INDEX IF EXISTS audit_resource_id_action_created_at_idx1;
INSERT INTO engine_schema(version) VALUES(39) ON CONFLICT DO NOTHING;

-- The protected-fact predicate asks, for every fact of a version, whether a prepared
-- decision request names its run. Without this index that is a scan of every request
-- per fact, which is what held the version lock for minutes and starved the workers.
CREATE INDEX IF NOT EXISTS decision_requests_prepared_run ON decision_requests((input->'body'->>'runId')) WHERE state='prepared';
INSERT INTO engine_schema(version) VALUES(40) ON CONFLICT DO NOTHING;

-- When a waiter last asked for admission: a request not renewed within the retry cadence
-- is not planned for, so a dead or handed-back waiter cannot hold an admission slot.
ALTER TABLE provider_admissions ADD COLUMN IF NOT EXISTS renewed_at timestamptz NOT NULL DEFAULT clock_timestamp();
INSERT INTO engine_schema(version) VALUES(41) ON CONFLICT DO NOTHING;

-- Two maintenance reads ran for every version on every pass without an index to probe
-- (2026-11-08): the source-support adoptions of one reconciliation scanned the whole audit
-- table (1.4 million rows, about 12 s) while holding the version lock, and the identity
-- candidates joined publications to facts by fact_id, whose only index has it last.
CREATE INDEX IF NOT EXISTS audit_support_adopted ON audit((details->>'reconciliation'))
  WHERE action='interpretation.source_support_adopted';
CREATE INDEX IF NOT EXISTS interpretation_publications_fact ON interpretation_publications(fact_id);
INSERT INTO engine_schema(version) VALUES(42) ON CONFLICT DO NOTHING;

-- A photo may be delivered again when the reader has since found lines on it (2026-11-09: a stand
-- start drawn on its sit start's line). Each delivery is kept; a later revision repeats every
-- earlier line unchanged and adds the new ones, which RockDB and Rockdev accept as an update.
ALTER TABLE source_topos ADD COLUMN IF NOT EXISTS revision integer NOT NULL DEFAULT 1;
ALTER TABLE source_topos DROP CONSTRAINT IF EXISTS source_topos_version_id_image_sha256_key;
CREATE UNIQUE INDEX IF NOT EXISTS source_topos_revision ON source_topos(version_id,image_sha256,revision);
INSERT INTO engine_schema(version) VALUES(43) ON CONFLICT DO NOTHING;

-- Photo cleanup in progress, so the apps can show it while it runs (2026-11-09). A row lives while one
-- page is being repaired; its unit is still written only when the page is done, so a running repair
-- never makes its source look unfinished.
CREATE TABLE IF NOT EXISTS topo_repair_progress (
    version_id uuid NOT NULL REFERENCES versions(id),
    page integer NOT NULL,
    started_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    steps integer NOT NULL DEFAULT 0,
    PRIMARY KEY (version_id, page)
);
INSERT INTO engine_schema(version) VALUES(44) ON CONFLICT DO NOTHING;

-- Each place's own guide maps (cropped figure and full page), on their way to RockDB (rockingest.source-map.v1).
CREATE TABLE IF NOT EXISTS source_maps (
    id uuid PRIMARY KEY,
    version_id uuid NOT NULL REFERENCES versions(id),
    subject_key text NOT NULL,
    revision integer NOT NULL CHECK (revision >= 1),
    content_sha256 text NOT NULL,
    payload jsonb NOT NULL,
    images jsonb NOT NULL,
    state text NOT NULL DEFAULT 'pending' CHECK (state IN ('pending','delivered','failed','superseded')),
    error_code text,
    attempts integer NOT NULL DEFAULT 0,
    retry_at timestamptz,
    delivered_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (version_id, subject_key, revision)
);
CREATE INDEX IF NOT EXISTS source_maps_pending ON source_maps(created_at) WHERE state='pending';
CREATE TABLE IF NOT EXISTS source_map_plans (
    version_id uuid PRIMARY KEY REFERENCES versions(id),
    inputs_sha text NOT NULL,
    planned_at timestamptz NOT NULL
);
INSERT INTO engine_schema(version) VALUES(45) ON CONFLICT DO NOTHING;

-- Source organisation is independent of capture format, processing state and fact approval.
CREATE TABLE IF NOT EXISTS source_categories (
    id uuid PRIMARY KEY,
    name text NOT NULL CHECK(length(btrim(name)) BETWEEN 1 AND 80),
    description text NOT NULL DEFAULT '' CHECK(length(description)<=500),
    position integer NOT NULL DEFAULT 0 CHECK(position BETWEEN 0 AND 10000),
    archived boolean NOT NULL DEFAULT false,
    revision integer NOT NULL DEFAULT 1 CHECK(revision>=1)
);
CREATE UNIQUE INDEX IF NOT EXISTS source_category_name ON source_categories(lower(name));
CREATE TABLE IF NOT EXISTS source_category_assignments (
    source_id uuid NOT NULL REFERENCES sources(id),
    category_id uuid NOT NULL REFERENCES source_categories(id),
    assigned_by uuid NOT NULL,
    assigned_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY(source_id,category_id)
);
CREATE INDEX IF NOT EXISTS source_category_members ON source_category_assignments(category_id,source_id);
-- Starter data only. Neither name nor ID selects a code path, and both entries are editable.
INSERT INTO source_categories(id,name,description,position) VALUES
    ('c1a5c7a0-9c01-4a8c-917c-4526e17da56e','Topos','Climbing guides, areas, sectors, climbs and access information.',0),
    ('7697cafa-145c-43c3-8120-90628d812aad','Gyms','Climbing facilities, opening hours, prices and services.',1)
    ON CONFLICT DO NOTHING;
INSERT INTO engine_schema(version) VALUES(46) ON CONFLICT DO NOTHING;

-- An explicit human selection (including empty) is sticky. Automated metadata
-- has no human actor; its evidence, catalogue and provider are retained by its unit.
ALTER TABLE sources ADD COLUMN IF NOT EXISTS categories_manual boolean NOT NULL DEFAULT false;
ALTER TABLE source_category_assignments ALTER COLUMN assigned_by DROP NOT NULL;
UPDATE sources s SET categories_manual=true WHERE NOT categories_manual
    AND EXISTS(SELECT 1 FROM source_category_assignments a WHERE a.source_id=s.id AND a.assigned_by IS NOT NULL);
INSERT INTO engine_schema(version) VALUES(47) ON CONFLICT DO NOTHING;

CREATE TABLE IF NOT EXISTS climb_withdrawal_requests (
 source_id uuid PRIMARY KEY REFERENCES sources(id),id uuid NOT NULL UNIQUE,actor_id uuid NOT NULL,
 reason text NOT NULL,created_at timestamptz NOT NULL DEFAULT now()
);
-- Raw Facts remain a review ledger. The only publication queue contains climbs.
CREATE TABLE IF NOT EXISTS climb_assembly_requests (
 version_id uuid PRIMARY KEY REFERENCES versions(id),generation bigint NOT NULL DEFAULT 1,queued_generation bigint NOT NULL DEFAULT 0,
 completed_generation bigint NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS climb_assemblies (
 id uuid PRIMARY KEY,version_id uuid NOT NULL REFERENCES versions(id),climb_id text NOT NULL,subject_id uuid NOT NULL,
 dependency_sha256 text NOT NULL,candidate jsonb NOT NULL,state text NOT NULL CHECK(state IN('pending','ready','failed')),
 created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS climb_assemblies_subject ON climb_assemblies(version_id,climb_id,created_at DESC);
CREATE TABLE IF NOT EXISTS climb_record_revisions (
 source_id uuid NOT NULL REFERENCES sources(id),record_id text NOT NULL,revision bigint NOT NULL CHECK(revision>0),
 content_sha256 text NOT NULL,PRIMARY KEY(source_id,record_id)
);
CREATE TABLE IF NOT EXISTS climb_outbox (
 id uuid PRIMARY KEY,assembly_id uuid NOT NULL REFERENCES climb_assemblies(id),source_id uuid NOT NULL REFERENCES sources(id),
 version_id uuid NOT NULL REFERENCES versions(id),climb_id text NOT NULL,revision bigint NOT NULL CHECK(revision>0),
 payload jsonb NOT NULL,payload_sha256 text NOT NULL CHECK(payload_sha256~'^[a-f0-9]{64}$'),
 state text NOT NULL DEFAULT 'pending' CHECK(state IN('pending','waiting','delivered','superseded')),
 attempt integer NOT NULL DEFAULT 0,error_code text,receipt jsonb,created_at timestamptz NOT NULL DEFAULT now(),delivered_at timestamptz,
 CHECK(coalesce(payload->>'contract'='rocksuite.climb-delivery.v1' AND payload->>'schemaVersion'='1' AND NOT payload?'facts',false)),
 CHECK(coalesce(payload->>'climbId'=climb_id AND payload->>'idempotencyKey'=id::text AND payload->>'sourceId'=source_id::text
  AND payload->>'sourceDocumentId'=version_id::text AND payload->>'revision'=revision::text,false)),
 CHECK(state<>'delivered' OR coalesce(receipt->>'contract'='rocksuite.climb-receipt.v1' AND receipt->>'idempotencyKey'=id::text
  AND receipt->>'payloadSha256'=payload_sha256 AND receipt->>'climbId'=climb_id AND receipt->>'revisionId'=payload->>'revisionId',false))
);
CREATE OR REPLACE FUNCTION retain_climb_envelope() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF TG_OP<>'UPDATE' THEN RAISE EXCEPTION 'A sealed RockSuite Climb is immutable'; END IF;
 IF ROW(NEW.id,NEW.assembly_id,NEW.source_id,NEW.version_id,NEW.climb_id,NEW.revision,NEW.payload,NEW.payload_sha256)
  IS DISTINCT FROM ROW(OLD.id,OLD.assembly_id,OLD.source_id,OLD.version_id,OLD.climb_id,OLD.revision,OLD.payload,OLD.payload_sha256) THEN
  RAISE EXCEPTION 'A sealed RockSuite Climb is immutable';
 END IF;
 IF OLD.receipt IS NOT NULL AND NEW.receipt IS DISTINCT FROM OLD.receipt THEN RAISE EXCEPTION 'A climb receipt is immutable'; END IF;
 RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS climb_outbox_envelope ON climb_outbox;
CREATE TRIGGER climb_outbox_envelope BEFORE UPDATE OR DELETE ON climb_outbox FOR EACH ROW EXECUTE FUNCTION retain_climb_envelope();
DROP TRIGGER IF EXISTS climb_outbox_no_truncate ON climb_outbox;
CREATE TRIGGER climb_outbox_no_truncate BEFORE TRUNCATE ON climb_outbox FOR EACH STATEMENT EXECUTE FUNCTION retain_climb_envelope();
CREATE INDEX IF NOT EXISTS climb_outbox_pending ON climb_outbox(source_id,climb_id) WHERE state IN('pending','waiting');
CREATE TABLE IF NOT EXISTS climb_media_assets (
 asset_id uuid PRIMARY KEY,version_id uuid NOT NULL REFERENCES versions(id),sha256 text NOT NULL,mime_type text NOT NULL,
 width integer NOT NULL,height integer NOT NULL,image_blob text NOT NULL,receipt jsonb,retry_at timestamptz,error_code text
);
CREATE TABLE IF NOT EXISTS climb_photo_associations (
 id uuid PRIMARY KEY,revision_id uuid NOT NULL REFERENCES source_fact_revisions(id),asset_id uuid NOT NULL REFERENCES climb_media_assets(asset_id),crop jsonb
);
UPDATE deliveries SET state='reviewed',error_code='raw_fact_delivery_retired' WHERE state NOT IN('delivered','revoked','reviewed');
INSERT INTO climb_assembly_requests(version_id) SELECT v.id FROM versions v JOIN sources s ON s.id=v.source_id
 WHERE v.current AND s.retired_at IS NULL AND EXISTS(SELECT 1 FROM decisions d JOIN facts f ON f.id=d.fact_id WHERE f.version_id=v.id AND d.decision='approved')
 ON CONFLICT DO NOTHING;
INSERT INTO engine_schema(version) VALUES(48) ON CONFLICT DO NOTHING;

CREATE TABLE IF NOT EXISTS climb_reconciliation (
 source_id uuid PRIMARY KEY REFERENCES sources(id), inventory jsonb NOT NULL, checked_at timestamptz NOT NULL
);

-- Public is the only current record setting. Signed historical Raw Facts remain unchanged.
ALTER TABLE sources ALTER COLUMN fact_visibility SET DEFAULT 'PUBLIC';
UPDATE sources SET fact_visibility='PUBLIC' WHERE fact_visibility<>'PUBLIC';
DO $$ BEGIN
 IF NOT EXISTS(SELECT 1 FROM pg_constraint WHERE conname='sources_public_records') THEN
  ALTER TABLE sources ADD CONSTRAINT sources_public_records CHECK(fact_visibility='PUBLIC');
 END IF;
END $$;

-- Current identities use boulders; immutable fact revisions retain their original source wording.
UPDATE entities SET kind='boulder' WHERE kind='low_cliff';
DO $$ BEGIN
 IF NOT EXISTS(SELECT 1 FROM pg_constraint WHERE conname='entities_current_kind') THEN
  ALTER TABLE entities ADD CONSTRAINT entities_current_kind CHECK(kind<>'low_cliff');
 END IF;
END $$;

-- Source-specific rebuilds stop new publication while the operator withdraws
-- old materialisations and queues reviewed source rechecks. Ingestion continues.
CREATE TABLE IF NOT EXISTS climb_source_rebuilds(
 id uuid PRIMARY KEY,source_id uuid NOT NULL REFERENCES sources(id),actor_id uuid NOT NULL,
 reason text NOT NULL CHECK(length(reason) BETWEEN 1 AND 2000),
 opened_at timestamptz NOT NULL DEFAULT now(),released_at timestamptz
);
CREATE UNIQUE INDEX IF NOT EXISTS climb_source_rebuild_active ON climb_source_rebuilds(source_id) WHERE released_at IS NULL;
INSERT INTO engine_schema(version) VALUES(49) ON CONFLICT DO NOTHING;

-- Native source rebuilds can be operator actions, like other source
-- maintenance. They do not manufacture a Platform user or approve facts.
ALTER TABLE climb_source_rebuilds ALTER COLUMN actor_id DROP NOT NULL;
INSERT INTO engine_schema(version) VALUES(50) ON CONFLICT DO NOTHING;

-- Current native projections are a derived view, separate from immutable
-- facts, publication receipts and human/system approval history.
CREATE TABLE IF NOT EXISTS interpretation_projection_heads (
 interpretation_id uuid PRIMARY KEY REFERENCES interpretation_units(id),
 revision_id uuid NOT NULL REFERENCES interpretation_revisions(id),
 evidence_blob text NOT NULL,policy text NOT NULL,
 active_fact_ids jsonb NOT NULL,pending_fact_ids jsonb NOT NULL,required_targets jsonb NOT NULL,
 updated_at timestamptz NOT NULL DEFAULT now()
);
INSERT INTO engine_schema(version) VALUES(51) ON CONFLICT DO NOTHING;

-- A durable climb, not a mutable page graph or assembly hash, owns completion.
-- Activation is explicit per source; old receipts remain immutable history.
ALTER TABLE sources ADD COLUMN IF NOT EXISTS climb_workflow text
 NOT NULL DEFAULT 'legacy' CHECK(climb_workflow IN ('legacy','requirements-v1'));
ALTER TABLE sources ADD COLUMN IF NOT EXISTS climb_rollout_subjects uuid[];
CREATE TABLE IF NOT EXISTS climb_work (
 id uuid PRIMARY KEY, source_id uuid NOT NULL REFERENCES sources(id),
 version_id uuid NOT NULL REFERENCES versions(id), subject_id uuid NOT NULL,
 climb_id text, state text NOT NULL DEFAULT 'pending'
 CHECK(state IN ('pending','running','waiting','blocked','failed','ready','queued','imported','withdrawn','superseded')),
 generation bigint NOT NULL DEFAULT 1, queued_generation bigint NOT NULL DEFAULT 0,
 completed_generation bigint NOT NULL DEFAULT 0, input_sha256 text,
 assembly_id uuid REFERENCES climb_assemblies(id), blocker jsonb NOT NULL DEFAULT '[]',
 neighbourhood jsonb NOT NULL DEFAULT '{}', last_progress_at timestamptz NOT NULL DEFAULT now(),
 retry_at timestamptz, attempts integer NOT NULL DEFAULT 0,
 created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(source_id,subject_id)
);
CREATE INDEX IF NOT EXISTS climb_work_due ON climb_work(version_id,generation)
 WHERE generation>queued_generation;
ALTER TABLE climb_work ADD COLUMN IF NOT EXISTS retry_at timestamptz;
ALTER TABLE climb_work ADD COLUMN IF NOT EXISTS attempts integer NOT NULL DEFAULT 0;
CREATE TABLE IF NOT EXISTS climb_requirements (
 id uuid PRIMARY KEY, version_id uuid NOT NULL REFERENCES versions(id),
 resource_key text NOT NULL, kind text NOT NULL, input_sha256 text NOT NULL,
 input jsonb NOT NULL, state text NOT NULL DEFAULT 'pending'
 CHECK(state IN ('pending','running','waiting','verified','absent','blocked','failed')),
 receipt jsonb, work_ids uuid[] NOT NULL DEFAULT '{}', reason text,
 created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(version_id,resource_key,kind,input_sha256),
 CHECK(state NOT IN ('verified','absent') OR receipt IS NOT NULL)
);
CREATE TABLE IF NOT EXISTS climb_dependencies (
 work_id uuid NOT NULL REFERENCES climb_work(id), generation bigint NOT NULL,
 requirement_id uuid NOT NULL REFERENCES climb_requirements(id),
 blocking boolean NOT NULL DEFAULT true,
 PRIMARY KEY(work_id,generation,requirement_id)
);
CREATE INDEX IF NOT EXISTS climb_dependencies_reverse ON climb_dependencies(requirement_id,work_id);
CREATE TABLE IF NOT EXISTS climb_work_events (
 version_id uuid NOT NULL REFERENCES versions(id), event_key text NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY(version_id,event_key)
);
CREATE TABLE IF NOT EXISTS climb_work_origins (
 root_id uuid NOT NULL REFERENCES interpretation_units(id), local_id text NOT NULL,
 work_id uuid NOT NULL REFERENCES climb_work(id), input_sha256 text NOT NULL,
 PRIMARY KEY(root_id,local_id)
);
CREATE INDEX IF NOT EXISTS climb_work_origins_work ON climb_work_origins(work_id);
CREATE TABLE IF NOT EXISTS climb_discovery_heads (
 root_id uuid PRIMARY KEY REFERENCES interpretation_units(id), revision_id uuid NOT NULL,
 policy text NOT NULL, updated_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE climb_reconciliation ADD COLUMN IF NOT EXISTS owner_basis jsonb;
CREATE INDEX IF NOT EXISTS climb_requirements_work_ids ON climb_requirements USING gin(work_ids);
CREATE INDEX IF NOT EXISTS climb_requirements_root ON climb_requirements(version_id,(input->>'rootId'));
CREATE INDEX IF NOT EXISTS climb_requirements_subject ON climb_requirements(version_id,(input->>'subjectId'));
CREATE OR REPLACE FUNCTION retain_climb_requirement_input() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF TG_OP<>'UPDATE' OR ROW(NEW.id,NEW.version_id,NEW.resource_key,NEW.kind,NEW.input_sha256,NEW.input)
  IS DISTINCT FROM ROW(OLD.id,OLD.version_id,OLD.resource_key,OLD.kind,OLD.input_sha256,OLD.input) THEN
  RAISE EXCEPTION 'Climb requirement inputs are immutable';
 END IF;
 IF OLD.receipt IS NOT NULL AND NEW.receipt IS DISTINCT FROM OLD.receipt THEN
  RAISE EXCEPTION 'A verified requirement receipt is immutable';
 END IF;
 RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS climb_requirement_input ON climb_requirements;
CREATE TRIGGER climb_requirement_input BEFORE UPDATE OR DELETE ON climb_requirements
 FOR EACH ROW EXECUTE FUNCTION retain_climb_requirement_input();
INSERT INTO engine_schema(version) VALUES(52) ON CONFLICT DO NOTHING;
-- 53: verified guide outline. A source opts in; its verified outline is the only
-- container ancestry for RockSuite climb assembly (guide_outline.py).
ALTER TABLE sources ADD COLUMN IF NOT EXISTS structure_policy text;
DO $$ BEGIN
 ALTER TABLE sources ADD CONSTRAINT sources_structure_policy CHECK (structure_policy IS NULL OR structure_policy IN ('guide-outline-v1'));
EXCEPTION WHEN duplicate_object THEN NULL; END $$;
CREATE TABLE IF NOT EXISTS guide_outlines (
 version_id uuid PRIMARY KEY REFERENCES versions(id), policy text NOT NULL, input_sha256 text NOT NULL,
 read_unit_id uuid NOT NULL REFERENCES units(id), verify_unit_id uuid NOT NULL REFERENCES units(id),
 outline jsonb NOT NULL, outline_sha256 text NOT NULL, structure jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS guide_outline_nodes (
 entity_key text PRIMARY KEY REFERENCES entities(key), version_id uuid NOT NULL REFERENCES versions(id),
 node_id text NOT NULL, subject_id uuid NOT NULL, UNIQUE(version_id,node_id)
);
CREATE TABLE IF NOT EXISTS guide_outline_map_assets (
 map_id uuid PRIMARY KEY, asset_id uuid NOT NULL REFERENCES climb_media_assets(asset_id)
);
INSERT INTO engine_schema(version) VALUES(53) ON CONFLICT DO NOTHING;
-- 54: verified sector climb inventory. With an adopted guide outline a source opts in;
-- each outline sector's climbs are read once, independently verified, and settle the
-- identity of matching readings without per-page re-reviews (climb_inventory.py).
ALTER TABLE sources ADD COLUMN IF NOT EXISTS climb_inventory_policy text;
DO $$ BEGIN
 ALTER TABLE sources ADD CONSTRAINT sources_climb_inventory_policy CHECK (climb_inventory_policy IS NULL OR climb_inventory_policy IN ('climb-inventory-v1'));
EXCEPTION WHEN duplicate_object THEN NULL; END $$;
CREATE TABLE IF NOT EXISTS climb_inventories (
 version_id uuid NOT NULL REFERENCES versions(id), sector_subject_id uuid NOT NULL, policy text NOT NULL,
 input_sha256 text NOT NULL, read_unit_id uuid NOT NULL REFERENCES units(id), verify_unit_id uuid NOT NULL REFERENCES units(id),
 inventory jsonb NOT NULL, inventory_sha256 text NOT NULL, structure jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(version_id, sector_subject_id)
);
INSERT INTO engine_schema(version) VALUES(54) ON CONFLICT DO NOTHING;
-- 55: a delivery's full producer verification, taken just before it posts the
-- climb. The owner's seal request for that same payload and dependency state
-- within the seal lifetime returns at once instead of repeating it past the
-- owner's 10 s budget (climb_assembly.proof).
CREATE TABLE IF NOT EXISTS climb_seal_checks (
 outbox_id uuid PRIMARY KEY REFERENCES climb_outbox(id), payload_sha256 text NOT NULL,
 dependency_sha256 text NOT NULL, checked_at timestamptz NOT NULL DEFAULT now()
);
INSERT INTO engine_schema(version) VALUES(55) ON CONFLICT DO NOTHING;
-- 56: reviewers whose review authority ended (for example a retired machine-path
-- cohort). Their approvals are history, not current approvals; the source's own
-- automatic review may approve the same facts again (retired_reviewers.py).
CREATE TABLE IF NOT EXISTS retired_reviewers (
 user_id uuid PRIMARY KEY, reason text NOT NULL, evidence jsonb NOT NULL, request_id text NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now()
);
INSERT INTO engine_schema(version) VALUES(56) ON CONFLICT DO NOTHING;
-- Bibliographic evidence, never the capture or import timestamp. Partial dates
-- preserve their actual precision in the shared contribution contract.
ALTER TABLE versions ADD COLUMN IF NOT EXISTS publication_date text
  CHECK(publication_date ~ '^\d{4}(-\d{2}(-\d{2})?)?$');
ALTER TABLE sources ADD COLUMN IF NOT EXISTS publication_date text
  CHECK(publication_date ~ '^\d{4}(-\d{2}(-\d{2})?)?$');

-- Preserve historical v1 envelope bytes while admitting v2 source contributions.
DO $rocksuite$
BEGIN
 IF EXISTS(SELECT 1 FROM pg_constraint WHERE conrelid='climb_outbox'::regclass AND conname='climb_outbox_payload_check') THEN
  ALTER TABLE climb_outbox DROP CONSTRAINT climb_outbox_payload_check;
 END IF;
 IF NOT EXISTS(SELECT 1 FROM pg_constraint WHERE conrelid='climb_outbox'::regclass AND conname='climb_outbox_contract') THEN
  ALTER TABLE climb_outbox ADD CONSTRAINT climb_outbox_contract CHECK(coalesce(
   ((payload->>'contract'='rocksuite.climb-delivery.v1' AND payload->>'schemaVersion'='1') OR
    (payload->>'contract'='rocksuite.source-contribution.v2' AND payload->>'schemaVersion'='2'))
   AND NOT payload?'facts',false));
 END IF;
END $rocksuite$;
CREATE OR REPLACE FUNCTION require_current_climb_contract() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF NEW.payload->>'contract' IS DISTINCT FROM 'rocksuite.source-contribution.v2' THEN
  RAISE EXCEPTION USING ERRCODE='23514',MESSAGE='A new envelope requires a v2 source contribution';
 END IF;
 RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS climb_outbox_current_contract ON climb_outbox;
CREATE TRIGGER climb_outbox_current_contract BEFORE INSERT ON climb_outbox FOR EACH ROW EXECUTE FUNCTION require_current_climb_contract();
INSERT INTO engine_schema(version) VALUES(57) ON CONFLICT DO NOTHING;
