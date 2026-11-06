#!/bin/sh
# Started by topomare-rockingest-topo-repair.timer. A throwaway container of the running engine's image,
# like the parser's, so it is not part of the service's Compose graph. The model and its libraries are read-only.
set -eu
paused=$(docker exec rockingest-database-1 psql -XAt -U climbing -d rockingest_engine_v1 -c "SELECT paused FROM settings WHERE id=1")
[ "$paused" = "f" ] || exit 0
load_limit=$(python3 -c 'import json; print(json.load(open("/etc/topomare/host-profile.json"))["resources"]["heavyWork"]["maximumLoad1"])')
image=$(docker inspect rockingest-engine-1 --format '{{.Config.Image}}')
name="rockingest-topo-repair-$(date +%s)"
exec docker run --rm --name "$name" --network topomare-rockingest-database-v1 \
  --memory 3g --cpus 2 --cpu-shares 256 --pids-limit 128 --oom-score-adj 800 \
  --read-only --tmpfs /tmp:rw,noexec,nosuid,nodev,size=1g,mode=1777 --cap-drop ALL --cap-add DAC_READ_SEARCH --cap-add CHOWN --security-opt no-new-privileges:true \
  --user 0:62005 -e ENGINE_DATABASE_URL_FILE=/run/repair/url -e ENGINE_EVIDENCE_DIR=/var/lib/rockingest/engine \
  -e PYTHONPATH=/opt/topo-repair/deps:/app/engine:/app/adapters -e TOPO_REPAIR_MODEL=/opt/topo-repair/model/lama_fp32.onnx -e TOPO_REPAIR_THREADS=2 -e TOPO_REPAIR_MAX_LOAD="$load_limit" -e HOME=/tmp \
  --mount type=bind,src=/etc/topomare/rockingest/secrets/engine-database-url,dst=/run/repair/url,readonly \
  --mount type=bind,src=/srv/topomare-data/apps/rockingest/evidence/engine-v1,dst=/var/lib/rockingest/engine \
  --mount type=bind,src=/srv/topomare-data/apps/rockingest/topo-repair,dst=/opt/topo-repair,readonly \
  --entrypoint python "$image" -m rockingest_engine.topo_repair work
