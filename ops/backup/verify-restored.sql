\set ON_ERROR_STOP on

DO $verification$
DECLARE
  relation_name text;
  role_name text;
  retirement_applied boolean;
  subscription_applied boolean;
  immutability_applied boolean;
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

  FOREACH relation_name IN ARRAY ARRAY[
    'schema_migrations', 'source_documents', 'source_pages', 'source_assets',
    'extraction_artifacts', 'rendered_page_tables', 'web_sources',
    'web_page_versions', 'web_snapshots', 'web_snapshot_pages',
    'heavy_job_attempts', 'backup_recovery_sets', 'restore_rehearsal_receipts',
    'deployment_receipts', 'catalog_proposal_snapshots',
    'catalog_proposal_submission_receipts'
  ] LOOP
    IF to_regclass(format('public.%I', relation_name)) IS NULL THEN
      RAISE EXCEPTION 'restored database is missing required Rockingest relation %', relation_name;
    END IF;
  END LOOP;

  SELECT EXISTS (
    SELECT 1 FROM schema_migrations
    WHERE filename = '027_workspace_and_codex_subscription.sql'
  ) INTO subscription_applied;
  SELECT EXISTS (
    SELECT 1 FROM schema_migrations
    WHERE filename = '028_retire_model_api_control.sql'
  ) INTO retirement_applied;
  SELECT EXISTS (
    SELECT 1 FROM schema_migrations
    WHERE filename = '029_immutable_source_artifacts.sql'
  ) INTO immutability_applied;

  IF subscription_applied THEN
    IF to_regclass('public.workspace_audit_events') IS NULL
       OR to_regclass('public.codex_jobs') IS NULL
       OR to_regclass('public.codex_runtime_events') IS NULL THEN
      RAISE EXCEPTION 'restored subscription job and audit relations are incomplete';
    END IF;
  END IF;

  FOREACH relation_name IN ARRAY ARRAY[
    'model_provider_state', 'model_credential_versions',
    'model_credential_audit_events', 'model_workload_assignments',
    'model_budget_ledgers', 'model_usage_reservations',
    'codex_usage_cross_checks', 'llm_usage_events'
  ] LOOP
    IF retirement_applied
       AND to_regclass(format('public.%I', relation_name)) IS NOT NULL THEN
      RAISE EXCEPTION 'restored database retained retired API-control relation %', relation_name;
    ELSIF NOT retirement_applied
       AND to_regclass(format('public.%I', relation_name)) IS NULL THEN
      RAISE EXCEPTION 'pre-retirement restore is missing rollback relation %', relation_name;
    END IF;
  END LOOP;

  IF retirement_applied AND NOT EXISTS (
    SELECT 1
    FROM pg_proc procedure
    JOIN pg_namespace namespace ON namespace.oid = procedure.pronamespace
    WHERE namespace.nspname = 'public'
      AND procedure.proname = 'reject_runtime_provider_secret'
      AND NOT procedure.prosecdef
  ) THEN
    RAISE EXCEPTION 'retired provider-secret runtime-setting guard is missing';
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

  FOREACH role_name IN ARRAY ARRAY['climbing_runtime', 'climbing_backup', 'climbing_api']
  LOOP
    IF NOT EXISTS (
      SELECT 1 FROM pg_roles
      WHERE rolname = role_name
        AND rolcanlogin = false
        AND NOT rolsuper
        AND NOT rolcreatedb
        AND NOT rolcreaterole
        AND NOT rolreplication
        AND NOT rolbypassrls
    ) THEN
      RAISE EXCEPTION 'isolated restored role % is absent or overprivileged', role_name;
    END IF;
  END LOOP;

  IF has_table_privilege('climbing_runtime', 'public.schema_migrations', 'SELECT')
     OR has_table_privilege('climbing_api', 'public.schema_migrations', 'SELECT')
     OR has_table_privilege('climbing_runtime', 'public.deployment_receipts', 'INSERT')
     OR has_table_privilege('climbing_api', 'public.deployment_receipts', 'INSERT')
     OR NOT has_table_privilege('climbing_backup', 'public.schema_migrations', 'SELECT')
     OR has_table_privilege('climbing_backup', 'public.backup_recovery_sets', 'DELETE') THEN
    RAISE EXCEPTION 'restored runtime ACLs grant forbidden mutation or migration access';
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
      )
  ) THEN
    RAISE EXCEPTION 'restored application routines expose unreviewed execution privileges';
  END IF;

  IF NOT EXISTS (
    SELECT 1
    FROM pg_trigger trigger_record
    JOIN pg_proc procedure ON procedure.oid = trigger_record.tgfoid
    JOIN pg_namespace namespace ON namespace.oid = procedure.pronamespace
    WHERE trigger_record.tgrelid = 'public.auto_patch_runs'::regclass
      AND trigger_record.tgname = 'auto_patch_runs_require_deployment_receipt'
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

  IF immutability_applied THEN
    FOREACH relation_name IN ARRAY ARRAY[
      'source_documents_original_immutable', 'source_pages_immutable',
      'source_assets_immutable', 'extraction_artifacts_immutable',
      'rendered_page_tables_immutable', 'web_snapshots_immutable',
      'web_snapshot_pages_immutable', 'web_page_versions_immutable',
      'web_sources_no_delete'
    ] LOOP
      IF NOT EXISTS (
        SELECT 1 FROM pg_trigger
        WHERE tgname = relation_name
          AND tgenabled = 'O'
          AND NOT tgisinternal
      ) THEN
        RAISE EXCEPTION 'restored immutable evidence trigger is missing: %', relation_name;
      END IF;
    END LOOP;
  END IF;
END;
$verification$;

SELECT count(*) >= 26
  AND count(*) <= 29
  AND count(sha256) = count(*) AS migration_ledger_supported
FROM schema_migrations \gset
\if :migration_ledger_supported
\else
  \quit 1
\endif
