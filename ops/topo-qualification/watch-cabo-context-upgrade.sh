#!/usr/bin/env bash
# Retry only lock/admission deferrals; a source or integrity failure stops work.
set -euo pipefail
umask 077
test "$(id -u)" = 0
test "$#" = 0
stage=/srv/topomare-data/release-authority/artifacts/rockingest-cabo-context-upgrade-20260929
model_stage=/srv/topomare-data/release-authority/artifacts/rockingest-cabo-model-qualification-20260929
test "$(stat -c '%u:%g:%a' "$stage")" = 0:0:700
test "$(stat -c '%u:%g:%a' "$stage/upgrade.sh")" = 0:0:400
test "$(sha256sum "$stage/upgrade.sh" | cut -d' ' -f1)" = 35eaa7b9aac2fa6cc9331539e00a86417789192e22b388182085700fb25b9158
deadline=$((SECONDS + 14400))
while (( SECONDS < deadline )); do
  if [ -e "$model_stage/queued.json" ]; then
    printf '{"phase":"cabo_context_upgrade_closed","reason":"model_job_already_queued","productionAcceptance":false}\n'
    exit 0
  fi
  driver_sha=$(sha256sum "$model_stage/sealed-source-job.mjs" | cut -d' ' -f1)
  launcher_sha=$(sha256sum "$model_stage/enqueue.sh" | cut -d' ' -f1)
  if [ "$driver_sha" = d24c86aa32b6489d5cf6649f44fb1fa60afc6539d57cee5718ccf9b62fcd9478 ] &&
     [ "$launcher_sha" = 0e48074e711045f8d6a060ad1054a50402eb165eec7d0d0288d7f47a1ef9769a ]; then
    printf '{"phase":"cabo_context_upgrade_verified","modelJobsQueued":0,"reviewWrites":0,"approvalsCreated":0,"productionAcceptance":false}\n'
    exit 0
  fi
  if bash "$stage/upgrade.sh"; then
    continue
  else
    result=$?
    if [ "$result" != 75 ]; then
      printf '{"phase":"cabo_context_upgrade_stopped","reason":"consumer_check_failed","productionAcceptance":false}\n'
      exit "$result"
    fi
  fi
  sleep 30
done
printf '{"phase":"cabo_context_upgrade_stopped","reason":"bounded_wait_expired","productionAcceptance":false}\n'
exit 75
