#!/usr/bin/env bash
set -euo pipefail
umask 077

readonly maximum_input_bytes=536870912
readonly restore_postgres_uid=999
readonly restore_postgres_gid=999
readonly work_root="${ROCKINGEST_RECOVERY_EXECUTOR_WORK_ROOT:-/work}"

[[ $(id -u) == 0 ]] || { printf 'recovery executor requires container root\n' >&2; exit 77; }
[[ $work_root == /work && -d $work_root && ! -L $work_root ]] || {
  printf 'recovery executor work root is not the exact tmpfs mount\n' >&2
  exit 64
}
[[ $(id -u postgres) == "$restore_postgres_uid" \
   && $(id -g postgres) == "$restore_postgres_gid" ]] || {
  printf 'pinned restore postgres identity drifted\n' >&2
  exit 65
}

input_tar=$work_root/input.tar
input_dir=$work_root/input
pgdata=$work_root/postgres
socket_dir=$work_root/socket
restore_postgres_pid=

stop_restore_postgres() {
  local pid=${restore_postgres_pid:-}
  if [[ -z $pid && -f $pgdata/postmaster.pid ]]; then
    IFS= read -r pid <"$pgdata/postmaster.pid" || true
  fi
  if [[ $pid =~ ^[1-9][0-9]*$ ]] && kill -0 "$pid" 2>/dev/null; then
    if ! runuser -u postgres -- pg_ctl -D "$pgdata" -m immediate -w -t 15 stop \
      >/dev/null 2>&1; then
      kill -0 "$pid" 2>/dev/null && return 1
    fi
  fi
  restore_postgres_pid=
}

cleanup() {
  local exit_code=$?
  if ! stop_restore_postgres; then
    printf 'temporary restore PostgreSQL process did not stop\n' >&2
    return 70
  fi
  return "$exit_code"
}
trap cleanup EXIT

# Read one byte beyond the contract maximum so an oversized stream cannot be
# mistaken for a valid truncated request.
dd of="$input_tar" bs=1M count=513 iflag=fullblock status=none
input_size=$(stat -c %s -- "$input_tar")
[[ $input_size -gt 0 && $input_size -le $maximum_input_bytes ]] || {
  printf 'recovery executor input exceeds the fixed limit\n' >&2
  exit 65
}

mapfile -t input_entries < <(tar -tf "$input_tar" | LC_ALL=C sort)
expected_entries=(database.dump evidence-manifest.sha256 request.json)
mapfile -t expected_entries < <(printf '%s\n' "${expected_entries[@]}" | LC_ALL=C sort)
[[ ${input_entries[*]} == "${expected_entries[*]}" ]] || {
  printf 'recovery executor input shape is invalid\n' >&2
  exit 65
}
mapfile -t input_types < <(tar -tvf "$input_tar" | cut -c1)
[[ ${#input_types[@]} == 3 ]] || exit 65
for input_type in "${input_types[@]}"; do
  [[ $input_type == - ]] || {
    printf 'recovery executor input contains a non-regular member\n' >&2
    exit 65
  }
done
expanded_bytes=$(tar -tvf "$input_tar" | awk '$1 ~ /^-/ {sum += $3} END {print sum+0}')
[[ $expanded_bytes -gt 0 && $expanded_bytes -le $maximum_input_bytes ]] || {
  printf 'recovery executor input expands beyond its fixed limit\n' >&2
  exit 65
}
install -d -o 0 -g 0 -m 0700 -- "$input_dir"
tar -xf "$input_tar" --no-same-owner --no-same-permissions -C "$input_dir"
for input_name in "${expected_entries[@]}"; do
  [[ -f $input_dir/$input_name && ! -L $input_dir/$input_name ]] || exit 65
done

request_file=$input_dir/request.json
request_raw=$(<"$request_file")
if ! request_canonical=$(jq -cS . "$request_file" 2>/dev/null); then
  printf 'recovery executor request is not valid JSON\n' >&2
  exit 65
fi
[[ -n $request_raw && $request_raw == "$request_canonical" ]] || {
  printf 'recovery executor request is not exact canonical JSON\n' >&2
  exit 65
}
jq -e '
  keys == [
    "backupRecoverySetId", "databaseDumpSha256", "evidenceManifestSha256",
    "evidenceObjectCount", "releaseCommit", "resticSnapshotId", "runId",
    "schemaVersion"
  ]
  and .schemaVersion == "rockingest.recovery-executor-request.v1"
  and (.runId | test("^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$"))
  and (.backupRecoverySetId | test("^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$"))
  and (.resticSnapshotId | test("^[a-f0-9]{64}$"))
  and (.databaseDumpSha256 | test("^[a-f0-9]{64}$"))
  and (.evidenceManifestSha256 | test("^[a-f0-9]{64}$"))
  and (.evidenceObjectCount | type == "number" and . >= 0 and . <= 536870912 and floor == .)
  and (.releaseCommit | test("^[a-f0-9]{40}$"))
' "$request_file" >/dev/null || {
  printf 'recovery executor request schema is invalid\n' >&2
  exit 65
}

run_id=$(jq -er .runId "$request_file")
epoch_id=$(jq -er .backupRecoverySetId "$request_file")
restic_snapshot=$(jq -er .resticSnapshotId "$request_file")
expected_dump_sha=$(jq -er .databaseDumpSha256 "$request_file")
expected_manifest_sha=$(jq -er .evidenceManifestSha256 "$request_file")
expected_object_count=$(jq -er .evidenceObjectCount "$request_file")
release_commit=$(jq -er .releaseCommit "$request_file")
dump_path=$input_dir/database.dump
manifest_path=$input_dir/evidence-manifest.sha256

[[ $(sha256sum -- "$dump_path" | awk '{print $1}') == "$expected_dump_sha" \
   && $(sha256sum -- "$manifest_path" | awk '{print $1}') == "$expected_manifest_sha" \
   && $(wc -l <"$manifest_path") == "$expected_object_count" ]] || {
  printf 'recovery executor payload differs from its immutable request\n' >&2
  exit 65
}
if (( expected_object_count == 0 )); then
  [[ ! -s $manifest_path ]] || exit 65
else
  awk '
    $0 !~ /^[a-f0-9]{64}  [A-Za-z0-9._\/-]+$/ { exit 1 }
    substr($0, 67) ~ /(^|\/)\.\.?($|\/)/ { exit 1 }
    previous != "" && $0 <= previous { exit 1 }
    { previous = $0 }
  ' "$manifest_path" || {
    printf 'recovery executor evidence manifest is unsafe or non-canonical\n' >&2
    exit 65
  }
fi

/usr/bin/setfacl --modify "user:${restore_postgres_uid}:--x" -- "$work_root"
work_acl=$(/usr/bin/getfacl -cpn -- "$work_root")
printf -v expected_work_acl \
  'user::rwx\nuser:%s:--x\ngroup::---\nmask::--x\nother::---' \
  "$restore_postgres_uid"
[[ $work_acl == "$expected_work_acl" \
   && $(stat -c %u -- "$work_root") == 0 \
   && $(stat -c %g -- "$work_root") == 0 \
   && $(stat -c %a -- "$work_root") == 710 ]] || {
  printf 'recovery executor tmpfs ACL is not exact\n' >&2
  exit 65
}
install -d -o postgres -g postgres -m 0700 -- "$pgdata" "$socket_dir"
runuser -u postgres -- initdb -D "$pgdata" --auth=trust --no-locale >/dev/null
runuser -u postgres -- pg_ctl -D "$pgdata" -o "-k $socket_dir -h ''" -w start >/dev/null
restore_postgres_pid=$(head -n 1 "$pgdata/postmaster.pid")
psql -h "$socket_dir" -U postgres -d postgres -Xq -v ON_ERROR_STOP=1 >/dev/null <<'SQL'
CREATE ROLE climbing_migrator NOLOGIN;
CREATE ROLE climbing_runtime NOLOGIN;
CREATE ROLE climbing_backup NOLOGIN;
CREATE ROLE climbing_api NOLOGIN;
CREATE DATABASE rockingest_restore;
SQL
if pg_restore --list "$dump_path" | grep -Eq '(^|[^A-Za-z0-9_])climbing_model_proxy([^A-Za-z0-9_]|$)'; then
  # Existing encrypted pre-retirement backups retain historical ACL records.
  # A temporary NOLOGIN compatibility principal exists only inside this
  # networkless tmpfs restore and is never provisioned on the state host.
  psql -h "$socket_dir" -U postgres -d postgres -Xq -v ON_ERROR_STOP=1 \
    -c 'CREATE ROLE climbing_model_proxy NOLOGIN'
fi
pg_restore -h "$socket_dir" -U postgres -d rockingest_restore \
  --exit-on-error --no-owner "$dump_path"
psql -h "$socket_dir" -U postgres -d rockingest_restore -Xq -v ON_ERROR_STOP=1 \
  -f /opt/rockingest/backup/verify-restored.sql >/dev/null

restored_paths_file=$work_root/restored-database-evidence-paths.txt
restored_references_file=$work_root/restored-database-evidence-references.txt
manifest_references_file=$work_root/manifest-evidence-references.txt
psql -h "$socket_dir" -U postgres -d rockingest_restore -XAtq -v ON_ERROR_STOP=1 \
  >"$restored_paths_file" <<'SQL'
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
SQL
: >"$restored_references_file"
while IFS= read -r path; do
  [[ $path == /var/lib/rockingest/evidence/* && $path != *$'\r'* ]] || {
    printf 'restored database references evidence outside the immutable root\n' >&2
    exit 65
  }
  relative=${path#/var/lib/rockingest/evidence/}
  [[ -n $relative && $relative != /* && $relative != *//* \
     && $relative =~ ^[A-Za-z0-9._/-]+$ \
     && /$relative/ != */../* && /$relative/ != */./* ]] || {
    printf 'restored database contains an unsafe evidence reference\n' >&2
    exit 65
  }
  printf '%s\n' "$relative" >>"$restored_references_file"
done <"$restored_paths_file"
sed -E 's/^[a-f0-9]{64}  //' "$manifest_path" >"$manifest_references_file"
cmp --silent "$restored_references_file" "$manifest_references_file" || {
  printf 'restored database evidence references differ from the immutable manifest\n' >&2
  exit 65
}

expected_ledger=$work_root/expected-migration-ledger.tsv
actual_ledger=$work_root/actual-migration-ledger.tsv
: >"$expected_ledger"
for migration in /opt/rockingest/migrations/[0-9][0-9][0-9]_*.sql; do
  printf '%s\t%s\n' "${migration##*/}" "$(sha256sum -- "$migration" | awk '{print $1}')" \
    >>"$expected_ledger"
done
[[ $(wc -l <"$expected_ledger") == 30 ]] || {
  printf 'release image does not contain the exact 30-migration chain\n' >&2
  exit 65
}
psql -h "$socket_dir" -U postgres -d rockingest_restore -XAtq -F $'\t' \
  -v ON_ERROR_STOP=1 -c 'SELECT filename, sha256 FROM schema_migrations ORDER BY filename' \
  >"$actual_ledger"
actual_migration_count=$(wc -l <"$actual_ledger")
[[ $actual_migration_count -ge 26 && $actual_migration_count -le 30 ]] || {
  printf 'restored migration ledger is outside the supported cutover range\n' >&2
  exit 65
}
head -n "$actual_migration_count" "$expected_ledger" >"$work_root/expected-migration-prefix.tsv"
[[ $(sha256sum -- "$work_root/expected-migration-prefix.tsv" | awk '{print $1}') == \
   $(sha256sum -- "$actual_ledger" | awk '{print $1}') ]] || {
  printf 'restored migration ledger differs from the release migration bytes\n' >&2
  exit 65
}

runuser -u postgres -- pg_ctl -D "$pgdata" -m fast -w stop >/dev/null
restore_postgres_pid=
request_sha=$(sha256sum -- "$request_file" | awk '{print $1}')
jq -cnS \
  --arg requestSha256 "$request_sha" \
  --arg runId "$run_id" \
  --arg backupRecoverySetId "$epoch_id" \
  --arg resticSnapshotId "$restic_snapshot" \
  --arg releaseCommit "$release_commit" \
  '{
    schemaVersion:"rockingest.recovery-executor-result.v1",
    requestSha256:$requestSha256,
    runId:$runId,
    backupRecoverySetId:$backupRecoverySetId,
    resticSnapshotId:$resticSnapshotId,
    releaseCommit:$releaseCommit,
    checks:{
      databaseInvariants:true,
      evidenceReferences:true,
      migrationLedger:true,
      runtimeAcls:true,
      sealedProposals:true,
      submissionReceipts:true
    }
  }'
