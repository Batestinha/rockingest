#!/usr/bin/env bash
# Upgrade only the waiting machine watcher; never interrupt an ingestion job.
set -euo pipefail
umask 077
test "$(id -u)" = 0
test "$#" = 0
stage=/srv/topomare-data/release-authority/artifacts/rockingest-cabo-model-qualification-20260929
unit=rockingest-cabo-model-qualification-20260929.service
test "$(stat -c '%u:%g:%a' "$stage")" = 0:0:700
test ! -e "$stage/queued.json"
test "$(systemctl show "$unit" -p ActiveState --value)" = active
exec 9>/run/topomare/heavy-work.lock
if ! flock --exclusive --nonblock 9; then
  printf '{"phase":"cabo_model_watch_upgrade_deferred","reason":"heavy_work_active","writes":0}\n'
  exit 75
fi
for job_unit in topomare-heavy-job.service topomare-work-light-job.service topomare-work-heavy-job.service; do
  if systemctl is-active --quiet "$job_unit"; then
    printf '{"phase":"cabo_model_watch_upgrade_deferred","reason":"work_unit_active","writes":0}\n'
    exit 75
  fi
done
exec 8>/run/lock/rockingest-direct-release.lock
flock --shared --nonblock 8
test "$(readlink -f /opt/topomare/rockingest/direct-current)" = /opt/topomare/rockingest/releases/44251f4192187d9a418fd3f58258fb3c67bac45e
test "$(docker inspect --format '{{.Image}}' rockingest-api-1)" = sha256:fb9f7efe96f01951a264f721de871e2383286234e5b6575e5ec7a89e8f8f3756
test -z "$(docker ps -aq --filter name=^/topomare-heavy-job$)"
files=(rockingest-sealed-source-job-context-20260929.mjs rockingest-enqueue-sealed-cabo-context-20260929.sh)
hashes=(d24c86aa32b6489d5cf6649f44fb1fa60afc6539d57cee5718ccf9b62fcd9478 0e48074e711045f8d6a060ad1054a50402eb165eec7d0d0288d7f47a1ef9769a)
names=(sealed-source-job.mjs enqueue.sh)
old_hashes=(f4c273f4492b691aded9c61dd91fec9af3d45ea03462df80d63ae1e436b98c90 8099541504e126a06a6c90536c4ca2664bd52be8e4528da6f986d4226653989f)
for index in 0 1; do
  incoming="/home/strongsidecar/${files[$index]}"
  test -f "$incoming" && test ! -L "$incoming"
  test "$(sha256sum "$incoming" | cut -d' ' -f1)" = "${hashes[$index]}"
  test "$(stat -c '%u:%g:%a' "$stage/${names[$index]}")" = 0:0:400
  test "$(sha256sum "$stage/${names[$index]}" | cut -d' ' -f1)" = "${old_hashes[$index]}"
done
bash -n /home/strongsidecar/rockingest-enqueue-sealed-cabo-context-20260929.sh
assert_waiting_source() {
  local guard
  guard=$(docker exec rockingest-database-1 psql -X -qAt -U climbing -d climbing_guide_ingest -v ON_ERROR_STOP=1 -c "
BEGIN READ ONLY;
SET LOCAL statement_timeout='5s';
SELECT EXISTS(SELECT 1 FROM source_documents d JOIN ingestion_runs r ON r.source_document_id=d.id
 WHERE d.id='862f3dfa-b0c0-4d60-9716-3f63a608f3ad'
 AND d.sha256='c6bfbf52a390c77c7a02fa37b37d62421e5eef33041d920e72c043afad1f53c3'
 AND r.id='ee74c735-c87c-41bc-ae29-36f095750f0f'
 AND r.status IN ('queued','processing') AND r.next_page_number<=121 AND rockingest_cycle_allowed(r.id)
 AND NOT EXISTS(SELECT 1 FROM topo_record_jobs j WHERE j.source_document_id=d.id));
ROLLBACK;
")
  test "$guard" = t
}
assert_waiting_source
systemctl stop "$unit"
restart_watcher() {
  if [ "$(systemctl show "$unit" -p LoadState --value)" = not-found ]; then
    systemd-run --quiet --unit "$unit" --service-type=exec \
      --property=User=root --property=UMask=0077 \
      --property=RuntimeMaxSec=172800 --property=MemoryMax=268435456 \
      --property=CPUQuota=10% --property=Nice=19 \
      --property=NoNewPrivileges=yes --property=PrivateTmp=yes \
      --property=PrivateNetwork=yes --property=ProtectHome=read-only \
      --property=ProtectSystem=strict \
      --property="ReadWritePaths=$stage /run/rockingest-sealed-source-job-20260929 /run/topomare /run/lock" \
      --property=RestrictAddressFamilies=AF_UNIX \
      --setenv=PATH=/usr/bin:/bin /usr/bin/bash "$stage/watch.sh"
  else systemctl start "$unit"; fi
}
trap restart_watcher EXIT
assert_waiting_source
for index in 0 1; do
  test ! -e "$stage/${names[$index]}.previous-${old_hashes[$index]}"
  cp -p "$stage/${names[$index]}" "$stage/${names[$index]}.previous-${old_hashes[$index]}"
  install -o root -g root -m 0400 "/home/strongsidecar/${files[$index]}" "$stage/${names[$index]}.next"
  test "$(sha256sum "$stage/${names[$index]}.next" | cut -d' ' -f1)" = "${hashes[$index]}"
done
for index in 0 1; do mv "$stage/${names[$index]}.next" "$stage/${names[$index]}"; done
restart_watcher
trap - EXIT
systemctl is-active --quiet "$unit"
printf '{"phase":"cabo_model_watch_context_guard_upgraded","nativeJobsQueued":0,"reviewWrites":0,"approvalsCreated":0,"catalogProposalWrites":0,"productionAcceptance":false}\n'
