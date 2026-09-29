#!/usr/bin/env bash
set -euo pipefail
umask 077
test "$(id -u)" = 0
test "$#" = 0
stage=/srv/topomare-data/release-authority/artifacts/rockingest-cabo-model-qualification-20260929
unit=rockingest-cabo-model-qualification-20260929.service
test "$(docker inspect --format '{{.Image}}' rockingest-api-1)" = sha256:fb9f7efe96f01951a264f721de871e2383286234e5b6575e5ec7a89e8f8f3756
test ! -e "$stage"
test ! -e /run/rockingest-sealed-source-job-20260929
test "$(systemctl show "$unit" -p LoadState --value)" = not-found
files=(rockingest-sealed-source-job-20260929.mjs rockingest-enqueue-sealed-cabo-20260929.sh rockingest-watch-sealed-cabo-20260929.sh read_cabo_checkpoint_bounded_20260929.sh)
hashes=(f4c273f4492b691aded9c61dd91fec9af3d45ea03462df80d63ae1e436b98c90 8099541504e126a06a6c90536c4ca2664bd52be8e4528da6f986d4226653989f 1c4001277b355c313904c0dea1059ca38eb3f94dbad624e97617a53ec75abbe6 4cf3b05ae5c6f773829804a40dca8cb14d8b864965916224b221f106c7e6ac3f)
names=(sealed-source-job.mjs enqueue.sh watch.sh checkpoint.sh)
for index in 0 1 2 3; do
  incoming="/home/strongsidecar/${files[$index]}"
  test -f "$incoming" && test ! -L "$incoming"
  test "$(sha256sum "$incoming" | cut -d' ' -f1)" = "${hashes[$index]}"
  if [ "$index" != 0 ]; then bash -n "$incoming"; fi
done
checkpoint=$(timeout --signal=TERM --kill-after=5s 30s bash /home/strongsidecar/read_cabo_checkpoint_bounded_20260929.sh)
jq -e '.runId=="ee74c735-c87c-41bc-ae29-36f095750f0f" and .sourceShaMatches==true and .cycleAllowed==true and
  (.status=="queued" or .status=="processing" or .status=="completed") and
  .completedPages>=0 and .completedPages<=121 and .nextPageNumber==(.completedPages+1)' <<<"$checkpoint" >/dev/null
install -d -o root -g root -m 0700 "$stage" /run/rockingest-sealed-source-job-20260929
for index in 0 1 2 3; do
  install -o root -g root -m 0400 "/home/strongsidecar/${files[$index]}" "$stage/${names[$index]}"
  test "$(sha256sum "$stage/${names[$index]}" | cut -d' ' -f1)" = "${hashes[$index]}"
done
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
systemctl show "$unit" -p ActiveState -p SubState -p User -p RuntimeMaxUSec \
  -p MemoryMax -p CPUQuotaPerSecUSec -p NoNewPrivileges -p PrivateNetwork -p ProtectSystem -p ProtectHome
jq '{phase:"cabo_model_watch_started",observedAt,completedPages,nextPageNumber,
  sourceShaMatches,pollSeconds:300,timeoutHours:48,
  machinePrincipal:"machine:sealed-topo-qualification",newCredentials:false,
  modelJobsQueued:0,reviewWrites:0,approvalsCreated:0,catalogProposalWrites:0,productionAcceptance:false}' <<<"$checkpoint"
