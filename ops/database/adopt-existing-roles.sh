#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

bootstrap_password=${POSTGRES_BOOTSTRAP_PASSWORD:?missing bootstrap database password}
migrator_password=${CLIMBING_INGEST_MIGRATOR_PASSWORD:?missing migrator database password}
runtime_password=${CLIMBING_INGEST_RUNTIME_PASSWORD:?missing runtime database password}
adoption_sql=${CLIMBING_INGEST_ROLE_ADOPTION_SQL:-/opt/climbing-ingest/database/adopt-existing-roles.sql}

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
[[ -f ${adoption_sql} && ! -L ${adoption_sql} ]] || {
  printf 'role-adoption SQL must be a regular non-symlink: %s\n' "${adoption_sql}" >&2
  exit 78
}

{
  printf '\\set bootstrap_password %s\n' "${bootstrap_password}"
  printf '\\set migrator_password %s\n' "${migrator_password}"
  printf '\\set runtime_password %s\n' "${runtime_password}"
  cat -- "${adoption_sql}"
} | psql --set=ON_ERROR_STOP=1 --username climbing --dbname climbing_guide_ingest

unset bootstrap_password migrator_password runtime_password password password_name
