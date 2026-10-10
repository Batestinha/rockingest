-- Isolated transaction tests only; native provider qualification uses actual commissioning.
WITH account AS (
      INSERT INTO agent_connections(name,provider,access_type,endpoint,capabilities)
      VALUES('Isolated workflow provider fixture','compatible','api','http://rockingest-local-model:8000/v1',
        '{"verifiedConfigurations":[{"model":"fixture-topo","reasoningSettings":{},"vision":true,"nativeContract":"2026-10-06.1"}]}') RETURNING id)
      UPDATE processing_settings SET routing=jsonb_build_object('version',3,'preferredAccountId',NULL,'tasks',
        (SELECT jsonb_object_agg(task,jsonb_build_object('primary',jsonb_build_object('provider','compatible',
          'accessType','api','endpoint','http://rockingest-local-model:8000/v1','model','fixture-topo',
          'reasoningSettings','{}'::jsonb,'accountPreferences',jsonb_build_array(account.id)),'fallbacks','[]'::jsonb))
         FROM unnest(ARRAY['runtime_review','candidate_review','topo_extraction','topo_verification','fact_correction','targeted_repair','parser_repair']) task))
      FROM account WHERE singleton;
