#!/usr/bin/env bash
set -euo pipefail

readonly heavy_lease_id=731058197222968115
readonly minimum_memory_kib=1572864
readonly maximum_load=6
readonly maximum_recovery_executor_input_bytes=536870912
readonly maximum_recovery_executor_result_bytes=16384

require_file() {
  [[ -f $1 && ! -L $1 && -s $1 ]] || {
    printf 'required private file is missing or invalid\n' >&2
    exit 64
  }
}

read_secret() {
  require_file "$1"
  local value
  IFS= read -r value <"$1" || [[ -n $value ]]
  [[ -n $value && $value != *[$'\r\n\t ']* ]] || {
    printf 'private file has an invalid value\n' >&2
    exit 64
  }
  printf '%s' "$value"
}

require_file "${DATABASE_URL_FILE:?}"
require_file "${RESTIC_PASSWORD_FILE:?}"
database_url=$(read_secret "$DATABASE_URL_FILE")
readonly database_url
readonly evidence_root="${EVIDENCE_ROOT:?}"
readonly scratch_root="${BACKUP_SCRATCH_ROOT:?}"
readonly repository_root="${RESTIC_REPOSITORY:?}"

[[ $evidence_root == /var/lib/rockingest/evidence && -d $evidence_root && ! -L $evidence_root ]] || {
  printf 'evidence root is not the exact reviewed mount\n' >&2
  exit 64
}
[[ $scratch_root == /var/lib/rockingest/backup-scratch && -d $scratch_root && ! -L $scratch_root ]] || {
  printf 'backup scratch root is not the exact reviewed mount\n' >&2
  exit 64
}
[[ $repository_root == /var/lib/topomare/rockingest/restic-repository \
   && -d $repository_root && ! -L $repository_root \
   && $(stat -c %u -- "$repository_root") == 0 \
   && $(stat -c %g -- "$repository_root") == 0 \
   && $(stat -c %a -- "$repository_root") == 700 \
   && $(/usr/bin/getfacl -cpn -- "$repository_root") == $'user::rwx\ngroup::---\nother::---' ]] || {
  printf 'Restic repository root is not the exact root-only reviewed mount\n' >&2
  exit 64
}
[[ ${RESTIC_RETENTION_DAYS:?} == 30 ]] || {
  printf 'backup retention must remain exactly 30 days\n' >&2
  exit 64
}

record_attempt() {
  local workload=$1 run_id=$2 state=$3 reason=${4:-}
  psql "$database_url" -Xq -v ON_ERROR_STOP=1 \
    -v workload="$workload" -v run_id="$run_id" -v state="$state" -v reason="$reason" <<'SQL'
INSERT INTO heavy_job_attempts (workload, run_id, state, reason_code)
VALUES (:'workload', :'run_id', :'state', NULLIF(:'reason', ''));
SQL
}

host_pressure_ready() {
  local load_one memory_kib
  load_one=$(awk '{print $1}' /proc/loadavg)
  memory_kib=$(awk '/^MemAvailable:/ {print $2; exit}' /proc/meminfo)
  [[ -n $load_one && -n $memory_kib ]] || return 1
  awk -v load_value="$load_one" -v memory_value="$memory_kib" \
    -v max_load_value="$maximum_load" -v min_memory_value="$minimum_memory_kib" \
    'BEGIN { exit ! (load_value < max_load_value && memory_value >= min_memory_value) }'
}

snapshot_keeper_pid=
snapshot_keeper_input_fd=
snapshot_keeper_output_fd=
active_epoch_id=
active_attempt_workload=
active_attempt_run_id=
active_attempt_terminal=true
work_dir=

cleanup() {
  local exit_code=$?
  if [[ -n ${snapshot_keeper_pid:-} ]]; then
    if [[ -n ${snapshot_keeper_input_fd:-} ]]; then
      printf '%s\n' \
        'ROLLBACK;' \
        "SELECT pg_advisory_unlock(${heavy_lease_id});" \
        '\q' 1>&"$snapshot_keeper_input_fd" 2>/dev/null || true
      { exec {snapshot_keeper_input_fd}>&-; } 2>/dev/null || true
    fi
    wait "$snapshot_keeper_pid" 2>/dev/null || true
  fi
  if [[ -n ${snapshot_keeper_output_fd:-} ]]; then
    { exec {snapshot_keeper_output_fd}<&-; } 2>/dev/null || true
  fi
  snapshot_keeper_pid=
  snapshot_keeper_input_fd=
  snapshot_keeper_output_fd=
  if [[ -n ${active_epoch_id:-} ]]; then
    psql "$database_url" -Xq -v ON_ERROR_STOP=1 -v id="$active_epoch_id" <<'SQL' || true
UPDATE backup_recovery_sets
SET status = 'failed', error_code = 'capture_failed', completed_at = now()
WHERE id = :'id' AND status = 'capturing';
SQL
  fi
  if (( exit_code != 0 )) \
     && [[ -n ${active_attempt_workload:-} && -n ${active_attempt_run_id:-} \
        && ${active_attempt_terminal:-true} != true ]]; then
    record_attempt "$active_attempt_workload" "$active_attempt_run_id" failed job_failed || true
    active_attempt_terminal=true
  fi
  if [[ -n ${work_dir:-} ]]; then
    case "$work_dir" in
      "$scratch_root"/run-[0-9a-f-]*) rm -rf -- "$work_dir" ;;
      *) printf 'refused unsafe backup scratch cleanup target\n' >&2 ;;
    esac
  fi
  return "$exit_code"
}
trap cleanup EXIT

begin_attempt() {
  active_attempt_workload=$1
  active_attempt_run_id=$2
  active_attempt_terminal=false
  record_attempt "$active_attempt_workload" "$active_attempt_run_id" started
}

finish_attempt() {
  local state=$1 reason=${2:-}
  record_attempt "$active_attempt_workload" "$active_attempt_run_id" "$state" "$reason"
  active_attempt_terminal=true
}

start_snapshot_keeper() {
  coproc SNAPSHOT_KEEPER {
    exec psql "$database_url" -XAtq -v ON_ERROR_STOP=1
  }
  snapshot_keeper_pid=$SNAPSHOT_KEEPER_PID
  snapshot_keeper_input_fd=${SNAPSHOT_KEEPER[1]}
  snapshot_keeper_output_fd=${SNAPSHOT_KEEPER[0]}
  # Keep psql idle on its stdin after exporting the snapshot. Cleanup can then
  # explicitly roll back and unlock the same session; there is no long-running
  # server query that can outlive a disconnected client.
  printf '%s\n' \
    "SELECT pg_try_advisory_lock(${heavy_lease_id});" \
    'BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;' \
    'SELECT pg_export_snapshot();' >&"$snapshot_keeper_input_fd"
  local acquired
  IFS= read -r acquired <&"$snapshot_keeper_output_fd"
  [[ $acquired == t ]] || return 75
  IFS= read -r exported_snapshot <&"$snapshot_keeper_output_fd"
  [[ $exported_snapshot =~ ^[0-9A-F:-]+$ ]] || return 1
}

recover_interrupted_backup_capture() {
  # The caller holds the global exclusive heavy-job lease. Any row still in
  # capturing state therefore belongs to a process that lost its PostgreSQL
  # session (for example after OOM or host restart), not to a live backup.
  psql "$database_url" -Xq -v ON_ERROR_STOP=1 <<'SQL'
UPDATE backup_recovery_sets
SET status = 'failed', error_code = 'capture_interrupted', completed_at = now()
WHERE status = 'capturing';
SQL
}

manifest_snapshot_paths() {
  local destination=$1
  psql "$database_url" -XAtq -v ON_ERROR_STOP=1 -v snapshot="$exported_snapshot" >"$destination" <<'SQL'
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET TRANSACTION SNAPSHOT :'snapshot';
SELECT DISTINCT storage_path
FROM (
  SELECT storage_path FROM source_documents WHERE NOT (metadata ? 'originalDeletedAt')
  UNION ALL SELECT image_storage_path FROM source_pages WHERE image_storage_path IS NOT NULL
  UNION ALL SELECT storage_path FROM source_assets
  UNION ALL SELECT storage_path FROM extraction_artifacts WHERE storage_path IS NOT NULL
  UNION ALL SELECT content_storage_path FROM web_page_versions
  UNION ALL SELECT screenshot_storage_path FROM web_page_versions WHERE screenshot_storage_path IS NOT NULL
  UNION ALL SELECT manifest_storage_path FROM web_snapshots
  UNION ALL SELECT archive_storage_path FROM web_snapshots WHERE archive_storage_path IS NOT NULL
) referenced(storage_path)
ORDER BY storage_path;
COMMIT;
SQL
}

build_evidence_manifest() {
  local paths_file=$1 manifest_file=$2 restic_files=$3 path relative digest resolved
  : >"$manifest_file"
  : >"$restic_files"
  while IFS= read -r path; do
    [[ $path == "$evidence_root"/* && $path != *$'\n'* && $path != *$'\r'* ]] || {
      printf 'database references evidence outside the immutable mount\n' >&2
      return 1
    }
    relative=${path#"$evidence_root"/}
    [[ -n $relative && $relative != /* && $relative != *//* \
       && $relative =~ ^[A-Za-z0-9._/-]+$ \
       && /$relative/ != */../* && /$relative/ != */./* ]] || {
      printf 'database contains an unsafe evidence path\n' >&2
      return 1
    }
    resolved=$(readlink -e -- "$path")
    [[ $resolved == "$path" && -f $path && ! -L $path ]] || {
      printf 'database-referenced evidence is missing or indirect\n' >&2
      return 1
    }
    digest=$(sha256sum -- "$path" | awk '{print $1}')
    printf '%s  %s\n' "$digest" "$relative" >>"$manifest_file"
    printf '%s\n' "$path" >>"$restic_files"
  done <"$paths_file"
}

verify_evidence_manifest() {
  local root=$1 manifest=$2 object_count=$3
  [[ $object_count =~ ^[0-9]+$ ]] || return 1
  if (( object_count == 0 )); then
    [[ ! -s $manifest ]] || {
      printf 'zero-object evidence manifest is not empty\n' >&2
      return 1
    }
    return 0
  fi
  [[ -d $root && ! -L $root ]] || {
    printf 'non-empty evidence manifest has no restored evidence root\n' >&2
    return 1
  }
  (cd "$root" && sha256sum --check --strict "$manifest" >/dev/null)
}

run_recovery_executor() {
  local run_id=$1 epoch_id=$2 restic_snapshot=$3 dump_path=$4 manifest_path=$5
  local dump_sha=$6 manifest_sha=$7 object_count=$8 result_path=$9
  local mode host port user private_key known_hosts image release_commit request_path
  local request_sha result_raw result_canonical result_sha payload_bytes local_executor
  local -a executor_command ssh_arguments

  mode=${RECOVERY_EXECUTOR_MODE:?}
  host=${RECOVERY_EXECUTOR_HOST:?}
  port=${RECOVERY_EXECUTOR_PORT:?}
  user=${RECOVERY_EXECUTOR_USER:?}
  private_key=${RECOVERY_EXECUTOR_SSH_PRIVATE_KEY_FILE:?}
  known_hosts=${RECOVERY_EXECUTOR_SSH_KNOWN_HOSTS_FILE:?}
  image=${ROCKINGEST_DATABASE_IMAGE:?}
  release_commit=${ROCKINGEST_RELEASE_COMMIT:?}
  [[ $mode =~ ^(local|pinned-ssh)$ \
     && $host =~ ^[A-Za-z0-9.-]{1,253}$ && $port =~ ^[0-9]{1,5}$ \
     && $port -ge 1 && $port -le 65535 \
     && ( $mode == local || $port -ge 1024 ) \
     && $user == topomare-recovery-executor \
     && $image =~ ^(ghcr\.io/batestinha|(127\.0\.0\.1|169\.254\.74\.1):[1-9][0-9]{0,4}/topomare)/rockingest-database@sha256:[a-f0-9]{64}$ \
     && $release_commit =~ ^[a-f0-9]{40}$ ]] || {
    printf 'recovery executor configuration is outside the reviewed interface\n' >&2
    return 65
  }

  request_path=$work_dir/recovery-executor-request.json
  jq -cnS \
    --arg runId "$run_id" \
    --arg backupRecoverySetId "$epoch_id" \
    --arg resticSnapshotId "$restic_snapshot" \
    --arg databaseDumpSha256 "$dump_sha" \
    --arg evidenceManifestSha256 "$manifest_sha" \
    --argjson evidenceObjectCount "$object_count" \
    --arg releaseCommit "$release_commit" \
    '{
      schemaVersion:"rockingest.recovery-executor-request.v1",
      runId:$runId,
      backupRecoverySetId:$backupRecoverySetId,
      resticSnapshotId:$resticSnapshotId,
      databaseDumpSha256:$databaseDumpSha256,
      evidenceManifestSha256:$evidenceManifestSha256,
      evidenceObjectCount:$evidenceObjectCount,
      releaseCommit:$releaseCommit
    }' >"$request_path"
  request_sha=$(sha256sum -- "$request_path" | awk '{print $1}')
  payload_bytes=$(( $(stat -c %s -- "$dump_path") \
    + $(stat -c %s -- "$manifest_path") + $(stat -c %s -- "$request_path") + 20480 ))
  [[ $payload_bytes -le $maximum_recovery_executor_input_bytes ]] || {
    printf 'recovery executor payload exceeds the fixed remote boundary\n' >&2
    return 65
  }

  if [[ $mode == local ]]; then
    local_executor=/usr/local/bin/rockingest-recovery-executor
    [[ -x $local_executor && $(findmnt -no FSTYPE /work) == tmpfs ]] || {
      printf 'local recovery executor or its tmpfs work root is unavailable\n' >&2
      return 69
    }
    executor_command=("$local_executor")
  else
    require_file "$private_key"
    require_file "$known_hosts"
    known_host_endpoint=$host
    [[ $port == 22 ]] || known_host_endpoint="[$host]:$port"
    [[ $(wc -l <"$known_hosts") == 1 ]]
    IFS=' ' read -r recorded_endpoint recorded_type recorded_key recorded_extra <"$known_hosts"
    [[ $recorded_endpoint == "$known_host_endpoint" && $recorded_type == ssh-ed25519 \
       && $recorded_key =~ ^[A-Za-z0-9+/]+={0,2}$ && -z $recorded_extra ]] || {
      printf 'pinned recovery executor host key does not bind the selected endpoint\n' >&2
      return 65
    }
    ssh_arguments=(
      -T -F /dev/null
      -i "$private_key"
      -p "$port"
      -o BatchMode=yes
      -o IdentitiesOnly=yes
      -o IdentityAgent=none
      -o PreferredAuthentications=publickey
      -o PasswordAuthentication=no
      -o KbdInteractiveAuthentication=no
      -o GSSAPIAuthentication=no
      -o StrictHostKeyChecking=yes
      -o "UserKnownHostsFile=$known_hosts"
      -o GlobalKnownHostsFile=/dev/null
      -o HostKeyAlgorithms=ssh-ed25519
      -o UpdateHostKeys=no
      -o CheckHostIP=yes
      -o ConnectTimeout=10
      -o ConnectionAttempts=1
      -o ServerAliveInterval=15
      -o ServerAliveCountMax=3
      -o ClearAllForwardings=yes
      -o ForwardAgent=no
      -o RequestTTY=no
      -o PermitLocalCommand=no
      -o ControlMaster=no
      -o ControlPath=none
      -o LogLevel=ERROR
    )
    executor_command=(/usr/bin/ssh "${ssh_arguments[@]}" "$user@$host" "restore-rehearsal $image")
  fi
  tar --format=ustar --sort=name --mtime=@0 --owner=0 --group=0 --numeric-owner \
    --mode=u+rw,go-rwx -cf - \
    -C "$(dirname -- "$dump_path")" "$(basename -- "$dump_path")" \
    -C "$(dirname -- "$manifest_path")" "$(basename -- "$manifest_path")" \
    -C "$(dirname -- "$request_path")" \
      --transform='s/^recovery-executor-request\.json$/request.json/' \
      "$(basename -- "$request_path")" \
    | "${executor_command[@]}" \
    | dd of="$result_path" bs=1 count=$((maximum_recovery_executor_result_bytes + 1)) \
        iflag=fullblock status=none
  [[ $(stat -c %s -- "$result_path") -gt 0 \
     && $(stat -c %s -- "$result_path") -le $maximum_recovery_executor_result_bytes ]] || {
    printf 'recovery executor result exceeds the fixed response boundary\n' >&2
    return 65
  }

  result_raw=$(<"$result_path")
  result_canonical=$(jq -cS . "$result_path")
  [[ -n $result_raw && $result_raw == "$result_canonical" ]] || {
    printf 'recovery executor result is not exact canonical JSON\n' >&2
    return 65
  }
  jq -e \
    --arg requestSha256 "$request_sha" \
    --arg runId "$run_id" \
    --arg backupRecoverySetId "$epoch_id" \
    --arg resticSnapshotId "$restic_snapshot" \
    --arg releaseCommit "$release_commit" '
      keys == [
        "backupRecoverySetId", "checks", "releaseCommit", "requestSha256",
        "resticSnapshotId", "runId", "schemaVersion"
      ]
      and .schemaVersion == "rockingest.recovery-executor-result.v1"
      and .requestSha256 == $requestSha256
      and .runId == $runId
      and .backupRecoverySetId == $backupRecoverySetId
      and .resticSnapshotId == $resticSnapshotId
      and .releaseCommit == $releaseCommit
      and (.checks | keys == [
        "databaseInvariants", "evidenceReferences", "migrationLedger",
        "runtimeAcls", "sealedProposals", "submissionReceipts"
      ])
      and (.checks | all(.[]; . == true))
    ' "$result_path" >/dev/null || {
    printf 'recovery executor result is not bound to the exact request and release\n' >&2
    return 65
  }
  result_sha=$(sha256sum -- "$result_path" | awk '{print $1}')
  printf '%s\t%s' "$request_sha" "$result_sha"
}

run_backup() {
  local run_id epoch_id database_dump paths_file manifest_file files_file
  local dump_sha manifest_sha object_count restic_output restic_snapshot
  run_id=$(cat /proc/sys/kernel/random/uuid)
  if ! host_pressure_ready; then
    record_attempt backup "$run_id" pressure_paused host_pressure
    exit 75
  fi
  begin_attempt backup "$run_id"
  if ! start_snapshot_keeper; then
    finish_attempt lease_busy heavy_lease
    exit 75
  fi
  recover_interrupted_backup_capture
  epoch_id=$(psql "$database_url" -XAtq -v ON_ERROR_STOP=1 -v run_id="$run_id" <<'SQL'
INSERT INTO backup_recovery_sets (id, status)
VALUES (:'run_id', 'capturing')
RETURNING id;
SQL
  )
  active_epoch_id=$epoch_id
  work_dir="$scratch_root/run-$epoch_id"
  install -d -m 0700 -- "$work_dir"
  database_dump="$work_dir/database.dump"
  paths_file="$work_dir/evidence-paths.txt"
  manifest_file="$work_dir/evidence-manifest.sha256"
  files_file="$work_dir/restic-files.txt"
  pg_dump "$database_url" --format=custom --no-owner --snapshot="$exported_snapshot" \
    --exclude-schema=tiger --exclude-schema=tiger_data --exclude-schema=topology \
    --exclude-table-data=public.spatial_ref_sys \
    --file="$database_dump"
  manifest_snapshot_paths "$paths_file"
  build_evidence_manifest "$paths_file" "$manifest_file" "$files_file"
  dump_sha=$(sha256sum -- "$database_dump" | awk '{print $1}')
  manifest_sha=$(sha256sum -- "$manifest_file" | awk '{print $1}')
  object_count=$(wc -l <"$manifest_file")
  restic_output="$work_dir/restic-output.json"
  restic backup "$database_dump" "$manifest_file" --files-from "$files_file" \
    --host rockingest-production --tag rockingest-recovery-set --tag "epoch:$epoch_id" \
    --json >"$restic_output"
  restic_snapshot=$(jq -r -s '[.[] | select(.message_type == "summary")][-1].snapshot_id // empty' \
    "$restic_output")
  [[ $restic_snapshot =~ ^[a-f0-9]{64}$ ]] || {
    printf 'Restic did not return an immutable snapshot identifier\n' >&2
    return 1
  }
  verify_evidence_manifest "$evidence_root" "$manifest_file" "$object_count"
  psql "$database_url" -Xq -v ON_ERROR_STOP=1 \
    -v id="$epoch_id" -v snapshot="$exported_snapshot" -v dump_sha="$dump_sha" \
    -v manifest_sha="$manifest_sha" -v object_count="$object_count" \
    -v restic_snapshot="$restic_snapshot" <<'SQL'
UPDATE backup_recovery_sets
SET database_snapshot = :'snapshot', status = 'completed',
    database_dump_sha256 = :'dump_sha', evidence_manifest_sha256 = :'manifest_sha',
    evidence_object_count = :'object_count', restic_snapshot_id = :'restic_snapshot',
    completed_at = now()
WHERE id = :'id' AND status = 'capturing';
SQL
  active_epoch_id=
  restic forget --keep-within 30d --tag rockingest-recovery-set --prune
  finish_attempt completed
}

run_restore_rehearsal() {
  local run_id record epoch_id restic_snapshot expected_dump_sha expected_manifest_sha expected_object_count
  local restore_root dump_path manifest_path restored_evidence actual_dump_sha actual_manifest_sha actual_object_count
  local receipt_json receipt_sha completed_at compute_result compute_result_path
  local compute_request_sha compute_result_sha release_commit
  run_id=$(cat /proc/sys/kernel/random/uuid)
  if ! host_pressure_ready; then
    record_attempt restore_rehearsal "$run_id" pressure_paused host_pressure
    exit 75
  fi
  begin_attempt restore_rehearsal "$run_id"
  if ! start_snapshot_keeper; then
    finish_attempt lease_busy heavy_lease
    exit 75
  fi
  record=$(psql "$database_url" -XAtq -F $'\t' -v ON_ERROR_STOP=1 -c \
    "SELECT id, restic_snapshot_id, database_dump_sha256, evidence_manifest_sha256, evidence_object_count FROM backup_recovery_sets WHERE status='completed' ORDER BY completed_at DESC LIMIT 1")
  IFS=$'\t' read -r epoch_id restic_snapshot expected_dump_sha expected_manifest_sha expected_object_count <<<"$record"
  [[ $epoch_id =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ \
     && $restic_snapshot =~ ^[a-f0-9]{64}$ \
     && $expected_dump_sha =~ ^[a-f0-9]{64}$ && $expected_manifest_sha =~ ^[a-f0-9]{64}$ \
     && $expected_object_count =~ ^[0-9]+$ ]] || {
    printf 'no completed recovery set is available for rehearsal\n' >&2
    exit 69
  }
  work_dir="$scratch_root/run-$run_id"
  restore_root="$work_dir/restore"
  install -d -m 0700 -- "$work_dir"
  install -d -m 0700 -- "$restore_root"
  restic restore "$restic_snapshot" --target "$restore_root"
  mapfile -t dump_matches < <(find "$restore_root$scratch_root" -type f -name database.dump -print)
  mapfile -t manifest_matches < <(find "$restore_root$scratch_root" -type f -name evidence-manifest.sha256 -print)
  [[ ${#dump_matches[@]} == 1 && ${#manifest_matches[@]} == 1 ]] || {
    printf 'recovery set has an ambiguous database dump or evidence manifest\n' >&2
    exit 65
  }
  dump_path=${dump_matches[0]}
  manifest_path=${manifest_matches[0]}
  actual_dump_sha=$(sha256sum -- "$dump_path" | awk '{print $1}')
  actual_manifest_sha=$(sha256sum -- "$manifest_path" | awk '{print $1}')
  actual_object_count=$(wc -l <"$manifest_path")
  [[ $actual_dump_sha == "$expected_dump_sha" \
     && $actual_manifest_sha == "$expected_manifest_sha" \
     && $actual_object_count == "$expected_object_count" ]] || {
    printf 'recovery-set hashes or evidence count differ from the immutable database receipt\n' >&2
    exit 65
  }
  restored_evidence="$restore_root${evidence_root}"
  if [[ -e $restored_evidence && ( ! -d $restored_evidence || -L $restored_evidence ) ]]; then
    printf 'restored evidence root is not a real directory\n' >&2
    exit 65
  fi
  verify_evidence_manifest "$restored_evidence" "$manifest_path" "$actual_object_count"

  compute_result_path=$work_dir/recovery-executor-result.json
  compute_result=$(run_recovery_executor \
    "$run_id" "$epoch_id" "$restic_snapshot" "$dump_path" "$manifest_path" \
    "$actual_dump_sha" "$actual_manifest_sha" "$actual_object_count" "$compute_result_path")
  IFS=$'\t' read -r compute_request_sha compute_result_sha <<<"$compute_result"
  [[ $compute_request_sha =~ ^[a-f0-9]{64}$ \
     && $compute_result_sha =~ ^[a-f0-9]{64}$ ]] || {
    printf 'recovery executor receipts are invalid\n' >&2
    exit 65
  }

  completed_at=$(date -u +%Y-%m-%dT%H:%M:%S.%6NZ)
  release_commit=${ROCKINGEST_RELEASE_COMMIT:?}
  receipt_json=$(jq -cnS --arg recoverySetId "$epoch_id" --arg snapshot "$restic_snapshot" \
    --arg completedAt "$completed_at" --arg requestSha256 "$compute_request_sha" \
    --arg resultSha256 "$compute_result_sha" --arg releaseCommit "$release_commit" \
    '{
      schemaVersion:"rockingest.restore-rehearsal-receipt.v2",
      backupRecoverySetId:$recoverySetId,
      resticSnapshotId:$snapshot,
      completedAt:$completedAt,
      compute:{
        executor:(env.RECOVERY_EXECUTOR_MODE // "unknown"),
        releaseCommit:$releaseCommit,
        requestSha256:$requestSha256,
        resultSha256:$resultSha256
      },
      checks:{
        databaseInvariants:true,
        runtimeAcls:true,
        migrationLedger:true,
        evidenceHashes:true,
        evidenceReferences:true,
        sealedProposals:true,
        submissionReceipts:true
      }
    }')
  receipt_sha=$(printf '%s' "$receipt_json" | sha256sum | awk '{print $1}')
  psql "$database_url" -Xq -v ON_ERROR_STOP=1 -v set_id="$epoch_id" \
    -v snapshot="$restic_snapshot" -v completed_at="$completed_at" \
    -v receipt_sha="$receipt_sha" <<'SQL'
INSERT INTO restore_rehearsal_receipts (
  backup_recovery_set_id, restic_snapshot_id, database_invariants_valid,
  runtime_acls_valid, migration_ledger_valid, evidence_hashes_valid,
  sealed_proposals_valid, submission_receipts_valid, completed_at, receipt_sha256
) VALUES (
  :'set_id', :'snapshot', true, true, true, true, true, true,
  :'completed_at'::timestamptz, :'receipt_sha'
);
SQL
  finish_attempt completed
}

case "${BACKUP_MODE:-backup}" in
  init)
    restic init
    ;;
  backup)
    run_backup
    ;;
  restore-rehearsal)
    run_restore_rehearsal
    ;;
  *)
    printf 'BACKUP_MODE must be init, backup, or restore-rehearsal\n' >&2
    exit 64
    ;;
esac
