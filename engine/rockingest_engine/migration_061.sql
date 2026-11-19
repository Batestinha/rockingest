-- 61: facility reading (user, 2026-11-19: gyms become Rockingest-fed). Gym, directory and municipal-wall sources state
-- climbing facilities, not natural rock. A source on facility-reading-v1 leaves the natural-rock interpretation, the
-- web guidebook and climb work. Each changed capture is read once for its venues and independently verified
-- (facility_reading.py), and Rockingest assembles one rocksuite.facility-contribution.v1 per venue across its
-- sources (facility_assembly.py).
ALTER TABLE sources ADD COLUMN IF NOT EXISTS reading_policy text;
DO $$ BEGIN
 ALTER TABLE sources ADD CONSTRAINT sources_reading_policy CHECK (reading_policy IS NULL OR reading_policy IN ('facility-reading-v1'));
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

-- One settled reading per captured version: the verified venue statements it makes. An identical later capture
-- re-confirms an earlier reading (reused_reading_id) without another call. id is the reading's evidence id on the wire.
CREATE TABLE IF NOT EXISTS facility_readings (
 id uuid PRIMARY KEY, version_id uuid NOT NULL UNIQUE REFERENCES versions(id), source_id uuid NOT NULL REFERENCES sources(id),
 policy text NOT NULL, recipe text NOT NULL, evidence_sha256 text NOT NULL CHECK(evidence_sha256 ~ '^[a-f0-9]{64}$'),
 state text NOT NULL CHECK(state IN ('verified','partial','unverified','empty','no_evidence')),
 read_unit_id uuid REFERENCES units(id), verify_unit_id uuid REFERENCES units(id),
 reused_reading_id uuid REFERENCES facility_readings(id),
 venues jsonb NOT NULL, findings jsonb NOT NULL DEFAULT '[]', pages jsonb NOT NULL,
 checked_at timestamptz NOT NULL, read_at timestamptz NOT NULL, created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS facility_readings_source ON facility_readings(source_id, evidence_sha256);

-- A venue Rockingest identified first: its permanent facility id and the explicit alias that established it.
CREATE TABLE IF NOT EXISTS facility_identities (
 facility_id uuid PRIMARY KEY, origin_alias text NOT NULL UNIQUE, created_at timestamptz NOT NULL DEFAULT now()
);

-- The whole facility catalogue is assembled in one deterministic pass (a few dozen venues): readings and source
-- retirements raise the generation; the owner snapshot is reconciled at least hourly.
CREATE TABLE IF NOT EXISTS facility_assembly_state (
 id integer PRIMARY KEY CHECK(id=1), generation bigint NOT NULL DEFAULT 1, queued_generation bigint NOT NULL DEFAULT 0,
 completed_generation bigint NOT NULL DEFAULT 0, checked_at timestamptz, retry_at timestamptz, failure text
);
INSERT INTO facility_assembly_state(id) VALUES(1) ON CONFLICT DO NOTHING;

-- Each venue's current assembly: ready to deliver, delivered, or waiting with an explicit blocker and the automatic
-- next step. A venue no explicit ID identifies yet is kept under 'unidentified:<digest>'.
CREATE TABLE IF NOT EXISTS facility_work (
 work_key text PRIMARY KEY, facility_id uuid, record_id text,
 state text NOT NULL CHECK(state IN ('waiting','held','queued','delivered','withdrawn')),
 blocker jsonb NOT NULL DEFAULT '[]', next_step text, candidate jsonb NOT NULL,
 dependency_sha256 text NOT NULL, updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS facility_work_facility ON facility_work(facility_id) WHERE facility_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS facility_outbox (
 id uuid PRIMARY KEY, facility_id uuid NOT NULL, record_id text NOT NULL, revision bigint NOT NULL CHECK(revision>0),
 operation text NOT NULL CHECK(operation IN ('UPSERT','WITHDRAW')),
 payload jsonb NOT NULL, payload_sha256 text NOT NULL, dependency_sha256 text NOT NULL, content_sha256 text NOT NULL,
 state text NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','waiting','delivered','superseded')),
 receipt jsonb, error_code text, detail jsonb, attempt integer NOT NULL DEFAULT 0,
 created_at timestamptz NOT NULL DEFAULT now(), delivered_at timestamptz,
 CHECK(payload->>'contract'='rocksuite.facility-contribution.v1' AND payload->>'schemaVersion'='1')
);
CREATE UNIQUE INDEX IF NOT EXISTS facility_outbox_open ON facility_outbox(facility_id) WHERE state IN ('pending','waiting');
CREATE INDEX IF NOT EXISTS facility_outbox_facility ON facility_outbox(facility_id, created_at);
-- The delivery's own verification just before it posts; the owner's seal request within the seal lifetime answers at once.
CREATE TABLE IF NOT EXISTS facility_seal_checks (
 outbox_id uuid PRIMARY KEY REFERENCES facility_outbox(id), payload_sha256 text NOT NULL, dependency_sha256 text NOT NULL,
 checked_at timestamptz NOT NULL DEFAULT now()
);

-- Addresses of venues no map link places, geocoded once (facility_reading.geocode, the engine's rate-limited Nominatim
-- client): found (a street or finer match, APPROXIMATE with an uncertainty by match level), not_found or ambiguous.
CREATE TABLE IF NOT EXISTS facility_geocodes (
 query_sha256 text PRIMARY KEY CHECK(query_sha256 ~ '^[a-f0-9]{64}$'), query text NOT NULL,
 status text NOT NULL CHECK(status IN ('found','not_found','ambiguous')),
 point jsonb, uncertainty_metres double precision, place_rank integer, unit_id uuid REFERENCES units(id),
 looked_up_at timestamptz NOT NULL DEFAULT now(),
 CHECK((status='found')=(point IS NOT NULL AND uncertainty_metres IS NOT NULL))
);

-- The existing gym, directory and municipal-wall sources, chosen by rule, never by name: every source the facility
-- monitoring manifest commissioned (ops/engine/configure-facility-monitoring.py audits facility.monitoring.configured)
-- or that is filed under the Gyms category.
WITH chosen AS (
  UPDATE sources s SET reading_policy='facility-reading-v1'
  WHERE s.retired_at IS NULL AND s.reading_policy IS NULL AND (
    EXISTS(SELECT 1 FROM audit a WHERE a.resource_id=s.id AND a.action='facility.monitoring.configured')
    OR EXISTS(SELECT 1 FROM source_category_assignments ca JOIN source_categories c ON c.id=ca.category_id
              WHERE ca.source_id=s.id AND lower(c.name)='gyms' AND NOT c.archived))
  RETURNING s.id)
INSERT INTO audit(actor_id,action,resource_id,details)
SELECT NULL,'facility.reading_policy_changed',id,jsonb_build_object('requestId','migration-061-facility-reading',
  'before',NULL,'after','facility-reading-v1','rule','facility.monitoring.configured audit or Gyms category') FROM chosen;
INSERT INTO engine_schema(version) SELECT 61 WHERE NOT EXISTS(SELECT 1 FROM engine_schema WHERE version=61);
