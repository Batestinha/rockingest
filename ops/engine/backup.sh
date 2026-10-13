#!/bin/bash
set -euo pipefail
umask 077
url=$(cat /run/secrets/engine-database-url)
pg_dump "$url" --format=custom --no-owner --file=/work/engine.dump
psql "$url" -XAt -v ON_ERROR_STOP=1 -c "SELECT json_build_object('sources',(SELECT count(*) FROM sources),'pages',(SELECT count(*) FROM pages),'decisions',(SELECT count(*) FROM decisions),'deliveries',(SELECT count(*) FROM deliveries))" > /work/counts.json
sha256sum /work/engine.dump > /work/database.sha256
restic --no-cache backup --json --tag rockingest-engine-v1 /work/engine.dump /work/counts.json /work/database.sha256 /evidence/sha256 /secrets/engine-database-url /secrets/engine-token /secrets/agent-connections /secrets/codex-subscription > /work/backup.jsonl
