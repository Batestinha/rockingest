#!/bin/bash
# Read-only browser journey over a disposable copy of production.
#   run.sh DUMP ENV_FILE BROWSER_IMAGE [journey args]
# DUMP: a verified engine pg_dump (e.g. a parser checkpoint's before-parser-release.dump).
# ENV_FILE: ENGINE_IMAGE, API_IMAGE, WEB_IMAGE, GATEWAY_IMAGE, BROWSER_IMAGE, EVIDENCE_DIR,
#           SUBNET (an unused /28; strongsidecar's default pools are exhausted).
# The copy is paused, has no provider credentials and no egress; the browser aborts
# every non-GET request, so nothing is approved, submitted or changed.
set -euo pipefail
dump=$1 env_file=$2 browser=$3; shift 3
here=$(cd "$(dirname "$0")" && pwd)
state=$(mktemp -d); chmod 700 "$state"; mkdir "$state/secrets"
trap 'docker compose -p rke2e -f "$here/compose.yaml" --env-file "$env_file" down -v >/dev/null 2>&1; rm -rf "$state"' EXIT
for name in engine-token internal-mutation-token; do
  head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n' > "$state/secrets/$name"
  chown root:62005 "$state/secrets/$name"; chmod 440 "$state/secrets/$name"
done
chmod 755 "$state/secrets"
export STATE_DIR=$state
compose() { docker compose -p rke2e -f "$here/compose.yaml" --env-file "$env_file" "$@"; }
compose up -d --wait db
compose exec -T db pg_restore --no-owner --no-acl -U e2e -d rockingest_engine_v1 < "$dump"
compose exec -T db psql -XqAt -U e2e -d rockingest_engine_v1 -c "UPDATE settings SET paused=true WHERE id=1"
compose up -d engine platform-api api web gateway tls
for i in $(seq 1 60); do compose exec -T api node -e "fetch('http://127.0.0.1:4100/health').then(r=>process.exit(r.ok?0:1)).catch(()=>process.exit(1))" && break; sleep 2; done
mkdir -p "$state/out"; chmod 777 "$state/out"
docker run --rm --network rke2e_e2e --memory 1500m --user 0 -e QA_UI_OUTPUT_DIR=/out \
  -v "$here/../ui_live_readonly.mjs:/x/ui_live_readonly.mjs:ro" -v "$state/out:/out" "$browser" node /x/ui_live_readonly.mjs "$@"
