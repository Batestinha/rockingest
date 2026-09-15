#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

defer_role_reconciliation=${ROCKINGEST_DEFER_ROLE_RECONCILIATION:-false}
case ${defer_role_reconciliation} in
  true|false) ;;
  *)
    printf 'ROCKINGEST_DEFER_ROLE_RECONCILIATION must be true or false\n' >&2
    exit 78
    ;;
esac

# Docker Compose bind-mounted secrets retain their host ownership and mode.
# Production keeps the database role credentials root:root 0400, so the
# official PostgreSQL first-boot phase (which runs as postgres) must not try to
# read them. The reviewed host deployer invokes this same script as container
# root after PostgreSQL is ready; only that invocation reconciles roles and
# writes the initialization marker.
if [[ ${defer_role_reconciliation} == true ]]; then
  current_uid=$(id -u)
  current_gid=$(id -g)
  if [[ ${current_uid}:${current_gid} == 999:999 ]]; then
    data_root=${PGDATA:?missing PGDATA}
    version_path=${data_root}/PG_VERSION
    pending_path=${data_root}/.rockingest-role-reconciliation-pending
    [[ -f ${version_path} && ! -L ${version_path} \
       && $(<"${version_path}") == "${PG_MAJOR:?missing PG_MAJOR}" ]] || {
      printf 'refusing to mark an invalid PostgreSQL data directory as pending\n' >&2
      exit 70
    }
    if [[ -e ${pending_path} ]]; then
      [[ -f ${pending_path} && ! -L ${pending_path} \
         && $(<"${pending_path}") == ROCKINGEST_POSTGRES_ROLE_RECONCILIATION_PENDING_V1 \
         && $(stat -c '%u:%g:%a' "${pending_path}") == 999:999:600 ]] || {
        printf 'existing Rockingest role-reconciliation marker is invalid\n' >&2
        exit 70
      }
    else
      pending_temp=${pending_path}.tmp.$$
      printf '%s\n' ROCKINGEST_POSTGRES_ROLE_RECONCILIATION_PENDING_V1 >"${pending_temp}"
      chmod 0600 "${pending_temp}"
      mv "${pending_temp}" "${pending_path}"
    fi
    printf 'deferring database role reconciliation to the root-only deployment phase\n'
    exit 0
  fi
  if [[ ${current_uid} != 0 ]]; then
    printf 'deferred database role reconciliation requires postgres 999:999 or root\n' >&2
    exit 78
  fi
  unset current_uid current_gid
fi
unset defer_role_reconciliation

cutover_phase=${ROCKINGEST_CUTOVER_PHASE:-api_control_retirement}
case ${cutover_phase} in
  subscription_additive) retire_model_proxy_role=false ;;
  api_control_retirement|local_parser_releases|evidence_review) retire_model_proxy_role=true ;;
  *)
    printf 'ROCKINGEST_CUTOVER_PHASE is invalid\n' >&2
    exit 78
    ;;
esac

read_secret() {
  local value_name=$1 file_name=$2 value file
  value=${!value_name-}
  file=${!file_name-}
  if [[ -n ${value} && -n ${file} ]]; then
    printf '%s and %s are mutually exclusive\n' "${value_name}" "${file_name}" >&2
    exit 78
  fi
  if [[ -n ${file} ]]; then
    [[ ${file} == /* && -f ${file} && ! -L ${file} ]] || {
      printf '%s must name one absolute regular non-symlink secret file\n' "${file_name}" >&2
      exit 78
    }
    value=$(<"${file}")
  fi
  [[ -n ${value} ]] || {
    printf '%s or %s is required\n' "${value_name}" "${file_name}" >&2
    exit 78
  }
  printf '%s' "${value}"
}

migrator_password=$(read_secret CLIMBING_INGEST_MIGRATOR_PASSWORD CLIMBING_INGEST_MIGRATOR_PASSWORD_FILE)
runtime_password=$(read_secret CLIMBING_INGEST_RUNTIME_PASSWORD CLIMBING_INGEST_RUNTIME_PASSWORD_FILE)
backup_password=$(read_secret CLIMBING_INGEST_BACKUP_PASSWORD CLIMBING_INGEST_BACKUP_PASSWORD_FILE)
api_password=$(read_secret CLIMBING_INGEST_API_PASSWORD CLIMBING_INGEST_API_PASSWORD_FILE)
bootstrap_password=$(read_secret POSTGRES_PASSWORD POSTGRES_PASSWORD_FILE)

declare -A observed_passwords=()
for password_name in bootstrap_password migrator_password runtime_password backup_password api_password; do
  password=${!password_name}
  if [[ ! ${password} =~ ^[A-Za-z0-9_-]{32,}$ || ${password} == replace-* ]]; then
    printf '%s must be a URL-safe secret of at least 32 characters\n' "${password_name}" >&2
    exit 78
  fi
  if [[ -n ${observed_passwords[$password]+present} ]]; then
    printf 'all database role passwords must be pairwise distinct\n' >&2
    exit 78
  fi
  observed_passwords["$password"]=$password_name
done

{
  printf '\\set retire_model_proxy_role %s\n' "${retire_model_proxy_role}"
  printf '\\set migrator_password %s\n' "${migrator_password}"
  printf '\\set runtime_password %s\n' "${runtime_password}"
  printf '\\set backup_password %s\n' "${backup_password}"
  printf '\\set api_password %s\n' "${api_password}"
  cat <<'SQL'
CREATE EXTENSION IF NOT EXISTS postgis;
CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";
CREATE EXTENSION IF NOT EXISTS pgcrypto;

SELECT format(
  'CREATE ROLE climbing_migrator LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE INHERIT NOREPLICATION NOBYPASSRLS PASSWORD %L',
  :'migrator_password'
)
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'climbing_migrator') \gexec

SELECT format(
  'CREATE ROLE climbing_runtime LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE INHERIT NOREPLICATION NOBYPASSRLS PASSWORD %L',
  :'runtime_password'
)
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'climbing_runtime') \gexec

SELECT format(
  'CREATE ROLE climbing_backup LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE INHERIT NOREPLICATION NOBYPASSRLS PASSWORD %L',
  :'backup_password'
)
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'climbing_backup') \gexec

SELECT format(
  'CREATE ROLE climbing_api LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE INHERIT NOREPLICATION NOBYPASSRLS PASSWORD %L',
  :'api_password'
)
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'climbing_api') \gexec

ALTER ROLE climbing_migrator
  LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE INHERIT NOREPLICATION NOBYPASSRLS
  PASSWORD :'migrator_password';
ALTER ROLE climbing_runtime
  LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE INHERIT NOREPLICATION NOBYPASSRLS
  PASSWORD :'runtime_password';
ALTER ROLE climbing_backup
  LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE INHERIT NOREPLICATION NOBYPASSRLS
  PASSWORD :'backup_password';
ALTER ROLE climbing_api
  LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE INHERIT NOREPLICATION NOBYPASSRLS
  PASSWORD :'api_password';
REVOKE ALL ON DATABASE climbing_guide_ingest FROM PUBLIC;
GRANT CONNECT ON DATABASE climbing_guide_ingest TO
  climbing_migrator, climbing_runtime, climbing_backup, climbing_api;
REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE, CREATE ON SCHEMA public TO climbing_migrator;
GRANT USAGE ON SCHEMA public TO climbing_runtime;
GRANT USAGE ON SCHEMA public TO climbing_backup;
GRANT USAGE ON SCHEMA public TO climbing_api;

-- The second subscription-cutover release retires the former proxy login.
-- Bootstrap owns roles, so it removes the principal after revoking every grant
-- in this database; migrations remain append-only and never need CREATEROLE.
\if :retire_model_proxy_role
DO $retire$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'climbing_model_proxy') THEN
    REVOKE CONNECT ON DATABASE climbing_guide_ingest FROM climbing_model_proxy;
    REVOKE ALL ON SCHEMA public FROM climbing_model_proxy;
    DROP OWNED BY climbing_model_proxy;
    EXECUTE 'DROP ROLE climbing_model_proxy';
  END IF;
END;
$retire$;
\endif
SQL
} | psql --set=ON_ERROR_STOP=1 \
  --username "${POSTGRES_USER}" \
  --dbname "${POSTGRES_DB}"

unset bootstrap_password migrator_password runtime_password backup_password api_password
unset password password_name observed_passwords
unset cutover_phase retire_model_proxy_role
unset -f read_secret

marker_path=${PGDATA:?missing PGDATA}/.rockingest-initialized
pending_path=${PGDATA}/.rockingest-role-reconciliation-pending
if [[ -e ${pending_path} ]]; then
  [[ -f ${pending_path} && ! -L ${pending_path} \
     && $(<"${pending_path}") == ROCKINGEST_POSTGRES_ROLE_RECONCILIATION_PENDING_V1 \
     && $(stat -c '%u:%g:%a' "${pending_path}") == 999:999:600 ]] || {
    printf 'existing Rockingest role-reconciliation marker is invalid\n' >&2
    exit 70
  }
fi
if [[ -e ${marker_path} ]]; then
  [[ -f ${marker_path} && ! -L ${marker_path} \
     && $(<"${marker_path}") == ROCKINGEST_POSTGRES_INITIALIZED_V1 ]] || {
    printf 'existing Rockingest initialization marker is invalid\n' >&2
    exit 70
  }
else
  marker_temp=${marker_path}.tmp.$$
  printf '%s\n' ROCKINGEST_POSTGRES_INITIALIZED_V1 > "${marker_temp}"
  chmod 0600 "${marker_temp}"
  mv "${marker_temp}" "${marker_path}"
fi
rm -f -- "${pending_path}"
