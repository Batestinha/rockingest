DO $$
DECLARE
  runtime_attributes record;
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
      EXECUTE format('GRANT SELECT, INSERT ON TABLE %s TO climbing_runtime', protected_relation);
    END IF;
  END LOOP;
END;
$$;

ALTER DEFAULT PRIVILEGES FOR ROLE climbing_migrator IN SCHEMA public
  REVOKE ALL ON TABLES FROM climbing_runtime;
ALTER DEFAULT PRIVILEGES FOR ROLE climbing_migrator IN SCHEMA public
  REVOKE ALL ON SEQUENCES FROM climbing_runtime;
ALTER DEFAULT PRIVILEGES FOR ROLE climbing_migrator IN SCHEMA public
  REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;
ALTER DEFAULT PRIVILEGES FOR ROLE climbing_migrator IN SCHEMA public
  REVOKE ALL ON FUNCTIONS FROM climbing_runtime;

COMMIT;

DO $$
BEGIN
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

  IF to_regclass('public.catalog_proposal_snapshots') IS NOT NULL
     AND (
       NOT has_table_privilege('climbing_runtime', 'public.catalog_proposal_snapshots', 'SELECT')
       OR NOT has_table_privilege('climbing_runtime', 'public.catalog_proposal_snapshots', 'INSERT')
       OR has_table_privilege('climbing_runtime', 'public.catalog_proposal_snapshots', 'UPDATE')
       OR has_table_privilege('climbing_runtime', 'public.catalog_proposal_snapshots', 'DELETE')
       OR has_table_privilege('climbing_runtime', 'public.catalog_proposal_snapshots', 'TRUNCATE')
     ) THEN
    RAISE EXCEPTION 'Catalog proposal snapshots have an invalid runtime privilege set';
  END IF;
END;
$$;
