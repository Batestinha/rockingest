-- Exact models and reasoning belong to assignments. Accounts are independent
-- execution candidates, with optional ordered preferences.
ALTER TABLE agent_connections ADD COLUMN cooldown_until timestamptz;

ALTER TABLE agent_connection_tests ADD COLUMN reasoning_effort text
  CHECK(reasoning_effort IS NULL OR reasoning_effort IN('none','minimal','low','medium','high','xhigh','max'));
DROP INDEX active_agent_connection_test;
CREATE UNIQUE INDEX active_agent_connection_test ON agent_connection_tests(
  connection_id,model,COALESCE(reasoning_effort,'model_default')) WHERE state IN('queued','running');

ALTER TABLE agent_calls ADD COLUMN reasoning_effort text
    CHECK(reasoning_effort IS NULL OR reasoning_effort IN('model_default','none','minimal','low','medium','high','xhigh','max')),
  ADD COLUMN selection_reason text NOT NULL DEFAULT 'legacy'
    CHECK(selection_reason IN('legacy','preferred','automatic','test'));

WITH migrated AS(
  SELECT p.singleton,
    ((p.assignments->'default')-'connectionId'::text)||jsonb_build_object(
      'provider',d.provider,'accountPreferences',jsonb_build_array(d.id)) AS default_assignment,
    COALESCE((SELECT jsonb_object_agg(item.key,
      (item.value-'connectionId'::text)||jsonb_build_object(
        'provider',c.provider,'accountPreferences',jsonb_build_array(c.id)))
      FROM jsonb_each(COALESCE(p.assignments->'overrides','{}'::jsonb)) item
      JOIN agent_connections c ON c.id=(item.value->>'connectionId')::uuid),'{}'::jsonb) AS overrides
  FROM processing_settings p
  JOIN agent_connections d ON d.id=(p.assignments->'default'->>'connectionId')::uuid
)
UPDATE processing_settings p SET
  assignments=jsonb_build_object('default',m.default_assignment,'overrides',m.overrides),
  fallbacks='[]'::jsonb,monthly_api_budget_usd=NULL,revision=revision+1,updated_at=now()
FROM migrated m WHERE p.singleton=m.singleton
  AND p.assignments->'default' ? 'connectionId';

UPDATE agent_connections SET capabilities=capabilities||jsonb_build_object(
  'verifiedConfigurations',COALESCE((SELECT jsonb_agg(jsonb_build_object(
    'model',models.model,'reasoningEffort','model_default','verifiedAt',
    to_char(COALESCE(last_checked_at,updated_at) AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.MS"Z"')))
    FROM jsonb_array_elements_text(COALESCE(capabilities->'testedModels','[]'::jsonb)) AS models(model)),'[]'::jsonb))
WHERE jsonb_array_length(COALESCE(capabilities->'testedModels','[]'::jsonb))>0
  AND NOT capabilities ? 'verifiedConfigurations';
