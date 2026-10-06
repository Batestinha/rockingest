-- Account admission is enforced by every worker, including commissioning tests.
ALTER TABLE agent_connections
  ADD COLUMN failure_streak integer NOT NULL DEFAULT 0 CHECK(failure_streak BETWEEN 0 AND 100),
  ADD COLUMN auth_blocked_revision integer CHECK(auth_blocked_revision>0);

-- Reconcile the known inconsistent health/auth state without retrying credentials
-- already rejected by the native client. Preserve all attempt history.
UPDATE agent_connections SET auth_state='error',auth_last_error_code=last_error_code,
  auth_blocked_revision=configuration_revision,cooldown_until=NULL
  WHERE last_error_code IN('agent_auth_unavailable','agent_auth_expired',
    'agent_auth_revoked','agent_auth_refresh_reused','agent_auth_invalid');

CREATE FUNCTION rockingest_account_ready(c agent_connections) RETURNS boolean
LANGUAGE sql STABLE AS $$
  SELECT c.enabled AND c.lifecycle_state='active'
    AND (c.credential_file IS NOT NULL OR (c.provider='compatible' AND c.endpoint='http://rockingest-local-model:8000/v1'))
    AND c.auth_blocked_revision IS DISTINCT FROM c.configuration_revision
    AND (c.cooldown_until IS NULL OR c.cooldown_until<=now())
$$;

-- No account can have two live canaries, even if different models are queued.
WITH ranked AS (
  SELECT id,row_number() OVER(PARTITION BY connection_id ORDER BY created_at,id) n
  FROM agent_connection_tests WHERE state='running'
) UPDATE agent_connection_tests SET state='queued',lease_expires_at=NULL
  WHERE id IN(SELECT id FROM ranked WHERE n>1);
CREATE UNIQUE INDEX one_running_agent_check_per_account
  ON agent_connection_tests(connection_id) WHERE state='running';

CREATE FUNCTION rockingest_task_accounts(task_name text)
RETURNS TABLE(connection_id uuid,model text,reasoning_settings jsonb,needs_vision boolean,access_checked boolean)
LANGUAGE sql STABLE AS $$
  -- Default endpoints follow the pinned 2026-10-06.1 provider contract.
  WITH defaults AS (SELECT '{"openai":"https://api.openai.com/v1","anthropic":"https://api.anthropic.com/v1","google":"https://generativelanguage.googleapis.com/v1beta","xai":"https://api.x.ai/v1","deepseek":"https://api.deepseek.com","qwen":"https://dashscope-intl.aliyuncs.com/compatible-mode/v1","mistral":"https://api.mistral.ai/v1","meta":"https://api.meta.ai/v1","kimi":"https://api.moonshot.ai/v1","cohere":"https://api.cohere.com","zai":"https://api.z.ai/api/paas/v4","minimax":"https://api.minimax.io/v1","compatible":""}'::jsonb AS endpoints)
  SELECT DISTINCT c.id,configuration->>'model',configuration->'reasoningSettings',
    task_name NOT IN('parser_repair','targeted_repair'),
    EXISTS(SELECT 1 FROM jsonb_array_elements(COALESCE(c.capabilities->'verifiedConfigurations','[]')) v
      WHERE v->>'model'=configuration->>'model' AND v->'reasoningSettings'=configuration->'reasoningSettings'
        AND v->>'nativeContract'='2026-10-06.1'
        AND (task_name IN('parser_repair','targeted_repair') OR v->>'vision' IS DISTINCT FROM 'false'))
  FROM processing_settings s,
    LATERAL jsonb_array_elements(jsonb_build_array(s.routing->'tasks'->task_name->'primary') ||
      COALESCE(s.routing->'tasks'->task_name->'fallbacks','[]')) configuration,
    agent_connections c,defaults
  WHERE c.enabled AND c.lifecycle_state='active' AND c.provider=configuration->>'provider'
    AND c.access_type=configuration->>'accessType'
    AND (c.access_type='subscription' OR
      rtrim(COALESCE(NULLIF(c.endpoint,''),defaults.endpoints->>c.provider),'/')=
      rtrim(COALESCE(NULLIF(configuration->>'endpoint',''),defaults.endpoints->>c.provider),'/'))
    AND (c.credential_file IS NOT NULL OR (c.provider='compatible' AND c.endpoint='http://rockingest-local-model:8000/v1'))
$$;

CREATE FUNCTION rockingest_task_readiness(task_name text) RETURNS jsonb LANGUAGE sql STABLE AS $$
  WITH candidates AS MATERIALIZED (
    SELECT c AS account,a.access_checked FROM rockingest_task_accounts(task_name) a JOIN agent_connections c ON c.id=a.connection_id
  ) SELECT jsonb_build_object(
    'ready',COALESCE(bool_or(rockingest_account_ready(account) AND access_checked),false),
    'reason',CASE
      WHEN bool_or(rockingest_account_ready(account) AND access_checked) THEN NULL
      WHEN count(*)=0 THEN 'agent_assignment_unavailable'
      WHEN bool_or(rockingest_account_ready(account)) THEN 'connection_check_required'
      WHEN bool_or((account).auth_blocked_revision IS DISTINCT FROM (account).configuration_revision AND (account).cooldown_until>now()) THEN 'agent_account_cooldown'
      ELSE 'agent_auth_unavailable' END,
    'retryAt',min((account).cooldown_until) FILTER(WHERE (account).auth_blocked_revision IS DISTINCT FROM (account).configuration_revision AND (account).cooldown_until>now()))
  FROM candidates
$$;
