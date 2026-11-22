-- 19f (sidecar-e7, 2026-11-22): which source versions a write touched, so the positions pass and the source maps digest read
-- again only those. place_positions.version_tokens() kept a token only while none of its tables took ANY write (a global
-- counter), so under live ingestion every pass rehashed every current version: all its facts, and (source_maps) all its map
-- readings' receipts. That was the largest reader in the database (facts 2.8 GB, decisions 1.5 GB, units 1.0 GB in 180 s).
--
-- Each write STATEMENT on those tables appends one row per DISTINCT key it touched, read from its transition table only: the
-- version id, or the source id (tables a source owns), or a decision's request id / a binding's entity key (resolved by the
-- reader, token_changes.markers). The function does no lookup and nothing in it can fail an ingestion write: no constraint
-- beyond the generated id, NULL keys skipped, no exception block (a subtransaction per statement). Append-only: writers share
-- no row lock. Pruned in bounded batches by token_changes.prune. CREATE TRIGGER takes a short lock per table and rewrites
-- nothing; it runs at engine start with the engine's writers stopped.
CREATE TABLE IF NOT EXISTS version_token_changes(
  id bigserial PRIMARY KEY,
  version_id uuid,
  source_id uuid,
  request_id uuid,
  entity_key text,
  logged_at timestamptz NOT NULL DEFAULT now());
CREATE INDEX IF NOT EXISTS version_token_changes_version ON version_token_changes(version_id, id) WHERE version_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS version_token_changes_source ON version_token_changes(source_id, id) WHERE source_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS version_token_changes_request ON version_token_changes(request_id, id) WHERE request_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS version_token_changes_entity ON version_token_changes(entity_key, id) WHERE entity_key IS NOT NULL;
CREATE INDEX IF NOT EXISTS version_token_changes_logged ON version_token_changes(logged_at);

CREATE OR REPLACE FUNCTION version_token_changed() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  -- TG_ARGV[0]: the key a row carries: 'version' (version_id), 'source' (source_id), 'decision' (request_id), 'binding'
  -- (entity_key).
  IF TG_OP IN ('INSERT','UPDATE') THEN
    IF TG_ARGV[0]='version' THEN
      INSERT INTO version_token_changes(version_id) SELECT DISTINCT version_id FROM new_rows WHERE version_id IS NOT NULL;
    ELSIF TG_ARGV[0]='source' THEN
      INSERT INTO version_token_changes(source_id) SELECT DISTINCT source_id FROM new_rows WHERE source_id IS NOT NULL;
    ELSIF TG_ARGV[0]='decision' THEN
      INSERT INTO version_token_changes(request_id) SELECT DISTINCT request_id FROM new_rows WHERE request_id IS NOT NULL;
    ELSIF TG_ARGV[0]='binding' THEN
      INSERT INTO version_token_changes(entity_key) SELECT DISTINCT entity_key FROM new_rows WHERE entity_key IS NOT NULL;
    END IF;
  END IF;
  IF TG_OP IN ('UPDATE','DELETE') THEN
    IF TG_ARGV[0]='version' THEN
      INSERT INTO version_token_changes(version_id) SELECT DISTINCT version_id FROM old_rows WHERE version_id IS NOT NULL;
    ELSIF TG_ARGV[0]='source' THEN
      INSERT INTO version_token_changes(source_id) SELECT DISTINCT source_id FROM old_rows WHERE source_id IS NOT NULL;
    ELSIF TG_ARGV[0]='decision' THEN
      INSERT INTO version_token_changes(request_id) SELECT DISTINCT request_id FROM old_rows WHERE request_id IS NOT NULL;
    ELSIF TG_ARGV[0]='binding' THEN
      INSERT INTO version_token_changes(entity_key) SELECT DISTINCT entity_key FROM old_rows WHERE entity_key IS NOT NULL;
    END IF;
  END IF;
  RETURN NULL;
END $$;

DO $$
DECLARE
  t record;
BEGIN
  FOR t IN SELECT * FROM (VALUES ('facts','version'),('entities','version'),('source_map_calibrations','version'),
      ('deliveries','version'),('units','version'),('interpretation_units','version'),('interpretation_runs','version'),
      ('pages','version'),
      ('decision_requests','source'),('source_subject_identities','source'),('decisions','decision'),
      ('source_entity_bindings','binding')) AS x(name, mode)
  LOOP
    EXECUTE format('DROP TRIGGER IF EXISTS %I ON %I', t.name||'_token_ins', t.name);
    EXECUTE format('DROP TRIGGER IF EXISTS %I ON %I', t.name||'_token_upd', t.name);
    EXECUTE format('DROP TRIGGER IF EXISTS %I ON %I', t.name||'_token_del', t.name);
    EXECUTE format('CREATE TRIGGER %I AFTER INSERT ON %I REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION version_token_changed(%L)', t.name||'_token_ins', t.name, t.mode);
    EXECUTE format('CREATE TRIGGER %I AFTER UPDATE ON %I REFERENCING OLD TABLE AS old_rows NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION version_token_changed(%L)', t.name||'_token_upd', t.name, t.mode);
    EXECUTE format('CREATE TRIGGER %I AFTER DELETE ON %I REFERENCING OLD TABLE AS old_rows FOR EACH STATEMENT EXECUTE FUNCTION version_token_changed(%L)', t.name||'_token_del', t.name, t.mode);
  END LOOP;
END $$;

INSERT INTO engine_schema(version) SELECT 69 WHERE NOT EXISTS(SELECT 1 FROM engine_schema WHERE version=69);
