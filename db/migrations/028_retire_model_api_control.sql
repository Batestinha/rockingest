-- Destructive half of the ChatGPT-subscription cutover. Deploy migration 027
-- and the subscription-backed controllers first; run this migration only once
-- that release is the rollback baseline.

DELETE FROM runtime_settings
WHERE key LIKE 'llm.%'
   OR key LIKE 'worker.llm%'
   OR key IN (
     'autoPatch.provider',
     'autoPatch.model',
     'autoPatch.maxRunsPerDay',
     'worker.renderedTableMaxPagesPerRun'
   );

-- Break the credential-state cycle, then retire only API-control and metering
-- relations in explicit dependency order. Mixed-migration recovery, evidence,
-- proposal, receipt, deployment, and heavy-job relations are intentionally
-- untouched.
ALTER TABLE model_provider_state
  DROP CONSTRAINT model_provider_state_active_credential_fk;

DROP TABLE codex_usage_cross_checks;
DROP TABLE model_usage_reservations;
DROP TABLE model_budget_ledgers;
DROP TABLE model_credential_audit_events;
DROP TABLE model_workload_assignments;
DROP TABLE model_credential_versions;
DROP TABLE model_provider_state;
DROP TABLE llm_usage_events;

DROP FUNCTION preserve_model_credential_version_immutable_fields();
DROP FUNCTION enforce_model_usage_settlement_transition();
DROP FUNCTION reject_model_workload_assignment_mutation();

-- Keep and strengthen the permanent database guard. Runtime settings are not
-- a provider-secret store, regardless of which provider or credential spelling
-- a future client attempts to use.
CREATE OR REPLACE FUNCTION reject_runtime_provider_secret()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
  IF lower(NEW.key) ~ '(^|[._-])(openai|gemini|anthropic)([._-]|$)'
     OR lower(NEW.key) ~ '(api.?key|access.?token|refresh.?token|client.?secret|provider.?secret)'
  THEN
    RAISE EXCEPTION 'provider credentials are forbidden in runtime settings';
  END IF;
  RETURN NEW;
END;
$$;

COMMENT ON FUNCTION reject_runtime_provider_secret() IS
  'Permanent guard preventing provider credentials from entering runtime_settings.';
