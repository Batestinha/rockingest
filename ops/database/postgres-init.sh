#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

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
model_proxy_password=$(read_secret CLIMBING_INGEST_MODEL_PROXY_PASSWORD CLIMBING_INGEST_MODEL_PROXY_PASSWORD_FILE)
bootstrap_password=$(read_secret POSTGRES_PASSWORD POSTGRES_PASSWORD_FILE)

declare -A observed_passwords=()
for password_name in bootstrap_password migrator_password runtime_password backup_password api_password model_proxy_password; do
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
  printf '\\set migrator_password %s\n' "${migrator_password}"
  printf '\\set runtime_password %s\n' "${runtime_password}"
  printf '\\set backup_password %s\n' "${backup_password}"
  printf '\\set api_password %s\n' "${api_password}"
  printf '\\set model_proxy_password %s\n' "${model_proxy_password}"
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

SELECT format(
  'CREATE ROLE climbing_model_proxy LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE INHERIT NOREPLICATION NOBYPASSRLS PASSWORD %L',
  :'model_proxy_password'
)
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'climbing_model_proxy') \gexec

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
ALTER ROLE climbing_model_proxy
  LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE INHERIT NOREPLICATION NOBYPASSRLS
  PASSWORD :'model_proxy_password';

REVOKE ALL ON DATABASE climbing_guide_ingest FROM PUBLIC;
GRANT CONNECT ON DATABASE climbing_guide_ingest TO
  climbing_migrator, climbing_runtime, climbing_backup, climbing_api, climbing_model_proxy;
REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE, CREATE ON SCHEMA public TO climbing_migrator;
GRANT USAGE ON SCHEMA public TO climbing_runtime;
GRANT USAGE ON SCHEMA public TO climbing_backup;
GRANT USAGE ON SCHEMA public TO climbing_api;
GRANT USAGE ON SCHEMA public TO climbing_model_proxy;
SQL
} | psql --set=ON_ERROR_STOP=1 \
  --username "${POSTGRES_USER}" \
  --dbname "${POSTGRES_DB}"

unset bootstrap_password migrator_password runtime_password backup_password api_password model_proxy_password
unset password password_name observed_passwords
unset -f read_secret

marker_path=${PGDATA:?missing PGDATA}/.rockingest-initialized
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
