-- Replace automatic categories/effort presets with visible, ordered exact entries.
-- Production receives the OLD router's decisions, captured by the release consumer.
ALTER TABLE processing_settings DROP CONSTRAINT processing_routing_version;
DO $$
DECLARE snapshot jsonb; saved processing_settings%ROWTYPE; accounts jsonb; tasks jsonb;
BEGIN
 SELECT * INTO saved FROM processing_settings WHERE singleton FOR UPDATE;
 snapshot:=NULLIF(current_setting('rockingest.native_routing_snapshot',true),'')::jsonb;
 IF snapshot IS NOT NULL THEN
   SELECT jsonb_agg(jsonb_build_object('id',id,'provider',provider,'accessType',access_type,'endpoint',endpoint,
     'enabled',enabled,'configurationRevision',configuration_revision) ORDER BY id) INTO accounts FROM agent_connections;
   IF (snapshot->>'expectedRevision')::integer<>saved.revision OR snapshot->'previousRouting'<>saved.routing
     OR snapshot->'accounts'<>COALESCE(accounts,'[]'::jsonb) THEN
     RAISE EXCEPTION 'Routing or accounts changed after migration snapshot; recapture and retry';
   END IF;
   IF snapshot->'routing'->>'version' IS DISTINCT FROM '3' THEN RAISE EXCEPTION 'Invalid native routing snapshot'; END IF;
   UPDATE processing_settings SET routing=snapshot->'routing',revision=revision+1,updated_at=now() WHERE singleton;
 ELSE
   IF EXISTS(SELECT 1 FROM agent_calls) OR EXISTS(SELECT 1 FROM agent_connections
     WHERE capabilities ?| ARRAY['modelCatalog','models','testedModels','verifiedConfigurations'])
     OR (EXISTS(SELECT 1 FROM jsonb_each(saved.routing->'tasks') p WHERE p.value->'override'<>'null'::jsonb)
       AND NOT (saved.revision=3 AND (SELECT count(*) FROM agent_connections)=1
         AND EXISTS(SELECT 1 FROM agent_connections WHERE id='d6974104-d413-4cae-8ff5-80930f3a5a77' AND capabilities='{}'::jsonb)
         AND NOT EXISTS(SELECT 1 FROM jsonb_each(saved.routing->'tasks') p WHERE p.value->'override'<>
           '{"provider":"openai","model":"gpt-5.6-sol","accountPreferences":["d6974104-d413-4cae-8ff5-80930f3a5a77"]}'::jsonb))) THEN
     RAISE EXCEPTION 'Configured installation requires a snapshot from the running v2 router';
   END IF;
   SELECT jsonb_object_agg(task,jsonb_build_object('primary',NULL,'fallbacks','[]'::jsonb)) INTO tasks
     FROM unnest(ARRAY['topo_extraction','topo_verification','runtime_review','candidate_review','fact_correction','parser_repair','targeted_repair']) task;
   UPDATE processing_settings SET routing=jsonb_build_object('version',3,'preferredAccountId',NULL,'tasks',tasks),
     revision=revision+1,updated_at=now() WHERE singleton;
 END IF;
END $$;
ALTER TABLE processing_settings ADD CONSTRAINT processing_routing_version CHECK(routing->>'version'='3');

-- Historical attempts keep their original fields. Native objects are authoritative
-- for new attempts; no old receipt is rewritten or given an invented setting.
ALTER TABLE agent_calls ADD COLUMN reasoning_settings jsonb CHECK(reasoning_settings IS NULL OR jsonb_typeof(reasoning_settings)='object');
ALTER TABLE agent_connection_tests ADD COLUMN reasoning_settings jsonb CHECK(reasoning_settings IS NULL OR jsonb_typeof(reasoning_settings)='object');
ALTER TABLE agent_calls DROP CONSTRAINT agent_calls_reasoning_effort_check;
ALTER TABLE agent_calls ADD CONSTRAINT agent_calls_reasoning_effort_check CHECK(reasoning_effort IS NULL OR reasoning_effort ~ '^[A-Za-z0-9_.-]{1,80}$');
ALTER TABLE agent_connection_tests DROP CONSTRAINT agent_connection_tests_reasoning_effort_check;
ALTER TABLE agent_connection_tests ADD CONSTRAINT agent_connection_tests_reasoning_effort_check CHECK(reasoning_effort IS NULL OR reasoning_effort ~ '^[A-Za-z0-9_.-]{1,80}$');
ALTER TABLE topo_model_passes DROP CONSTRAINT topo_model_passes_reasoning_effort_check;
ALTER TABLE topo_model_passes ADD CONSTRAINT topo_model_passes_reasoning_effort_check CHECK(reasoning_effort ~ '^[A-Za-z0-9_.-]{1,80}$');
ALTER TABLE agent_calls DROP CONSTRAINT agent_calls_selection_reason_check;
ALTER TABLE agent_calls ADD CONSTRAINT agent_calls_selection_reason_check CHECK(selection_reason IN('legacy','preferred','automatic','test','fallback'));
-- New workers queue only configured native checks. Historical checks remain auditable.
UPDATE agent_connection_tests SET state='failed',error_code='agent_check_superseded',finished_at=now(),lease_expires_at=NULL
 WHERE state IN('queued','running');
DROP INDEX active_agent_connection_test;
CREATE UNIQUE INDEX active_agent_connection_test ON agent_connection_tests
 (connection_id,model,reasoning_settings,COALESCE(registry_version,''),needs_vision,connection_revision)
 WHERE state IN('queued','running');

CREATE OR REPLACE FUNCTION protect_agent_call() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF TG_OP='DELETE' OR OLD.state<>'running' THEN RAISE EXCEPTION 'Agent attempt history is immutable'; END IF;
 IF (NEW.task,NEW.job_id,NEW.connection_id,NEW.model,NEW.settings_revision,NEW.input_sha256,NEW.reserved_usd,NEW.created_at,NEW.lease_expires_at,
     NEW.reasoning_effort,NEW.reasoning_budget,NEW.reasoning_settings,NEW.configuration_key,NEW.case_key,NEW.routing_evidence,NEW.selection_reason)
 IS DISTINCT FROM
    (OLD.task,OLD.job_id,OLD.connection_id,OLD.model,OLD.settings_revision,OLD.input_sha256,OLD.reserved_usd,OLD.created_at,OLD.lease_expires_at,
     OLD.reasoning_effort,OLD.reasoning_budget,OLD.reasoning_settings,OLD.configuration_key,OLD.case_key,OLD.routing_evidence,OLD.selection_reason)
 THEN RAISE EXCEPTION 'Agent assignment is pinned to its attempt'; END IF;
 RETURN NEW;
END $$;
