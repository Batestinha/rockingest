#!/usr/bin/env bash
# One fixed machine job. Native enqueue performs the evidence preflight.
set -euo pipefail
umask 077
test "$(id -u)" = 0
test "$#" = 0
stage=/srv/topomare-data/release-authority/artifacts/rockingest-cabo-model-qualification-20260929
test "$(stat -c '%u:%g:%a' "$stage")" = 0:0:700
probe="$stage/sealed-source-job.mjs"
test -f "$probe" && test ! -L "$probe"
test "$(stat -c '%u:%g:%a' "$probe")" = 0:0:400
test "$(sha256sum "$probe" | cut -d' ' -f1)" = d24c86aa32b6489d5cf6649f44fb1fa60afc6539d57cee5718ccf9b62fcd9478
exec 9>/run/topomare/heavy-work.lock
flock --exclusive --wait 900 9
waited=0
while systemctl is-active --quiet topomare-heavy-job.service ||
      systemctl is-active --quiet topomare-work-light-job.service ||
      systemctl is-active --quiet topomare-work-heavy-job.service; do
  test "$waited" -lt 900
  sleep 5
  waited=$((waited + 5))
done
exec 8>/run/lock/rockingest-direct-release.lock
flock --shared --wait 900 8
test "$(sha256sum "$probe" | cut -d' ' -f1)" = d24c86aa32b6489d5cf6649f44fb1fa60afc6539d57cee5718ccf9b62fcd9478
test "$(readlink -f /opt/topomare/rockingest/direct-current)" = /opt/topomare/rockingest/releases/44251f4192187d9a418fd3f58258fb3c67bac45e
image=sha256:fb9f7efe96f01951a264f721de871e2383286234e5b6575e5ec7a89e8f8f3756
test "$(docker inspect --format '{{.Image}}' rockingest-api-1)" = "$image"
test -z "$(docker ps -aq --filter name=^/topomare-heavy-job$)"
credential=$(docker inspect rockingest-api-1 | jq -er '.[0].Mounts |
  map(select(.Destination=="/run/secrets/api-database-url")) |
  if length==1 and .[0].Type=="bind" then .[0].Source else error("database mount mismatch") end')
test -f "$credential" && test ! -L "$credential"
test "$(stat -c '%u:%g:%a' "$credential")" = 62005:62005:400
case "$credential" in /etc/topomare/rockingest/*) ;; *) exit 1 ;; esac
evidence=$(docker inspect rockingest-api-1 | jq -er '.[0].Mounts |
  map(select(.Destination=="/var/lib/rockingest/evidence")) |
  if length==1 and .[0].Type=="volume" then .[0].Name else error("evidence mount mismatch") end')
test "$evidence" = topomare-rockingest-evidence-v1
test "$(docker inspect rockingest-database-1 | jq -r '.[0].NetworkSettings.Networks |
  keys==["topomare-rockingest-database-v1"]')" = true
test "$(docker network inspect topomare-rockingest-database-v1 | jq -r '.[0].Internal')" = true
waited=0
while ! awk -v required="$(jq '[.resources.hostReserveMiB,.resources.heavyWork.minimumHeadroomMiB]|max|.+2048' /etc/topomare/host-profile.json)" \
       -v maximum="$(jq -r '.resources.heavyWork.maximumLoad1' /etc/topomare/host-profile.json)" \
       -v io_max="$(jq -r '.resources.heavyWork.ioPressure.maximumFullAvg10 // 10' /etc/topomare/host-profile.json)" \
       'FILENAME=="/proc/meminfo" && $1=="MemAvailable:" {available=$2/1024}
        FILENAME=="/proc/loadavg" {load=$1}
        FILENAME=="/proc/pressure/io" && $1=="full" {split($2,a,"=");io=a[2]}
        END {exit !(available>required && load<=maximum && io<io_max)}' \
       /proc/meminfo /proc/loadavg /proc/pressure/io; do
  test "$waited" -lt 180
  sleep 5
  waited=$((waited + 5))
done
test "$(stat -c '%u:%g:%a' /run/rockingest-sealed-source-job-20260929)" = 0:0:700
scratch=$(mktemp -d /run/rockingest-sealed-source-job-20260929/job.XXXXXX)
request="$(date +%s%3N)-rockingest-sealed-topo-qualification-$(cat /proc/sys/kernel/random/uuid)"
created=0
cleanup() {
  if [ "$created" = 1 ] && [ "$(docker inspect --format '{{index .Config.Labels "topomare.work.request"}}' topomare-heavy-job 2>/dev/null || true)" = "$request" ]; then
    docker rm -f topomare-heavy-job >/dev/null 2>&1 || true
  fi
  rm -rf -- "$scratch"
}
trap cleanup EXIT
install -o root -g root -m 0444 "$probe" "$scratch/job.mjs"
test "$(sha256sum "$scratch/job.mjs" | cut -d' ' -f1)" = d24c86aa32b6489d5cf6649f44fb1fa60afc6539d57cee5718ccf9b62fcd9478
created=1
set +e
timeout --signal=TERM --kill-after=5s 3600s docker run --rm --pull never --name topomare-heavy-job \
  --label topomare.work=v2 --label topomare.work.lane=heavy --label "topomare.work.request=$request" \
  --network topomare-rockingest-database-v1 --user 62005:62005 --cpus=1 --memory=2048m --memory-swap=2048m \
  --cgroup-parent topomare-work-heavy.slice --oom-score-adj 900 \
  --pids-limit=128 --read-only --cap-drop ALL --security-opt no-new-privileges \
  --tmpfs /tmp:rw,nosuid,nodev,size=67108864,mode=1777 \
  --mount "type=bind,source=$credential,target=/run/secrets/api-database-url,readonly" \
  --mount "type=volume,source=$evidence,target=/var/lib/rockingest/evidence,readonly" \
  --mount "type=bind,source=$scratch/job.mjs,target=/qualification.mjs,readonly" \
  --env NODE_ENV=test --env STORAGE_DIR=/var/lib/rockingest/evidence \
  --env PLATFORM_API_ORIGIN=https://topomare.de --env ROCKDB_API_ORIGIN=https://rockdb.topomare.de \
  --env TOPO_RECORD_PIPELINE_ENABLED=true --env TOPO_QUALIFICATION_ENVIRONMENT=production \
  --env TOPO_QUALIFICATION_ACTION=enqueue \
  --entrypoint node "$image" --max-old-space-size=1024 /qualification.mjs \
  >"$scratch/result.jsonl" 2>"$scratch/private-error.log"
status=$?
set -e
if [ "$status" = 0 ] && jq -se 'length==1 and (.[0] |
  .schemaVersion=="rockingest.sealed-source-machine-job.v1" and .environment=="production" and
  .action=="enqueue" and .machinePrincipal=="machine:sealed-topo-qualification" and
  .documentId=="862f3dfa-b0c0-4d60-9716-3f63a608f3ad" and
  .runId=="ee74c735-c87c-41bc-ae29-36f095750f0f" and
  .sourceSha256=="c6bfbf52a390c77c7a02fa37b37d62421e5eef33041d920e72c043afad1f53c3" and
  .completedSourcePages==121 and .routeRows==862 and
  (.modelJobsQueued==0 or .modelJobsQueued==1) and
  (.jobId|test("^[a-f0-9-]{36}$")) and
  .reviewWrites==0 and .approvalsCreated==0 and .catalogProposalWrites==0 and .productionAcceptance==false)' \
  "$scratch/result.jsonl" >/dev/null; then
  jq -s '.[0]' "$scratch/result.jsonl"
else
  printf '{"phase":"sealed_source_machine_job_failed","exitCode":%d,"reviewWrites":0,"approvalsCreated":0,"catalogProposalWrites":0}\n' "$status"
  jq -Rc 'fromjson? | select(.phase=="sealed_source_machine_job_failed") | {phase,type,code}' "$scratch/private-error.log"
  exit 1
fi
