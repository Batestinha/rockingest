-- Task policies replace the global model. Keep the legacy JSON as historical
-- migration input; v2 workers and the settings UI use routing exclusively.
ALTER TABLE agent_connections DROP CONSTRAINT agent_connections_provider_check;
ALTER TABLE agent_connections ADD CONSTRAINT agent_connections_provider_check
 CHECK(provider IN('openai','anthropic','google','xai','deepseek','qwen','mistral','meta','kimi','cohere','zai','minimax','compatible'));
ALTER TABLE agent_connections ADD CONSTRAINT agent_subscription_provider_check
 CHECK(access_type='api' OR provider IN('openai','anthropic','google'));

ALTER TABLE processing_settings ADD COLUMN routing jsonb;
UPDATE processing_settings SET routing=jsonb_build_object(
 'version',2,'preferredAccountId',assignments->'default'->'accountPreferences'->0,
 'tasks',jsonb_build_object(
  'extraction',jsonb_build_object('startingCategory','efficient','startingEffort','medium',
    'allowedCategories',jsonb_build_array('efficient','balanced','frontier'),'override',assignments->'overrides'->'extraction'),
  'verification',jsonb_build_object('startingCategory','balanced','startingEffort','high',
    'allowedCategories',jsonb_build_array('efficient','balanced','frontier'),'override',assignments->'overrides'->'verification'),
  'recovery',jsonb_build_object('startingCategory','frontier','startingEffort','high',
    'allowedCategories',jsonb_build_array('efficient','balanced','frontier'),'override',assignments->'overrides'->'recovery')
 )),revision=revision+1,updated_at=now();
ALTER TABLE processing_settings ALTER COLUMN routing SET NOT NULL;
ALTER TABLE processing_settings ADD CONSTRAINT processing_routing_version CHECK(routing->>'version'='2');

ALTER TABLE agent_calls ADD COLUMN reasoning_budget integer CHECK(reasoning_budget BETWEEN 0 AND 262144),
 ADD COLUMN configuration_key text,
 ADD COLUMN case_key text,
 ADD COLUMN routing_evidence jsonb NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE agent_connection_tests ADD COLUMN reasoning_budget integer CHECK(reasoning_budget BETWEEN 0 AND 262144),
 ADD COLUMN registry_version text,
 ADD COLUMN needs_vision boolean NOT NULL DEFAULT true;
DROP INDEX active_agent_connection_test;
CREATE UNIQUE INDEX active_agent_connection_test ON agent_connection_tests
 (connection_id,model,COALESCE(reasoning_effort,'model_default'),COALESCE(reasoning_budget,-1),COALESCE(registry_version,''),needs_vision)
 WHERE state IN('queued','running');
CREATE INDEX agent_call_configuration_history ON agent_calls(task,configuration_key,created_at DESC);

CREATE OR REPLACE FUNCTION protect_agent_call() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF TG_OP='DELETE' OR OLD.state<>'running' THEN RAISE EXCEPTION 'Agent attempt history is immutable'; END IF;
 IF (NEW.task,NEW.job_id,NEW.connection_id,NEW.model,NEW.settings_revision,NEW.input_sha256,NEW.reserved_usd,NEW.created_at,NEW.lease_expires_at,
     NEW.reasoning_effort,NEW.reasoning_budget,NEW.configuration_key,NEW.case_key,NEW.routing_evidence,NEW.selection_reason)
 IS DISTINCT FROM
    (OLD.task,OLD.job_id,OLD.connection_id,OLD.model,OLD.settings_revision,OLD.input_sha256,OLD.reserved_usd,OLD.created_at,OLD.lease_expires_at,
     OLD.reasoning_effort,OLD.reasoning_budget,OLD.configuration_key,OLD.case_key,OLD.routing_evidence,OLD.selection_reason)
 THEN RAISE EXCEPTION 'Agent assignment is pinned to its attempt'; END IF;
 RETURN NEW;
END $$;

CREATE TABLE agent_task_assessments (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 call_id uuid NOT NULL REFERENCES agent_calls(id),
 source_kind text NOT NULL CHECK(source_kind IN('task_check','human_review','agreement')),
 source_id text NOT NULL CHECK(length(source_id) BETWEEN 1 AND 240),
 verdict text NOT NULL CHECK(verdict IN('passed','failed')),
 detail text NOT NULL CHECK(length(detail)<=400),
 created_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(call_id,source_kind,source_id)
);
CREATE INDEX agent_task_assessments_call ON agent_task_assessments(call_id);
CREATE TRIGGER immutable_agent_task_assessment BEFORE UPDATE OR DELETE ON agent_task_assessments
 FOR EACH ROW EXECUTE FUNCTION protect_preparation_history();
GRANT SELECT ON agent_task_assessments TO climbing_api;
GRANT SELECT,INSERT ON agent_task_assessments TO climbing_runtime;

-- New receipts carry the effort actually used, rather than the historical high constant.
ALTER TABLE topo_model_passes DROP CONSTRAINT topo_model_passes_reasoning_effort_check;
ALTER TABLE topo_model_passes ADD CONSTRAINT topo_model_passes_reasoning_effort_check
 CHECK(reasoning_effort IN('model_default','none','minimal','low','medium','high','xhigh','max'));

-- Human observations retain the immutable human decision that supplied them.
CREATE FUNCTION validate_agent_assessment() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF NOT EXISTS(SELECT 1 FROM agent_calls WHERE id=NEW.call_id AND state='succeeded' AND configuration_key IS NOT NULL)
 THEN RAISE EXCEPTION 'Assessment requires a completed, attributable call'; END IF;
 IF NEW.source_kind='human_review' THEN
  IF current_user='climbing_runtime' OR NOT EXISTS(SELECT 1 FROM fact_decisions d
    WHERE NEW.source_id='fact_decision:'||d.id::text)
  THEN RAISE EXCEPTION 'Human assessment requires an existing human fact decision'; END IF;
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER validate_agent_task_assessment BEFORE INSERT ON agent_task_assessments
 FOR EACH ROW EXECUTE FUNCTION validate_agent_assessment();
GRANT INSERT ON agent_task_assessments TO climbing_api;
