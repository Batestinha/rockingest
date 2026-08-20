#!/usr/bin/env bash
set -Eeuo pipefail

data_root=${PGDATA:?missing PGDATA}
marker=${data_root}/.rockingest-initialized

if [[ -e ${data_root}/PG_VERSION ]]; then
  [[ -f ${marker} && ! -L ${marker} ]] || {
    printf 'refusing a foreign or unverified Rockingest PGDATA (marker absent)\n' >&2
    exit 70
  }
  [[ $(<"${marker}") == ROCKINGEST_POSTGRES_INITIALIZED_V1 ]] || {
    printf 'refusing a Rockingest PGDATA with an invalid initialization marker\n' >&2
    exit 70
  }
else
  [[ ! -e ${marker} ]] || {
    printf 'refusing an uninitialized PGDATA containing a stale marker\n' >&2
    exit 70
  }
fi

exec /usr/local/bin/docker-entrypoint.sh "$@"
