DO $$
DECLARE
  runtime_attributes record;
  backup_attributes record;
  api_attributes record;
  model_proxy_attributes record;
BEGIN
  IF current_database() <> 'climbing_guide_ingest' THEN
    RAISE EXCEPTION 'runtime access must be reconciled only in climbing_guide_ingest';
  END IF;
  IF current_user <> 'climbing_migrator' THEN
    RAISE EXCEPTION 'runtime access must be reconciled by climbing_migrator';
  END IF;

  SELECT rolcanlogin, rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls
    INTO runtime_attributes
    FROM pg_roles
   WHERE rolname = 'climbing_runtime';
  IF NOT FOUND
     OR NOT runtime_attributes.rolcanlogin
     OR runtime_attributes.rolsuper
     OR runtime_attributes.rolcreatedb
     OR runtime_attributes.rolcreaterole
     OR runtime_attributes.rolreplication
     OR runtime_attributes.rolbypassrls THEN
    RAISE EXCEPTION 'climbing_runtime is absent or overprivileged';
  END IF;

  SELECT rolcanlogin, rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls
    INTO backup_attributes
    FROM pg_roles
   WHERE rolname = 'climbing_backup';
  IF NOT FOUND
     OR NOT backup_attributes.rolcanlogin
     OR backup_attributes.rolsuper
     OR backup_attributes.rolcreatedb
     OR backup_attributes.rolcreaterole
     OR backup_attributes.rolreplication
     OR backup_attributes.rolbypassrls THEN
    RAISE EXCEPTION 'climbing_backup is absent or overprivileged';
  END IF;

  SELECT rolcanlogin, rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls
    INTO api_attributes
    FROM pg_roles
   WHERE rolname = 'climbing_api';
  IF NOT FOUND
     OR NOT api_attributes.rolcanlogin
     OR api_attributes.rolsuper
     OR api_attributes.rolcreatedb
     OR api_attributes.rolcreaterole
     OR api_attributes.rolreplication
     OR api_attributes.rolbypassrls THEN
    RAISE EXCEPTION 'climbing_api is absent or overprivileged';
  END IF;

  SELECT rolcanlogin, rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls
    INTO model_proxy_attributes
    FROM pg_roles
   WHERE rolname = 'climbing_model_proxy';
  IF NOT FOUND
     OR NOT model_proxy_attributes.rolcanlogin
     OR model_proxy_attributes.rolsuper
     OR model_proxy_attributes.rolcreatedb
     OR model_proxy_attributes.rolcreaterole
     OR model_proxy_attributes.rolreplication
     OR model_proxy_attributes.rolbypassrls THEN
    RAISE EXCEPTION 'climbing_model_proxy is absent or overprivileged';
  END IF;

  -- Database and schema ACLs are bootstrap-owned. The non-superuser migrator
  -- must verify this boundary, never emit owner-only GRANT/REVOKE statements
  -- that can degrade to warnings without repairing drift.
  IF NOT has_database_privilege('climbing_runtime', current_database(), 'CONNECT')
     OR has_database_privilege('climbing_runtime', current_database(), 'CREATE')
     OR has_database_privilege('climbing_runtime', current_database(), 'TEMPORARY')
     OR NOT has_schema_privilege('climbing_runtime', 'public', 'USAGE')
     OR has_schema_privilege('climbing_runtime', 'public', 'CREATE') THEN
    RAISE EXCEPTION 'climbing_runtime database or schema privileges have drifted';
  END IF;
  IF NOT has_database_privilege('climbing_backup', current_database(), 'CONNECT')
     OR has_database_privilege('climbing_backup', current_database(), 'CREATE')
     OR has_database_privilege('climbing_backup', current_database(), 'TEMPORARY')
     OR NOT has_schema_privilege('climbing_backup', 'public', 'USAGE')
     OR has_schema_privilege('climbing_backup', 'public', 'CREATE') THEN
    RAISE EXCEPTION 'climbing_backup database or schema privileges have drifted';
  END IF;
  IF NOT has_database_privilege('climbing_api', current_database(), 'CONNECT')
     OR has_database_privilege('climbing_api', current_database(), 'CREATE')
     OR has_database_privilege('climbing_api', current_database(), 'TEMPORARY')
     OR NOT has_schema_privilege('climbing_api', 'public', 'USAGE')
     OR has_schema_privilege('climbing_api', 'public', 'CREATE') THEN
    RAISE EXCEPTION 'climbing_api database or schema privileges have drifted';
  END IF;
  IF NOT has_database_privilege('climbing_model_proxy', current_database(), 'CONNECT')
     OR has_database_privilege('climbing_model_proxy', current_database(), 'CREATE')
     OR has_database_privilege('climbing_model_proxy', current_database(), 'TEMPORARY')
     OR NOT has_schema_privilege('climbing_model_proxy', 'public', 'USAGE')
     OR has_schema_privilege('climbing_model_proxy', 'public', 'CREATE') THEN
    RAISE EXCEPTION 'climbing_model_proxy database or schema privileges have drifted';
  END IF;

  IF EXISTS (
    SELECT 1
      FROM pg_database database_record
      CROSS JOIN LATERAL aclexplode(
        COALESCE(database_record.datacl, acldefault('d', database_record.datdba))
      ) acl
     WHERE database_record.datname = current_database()
       AND acl.grantee = 0
       AND acl.privilege_type IN ('CONNECT', 'CREATE', 'TEMPORARY')
  ) OR EXISTS (
    SELECT 1
      FROM pg_namespace namespace
      CROSS JOIN LATERAL aclexplode(
        COALESCE(namespace.nspacl, acldefault('n', namespace.nspowner))
      ) acl
     WHERE namespace.nspname = 'public'
       AND acl.grantee = 0
  ) THEN
    RAISE EXCEPTION 'PUBLIC database or public-schema privileges have drifted';
  END IF;

  IF EXISTS (
    SELECT 1
      FROM pg_class relation
      JOIN pg_namespace namespace ON namespace.oid = relation.relnamespace
     WHERE namespace.nspname = 'public'
       AND relation.relkind IN ('r', 'p', 'S', 'v', 'm', 'f')
       AND relation.relowner <> (SELECT oid FROM pg_roles WHERE rolname = current_user)
       AND NOT EXISTS (
         SELECT 1
           FROM pg_depend dependency
          WHERE dependency.classid = 'pg_class'::regclass
            AND dependency.objid = relation.oid
            AND dependency.deptype = 'e'
       )
  ) THEN
    RAISE EXCEPTION 'public contains a non-extension application relation not owned by climbing_migrator';
  END IF;
  IF EXISTS (
    SELECT 1
      FROM pg_proc procedure
      JOIN pg_namespace namespace ON namespace.oid = procedure.pronamespace
     WHERE namespace.nspname = 'public'
       AND procedure.prokind IN ('f', 'p')
       AND procedure.proowner <> (SELECT oid FROM pg_roles WHERE rolname = current_user)
       AND NOT EXISTS (
         SELECT 1
           FROM pg_depend dependency
          WHERE dependency.classid = 'pg_proc'::regclass
            AND dependency.objid = procedure.oid
            AND dependency.deptype = 'e'
       )
  ) THEN
    RAISE EXCEPTION 'public contains a non-extension application routine not owned by climbing_migrator';
  END IF;
END;
$$;

DO $$
DECLARE
  legacy_relation text;
BEGIN
  FOREACH legacy_relation IN ARRAY ARRAY[
    'areas', 'crags', 'sectors', 'walls', 'routes', 'pitches',
    'route_aliases', 'topo_images', 'route_topo_links', 'approaches',
    'parking_locations', 'access_notes', 'hazard_notes', 'source_citations'
  ]
  LOOP
    IF to_regclass(format('public.%I', legacy_relation)) IS NOT NULL THEN
      RAISE EXCEPTION 'Rockingest runtime refused legacy canonical relation public.%', legacy_relation;
    END IF;
  END LOOP;

  IF EXISTS (
    SELECT 1
      FROM information_schema.columns
     WHERE table_schema = 'public'
       AND table_name = 'review_decisions'
       AND column_name IN ('canonical_table', 'canonical_id')
  ) THEN
    RAISE EXCEPTION 'Rockingest runtime refused legacy canonical review pointers';
  END IF;

  IF NOT EXISTS (
    SELECT 1
      FROM pg_extension extension_record
      JOIN pg_namespace namespace ON namespace.oid = extension_record.extnamespace
     WHERE extension_record.extname = 'postgis'
       AND pg_get_userbyid(extension_record.extowner) = 'climbing'
       AND namespace.nspname = 'public'
  ) THEN
    RAISE EXCEPTION 'Rockingest historical migration chain requires the bootstrap-owned public PostGIS extension';
  END IF;

  IF NOT EXISTS (
    SELECT 1
      FROM pg_trigger trigger_record
      JOIN pg_proc function_record ON function_record.oid = trigger_record.tgfoid
      JOIN pg_namespace namespace ON namespace.oid = function_record.pronamespace
      JOIN pg_language language ON language.oid = function_record.prolang
     WHERE trigger_record.tgrelid = 'public.catalog_proposal_snapshots'::regclass
       AND trigger_record.tgname = 'catalog_proposal_snapshots_require_final_reviewer_submitter'
       AND trigger_record.tgenabled = 'O'
       AND trigger_record.tgtype = 7
       AND NOT trigger_record.tgisinternal
       AND function_record.proname = 'require_final_reviewer_catalog_submitter'
       AND namespace.nspname = 'public'
       AND language.lanname = 'plpgsql'
       AND NOT function_record.prosecdef
  ) THEN
    RAISE EXCEPTION 'Catalog Final Stamp submitter trigger is missing or invalid';
  END IF;
END;
$$;

BEGIN;

DO $$
DECLARE
  application_object record;
BEGIN
  FOR application_object IN
    SELECT namespace.nspname AS schema_name, relation.relname AS object_name, relation.relkind
      FROM pg_class relation
      JOIN pg_namespace namespace ON namespace.oid = relation.relnamespace
     WHERE namespace.nspname = 'public'
       AND relation.relowner = (SELECT oid FROM pg_roles WHERE rolname = current_user)
       AND relation.relkind IN ('r', 'p', 'S', 'v', 'm', 'f')
       AND NOT EXISTS (
         SELECT 1
           FROM pg_depend dependency
          WHERE dependency.classid = 'pg_class'::regclass
            AND dependency.objid = relation.oid
            AND dependency.deptype = 'e'
       )
     ORDER BY relation.relkind, relation.relname
  LOOP
    IF application_object.relkind = 'S' THEN
      EXECUTE format(
        'REVOKE ALL ON SEQUENCE %I.%I FROM climbing_runtime',
        application_object.schema_name,
        application_object.object_name
      );
      EXECUTE format(
        'GRANT USAGE, SELECT ON SEQUENCE %I.%I TO climbing_runtime',
        application_object.schema_name,
        application_object.object_name
      );
      EXECUTE format(
        'REVOKE ALL ON SEQUENCE %I.%I FROM climbing_api',
        application_object.schema_name,
        application_object.object_name
      );
      EXECUTE format(
        'GRANT USAGE, SELECT ON SEQUENCE %I.%I TO climbing_api',
        application_object.schema_name,
        application_object.object_name
      );
      EXECUTE format(
        'REVOKE ALL ON SEQUENCE %I.%I FROM climbing_backup',
        application_object.schema_name,
        application_object.object_name
      );
      EXECUTE format(
        'GRANT SELECT ON SEQUENCE %I.%I TO climbing_backup',
        application_object.schema_name,
        application_object.object_name
      );
      EXECUTE format(
        'REVOKE ALL ON SEQUENCE %I.%I FROM climbing_model_proxy',
        application_object.schema_name,
        application_object.object_name
      );
    ELSIF application_object.relkind IN ('v', 'm') THEN
      EXECUTE format(
        'REVOKE ALL ON TABLE %I.%I FROM climbing_runtime',
        application_object.schema_name,
        application_object.object_name
      );
      EXECUTE format(
        'GRANT SELECT ON TABLE %I.%I TO climbing_runtime',
        application_object.schema_name,
        application_object.object_name
      );
      EXECUTE format(
        'REVOKE ALL ON TABLE %I.%I FROM climbing_api',
        application_object.schema_name,
        application_object.object_name
      );
      EXECUTE format(
        'GRANT SELECT ON TABLE %I.%I TO climbing_api',
        application_object.schema_name,
        application_object.object_name
      );
      EXECUTE format(
        'REVOKE ALL ON TABLE %I.%I FROM climbing_backup',
        application_object.schema_name,
        application_object.object_name
      );
      EXECUTE format(
        'GRANT SELECT ON TABLE %I.%I TO climbing_backup',
        application_object.schema_name,
        application_object.object_name
      );
      EXECUTE format(
        'REVOKE ALL ON TABLE %I.%I FROM climbing_model_proxy',
        application_object.schema_name,
        application_object.object_name
      );
    ELSE
      EXECUTE format(
        'REVOKE ALL ON TABLE %I.%I FROM climbing_runtime',
        application_object.schema_name,
        application_object.object_name
      );
      EXECUTE format(
        'GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE %I.%I TO climbing_runtime',
        application_object.schema_name,
        application_object.object_name
      );
      EXECUTE format(
        'REVOKE ALL ON TABLE %I.%I FROM climbing_api',
        application_object.schema_name,
        application_object.object_name
      );
      EXECUTE format(
        'GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE %I.%I TO climbing_api',
        application_object.schema_name,
        application_object.object_name
      );
      EXECUTE format(
        'REVOKE ALL ON TABLE %I.%I FROM climbing_backup',
        application_object.schema_name,
        application_object.object_name
      );
      EXECUTE format(
        'GRANT SELECT ON TABLE %I.%I TO climbing_backup',
        application_object.schema_name,
        application_object.object_name
      );
      EXECUTE format(
        'REVOKE ALL ON TABLE %I.%I FROM climbing_model_proxy',
        application_object.schema_name,
        application_object.object_name
      );
    END IF;
  END LOOP;
END;
$$;

DO $$
DECLARE
  protected_relation text;
BEGIN
  FOREACH protected_relation IN ARRAY ARRAY[
    'public.schema_migrations',
    'public.schema_migration_adoptions'
  ]
  LOOP
    IF to_regclass(protected_relation) IS NOT NULL THEN
      EXECUTE format('REVOKE ALL ON TABLE %s FROM climbing_runtime', protected_relation);
      EXECUTE format('REVOKE ALL ON TABLE %s FROM climbing_api', protected_relation);
      EXECUTE format('REVOKE ALL ON TABLE %s FROM climbing_model_proxy', protected_relation);
    END IF;
  END LOOP;

  FOREACH protected_relation IN ARRAY ARRAY[
    'public.catalog_proposal_snapshots',
    'public.catalog_proposal_submission_receipts',
    'public.catalog_proposal_audit_events'
  ]
  LOOP
    IF to_regclass(protected_relation) IS NOT NULL THEN
      EXECUTE format('REVOKE ALL ON TABLE %s FROM climbing_runtime', protected_relation);
      EXECUTE format('GRANT SELECT ON TABLE %s TO climbing_runtime', protected_relation);
      EXECUTE format('REVOKE ALL ON TABLE %s FROM climbing_api', protected_relation);
      EXECUTE format('GRANT SELECT, INSERT ON TABLE %s TO climbing_api', protected_relation);
    END IF;
  END LOOP;

  IF to_regclass('public.model_credential_audit_events') IS NOT NULL THEN
    REVOKE ALL ON TABLE public.model_credential_audit_events FROM climbing_runtime;
    REVOKE ALL ON TABLE public.model_credential_audit_events FROM climbing_api;
    REVOKE INSERT (
      id, provider, credential_version_id, actor_user_id, actor_machine_principal, action,
      credential_fingerprint, occurred_at
    ) ON TABLE public.model_credential_audit_events FROM climbing_api;
    GRANT SELECT ON TABLE public.model_credential_audit_events TO climbing_api;
    GRANT INSERT (
      provider, credential_version_id, actor_user_id, actor_machine_principal,
      action, credential_fingerprint
    ) ON TABLE public.model_credential_audit_events TO climbing_api;
  END IF;

  IF to_regclass('public.codex_usage_cross_checks') IS NOT NULL THEN
    REVOKE ALL ON TABLE public.codex_usage_cross_checks FROM climbing_runtime;
    GRANT SELECT, INSERT ON TABLE public.codex_usage_cross_checks TO climbing_runtime;
    REVOKE ALL ON TABLE public.codex_usage_cross_checks FROM climbing_api;
    GRANT SELECT ON TABLE public.codex_usage_cross_checks TO climbing_api;
  END IF;

  IF to_regclass('public.deployment_receipts') IS NOT NULL THEN
    REVOKE ALL ON TABLE public.deployment_receipts FROM climbing_runtime;
    GRANT SELECT ON TABLE public.deployment_receipts TO climbing_runtime;
    REVOKE ALL ON TABLE public.deployment_receipts FROM climbing_api;
    GRANT SELECT ON TABLE public.deployment_receipts TO climbing_api;
  END IF;

  IF to_regclass('public.restore_rehearsal_receipts') IS NOT NULL THEN
    REVOKE ALL ON TABLE public.restore_rehearsal_receipts FROM climbing_runtime;
    GRANT SELECT ON TABLE public.restore_rehearsal_receipts TO climbing_runtime;
    REVOKE ALL ON TABLE public.restore_rehearsal_receipts FROM climbing_api;
    GRANT SELECT ON TABLE public.restore_rehearsal_receipts TO climbing_api;
    GRANT INSERT ON TABLE public.restore_rehearsal_receipts TO climbing_backup;
  END IF;

  IF to_regclass('public.heavy_job_attempts') IS NOT NULL THEN
    REVOKE ALL ON TABLE public.heavy_job_attempts FROM climbing_runtime;
    GRANT SELECT, INSERT ON TABLE public.heavy_job_attempts TO climbing_runtime;
    REVOKE ALL ON TABLE public.heavy_job_attempts FROM climbing_api;
    GRANT SELECT ON TABLE public.heavy_job_attempts TO climbing_api;
    GRANT INSERT ON TABLE public.heavy_job_attempts TO climbing_backup;
  END IF;

  IF to_regclass('public.backup_recovery_sets') IS NOT NULL THEN
    REVOKE ALL ON TABLE public.backup_recovery_sets FROM climbing_runtime;
    GRANT SELECT ON TABLE public.backup_recovery_sets TO climbing_runtime;
    REVOKE ALL ON TABLE public.backup_recovery_sets FROM climbing_api;
    GRANT SELECT ON TABLE public.backup_recovery_sets TO climbing_api;
    GRANT INSERT, UPDATE ON TABLE public.backup_recovery_sets TO climbing_backup;
  END IF;

  IF to_regclass('public.model_provider_state') IS NOT NULL THEN
    REVOKE ALL ON TABLE public.model_provider_state FROM climbing_runtime;
    REVOKE ALL ON TABLE public.model_provider_state FROM climbing_api;
    GRANT SELECT, UPDATE ON TABLE public.model_provider_state TO climbing_api;
    -- SELECT ... FOR UPDATE needs UPDATE on at least one column. The provider
    -- key is constrained to the single literal 'openai', so granting UPDATE
    -- only there permits the proxy's serialization lock without letting it
    -- unpause work, replace the active credential, or rewrite admin state.
    GRANT SELECT ON TABLE public.model_provider_state TO climbing_model_proxy;
    GRANT UPDATE (provider) ON TABLE public.model_provider_state TO climbing_model_proxy;
  END IF;
  IF to_regclass('public.model_credential_versions') IS NOT NULL THEN
    REVOKE ALL ON TABLE public.model_credential_versions FROM climbing_runtime;
    REVOKE ALL ON TABLE public.model_credential_versions FROM climbing_api;
    REVOKE INSERT (
      id, provider, version, ciphertext_envelope_json, recipient_key_fingerprint,
      credential_fingerprint, status, validation_status, validation_code,
      request_generation, created_by_user_id, created_by_machine_principal,
      created_at, validated_at,
      activated_at, revoked_at
    ) ON TABLE public.model_credential_versions FROM climbing_api;
    REVOKE UPDATE (
      id, provider, version, ciphertext_envelope_json, recipient_key_fingerprint,
      credential_fingerprint, status, validation_status, validation_code,
      request_generation, created_by_user_id, created_by_machine_principal,
      created_at, validated_at,
      activated_at, revoked_at
    ) ON TABLE public.model_credential_versions FROM climbing_api;
    GRANT SELECT ON TABLE public.model_credential_versions TO climbing_api;
    GRANT INSERT (
      provider, ciphertext_envelope_json, recipient_key_fingerprint,
      credential_fingerprint, status, validation_status,
      request_generation, created_by_user_id, created_by_machine_principal
    ) ON TABLE public.model_credential_versions TO climbing_api;
    GRANT UPDATE (
      status, validation_status, validation_code, validated_at, activated_at, revoked_at
    ) ON TABLE public.model_credential_versions TO climbing_api;
    GRANT SELECT ON TABLE public.model_credential_versions TO climbing_model_proxy;
  END IF;
  IF to_regclass('public.model_workload_assignments') IS NOT NULL THEN
    REVOKE ALL ON TABLE public.model_workload_assignments FROM climbing_runtime;
    GRANT SELECT ON TABLE public.model_workload_assignments TO climbing_runtime;
    REVOKE ALL ON TABLE public.model_workload_assignments FROM climbing_api;
    GRANT SELECT ON TABLE public.model_workload_assignments TO climbing_api;
    GRANT SELECT ON TABLE public.model_workload_assignments TO climbing_model_proxy;
  END IF;
  IF to_regclass('public.model_budget_ledgers') IS NOT NULL THEN
    REVOKE ALL ON TABLE public.model_budget_ledgers FROM climbing_runtime;
    REVOKE ALL ON TABLE public.model_budget_ledgers FROM climbing_api;
    REVOKE ALL ON TABLE public.model_budget_ledgers FROM climbing_model_proxy;
    REVOKE INSERT (
      period_kind, period_start, timezone, ceiling_micro_eur,
      reserved_micro_eur, spent_micro_eur, updated_at
    ) ON TABLE public.model_budget_ledgers FROM climbing_model_proxy;
    REVOKE UPDATE (
      period_kind, period_start, timezone, ceiling_micro_eur,
      reserved_micro_eur, spent_micro_eur, updated_at
    ) ON TABLE public.model_budget_ledgers FROM climbing_model_proxy;
    GRANT SELECT ON TABLE public.model_budget_ledgers TO climbing_api;
    GRANT SELECT ON TABLE public.model_budget_ledgers TO climbing_model_proxy;
    GRANT INSERT (
      period_kind, period_start, ceiling_micro_eur
    ) ON TABLE public.model_budget_ledgers TO climbing_model_proxy;
    GRANT UPDATE (
      reserved_micro_eur, spent_micro_eur, updated_at
    ) ON TABLE public.model_budget_ledgers TO climbing_model_proxy;
  END IF;
  IF to_regclass('public.model_usage_reservations') IS NOT NULL THEN
    REVOKE ALL ON TABLE public.model_usage_reservations FROM climbing_runtime;
    GRANT SELECT ON TABLE public.model_usage_reservations TO climbing_runtime;
    REVOKE ALL ON TABLE public.model_usage_reservations FROM climbing_api;
    REVOKE ALL ON TABLE public.model_usage_reservations FROM climbing_model_proxy;
    REVOKE INSERT (
      id, request_id, workload, run_id, model, response_id,
      credential_version_id, price_catalog_version, price_catalog_sha256,
      reserved_input_tokens, reserved_output_tokens, input_tokens,
      cached_input_tokens, cache_write_tokens, output_tokens, reasoning_tokens,
      reserved_cost_micro_eur, settled_cost_micro_eur, status, raw_usage_sha256,
      day_period_start, month_period_start, created_at, settled_at
    ) ON TABLE public.model_usage_reservations FROM climbing_model_proxy;
    REVOKE UPDATE (
      id, request_id, workload, run_id, model, response_id,
      credential_version_id, price_catalog_version, price_catalog_sha256,
      reserved_input_tokens, reserved_output_tokens, input_tokens,
      cached_input_tokens, cache_write_tokens, output_tokens, reasoning_tokens,
      reserved_cost_micro_eur, settled_cost_micro_eur, status, raw_usage_sha256,
      day_period_start, month_period_start, created_at, settled_at
    ) ON TABLE public.model_usage_reservations FROM climbing_model_proxy;
    GRANT SELECT ON TABLE public.model_usage_reservations TO climbing_api;
    GRANT SELECT ON TABLE public.model_usage_reservations TO climbing_model_proxy;
    GRANT INSERT (
      request_id, workload, run_id, model, credential_version_id,
      price_catalog_version, price_catalog_sha256, reserved_input_tokens,
      reserved_output_tokens, reserved_cost_micro_eur,
      day_period_start, month_period_start
    ) ON TABLE public.model_usage_reservations TO climbing_model_proxy;
    GRANT UPDATE (
      response_id, input_tokens, cached_input_tokens, cache_write_tokens,
      output_tokens, reasoning_tokens, settled_cost_micro_eur, status,
      raw_usage_sha256, settled_at
    ) ON TABLE public.model_usage_reservations TO climbing_model_proxy;
  END IF;
END;
$$;

DO $$
DECLARE
  application_routine record;
BEGIN
  FOR application_routine IN
    SELECT namespace.nspname AS schema_name,
           procedure.proname AS routine_name,
           procedure.prokind,
           pg_get_function_identity_arguments(procedure.oid) AS identity_arguments
      FROM pg_proc procedure
      JOIN pg_namespace namespace ON namespace.oid = procedure.pronamespace
     WHERE namespace.nspname = 'public'
       AND procedure.proowner = (SELECT oid FROM pg_roles WHERE rolname = current_user)
       AND procedure.prokind IN ('f', 'p')
       AND NOT EXISTS (
         SELECT 1
           FROM pg_depend dependency
          WHERE dependency.classid = 'pg_proc'::regclass
            AND dependency.objid = procedure.oid
            AND dependency.deptype = 'e'
       )
     ORDER BY procedure.proname, procedure.oid
  LOOP
    EXECUTE format(
      'REVOKE ALL PRIVILEGES ON %s %I.%I(%s) FROM PUBLIC, climbing_runtime, climbing_backup, climbing_api, climbing_model_proxy',
      CASE application_routine.prokind WHEN 'p' THEN 'PROCEDURE' ELSE 'FUNCTION' END,
      application_routine.schema_name,
      application_routine.routine_name,
      application_routine.identity_arguments
    );
  END LOOP;
END;
$$;

ALTER DEFAULT PRIVILEGES FOR ROLE climbing_migrator IN SCHEMA public
  REVOKE ALL ON TABLES FROM climbing_runtime;
ALTER DEFAULT PRIVILEGES FOR ROLE climbing_migrator IN SCHEMA public
  REVOKE ALL ON SEQUENCES FROM climbing_runtime;
ALTER DEFAULT PRIVILEGES FOR ROLE climbing_migrator IN SCHEMA public
  REVOKE ALL ON TABLES FROM climbing_backup;
ALTER DEFAULT PRIVILEGES FOR ROLE climbing_migrator IN SCHEMA public
  REVOKE ALL ON SEQUENCES FROM climbing_backup;
ALTER DEFAULT PRIVILEGES FOR ROLE climbing_migrator IN SCHEMA public
  REVOKE ALL ON TABLES FROM climbing_api;
ALTER DEFAULT PRIVILEGES FOR ROLE climbing_migrator IN SCHEMA public
  REVOKE ALL ON SEQUENCES FROM climbing_api;
ALTER DEFAULT PRIVILEGES FOR ROLE climbing_migrator IN SCHEMA public
  REVOKE ALL ON TABLES FROM climbing_model_proxy;
ALTER DEFAULT PRIVILEGES FOR ROLE climbing_migrator IN SCHEMA public
  REVOKE ALL ON SEQUENCES FROM climbing_model_proxy;
ALTER DEFAULT PRIVILEGES FOR ROLE climbing_migrator IN SCHEMA public
  REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;
ALTER DEFAULT PRIVILEGES FOR ROLE climbing_migrator IN SCHEMA public
  REVOKE ALL ON FUNCTIONS FROM climbing_runtime;
ALTER DEFAULT PRIVILEGES FOR ROLE climbing_migrator IN SCHEMA public
  REVOKE ALL ON FUNCTIONS FROM climbing_backup;
ALTER DEFAULT PRIVILEGES FOR ROLE climbing_migrator IN SCHEMA public
  REVOKE ALL ON FUNCTIONS FROM climbing_api;
ALTER DEFAULT PRIVILEGES FOR ROLE climbing_migrator IN SCHEMA public
  REVOKE ALL ON FUNCTIONS FROM climbing_model_proxy;

COMMIT;

DO $$
BEGIN
  IF EXISTS (
    SELECT 1
      FROM pg_proc procedure
      JOIN pg_namespace namespace ON namespace.oid = procedure.pronamespace
     WHERE namespace.nspname = 'public'
       AND procedure.proowner = (SELECT oid FROM pg_roles WHERE rolname = current_user)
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
    RAISE EXCEPTION 'Application routines retain unreviewed execution privileges';
  END IF;

  IF has_database_privilege('climbing_runtime', current_database(), 'CREATE')
     OR has_database_privilege('climbing_runtime', current_database(), 'TEMPORARY')
     OR has_schema_privilege('climbing_runtime', 'public', 'CREATE')
     OR NOT has_database_privilege('climbing_runtime', current_database(), 'CONNECT')
     OR NOT has_schema_privilege('climbing_runtime', 'public', 'USAGE')
     OR has_table_privilege('climbing_runtime', 'public.schema_migrations', 'SELECT')
     OR has_table_privilege('climbing_runtime', 'public.schema_migrations', 'INSERT')
     OR has_table_privilege('climbing_runtime', 'public.schema_migrations', 'UPDATE')
     OR has_table_privilege('climbing_runtime', 'public.schema_migrations', 'DELETE')
     OR has_table_privilege('climbing_runtime', 'public.schema_migrations', 'TRUNCATE') THEN
    RAISE EXCEPTION 'climbing_runtime retained administrative or migration-ledger authority';
  END IF;

  IF has_database_privilege('climbing_backup', current_database(), 'CREATE')
     OR has_database_privilege('climbing_backup', current_database(), 'TEMPORARY')
     OR has_schema_privilege('climbing_backup', 'public', 'CREATE')
     OR NOT has_database_privilege('climbing_backup', current_database(), 'CONNECT')
     OR NOT has_schema_privilege('climbing_backup', 'public', 'USAGE')
     OR NOT has_table_privilege('climbing_backup', 'public.schema_migrations', 'SELECT')
     OR has_table_privilege('climbing_backup', 'public.schema_migrations', 'INSERT')
     OR has_table_privilege('climbing_backup', 'public.schema_migrations', 'UPDATE')
     OR has_table_privilege('climbing_backup', 'public.schema_migrations', 'DELETE')
     OR has_table_privilege('climbing_backup', 'public.schema_migrations', 'TRUNCATE') THEN
    RAISE EXCEPTION 'climbing_backup retained excessive authority or cannot read the migration ledger';
  END IF;

  IF has_database_privilege('climbing_api', current_database(), 'CREATE')
     OR has_database_privilege('climbing_api', current_database(), 'TEMPORARY')
     OR has_schema_privilege('climbing_api', 'public', 'CREATE')
     OR NOT has_database_privilege('climbing_api', current_database(), 'CONNECT')
     OR NOT has_schema_privilege('climbing_api', 'public', 'USAGE')
     OR has_table_privilege('climbing_api', 'public.schema_migrations', 'SELECT')
     OR has_table_privilege('climbing_api', 'public.schema_migrations', 'INSERT')
     OR has_table_privilege('climbing_api', 'public.schema_migrations', 'UPDATE')
     OR has_table_privilege('climbing_api', 'public.schema_migrations', 'DELETE')
     OR has_table_privilege('climbing_api', 'public.schema_migrations', 'TRUNCATE') THEN
    RAISE EXCEPTION 'climbing_api retained administrative or migration-ledger authority';
  END IF;

  IF has_database_privilege('climbing_model_proxy', current_database(), 'CREATE')
     OR has_database_privilege('climbing_model_proxy', current_database(), 'TEMPORARY')
     OR has_schema_privilege('climbing_model_proxy', 'public', 'CREATE')
     OR NOT has_database_privilege('climbing_model_proxy', current_database(), 'CONNECT')
     OR NOT has_schema_privilege('climbing_model_proxy', 'public', 'USAGE')
     OR has_table_privilege('climbing_model_proxy', 'public.schema_migrations', 'SELECT')
     OR has_table_privilege('climbing_model_proxy', 'public.schema_migrations', 'INSERT')
     OR has_table_privilege('climbing_model_proxy', 'public.schema_migrations', 'UPDATE')
     OR has_table_privilege('climbing_model_proxy', 'public.schema_migrations', 'DELETE')
     OR has_table_privilege('climbing_model_proxy', 'public.schema_migrations', 'TRUNCATE') THEN
    RAISE EXCEPTION 'climbing_model_proxy retained administrative or migration-ledger authority';
  END IF;

  IF to_regclass('public.backup_recovery_sets') IS NOT NULL
     AND (
       NOT has_table_privilege('climbing_backup', 'public.backup_recovery_sets', 'SELECT')
       OR NOT has_table_privilege('climbing_backup', 'public.backup_recovery_sets', 'INSERT')
       OR NOT has_table_privilege('climbing_backup', 'public.backup_recovery_sets', 'UPDATE')
       OR has_table_privilege('climbing_backup', 'public.backup_recovery_sets', 'DELETE')
       OR has_table_privilege('climbing_backup', 'public.backup_recovery_sets', 'TRUNCATE')
     ) THEN
    RAISE EXCEPTION 'backup recovery-set privileges are invalid';
  END IF;

  IF to_regclass('public.catalog_proposal_snapshots') IS NOT NULL
     AND (
       NOT has_table_privilege('climbing_runtime', 'public.catalog_proposal_snapshots', 'SELECT')
       OR has_table_privilege('climbing_runtime', 'public.catalog_proposal_snapshots', 'INSERT')
       OR has_table_privilege('climbing_runtime', 'public.catalog_proposal_snapshots', 'UPDATE')
       OR has_table_privilege('climbing_runtime', 'public.catalog_proposal_snapshots', 'DELETE')
       OR has_table_privilege('climbing_runtime', 'public.catalog_proposal_snapshots', 'TRUNCATE')
       OR NOT has_table_privilege('climbing_api', 'public.catalog_proposal_snapshots', 'SELECT')
       OR NOT has_table_privilege('climbing_api', 'public.catalog_proposal_snapshots', 'INSERT')
       OR has_table_privilege('climbing_api', 'public.catalog_proposal_snapshots', 'UPDATE')
       OR has_table_privilege('climbing_api', 'public.catalog_proposal_snapshots', 'DELETE')
       OR has_table_privilege('climbing_api', 'public.catalog_proposal_snapshots', 'TRUNCATE')
     ) THEN
    RAISE EXCEPTION 'Catalog proposal snapshots have an invalid API/runtime privilege set';
  END IF;


  IF to_regclass('public.model_credential_audit_events') IS NOT NULL
     AND (
       has_table_privilege('climbing_runtime', 'public.model_credential_audit_events', 'SELECT')
       OR has_table_privilege('climbing_runtime', 'public.model_credential_audit_events', 'INSERT')
       OR has_table_privilege('climbing_runtime', 'public.model_credential_audit_events', 'UPDATE')
       OR has_table_privilege('climbing_runtime', 'public.model_credential_audit_events', 'DELETE')
       OR has_table_privilege('climbing_runtime', 'public.model_credential_audit_events', 'TRUNCATE')
       OR NOT has_table_privilege('climbing_api', 'public.model_credential_audit_events', 'SELECT')
       OR has_table_privilege('climbing_api', 'public.model_credential_audit_events', 'INSERT')
       OR has_table_privilege('climbing_api', 'public.model_credential_audit_events', 'UPDATE')
       OR has_table_privilege('climbing_api', 'public.model_credential_audit_events', 'DELETE')
       OR has_table_privilege('climbing_api', 'public.model_credential_audit_events', 'TRUNCATE')
       OR NOT has_column_privilege(
         'climbing_api', 'public.model_credential_audit_events', 'provider', 'INSERT'
       )
       OR NOT has_column_privilege(
         'climbing_api', 'public.model_credential_audit_events', 'credential_version_id', 'INSERT'
       )
       OR NOT has_column_privilege(
         'climbing_api', 'public.model_credential_audit_events', 'actor_user_id', 'INSERT'
       )
       OR NOT has_column_privilege(
         'climbing_api', 'public.model_credential_audit_events', 'actor_machine_principal', 'INSERT'
       )
       OR NOT has_column_privilege(
         'climbing_api', 'public.model_credential_audit_events', 'action', 'INSERT'
       )
       OR NOT has_column_privilege(
         'climbing_api', 'public.model_credential_audit_events', 'credential_fingerprint', 'INSERT'
       )
       OR has_column_privilege(
         'climbing_api', 'public.model_credential_audit_events', 'id', 'INSERT'
       )
       OR has_column_privilege(
         'climbing_api', 'public.model_credential_audit_events', 'occurred_at', 'INSERT'
       )
     ) THEN
    RAISE EXCEPTION 'Model credential audit events have an invalid API/runtime privilege set';
  END IF;

  IF to_regclass('public.model_credential_versions') IS NOT NULL
     AND (
       has_table_privilege('climbing_runtime', 'public.model_credential_versions', 'SELECT')
       OR has_table_privilege('climbing_runtime', 'public.model_credential_versions', 'INSERT')
       OR has_table_privilege('climbing_runtime', 'public.model_credential_versions', 'UPDATE')
       OR has_table_privilege('climbing_runtime', 'public.model_credential_versions', 'DELETE')
       OR has_table_privilege('climbing_runtime', 'public.model_credential_versions', 'TRUNCATE')
       OR NOT has_table_privilege('climbing_api', 'public.model_credential_versions', 'SELECT')
       OR has_table_privilege('climbing_api', 'public.model_credential_versions', 'INSERT')
       OR has_table_privilege('climbing_api', 'public.model_credential_versions', 'UPDATE')
       OR has_table_privilege('climbing_api', 'public.model_credential_versions', 'DELETE')
       OR has_table_privilege('climbing_api', 'public.model_credential_versions', 'TRUNCATE')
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
         'climbing_api', 'public.model_credential_versions', 'status', 'INSERT'
       )
       OR NOT has_column_privilege(
         'climbing_api', 'public.model_credential_versions', 'validation_status', 'INSERT'
       )
       OR NOT has_column_privilege(
         'climbing_api', 'public.model_credential_versions', 'request_generation', 'INSERT'
       )
       OR NOT has_column_privilege(
         'climbing_api', 'public.model_credential_versions', 'created_by_user_id', 'INSERT'
       )
       OR NOT has_column_privilege(
         'climbing_api', 'public.model_credential_versions', 'created_by_machine_principal', 'INSERT'
       )
       OR has_column_privilege(
         'climbing_api', 'public.model_credential_versions', 'id', 'INSERT'
       )
       OR has_column_privilege(
         'climbing_api', 'public.model_credential_versions', 'version', 'INSERT'
       )
       OR has_column_privilege(
         'climbing_api', 'public.model_credential_versions', 'validation_code', 'INSERT'
       )
       OR has_column_privilege(
         'climbing_api', 'public.model_credential_versions', 'created_at', 'INSERT'
       )
       OR has_column_privilege(
         'climbing_api', 'public.model_credential_versions', 'validated_at', 'INSERT'
       )
       OR has_column_privilege(
         'climbing_api', 'public.model_credential_versions', 'activated_at', 'INSERT'
       )
       OR has_column_privilege(
         'climbing_api', 'public.model_credential_versions', 'revoked_at', 'INSERT'
       )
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
         'climbing_api', 'public.model_credential_versions', 'request_generation', 'UPDATE'
       )
       OR has_column_privilege(
         'climbing_api', 'public.model_credential_versions', 'created_by_user_id', 'UPDATE'
       )
       OR has_column_privilege(
         'climbing_api', 'public.model_credential_versions', 'created_by_machine_principal', 'UPDATE'
       )
       OR NOT has_table_privilege(
         'climbing_model_proxy', 'public.model_credential_versions', 'SELECT'
       )
       OR has_table_privilege(
         'climbing_model_proxy', 'public.model_credential_versions', 'INSERT'
       )
       OR has_table_privilege(
         'climbing_model_proxy', 'public.model_credential_versions', 'UPDATE'
       )
       OR has_table_privilege(
         'climbing_model_proxy', 'public.model_credential_versions', 'DELETE'
       )
       OR has_table_privilege(
         'climbing_model_proxy', 'public.model_credential_versions', 'TRUNCATE'
       )
     ) THEN
    RAISE EXCEPTION 'Model credential versions expose immutable ciphertext or excessive authority';
  END IF;

  IF to_regclass('public.model_provider_state') IS NOT NULL
     AND (
       NOT has_table_privilege('climbing_api', 'public.model_provider_state', 'SELECT')
       OR NOT has_table_privilege('climbing_api', 'public.model_provider_state', 'UPDATE')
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
         'climbing_model_proxy', 'public.model_provider_state',
         'active_credential_version_id', 'UPDATE'
       )
       OR has_column_privilege(
         'climbing_model_proxy', 'public.model_provider_state', 'mutation_generation', 'UPDATE'
       )
       OR has_column_privilege(
         'climbing_model_proxy', 'public.model_provider_state', 'updated_at', 'UPDATE'
       )
       OR has_table_privilege('climbing_model_proxy', 'public.model_provider_state', 'INSERT')
       OR has_table_privilege('climbing_model_proxy', 'public.model_provider_state', 'DELETE')
       OR has_table_privilege('climbing_model_proxy', 'public.model_provider_state', 'TRUNCATE')
     ) THEN
    RAISE EXCEPTION 'Model provider state privileges do not isolate admin mutations from the proxy';
  END IF;

  IF to_regclass('public.model_budget_ledgers') IS NOT NULL
     AND (
       has_table_privilege('climbing_runtime', 'public.model_budget_ledgers', 'SELECT')
       OR has_table_privilege('climbing_runtime', 'public.model_budget_ledgers', 'INSERT')
       OR has_table_privilege('climbing_runtime', 'public.model_budget_ledgers', 'UPDATE')
       OR has_table_privilege('climbing_runtime', 'public.model_budget_ledgers', 'DELETE')
       OR has_table_privilege('climbing_runtime', 'public.model_budget_ledgers', 'TRUNCATE')
       OR NOT has_table_privilege('climbing_api', 'public.model_budget_ledgers', 'SELECT')
       OR has_table_privilege('climbing_api', 'public.model_budget_ledgers', 'INSERT')
       OR has_table_privilege('climbing_api', 'public.model_budget_ledgers', 'UPDATE')
       OR has_table_privilege('climbing_api', 'public.model_budget_ledgers', 'DELETE')
       OR has_table_privilege('climbing_api', 'public.model_budget_ledgers', 'TRUNCATE')
       OR NOT has_table_privilege('climbing_model_proxy', 'public.model_budget_ledgers', 'SELECT')
       OR has_table_privilege('climbing_model_proxy', 'public.model_budget_ledgers', 'INSERT')
       OR has_table_privilege('climbing_model_proxy', 'public.model_budget_ledgers', 'UPDATE')
       OR has_table_privilege('climbing_model_proxy', 'public.model_budget_ledgers', 'DELETE')
       OR has_table_privilege('climbing_model_proxy', 'public.model_budget_ledgers', 'TRUNCATE')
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
     ) THEN
    RAISE EXCEPTION 'Model budget ledger privileges do not isolate the proxy';
  END IF;

  IF to_regclass('public.model_usage_reservations') IS NOT NULL
     AND (
       NOT has_table_privilege('climbing_runtime', 'public.model_usage_reservations', 'SELECT')
       OR has_table_privilege('climbing_runtime', 'public.model_usage_reservations', 'INSERT')
       OR has_table_privilege('climbing_runtime', 'public.model_usage_reservations', 'UPDATE')
       OR has_table_privilege('climbing_runtime', 'public.model_usage_reservations', 'DELETE')
       OR has_table_privilege('climbing_runtime', 'public.model_usage_reservations', 'TRUNCATE')
       OR NOT has_table_privilege('climbing_api', 'public.model_usage_reservations', 'SELECT')
       OR has_table_privilege('climbing_api', 'public.model_usage_reservations', 'INSERT')
       OR has_table_privilege('climbing_api', 'public.model_usage_reservations', 'UPDATE')
       OR has_table_privilege('climbing_api', 'public.model_usage_reservations', 'DELETE')
       OR has_table_privilege('climbing_api', 'public.model_usage_reservations', 'TRUNCATE')
       OR NOT has_table_privilege('climbing_model_proxy', 'public.model_usage_reservations', 'SELECT')
       OR has_table_privilege('climbing_model_proxy', 'public.model_usage_reservations', 'INSERT')
       OR has_table_privilege('climbing_model_proxy', 'public.model_usage_reservations', 'UPDATE')
       OR has_table_privilege('climbing_model_proxy', 'public.model_usage_reservations', 'DELETE')
       OR has_table_privilege('climbing_model_proxy', 'public.model_usage_reservations', 'TRUNCATE')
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
     ) THEN
    RAISE EXCEPTION 'Model usage privileges do not isolate metering from workers and the API';
  END IF;

  IF to_regclass('public.deployment_receipts') IS NOT NULL
     AND (
       NOT has_table_privilege('climbing_runtime', 'public.deployment_receipts', 'SELECT')
       OR has_table_privilege('climbing_runtime', 'public.deployment_receipts', 'INSERT')
       OR has_table_privilege('climbing_runtime', 'public.deployment_receipts', 'UPDATE')
       OR has_table_privilege('climbing_runtime', 'public.deployment_receipts', 'DELETE')
       OR has_table_privilege('climbing_runtime', 'public.deployment_receipts', 'TRUNCATE')
       OR has_table_privilege('climbing_api', 'public.deployment_receipts', 'INSERT')
       OR has_table_privilege('climbing_api', 'public.deployment_receipts', 'UPDATE')
       OR has_table_privilege('climbing_api', 'public.deployment_receipts', 'DELETE')
       OR has_table_privilege('climbing_api', 'public.deployment_receipts', 'TRUNCATE')
     ) THEN
    RAISE EXCEPTION 'Deployment receipts can be forged by an application role';
  END IF;
END;
$$;
