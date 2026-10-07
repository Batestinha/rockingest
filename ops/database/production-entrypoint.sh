#!/usr/bin/env bash
set -Eeuo pipefail

data_root=${PGDATA:?missing PGDATA}
marker=${data_root}/.rockingest-initialized
pending_marker=${data_root}/.rockingest-role-reconciliation-pending
defer_role_reconciliation=${ROCKINGEST_DEFER_ROLE_RECONCILIATION:-false}

case ${defer_role_reconciliation} in
  true|false) ;;
  *)
    printf 'ROCKINGEST_DEFER_ROLE_RECONCILIATION must be true or false\n' >&2
    exit 78
    ;;
esac

validate_pending_marker() {
  [[ -f ${pending_marker} && ! -L ${pending_marker} \
     && $(<"${pending_marker}") == ROCKINGEST_POSTGRES_ROLE_RECONCILIATION_PENDING_V1 \
     && $(stat -c '%u:%g:%a' "${pending_marker}") == 999:999:600 ]] || {
    printf 'refusing an invalid Rockingest role-reconciliation marker\n' >&2
    exit 70
  }
}

if [[ -e ${data_root}/PG_VERSION ]]; then
  if [[ -e ${marker} ]]; then
    [[ -f ${marker} && ! -L ${marker} \
       && $(<"${marker}") == ROCKINGEST_POSTGRES_INITIALIZED_V1 ]] || {
      printf 'refusing a Rockingest PGDATA with an invalid initialization marker\n' >&2
      exit 70
    }
    [[ ! -e ${pending_marker} ]] || validate_pending_marker
  else
    [[ ${defer_role_reconciliation} == true && -e ${pending_marker} ]] || {
      printf 'refusing a foreign or unverified Rockingest PGDATA (marker absent)\n' >&2
      exit 70
    }
    validate_pending_marker
  fi
else
  [[ ! -e ${marker} && ! -e ${pending_marker} ]] || {
    printf 'refusing an uninitialized PGDATA containing a stale Rockingest marker\n' >&2
    exit 70
  }
fi

unset defer_role_reconciliation
unset -f validate_pending_marker

exec /usr/local/bin/docker-entrypoint.sh "$@"
