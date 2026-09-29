#!/usr/bin/env bash
set -euo pipefail
test "$(id -u)" = 0
test "$#" = 0
stage=/srv/topomare-data/release-authority/artifacts/rockingest-cabo-model-qualification-20260929
test "$(stat -c '%u:%g:%a' "$stage")" = 0:0:700
systemctl show rockingest-cabo-model-qualification-20260929.service \
  -p ActiveState -p SubState -p ExecMainStatus -p Result -p MemoryCurrent
if test -f "$stage/status.json"; then
  jq '{schemaVersion,observedAt,runId,status,completedPages,nextPageNumber,
    sourceShaMatches,reviewWrites,approvalsCreated,productionAcceptance}' "$stage/status.json"
fi
if test -f "$stage/queued.json"; then
  jq '{schemaVersion,checkedAt,environment,action,machinePrincipal,documentId,runId,sourceSha256,
    sourceEvidenceSha256,completedSourcePages,routeRows,jobId,jobState,modelJobsQueued,existingJobReused,
    reviewWrites,approvalsCreated,catalogProposalWrites,productionAcceptance}' "$stage/queued.json"
fi
