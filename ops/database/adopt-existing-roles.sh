#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

cutover_phase=${ROCKINGEST_CUTOVER_PHASE:-api_control_retirement}
case ${cutover_phase} in
  subscription_additive|api_control_retirement|local_parser_releases|evidence_review) ;;
  *) printf 'ROCKINGEST_CUTOVER_PHASE is invalid\n' >&2; exit 78 ;;
esac

bootstrap_password=${POSTGRES_BOOTSTRAP_PASSWORD:?missing bootstrap database password}
migrator_password=${CLIMBING_INGEST_MIGRATOR_PASSWORD:?missing migrator database password}
runtime_password=${CLIMBING_INGEST_RUNTIME_PASSWORD:?missing runtime database password}
backup_password=${CLIMBING_INGEST_BACKUP_PASSWORD:?missing backup database password}
api_password=${CLIMBING_INGEST_API_PASSWORD:?missing API database password}
adoption_sql=${CLIMBING_INGEST_ROLE_ADOPTION_SQL:-/opt/climbing-ingest/database/adopt-existing-roles.sql}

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
[[ -f ${adoption_sql} && ! -L ${adoption_sql} ]] || {
  printf 'role-adoption SQL must be a regular non-symlink: %s\n' "${adoption_sql}" >&2
  exit 78
}

{
  printf '\\set bootstrap_password %s\n' "${bootstrap_password}"
  printf '\\set migrator_password %s\n' "${migrator_password}"
  printf '\\set runtime_password %s\n' "${runtime_password}"
  printf '\\set backup_password %s\n' "${backup_password}"
  printf '\\set api_password %s\n' "${api_password}"
  cat -- "${adoption_sql}"
} | psql --set=ON_ERROR_STOP=1 --username climbing --dbname climbing_guide_ingest

unset bootstrap_password migrator_password runtime_password backup_password api_password
unset password password_name observed_passwords
unset cutover_phase
