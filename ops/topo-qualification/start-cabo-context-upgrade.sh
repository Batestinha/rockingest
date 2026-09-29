#!/usr/bin/env bash
set -euo pipefail
umask 077
test "$(id -u)" = 0
test "$#" = 0
stage=/srv/topomare-data/release-authority/artifacts/rockingest-cabo-context-upgrade-20260929
model_stage=/srv/topomare-data/release-authority/artifacts/rockingest-cabo-model-qualification-20260929
unit=rockingest-cabo-context-upgrade-20260929.service
test ! -e "$stage"
test "$(stat -c '%u:%g:%a' "$model_stage")" = 0:0:700
test ! -e "$model_stage/queued.json"
test "$(systemctl show "$unit" -p LoadState --value)" = not-found
test "$(systemctl show rockingest-cabo-model-qualification-20260929.service -p ActiveState --value)" = active
files=(rockingest-upgrade-sealed-cabo-watch-20260929.sh rockingest-watch-cabo-context-upgrade-20260929.sh)
hashes=(35eaa7b9aac2fa6cc9331539e00a86417789192e22b388182085700fb25b9158 52f1876284dca9ae10324e58b2804b2f61274907e89f95002814d64b651f27a0)
names=(upgrade.sh watch.sh)
for index in 0 1; do
  incoming="/home/strongsidecar/${files[$index]}"
  test -f "$incoming" && test ! -L "$incoming"
  test "$(sha256sum "$incoming" | cut -d' ' -f1)" = "${hashes[$index]}"
  bash -n "$incoming"
done
install -d -o root -g root -m 0700 "$stage"
for index in 0 1; do
  install -o root -g root -m 0400 "/home/strongsidecar/${files[$index]}" "$stage/${names[$index]}"
  test "$(sha256sum "$stage/${names[$index]}" | cut -d' ' -f1)" = "${hashes[$index]}"
done
systemd-run --quiet --unit "$unit" --service-type=exec \
  --property=User=root --property=UMask=0077 \
  --property=RuntimeMaxSec=14460 --property=MemoryMax=134217728 \
  --property=CPUQuota=5% --property=Nice=19 \
  --property=NoNewPrivileges=yes --property=PrivateTmp=yes \
  --property=PrivateNetwork=yes --property=ProtectHome=read-only \
  --property=ProtectSystem=strict \
  --property="ReadWritePaths=$model_stage /run/rockingest-sealed-source-job-20260929 /run/topomare /run/lock" \
  --property=RestrictAddressFamilies=AF_UNIX \
  --setenv=PATH=/usr/bin:/bin /usr/bin/bash "$stage/watch.sh"
systemctl show "$unit" -p ActiveState -p SubState -p RuntimeMaxUSec \
  -p MemoryMax -p CPUQuotaPerSecUSec -p NoNewPrivileges -p PrivateNetwork -p ProtectSystem
printf '{"phase":"cabo_context_upgrade_wait_started","pollSeconds":30,"timeoutHours":4,"modelJobsQueued":0,"reviewWrites":0,"approvalsCreated":0,"productionAcceptance":false}\n'
