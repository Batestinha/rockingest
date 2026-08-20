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
bootstrap_password=$(read_secret POSTGRES_PASSWORD POSTGRES_PASSWORD_FILE)

for password_name in bootstrap_password migrator_password runtime_password; do
  password=${!password_name}
  if [[ ! ${password} =~ ^[A-Za-z0-9_-]{32,}$ || ${password} == replace-* ]]; then
    printf '%s must be a URL-safe secret of at least 32 characters\n' "${password_name}" >&2
    exit 78
  fi
done
if [[ ${bootstrap_password} == "${migrator_password}" \
   || ${bootstrap_password} == "${runtime_password}" \
   || ${migrator_password} == "${runtime_password}" ]]; then
  printf 'bootstrap, migrator, and runtime database passwords must be pairwise distinct\n' >&2
  exit 78
fi

{
  printf '\\set migrator_password %s\n' "${migrator_password}"
  printf '\\set runtime_password %s\n' "${runtime_password}"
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

ALTER ROLE climbing_migrator
  LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE INHERIT NOREPLICATION NOBYPASSRLS
  PASSWORD :'migrator_password';
ALTER ROLE climbing_runtime
  LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE INHERIT NOREPLICATION NOBYPASSRLS
  PASSWORD :'runtime_password';

REVOKE ALL ON DATABASE climbing_guide_ingest FROM PUBLIC;
GRANT CONNECT ON DATABASE climbing_guide_ingest TO climbing_migrator, climbing_runtime;
REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE, CREATE ON SCHEMA public TO climbing_migrator;
GRANT USAGE ON SCHEMA public TO climbing_runtime;
SQL
} | psql --set=ON_ERROR_STOP=1 \
  --username "${POSTGRES_USER}" \
  --dbname "${POSTGRES_DB}"

unset bootstrap_password migrator_password runtime_password password password_name
unset -f read_secret

marker_path=${PGDATA:?missing PGDATA}/.rockingest-initialized
marker_temp=${marker_path}.tmp.$$
printf '%s\n' ROCKINGEST_POSTGRES_INITIALIZED_V1 > "${marker_temp}"
chmod 0600 "${marker_temp}"
mv -f "${marker_temp}" "${marker_path}"
