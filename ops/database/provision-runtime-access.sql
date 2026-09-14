DO $$
DECLARE
  role_name text;
  attributes record;
BEGIN
  IF current_database() <> 'climbing_guide_ingest' THEN
    RAISE EXCEPTION 'runtime access must be reconciled only in climbing_guide_ingest';
  END IF;
  IF current_user <> 'climbing_migrator' THEN
    RAISE EXCEPTION 'runtime access must be reconciled by climbing_migrator';
  END IF;

  FOREACH role_name IN ARRAY ARRAY['climbing_runtime', 'climbing_backup', 'climbing_api']
  LOOP
    SELECT rolcanlogin, rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls
      INTO attributes
      FROM pg_roles
     WHERE rolname = role_name;
    IF NOT FOUND
       OR NOT attributes.rolcanlogin
       OR attributes.rolsuper
       OR attributes.rolcreatedb
       OR attributes.rolcreaterole
       OR attributes.rolreplication
       OR attributes.rolbypassrls THEN
      RAISE EXCEPTION '% is absent or overprivileged', role_name;
    END IF;
    IF NOT has_database_privilege(role_name, current_database(), 'CONNECT')
       OR has_database_privilege(role_name, current_database(), 'CREATE')
       OR has_database_privilege(role_name, current_database(), 'TEMPORARY')
       OR NOT has_schema_privilege(role_name, 'public', 'USAGE')
       OR has_schema_privilege(role_name, 'public', 'CREATE') THEN
      RAISE EXCEPTION '% database or schema privileges have drifted', role_name;
    END IF;
  END LOOP;

  IF current_setting('rockingest.cutover_phase') IN ('api_control_retirement', 'local_parser_releases')
     AND EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'climbing_model_proxy') THEN
    RAISE EXCEPTION 'retired climbing_model_proxy role still exists';
  END IF;

  IF EXISTS (
    SELECT 1
      FROM pg_database database_record
      CROSS JOIN LATERAL aclexplode(COALESCE(
        database_record.datacl,
        acldefault('d', database_record.datdba)
      )) acl
     WHERE database_record.datname = current_database()
       AND acl.grantee = 0
       AND acl.privilege_type IN ('CONNECT', 'CREATE', 'TEMPORARY')
  ) OR EXISTS (
    SELECT 1
      FROM pg_namespace namespace
      CROSS JOIN LATERAL aclexplode(COALESCE(
        namespace.nspacl,
        acldefault('n', namespace.nspowner)
      )) acl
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
         SELECT 1 FROM pg_depend dependency
          WHERE dependency.classid = 'pg_class'::regclass
            AND dependency.objid = relation.oid
            AND dependency.deptype = 'e'
       )
  ) THEN
    RAISE EXCEPTION 'public contains a non-extension application relation not owned by climbing_migrator';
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
    SELECT 1 FROM information_schema.columns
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
         SELECT 1 FROM pg_depend dependency
          WHERE dependency.classid = 'pg_class'::regclass
            AND dependency.objid = relation.oid
            AND dependency.deptype = 'e'
       )
     ORDER BY relation.relkind, relation.relname
  LOOP
    IF application_object.relkind = 'S' THEN
      EXECUTE format('REVOKE ALL ON SEQUENCE %I.%I FROM climbing_runtime, climbing_api, climbing_backup',
        application_object.schema_name, application_object.object_name);
      EXECUTE format('GRANT USAGE, SELECT ON SEQUENCE %I.%I TO climbing_runtime, climbing_api',
        application_object.schema_name, application_object.object_name);
      EXECUTE format('GRANT SELECT ON SEQUENCE %I.%I TO climbing_backup',
        application_object.schema_name, application_object.object_name);
    ELSIF application_object.relkind IN ('v', 'm') THEN
      EXECUTE format('REVOKE ALL ON TABLE %I.%I FROM climbing_runtime, climbing_api, climbing_backup',
        application_object.schema_name, application_object.object_name);
      EXECUTE format('GRANT SELECT ON TABLE %I.%I TO climbing_runtime, climbing_api, climbing_backup',
        application_object.schema_name, application_object.object_name);
    ELSE
      EXECUTE format('REVOKE ALL ON TABLE %I.%I FROM climbing_runtime, climbing_api, climbing_backup',
        application_object.schema_name, application_object.object_name);
      EXECUTE format('GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE %I.%I TO climbing_runtime, climbing_api',
        application_object.schema_name, application_object.object_name);
      EXECUTE format('GRANT SELECT ON TABLE %I.%I TO climbing_backup',
        application_object.schema_name, application_object.object_name);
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
      EXECUTE format('REVOKE ALL ON TABLE %s FROM climbing_runtime, climbing_api', protected_relation);
      EXECUTE format('REVOKE ALL ON TABLE %s FROM climbing_backup', protected_relation);
      EXECUTE format('GRANT SELECT ON TABLE %s TO climbing_backup', protected_relation);
    END IF;
  END LOOP;

  FOREACH protected_relation IN ARRAY ARRAY[
    'public.catalog_proposal_snapshots',
    'public.catalog_proposal_submission_receipts',
    'public.catalog_proposal_audit_events'
  ]
  LOOP
    IF to_regclass(protected_relation) IS NOT NULL THEN
      EXECUTE format('REVOKE ALL ON TABLE %s FROM climbing_runtime, climbing_api', protected_relation);
      EXECUTE format('GRANT SELECT ON TABLE %s TO climbing_runtime', protected_relation);
      EXECUTE format('GRANT SELECT, INSERT ON TABLE %s TO climbing_api', protected_relation);
    END IF;
  END LOOP;

  IF to_regclass('public.workspace_audit_events') IS NOT NULL THEN
    REVOKE ALL ON TABLE public.workspace_audit_events FROM climbing_runtime, climbing_api;
    GRANT SELECT, INSERT ON TABLE public.workspace_audit_events TO climbing_api;
  END IF;

  IF to_regclass('public.codex_runtime_events') IS NOT NULL THEN
    REVOKE ALL ON TABLE public.codex_runtime_events FROM climbing_runtime, climbing_api;
    GRANT SELECT, INSERT ON TABLE public.codex_runtime_events TO climbing_runtime;
    GRANT SELECT ON TABLE public.codex_runtime_events TO climbing_api;
  END IF;

  IF to_regclass('public.codex_jobs') IS NOT NULL THEN
    REVOKE ALL ON TABLE public.codex_jobs FROM climbing_runtime, climbing_api;
    GRANT SELECT, INSERT, UPDATE ON TABLE public.codex_jobs TO climbing_runtime;
    GRANT SELECT, INSERT ON TABLE public.codex_jobs TO climbing_api;
  END IF;

  -- During the additive subscription phase these relations remain only so the
  -- preceding release can still be restored. Current runtime/API identities
  -- must not regain provider-control or metering authority from the generic
  -- table grants above; backup retains read access until migration 028 drops
  -- the relations.
  FOREACH protected_relation IN ARRAY ARRAY[
    'public.model_provider_state',
    'public.model_credential_versions',
    'public.model_credential_audit_events',
    'public.model_workload_assignments',
    'public.model_budget_ledgers',
    'public.model_usage_reservations',
    'public.codex_usage_cross_checks',
    'public.llm_usage_events'
  ]
  LOOP
    IF to_regclass(protected_relation) IS NOT NULL THEN
      EXECUTE format('REVOKE ALL ON TABLE %s FROM climbing_runtime, climbing_api',
        protected_relation);
    END IF;
  END LOOP;

  IF to_regclass('public.parser_release_rollbacks') IS NOT NULL THEN
    REVOKE ALL ON TABLE public.parser_release_rollbacks FROM climbing_runtime, climbing_api;
    GRANT SELECT ON TABLE public.parser_release_rollbacks TO climbing_runtime, climbing_api;
    GRANT INSERT (patch_run_id) ON TABLE public.parser_release_rollbacks TO climbing_api;
  END IF;

  IF to_regclass('public.deployment_receipts') IS NOT NULL THEN
    REVOKE ALL ON TABLE public.deployment_receipts FROM climbing_runtime, climbing_api;
    GRANT SELECT ON TABLE public.deployment_receipts TO climbing_runtime, climbing_api;
  END IF;

  IF to_regclass('public.restore_rehearsal_receipts') IS NOT NULL THEN
    REVOKE ALL ON TABLE public.restore_rehearsal_receipts FROM climbing_runtime, climbing_api;
    GRANT SELECT ON TABLE public.restore_rehearsal_receipts TO climbing_runtime, climbing_api;
    GRANT INSERT ON TABLE public.restore_rehearsal_receipts TO climbing_backup;
  END IF;

  IF to_regclass('public.heavy_job_attempts') IS NOT NULL THEN
    REVOKE ALL ON TABLE public.heavy_job_attempts FROM climbing_runtime, climbing_api;
    GRANT SELECT, INSERT ON TABLE public.heavy_job_attempts TO climbing_runtime;
    GRANT SELECT ON TABLE public.heavy_job_attempts TO climbing_api;
    GRANT INSERT ON TABLE public.heavy_job_attempts TO climbing_backup;
  END IF;

  IF to_regclass('public.backup_recovery_sets') IS NOT NULL THEN
    REVOKE ALL ON TABLE public.backup_recovery_sets FROM climbing_runtime, climbing_api;
    GRANT SELECT ON TABLE public.backup_recovery_sets TO climbing_runtime, climbing_api;
    GRANT INSERT, UPDATE ON TABLE public.backup_recovery_sets TO climbing_backup;
  END IF;

  FOREACH protected_relation IN ARRAY ARRAY[
    'public.source_documents',
    'public.source_pages',
    'public.source_images',
    'public.extraction_artifacts',
    'public.web_snapshots',
    'public.web_snapshot_pages',
    'public.web_snapshot_assets'
  ]
  LOOP
    IF to_regclass(protected_relation) IS NOT NULL THEN
      EXECUTE format('REVOKE DELETE, TRUNCATE ON TABLE %s FROM climbing_runtime, climbing_api', protected_relation);
    END IF;
  END LOOP;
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
         SELECT 1 FROM pg_depend dependency
          WHERE dependency.classid = 'pg_proc'::regclass
            AND dependency.objid = procedure.oid
            AND dependency.deptype = 'e'
       )
     ORDER BY procedure.proname, procedure.oid
  LOOP
    EXECUTE format(
      'REVOKE ALL PRIVILEGES ON %s %I.%I(%s) FROM PUBLIC, climbing_runtime, climbing_backup, climbing_api',
      CASE application_routine.prokind WHEN 'p' THEN 'PROCEDURE' ELSE 'FUNCTION' END,
      application_routine.schema_name,
      application_routine.routine_name,
      application_routine.identity_arguments
    );
  END LOOP;
END;
$$;

ALTER DEFAULT PRIVILEGES FOR ROLE climbing_migrator IN SCHEMA public
  REVOKE ALL ON TABLES FROM climbing_runtime, climbing_backup, climbing_api;
ALTER DEFAULT PRIVILEGES FOR ROLE climbing_migrator IN SCHEMA public
  REVOKE ALL ON SEQUENCES FROM climbing_runtime, climbing_backup, climbing_api;
ALTER DEFAULT PRIVILEGES FOR ROLE climbing_migrator IN SCHEMA public
  REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;
ALTER DEFAULT PRIVILEGES FOR ROLE climbing_migrator IN SCHEMA public
  REVOKE ALL ON FUNCTIONS FROM climbing_runtime, climbing_backup, climbing_api;

COMMIT;

DO $$
DECLARE
  role_name text;
  retired_control_relation text;
BEGIN
  FOREACH role_name IN ARRAY ARRAY['climbing_runtime', 'climbing_backup', 'climbing_api']
  LOOP
    IF has_database_privilege(role_name, current_database(), 'CREATE')
       OR has_database_privilege(role_name, current_database(), 'TEMPORARY')
       OR has_schema_privilege(role_name, 'public', 'CREATE')
       OR NOT has_database_privilege(role_name, current_database(), 'CONNECT')
       OR NOT has_schema_privilege(role_name, 'public', 'USAGE') THEN
      RAISE EXCEPTION '% retained invalid database or schema authority', role_name;
    END IF;
  END LOOP;

  IF has_table_privilege('climbing_runtime', 'public.schema_migrations', 'SELECT')
     OR has_table_privilege('climbing_api', 'public.schema_migrations', 'SELECT')
     OR NOT has_table_privilege('climbing_backup', 'public.schema_migrations', 'SELECT') THEN
    RAISE EXCEPTION 'migration-ledger privileges are invalid';
  END IF;

  IF to_regclass('public.workspace_audit_events') IS NOT NULL
     AND (
       NOT has_table_privilege('climbing_api', 'public.workspace_audit_events', 'SELECT')
       OR NOT has_table_privilege('climbing_api', 'public.workspace_audit_events', 'INSERT')
       OR has_table_privilege('climbing_api', 'public.workspace_audit_events', 'UPDATE')
       OR has_table_privilege('climbing_api', 'public.workspace_audit_events', 'DELETE')
     ) THEN
    RAISE EXCEPTION 'workspace audit privileges are invalid';
  END IF;

  IF to_regclass('public.codex_runtime_events') IS NOT NULL
     AND (
       NOT has_table_privilege('climbing_runtime', 'public.codex_runtime_events', 'INSERT')
       OR has_table_privilege('climbing_runtime', 'public.codex_runtime_events', 'UPDATE')
       OR has_table_privilege('climbing_runtime', 'public.codex_runtime_events', 'DELETE')
       OR NOT has_table_privilege('climbing_api', 'public.codex_runtime_events', 'SELECT')
       OR has_table_privilege('climbing_api', 'public.codex_runtime_events', 'INSERT')
     ) THEN
    RAISE EXCEPTION 'Codex runtime-event privileges are invalid';
  END IF;

  IF to_regclass('public.codex_jobs') IS NOT NULL
     AND (
       NOT has_table_privilege('climbing_runtime', 'public.codex_jobs', 'SELECT')
       OR NOT has_table_privilege('climbing_runtime', 'public.codex_jobs', 'INSERT')
       OR NOT has_table_privilege('climbing_runtime', 'public.codex_jobs', 'UPDATE')
       OR has_table_privilege('climbing_runtime', 'public.codex_jobs', 'DELETE')
       OR NOT has_table_privilege('climbing_api', 'public.codex_jobs', 'SELECT')
       OR NOT has_table_privilege('climbing_api', 'public.codex_jobs', 'INSERT')
       OR has_table_privilege('climbing_api', 'public.codex_jobs', 'UPDATE')
     ) THEN
    RAISE EXCEPTION 'Codex job privileges are invalid';
  END IF;

  FOREACH retired_control_relation IN ARRAY ARRAY[
    'public.model_provider_state',
    'public.model_credential_versions',
    'public.model_credential_audit_events',
    'public.model_workload_assignments',
    'public.model_budget_ledgers',
    'public.model_usage_reservations',
    'public.codex_usage_cross_checks',
    'public.llm_usage_events'
  ]
  LOOP
    IF to_regclass(retired_control_relation) IS NOT NULL
       AND (
         has_table_privilege('climbing_runtime', retired_control_relation, 'SELECT')
         OR has_table_privilege('climbing_api', retired_control_relation, 'SELECT')
       ) THEN
      RAISE EXCEPTION 'current runtime identities retain retired API-control access to %',
        retired_control_relation;
    END IF;
  END LOOP;

  IF EXISTS (
    SELECT 1
      FROM pg_proc procedure
      JOIN pg_namespace namespace ON namespace.oid = procedure.pronamespace
     WHERE namespace.nspname = 'public'
       AND procedure.proowner = (SELECT oid FROM pg_roles WHERE rolname = current_user)
       AND procedure.prokind IN ('f', 'p')
       AND (
         has_function_privilege('climbing_runtime', procedure.oid, 'EXECUTE')
         OR has_function_privilege('climbing_backup', procedure.oid, 'EXECUTE')
         OR has_function_privilege('climbing_api', procedure.oid, 'EXECUTE')
       )
  ) THEN
    RAISE EXCEPTION 'Application routines retain unreviewed execution privileges';
  END IF;
END;
$$;
