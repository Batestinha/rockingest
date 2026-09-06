\set ON_ERROR_STOP on

DO $$
DECLARE
  relation_name text;
BEGIN
  FOREACH relation_name IN ARRAY ARRAY[
    'areas', 'crags', 'sectors', 'walls', 'routes', 'pitches',
    'route_aliases', 'topo_images', 'route_topo_links', 'approaches',
    'parking_locations', 'access_notes', 'hazard_notes', 'source_citations'
  ] LOOP
    IF to_regclass(format('public.%I', relation_name)) IS NOT NULL THEN
      RAISE EXCEPTION 'restored database contains retired Catalog relation %', relation_name;
    END IF;
  END LOOP;
  IF to_regclass('public.schema_migrations') IS NULL
     OR to_regclass('public.model_budget_ledgers') IS NULL
     OR to_regclass('public.model_usage_reservations') IS NULL
     OR to_regclass('public.model_credential_versions') IS NULL
     OR to_regclass('public.catalog_proposal_snapshots') IS NULL
     OR to_regclass('public.catalog_proposal_submission_receipts') IS NULL THEN
    RAISE EXCEPTION 'restored database is missing a required Rockingest relation';
  END IF;
  IF EXISTS (
    SELECT 1 FROM catalog_proposal_snapshots snapshot
    JOIN codex_candidate_decision_proposals proposal
      ON proposal.id = snapshot.final_stamp_proposal_id
    WHERE proposal.final_reviewer_id IS NULL
       OR proposal.final_reviewer_id IS DISTINCT FROM snapshot.submitted_by_topomare_user_id
  ) THEN
    RAISE EXCEPTION 'restored sealed proposal violates the Final Stamp identity invariant';
  END IF;
  IF EXISTS (
    SELECT 1 FROM catalog_proposal_submission_receipts receipt
    JOIN catalog_proposal_snapshots snapshot ON snapshot.id = receipt.snapshot_id
    WHERE receipt.central_payload_sha256 IS DISTINCT FROM snapshot.envelope_sha256
  ) THEN
    RAISE EXCEPTION 'restored proposal receipt does not bind its sealed envelope';
  END IF;
  IF has_table_privilege('climbing_runtime', 'public.schema_migrations', 'SELECT')
     OR has_table_privilege('climbing_runtime', 'public.model_budget_ledgers', 'SELECT')
     OR has_table_privilege('climbing_runtime', 'public.model_credential_versions', 'SELECT')
     OR has_table_privilege('climbing_runtime', 'public.deployment_receipts', 'INSERT')
     OR NOT has_table_privilege('climbing_backup', 'public.schema_migrations', 'SELECT')
     OR has_table_privilege('climbing_backup', 'public.backup_recovery_sets', 'DELETE')
     OR NOT has_table_privilege('climbing_api', 'public.model_credential_versions', 'SELECT')
     OR has_table_privilege('climbing_api', 'public.model_credential_versions', 'INSERT')
     OR NOT has_column_privilege(
       'climbing_api', 'public.model_credential_versions', 'provider', 'INSERT'
     )
     OR NOT has_column_privilege(
       'climbing_api', 'public.model_credential_versions', 'ciphertext_envelope_json', 'INSERT'
     )
     OR NOT has_column_privilege(
       'climbing_api', 'public.model_credential_versions', 'recipient_key_fingerprint', 'INSERT'
     )
     OR NOT has_column_privilege(
       'climbing_api', 'public.model_credential_versions', 'credential_fingerprint', 'INSERT'
     )
     OR NOT has_column_privilege(
       'climbing_api', 'public.model_credential_versions', 'created_by_machine_principal', 'INSERT'
     )
     OR has_column_privilege(
       'climbing_api', 'public.model_credential_versions', 'id', 'INSERT'
     )
     OR has_column_privilege(
       'climbing_api', 'public.model_credential_versions', 'created_at', 'INSERT'
     )
     OR has_table_privilege('climbing_api', 'public.model_credential_versions', 'UPDATE')
     OR NOT has_column_privilege(
       'climbing_api', 'public.model_credential_versions', 'status', 'UPDATE'
     )
     OR NOT has_column_privilege(
       'climbing_api', 'public.model_credential_versions', 'validation_status', 'UPDATE'
     )
     OR NOT has_column_privilege(
       'climbing_api', 'public.model_credential_versions', 'validation_code', 'UPDATE'
     )
     OR NOT has_column_privilege(
       'climbing_api', 'public.model_credential_versions', 'validated_at', 'UPDATE'
     )
     OR NOT has_column_privilege(
       'climbing_api', 'public.model_credential_versions', 'activated_at', 'UPDATE'
     )
     OR NOT has_column_privilege(
       'climbing_api', 'public.model_credential_versions', 'revoked_at', 'UPDATE'
     )
     OR has_column_privilege(
       'climbing_api', 'public.model_credential_versions', 'ciphertext_envelope_json', 'UPDATE'
     )
     OR has_column_privilege(
       'climbing_api', 'public.model_credential_versions', 'recipient_key_fingerprint', 'UPDATE'
     )
     OR has_column_privilege(
       'climbing_api', 'public.model_credential_versions', 'credential_fingerprint', 'UPDATE'
     )
     OR has_column_privilege(
       'climbing_api', 'public.model_credential_versions', 'created_by_machine_principal', 'UPDATE'
     )
     OR NOT has_table_privilege(
       'climbing_api', 'public.model_credential_audit_events', 'SELECT'
     )
     OR has_table_privilege(
       'climbing_api', 'public.model_credential_audit_events', 'INSERT'
     )
     OR NOT has_column_privilege(
       'climbing_api', 'public.model_credential_audit_events', 'action', 'INSERT'
     )
     OR NOT has_column_privilege(
       'climbing_api', 'public.model_credential_audit_events', 'actor_machine_principal', 'INSERT'
     )
     OR has_column_privilege(
       'climbing_api', 'public.model_credential_audit_events', 'id', 'INSERT'
     )
     OR has_column_privilege(
       'climbing_api', 'public.model_credential_audit_events', 'occurred_at', 'INSERT'
     )
     OR has_table_privilege('climbing_api', 'public.model_budget_ledgers', 'UPDATE')
     OR has_table_privilege('climbing_api', 'public.deployment_receipts', 'INSERT')
     OR NOT has_table_privilege('climbing_model_proxy', 'public.model_budget_ledgers', 'SELECT')
     OR has_table_privilege('climbing_model_proxy', 'public.model_budget_ledgers', 'INSERT')
     OR has_table_privilege('climbing_model_proxy', 'public.model_budget_ledgers', 'UPDATE')
     OR EXISTS (
       SELECT 1
         FROM information_schema.columns column_record
        WHERE column_record.table_schema = 'public'
          AND column_record.table_name = 'model_budget_ledgers'
          AND has_column_privilege(
            'climbing_model_proxy', 'public.model_budget_ledgers',
            column_record.column_name, 'INSERT'
          ) IS DISTINCT FROM (
            column_record.column_name = ANY (ARRAY[
              'period_kind', 'period_start', 'ceiling_micro_eur'
            ]::text[])
          )
     )
     OR EXISTS (
       SELECT 1
         FROM information_schema.columns column_record
        WHERE column_record.table_schema = 'public'
          AND column_record.table_name = 'model_budget_ledgers'
          AND has_column_privilege(
            'climbing_model_proxy', 'public.model_budget_ledgers',
            column_record.column_name, 'UPDATE'
          ) IS DISTINCT FROM (
            column_record.column_name = ANY (ARRAY[
              'reserved_micro_eur', 'spent_micro_eur', 'updated_at'
            ]::text[])
          )
     )
     OR NOT has_table_privilege(
       'climbing_model_proxy', 'public.model_usage_reservations', 'SELECT'
     )
     OR has_table_privilege(
       'climbing_model_proxy', 'public.model_usage_reservations', 'INSERT'
     )
     OR has_table_privilege(
       'climbing_model_proxy', 'public.model_usage_reservations', 'UPDATE'
     )
     OR EXISTS (
       SELECT 1
         FROM information_schema.columns column_record
        WHERE column_record.table_schema = 'public'
          AND column_record.table_name = 'model_usage_reservations'
          AND has_column_privilege(
            'climbing_model_proxy', 'public.model_usage_reservations',
            column_record.column_name, 'INSERT'
          ) IS DISTINCT FROM (
            column_record.column_name = ANY (ARRAY[
              'request_id', 'workload', 'run_id', 'model',
              'credential_version_id', 'price_catalog_version',
              'price_catalog_sha256', 'reserved_input_tokens',
              'reserved_output_tokens', 'reserved_cost_micro_eur',
              'day_period_start', 'month_period_start'
            ]::text[])
          )
     )
     OR EXISTS (
       SELECT 1
         FROM information_schema.columns column_record
        WHERE column_record.table_schema = 'public'
          AND column_record.table_name = 'model_usage_reservations'
          AND has_column_privilege(
            'climbing_model_proxy', 'public.model_usage_reservations',
            column_record.column_name, 'UPDATE'
          ) IS DISTINCT FROM (
            column_record.column_name = ANY (ARRAY[
              'response_id', 'input_tokens', 'cached_input_tokens',
              'cache_write_tokens', 'output_tokens', 'reasoning_tokens',
              'settled_cost_micro_eur', 'status', 'raw_usage_sha256',
              'settled_at'
            ]::text[])
          )
     )
     OR NOT has_table_privilege('climbing_model_proxy', 'public.model_provider_state', 'SELECT')
     OR has_table_privilege('climbing_model_proxy', 'public.model_provider_state', 'UPDATE')
     OR NOT has_column_privilege(
       'climbing_model_proxy', 'public.model_provider_state', 'provider', 'UPDATE'
     )
     OR has_column_privilege(
       'climbing_model_proxy', 'public.model_provider_state', 'paused', 'UPDATE'
     )
     OR has_column_privilege(
       'climbing_model_proxy', 'public.model_provider_state', 'pause_reason', 'UPDATE'
     )
     OR has_column_privilege(
       'climbing_model_proxy', 'public.model_provider_state', 'active_credential_version_id', 'UPDATE'
     )
     OR has_column_privilege(
       'climbing_model_proxy', 'public.model_provider_state', 'mutation_generation', 'UPDATE'
     )
     OR has_column_privilege(
       'climbing_model_proxy', 'public.model_provider_state', 'updated_at', 'UPDATE'
     )
     OR has_table_privilege('climbing_model_proxy', 'public.runtime_settings', 'SELECT')
     OR has_table_privilege('climbing_model_proxy', 'public.deployment_receipts', 'INSERT') THEN
    RAISE EXCEPTION 'restored runtime ACLs grant forbidden mutation or migration access';
  END IF;
  IF EXISTS (
    SELECT 1 FROM information_schema.columns
    WHERE table_schema = 'public'
      AND table_name = 'model_credential_audit_events'
      AND column_name = 'details_json'
  ) THEN
    RAISE EXCEPTION 'restored credential audit records expose an unrestricted payload column';
  END IF;
  IF EXISTS (
    SELECT 1
     FROM pg_proc procedure
      JOIN pg_namespace namespace ON namespace.oid = procedure.pronamespace
     WHERE namespace.nspname = 'public'
       AND procedure.prokind IN ('f', 'p')
       AND NOT EXISTS (
         SELECT 1
           FROM pg_depend dependency
          WHERE dependency.classid = 'pg_proc'::regclass
            AND dependency.objid = procedure.oid
            AND dependency.deptype = 'e'
       )
       AND (
         has_function_privilege('climbing_runtime', procedure.oid, 'EXECUTE')
         OR has_function_privilege('climbing_backup', procedure.oid, 'EXECUTE')
         OR has_function_privilege('climbing_api', procedure.oid, 'EXECUTE')
         OR has_function_privilege('climbing_model_proxy', procedure.oid, 'EXECUTE')
       )
  ) THEN
    RAISE EXCEPTION 'restored application routines expose unreviewed execution privileges';
  END IF;
  IF NOT EXISTS (
       SELECT 1
         FROM pg_constraint constraint_record
        WHERE constraint_record.conrelid = 'public.model_credential_versions'::regclass
          AND constraint_record.conname = 'model_credential_envelope_v1'
          AND constraint_record.contype = 'c'
          AND constraint_record.convalidated
     )
     OR NOT EXISTS (
       SELECT 1
         FROM pg_trigger trigger_record
        WHERE trigger_record.tgrelid = 'public.model_credential_versions'::regclass
          AND trigger_record.tgname = 'model_credential_versions_preserve_immutable_fields'
          AND trigger_record.tgenabled = 'O'
          AND NOT trigger_record.tgisinternal
     )
     OR NOT EXISTS (
       SELECT 1
         FROM pg_constraint constraint_record
        WHERE constraint_record.conrelid = 'public.model_credential_versions'::regclass
          AND constraint_record.conname = 'model_credential_version_actor_v1'
          AND constraint_record.contype = 'c'
          AND constraint_record.convalidated
     )
     OR NOT EXISTS (
       SELECT 1
         FROM pg_constraint constraint_record
        WHERE constraint_record.conrelid = 'public.model_credential_audit_events'::regclass
          AND constraint_record.conname = 'model_credential_audit_actor_v1'
          AND constraint_record.contype = 'c'
          AND constraint_record.convalidated
     ) THEN
    RAISE EXCEPTION 'restored credential envelope immutability invariants are incomplete';
  END IF;
  IF NOT EXISTS (
       SELECT 1
         FROM pg_trigger trigger_record
         JOIN pg_proc procedure ON procedure.oid = trigger_record.tgfoid
         JOIN pg_namespace namespace ON namespace.oid = procedure.pronamespace
        WHERE trigger_record.tgrelid = 'public.model_usage_reservations'::regclass
          AND trigger_record.tgname = 'model_usage_reservations_settlement_once'
          AND trigger_record.tgtype = 27
          AND trigger_record.tgenabled = 'O'
          AND NOT trigger_record.tgisinternal
          AND procedure.proname = 'enforce_model_usage_settlement_transition'
          AND namespace.nspname = 'public'
          AND NOT procedure.prosecdef
  ) THEN
    RAISE EXCEPTION 'restored model usage settlement immutability invariant is incomplete';
  END IF;
  IF NOT EXISTS (
       SELECT 1
         FROM pg_trigger trigger_record
         JOIN pg_proc procedure ON procedure.oid = trigger_record.tgfoid
         JOIN pg_namespace namespace ON namespace.oid = procedure.pronamespace
        WHERE trigger_record.tgrelid = 'public.auto_patch_runs'::regclass
          AND trigger_record.tgname = 'auto_patch_runs_require_deployment_receipt'
          AND trigger_record.tgtype = 23
          AND trigger_record.tgenabled = 'O'
          AND NOT trigger_record.tgisinternal
          AND procedure.proname = 'require_auto_patch_deployment_receipt'
          AND namespace.nspname = 'public'
          AND NOT procedure.prosecdef
          AND pg_get_functiondef(procedure.oid) LIKE
            '%NEW.commit_sha IS DISTINCT FROM receipt_source_commit%'
          AND pg_get_functiondef(procedure.oid) LIKE
            '%NEW.deployment_commit_sha IS DISTINCT FROM receipt_source_commit%'
          AND pg_get_functiondef(procedure.oid) LIKE
            '%Deployed parser patch receipt binding is immutable%'
     ) THEN
    RAISE EXCEPTION 'restored parser deployment receipt binding invariant is incomplete';
  END IF;
END;
$$;

SELECT count(*) = 26 AND count(sha256) = 26 AS migration_ledger_complete FROM schema_migrations \gset
\if :migration_ledger_complete
\else
  \quit 1
\endif
