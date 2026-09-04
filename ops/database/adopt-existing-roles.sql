\set ON_ERROR_STOP on

DO $$
BEGIN
  IF current_database() <> 'climbing_guide_ingest' THEN
    RAISE EXCEPTION 'role adoption must run only in climbing_guide_ingest';
  END IF;
  IF current_user <> 'climbing' THEN
    RAISE EXCEPTION 'role adoption must run as the existing climbing bootstrap user';
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_roles
     WHERE rolname = 'climbing'
       AND rolcanlogin AND rolsuper
  ) THEN
    RAISE EXCEPTION 'climbing is absent or is not the bootstrap login superuser';
  END IF;
  IF EXISTS (SELECT 1 FROM pg_roles
              WHERE rolname IN (
                'climbing_migrator', 'climbing_runtime', 'climbing_backup',
                'climbing_api', 'climbing_model_proxy'
              )) THEN
    RAISE EXCEPTION 'target roles already exist; inspect the partial adoption before retrying';
  END IF;
END;
$$;

BEGIN;

-- Migration 023 is the first migration to require pgcrypto. Install it while
-- the reviewed legacy bootstrap superuser is still the current user so the
-- subsequent non-superuser migrator can apply an upgrade from migration 022.
CREATE EXTENSION IF NOT EXISTS pgcrypto;

SELECT format(
  'CREATE ROLE climbing_migrator LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE INHERIT NOREPLICATION NOBYPASSRLS PASSWORD %L',
  :'migrator_password'
) \gexec

ALTER ROLE climbing PASSWORD :'bootstrap_password';

SELECT format(
  'CREATE ROLE climbing_runtime LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE INHERIT NOREPLICATION NOBYPASSRLS PASSWORD %L',
  :'runtime_password'
) \gexec

SELECT format(
  'CREATE ROLE climbing_backup LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE INHERIT NOREPLICATION NOBYPASSRLS PASSWORD %L',
  :'backup_password'
) \gexec

SELECT format(
  'CREATE ROLE climbing_api LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE INHERIT NOREPLICATION NOBYPASSRLS PASSWORD %L',
  :'api_password'
) \gexec

SELECT format(
  'CREATE ROLE climbing_model_proxy LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE INHERIT NOREPLICATION NOBYPASSRLS PASSWORD %L',
  :'model_proxy_password'
) \gexec

-- Preserve bootstrap ownership of extension members, the database, and the
-- public schema. Move only application objects so future migrations can alter
-- the existing schema without granting cluster administration authority.
DO $$
DECLARE
  application_object record;
BEGIN
  FOR application_object IN
    SELECT relation.relkind,
           namespace.nspname AS schema_name,
           relation.relname AS object_name
      FROM pg_class relation
      JOIN pg_namespace namespace ON namespace.oid = relation.relnamespace
     WHERE namespace.nspname = 'public'
       AND relation.relowner = (SELECT oid FROM pg_roles WHERE rolname = 'climbing')
       AND relation.relkind IN ('r', 'p', 'S', 'v', 'm', 'f')
       AND NOT EXISTS (
         SELECT 1 FROM pg_depend dependency
          WHERE dependency.classid = 'pg_class'::regclass
            AND dependency.objid = relation.oid
            AND dependency.deptype = 'e'
       )
     ORDER BY relation.relkind, relation.relname
  LOOP
    EXECUTE format(
      'ALTER %s %I.%I OWNER TO climbing_migrator',
      CASE application_object.relkind
        WHEN 'S' THEN 'SEQUENCE'
        WHEN 'v' THEN 'VIEW'
        WHEN 'm' THEN 'MATERIALIZED VIEW'
        WHEN 'f' THEN 'FOREIGN TABLE'
        ELSE 'TABLE'
      END,
      application_object.schema_name,
      application_object.object_name
    );
  END LOOP;

  FOR application_object IN
    SELECT namespace.nspname AS schema_name,
           procedure.proname AS object_name,
           procedure.prokind,
           pg_get_function_identity_arguments(procedure.oid) AS identity_arguments
      FROM pg_proc procedure
      JOIN pg_namespace namespace ON namespace.oid = procedure.pronamespace
     WHERE namespace.nspname = 'public'
       AND procedure.proowner = (SELECT oid FROM pg_roles WHERE rolname = 'climbing')
       AND NOT EXISTS (
         SELECT 1 FROM pg_depend dependency
          WHERE dependency.classid = 'pg_proc'::regclass
            AND dependency.objid = procedure.oid
            AND dependency.deptype = 'e'
       )
     ORDER BY procedure.proname, procedure.oid
  LOOP
    EXECUTE format(
      'ALTER %s %I.%I(%s) OWNER TO climbing_migrator',
      CASE application_object.prokind WHEN 'p' THEN 'PROCEDURE' ELSE 'FUNCTION' END,
      application_object.schema_name,
      application_object.object_name,
      application_object.identity_arguments
    );
  END LOOP;

  FOR application_object IN
    SELECT namespace.nspname AS schema_name, type_record.typname AS object_name
      FROM pg_type type_record
      JOIN pg_namespace namespace ON namespace.oid = type_record.typnamespace
     WHERE namespace.nspname = 'public'
       AND type_record.typowner = (SELECT oid FROM pg_roles WHERE rolname = 'climbing')
       AND type_record.typrelid = 0
       AND type_record.typelem = 0
       AND type_record.typtype IN ('b', 'c', 'd', 'e', 'm', 'r')
       AND NOT EXISTS (
         SELECT 1 FROM pg_depend dependency
          WHERE dependency.classid = 'pg_type'::regclass
            AND dependency.objid = type_record.oid
            AND dependency.deptype = 'e'
       )
     ORDER BY type_record.typname
  LOOP
    EXECUTE format(
      'ALTER TYPE %I.%I OWNER TO climbing_migrator',
      application_object.schema_name,
      application_object.object_name
    );
  END LOOP;
END;
$$;

REVOKE ALL ON DATABASE climbing_guide_ingest FROM PUBLIC;
GRANT CONNECT ON DATABASE climbing_guide_ingest TO
  climbing_migrator, climbing_runtime, climbing_backup, climbing_api, climbing_model_proxy;
REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE, CREATE ON SCHEMA public TO climbing_migrator;
GRANT USAGE ON SCHEMA public TO climbing_runtime;
GRANT USAGE ON SCHEMA public TO climbing_backup;
GRANT USAGE ON SCHEMA public TO climbing_api;
GRANT USAGE ON SCHEMA public TO climbing_model_proxy;

DO $$
BEGIN
  IF EXISTS (
    SELECT 1 FROM pg_roles
     WHERE rolname IN (
       'climbing_migrator', 'climbing_runtime', 'climbing_backup',
       'climbing_api', 'climbing_model_proxy'
     )
       AND (rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls)
  ) THEN
    RAISE EXCEPTION 'adopted application roles retained an elevated attribute';
  END IF;
END;
$$;

COMMIT;
