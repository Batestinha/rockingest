#!/usr/bin/env bash
# Wait for native completion; queue exactly one source-bound machine job.
set -euo pipefail
umask 077
test "$(id -u)" = 0
test "$#" = 0
stage=/srv/topomare-data/release-authority/artifacts/rockingest-cabo-model-qualification-20260929
test "$(stat -c '%u:%g:%a' "$stage")" = 0:0:700
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
last_state=''
while true; do
  if ! timeout --signal=TERM --kill-after=5s 30s bash "$stage/checkpoint.sh" >"$scratch/checkpoint.json" 2>"$scratch/private-error"; then
    printf '{"phase":"cabo_model_watch_failed","stage":"checkpoint","productionAcceptance":false}\n'
    exit 1
  fi
  jq -e '.runId=="ee74c735-c87c-41bc-ae29-36f095750f0f" and .sourceShaMatches==true and
    .cycleAllowed==true and (.status=="queued" or .status=="processing" or .status=="completed") and
    (.completedPages|type)=="number" and .completedPages>=0 and .completedPages<=121 and
    (.completedPages|floor)==.completedPages and .nextPageNumber==(.completedPages+1) and
    (.status!="completed" or .completedPages==121)' "$scratch/checkpoint.json" >/dev/null
  state=$(jq -c '{status,completedPages}' "$scratch/checkpoint.json")
  if [ "$state" != "$last_state" ]; then
    jq -c '{phase:"cabo_model_watch_wait",observedAt,status,completedPages,productionAcceptance:false}' "$scratch/checkpoint.json"
    last_state=$state
  fi
  jq '{schemaVersion:"rockingest.cabo-model-watch-status.v1",observedAt,runId,status,
    completedPages,nextPageNumber,sourceShaMatches,reviewWrites:0,approvalsCreated:0,productionAcceptance:false}' \
    "$scratch/checkpoint.json" >"$stage/status.json.tmp"
  mv "$stage/status.json.tmp" "$stage/status.json"
  if jq -e '.status=="completed" and .completedPages==121' "$scratch/checkpoint.json" >/dev/null; then
    if ! timeout --signal=TERM --kill-after=10s 5700s bash "$stage/enqueue.sh" \
      >"$scratch/job.json" 2>"$scratch/private-error"; then
      printf '{"phase":"cabo_model_watch_failed","stage":"native_enqueue","productionAcceptance":false}\n'
      jq -Rc 'fromjson? | select(.phase=="sealed_source_machine_job_failed") | {phase,type,code,exitCode}' "$scratch/job.json"
      exit 1
    fi
    jq -e '.schemaVersion=="rockingest.sealed-source-machine-job.v1" and .reviewWrites==0 and
      .approvalsCreated==0 and .catalogProposalWrites==0 and .productionAcceptance==false' "$scratch/job.json" >/dev/null
    install -o root -g root -m 0600 "$scratch/job.json" "$stage/queued.json.tmp"
    ln "$stage/queued.json.tmp" "$stage/queued.json"
    rm "$stage/queued.json.tmp"
    cat "$stage/queued.json"
    exit 0
  fi
  sleep 300
done
