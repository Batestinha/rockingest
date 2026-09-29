#!/usr/bin/env bash
set -euo pipefail
test "$(id -u)" = 0
test "$#" = 0
stage=/srv/topomare-data/release-authority/artifacts/rockingest-cabo-model-qualification-20260929
systemctl show rockingest-cabo-context-upgrade-20260929.service \
  -p ActiveState -p SubState -p Result -p ExecMainStatus -p MemoryCurrent \
  -p RuntimeMaxUSec -p MemoryMax -p CPUQuotaPerSecUSec \
  -p NoNewPrivileges -p PrivateNetwork -p ProtectSystem
driver_sha=$(sha256sum "$stage/sealed-source-job.mjs" | cut -d' ' -f1)
launcher_sha=$(sha256sum "$stage/enqueue.sh" | cut -d' ' -f1)
queued=false
if [ -e "$stage/queued.json" ]; then queued=true; fi
jq -n --arg driver "$driver_sha" --arg launcher "$launcher_sha" --argjson queued "$queued" \
  '{schemaVersion:"rockingest.cabo-context-upgrade-status.v1",
    driverSha256:$driver,launcherSha256:$launcher,
    contextGuardUpgraded:($driver=="d24c86aa32b6489d5cf6649f44fb1fa60afc6539d57cee5718ccf9b62fcd9478" and
      $launcher=="0e48074e711045f8d6a060ad1054a50402eb165eec7d0d0288d7f47a1ef9769a"),
    modelReceiptPresent:$queued,reviewWrites:0,approvalsCreated:0,productionAcceptance:false}'
