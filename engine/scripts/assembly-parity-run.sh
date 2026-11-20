#!/bin/sh
# Read-only assembler parity trial: one throwaway container, database + owner networks, removed on exit.
set -eu
D=/tmp/sidecar-iq-parity
IMG=$(docker inspect rockingest-engine-1 --format '{{.Config.Image}}')
NAME=sidecar-iq-parity-$$
docker create --rm -i --name "$NAME" --user 0:0 --cap-drop ALL --cap-add DAC_OVERRIDE --memory 2g --cpus 1 --cgroup-parent topomare-work-heavy.slice --cpu-shares 128 --read-only --tmpfs /tmp:size=256m \
  --network topomare-rockingest-database-v1 \
  -e ENGINE_DATABASE_URL_FILE=/run/secrets/engine-database-url \
  -e ROCKDB_APPROVED_DELIVERY_ORIGIN=http://rockdb-api:3200 \
  -e ROCKDB_APPROVED_DELIVERY_TOKEN_FILE=/run/secrets/approved-delivery-token \
  -e PGOPTIONS="-c default_transaction_read_only=on -c statement_timeout=120000" \
  -v /etc/topomare/rockingest/secrets/engine-database-url:/run/secrets/engine-database-url:ro \
  -v /etc/topomare/rockingest/secrets/approved-delivery-token:/run/secrets/approved-delivery-token:ro \
  -v /srv/topomare-data/apps/rockingest/evidence/engine-v1:/var/lib/rockingest/engine:ro \
  -v $D/assembly_parity.py:/app/engine/rockingest_engine/assembly_parity.py:ro \
  -v $D/new.mjs:/parity/new.mjs:ro -v /run/topomare:/run/topomare:ro \
  --entrypoint ionice -w /app/engine "$IMG" -c3 nice -n 10 python3 -m rockingest_engine.assembly_parity \
  --old /app/engine/rockingest_engine/assembly/assembler.mjs --new /parity/new.mjs "$@" >/dev/null
docker network connect topomare-providers-v1 "$NAME"
docker start -a -i "$NAME" </dev/null
