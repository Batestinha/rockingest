-- Match task_routing.access_checked without rewriting historical canary evidence.
-- Legacy settings decode to the exact native parameters the old adapter sent.
CREATE OR REPLACE FUNCTION rockingest_task_accounts(task_name text)
RETURNS TABLE(connection_id uuid,model text,reasoning_settings jsonb,needs_vision boolean,access_checked boolean)
LANGUAGE sql STABLE AS $$
  WITH defaults AS (SELECT '{"openai":"https://api.openai.com/v1","anthropic":"https://api.anthropic.com/v1","google":"https://generativelanguage.googleapis.com/v1beta","xai":"https://api.x.ai/v1","deepseek":"https://api.deepseek.com","qwen":"https://dashscope-intl.aliyuncs.com/compatible-mode/v1","mistral":"https://api.mistral.ai/v1","meta":"https://api.meta.ai/v1","kimi":"https://api.moonshot.ai/v1","cohere":"https://api.cohere.com","zai":"https://api.z.ai/api/paas/v4","minimax":"https://api.minimax.io/v1","compatible":""}'::jsonb AS endpoints)
  SELECT DISTINCT c.id,configuration->>'model',configuration->'reasoningSettings',
    task_name NOT IN('parser_repair','targeted_repair'),
    (EXISTS(SELECT 1 FROM jsonb_array_elements(COALESCE(c.capabilities->'verifiedConfigurations','[]')) v
      CROSS JOIN LATERAL (SELECT NULLIF(v->>'reasoningEffort','model_default') effort,
        NULLIF(v->'reasoningBudget','null'::jsonb) budget) legacy
      CROSS JOIN LATERAL (SELECT CASE
        WHEN c.provider='openai' THEN jsonb_strip_nulls(jsonb_build_object('reasoning.effort',legacy.effort))
        WHEN c.provider='anthropic' THEN
          jsonb_strip_nulls(jsonb_build_object(CASE WHEN c.access_type='api' THEN 'output_config.effort' ELSE 'effort' END,legacy.effort)) ||
          CASE WHEN legacy.budget IS NOT NULL THEN
            CASE WHEN c.access_type='api' THEN jsonb_build_object('thinking.type','enabled','thinking.budget_tokens',legacy.budget)
              ELSE jsonb_build_object('MAX_THINKING_TOKENS',legacy.budget) END
          WHEN legacy.effort IS NOT NULL AND c.access_type='api' AND NOT starts_with(v->>'model','claude-opus-4-5')
            THEN '{"thinking.type":"adaptive"}'::jsonb ELSE '{}'::jsonb END
        WHEN c.provider='google' THEN CASE WHEN legacy.budget IS NOT NULL
          THEN jsonb_build_object('thinkingConfig.thinkingBudget',legacy.budget)
          ELSE jsonb_strip_nulls(jsonb_build_object('thinkingConfig.thinkingLevel',upper(legacy.effort))) END
        WHEN c.provider='cohere' AND legacy.budget IS NOT NULL
          THEN jsonb_build_object('thinking.type','enabled','thinking.token_budget',legacy.budget)
        WHEN legacy.effort IS NULL THEN '{}'::jsonb
        ELSE jsonb_build_object('reasoning_effort',legacy.effort) ||
          CASE WHEN c.provider IN('deepseek','zai') THEN '{"thinking.type":"enabled"}'::jsonb
            WHEN c.provider='qwen' THEN jsonb_build_object('enable_thinking',legacy.effort<>'none')
            ELSE '{}'::jsonb END END AS settings) decoded
      WHERE v->>'model'=configuration->>'model'
        AND (task_name IN('parser_repair','targeted_repair') OR v->>'vision' IS DISTINCT FROM 'false')
        AND CASE WHEN v ? 'reasoningSettings' THEN v->>'nativeContract'='2026-10-06.1'
          AND v->'reasoningSettings'=configuration->'reasoningSettings'
        ELSE (v->>'registryVersion' IS NULL OR v->>'registryVersion'='2026-10-05.3')
          AND decoded.settings=configuration->'reasoningSettings' END)
      OR (configuration->'reasoningSettings'='{}'::jsonb
        AND COALESCE(c.capabilities->'testedModels','[]'::jsonb) ? (configuration->>'model')
        AND NOT EXISTS(SELECT 1 FROM jsonb_array_elements(COALESCE(c.capabilities->'verifiedConfigurations','[]')) v
          WHERE v->>'model'=configuration->>'model')))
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
