#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

repository_root=$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
rehearsal_root=$(mktemp -d /tmp/climbing-ingest-backup-rehearsal.XXXXXX)
rehearsal_suffix=${rehearsal_root##*.}
rehearsal_label_key=topomare.climbing-ingest.rehearsal
rehearsal_label="${rehearsal_label_key}=${rehearsal_suffix}"
network_name="climbing-ingest-rehearsal-${rehearsal_suffix}"
source_database="climbing-ingest-source-db-${rehearsal_suffix}"
source_api="climbing-ingest-source-api-${rehearsal_suffix}"
restore_database="climbing-ingest-restore-db-${rehearsal_suffix}"
restore_api="climbing-ingest-restore-api-${rehearsal_suffix}"
canonical_database_image=postgis/postgis@sha256:44126d872ac91993766c341e369c539e8196614321765d36a6f1bab0419a5fa5
database_image=${CLIMBING_INGEST_BACKUP_TEST_DATABASE_IMAGE:-${canonical_database_image}}
api_image=${CLIMBING_INGEST_API_IMAGE:-}
bootstrap_password=backup-bootstrap-password-xxxxxxxxxxxxxxxx
migrator_password=backup-migrator-password-xxxxxxxxxxxxxxxxx
runtime_password=backup-runtime-password-xxxxxxxxxxxxxxxxxxx
backup_role_password=backup-reader-password-xxxxxxxxxxxxxxxxxxxx
api_password=backup-api-password-xxxxxxxxxxxxxxxxxxxxxxxx
source_parent=${rehearsal_root}/source
source_storage=${source_parent}/storage
source_upload_staging=${source_storage}/.upload-staging
restore_parent=${rehearsal_root}/restore
restore_storage=${restore_parent}/storage
backup_directory=${rehearsal_root}/backup
fixture_directory=${rehearsal_root}/fixtures
runtime_secrets_directory=${rehearsal_root}/runtime-secrets
init_script=${rehearsal_root}/postgres-init.sh
operator_uid=$(id -u)
network_id=
source_database_id=
source_api_id=
restore_database_id=
restore_api_id=
api_image_id=
database_image_id=
api_boundary_args=()

cleanup_container() {
  local container_id=$1
  local report_logs=$2
  [[ -n ${container_id} ]] || return 0
  command -v docker >/dev/null 2>&1 || return 0
  local observed_label
  observed_label=$(docker inspect --format "{{index .Config.Labels \"${rehearsal_label_key}\"}}" \
    "${container_id}" 2>/dev/null) || return 0
  if [[ ${observed_label} != "${rehearsal_suffix}" ]]; then
    printf 'refusing to clean a container without the exact rehearsal label: %s\n' \
      "${container_id}" >&2
    return 0
  fi
  if [[ ${report_logs} == true ]]; then
    docker inspect --format '{{json .State}} {{json .Config.Image}} {{json .Mounts}}' \
      "${container_id}" >&2 2>/dev/null || true
    docker logs "${container_id}" >&2 2>/dev/null || true
  fi
  docker rm --force "${container_id}" >/dev/null 2>&1 || true
}

cleanup() {
  local status=$?
  local report_logs=false
  (( status == 0 )) || report_logs=true
  cleanup_container "${source_api_id}" "${report_logs}"
  cleanup_container "${source_database_id}" "${report_logs}"
  cleanup_container "${restore_api_id}" "${report_logs}"
  cleanup_container "${restore_database_id}" "${report_logs}"
  if [[ -n ${network_id} ]] && command -v docker >/dev/null 2>&1; then
    local observed_network_label
    observed_network_label=$(docker network inspect --format \
      "{{index .Labels \"${rehearsal_label_key}\"}}" "${network_id}" 2>/dev/null) || true
    if [[ ${observed_network_label} == "${rehearsal_suffix}" ]]; then
      docker network rm "${network_id}" >/dev/null 2>&1 || true
    else
      printf 'refusing to clean a network without the exact rehearsal label: %s\n' \
        "${network_id}" >&2
    fi
  fi
  chmod u+rwx "${fixture_directory}" >/dev/null 2>&1 || true
  case "${rehearsal_root}" in
    /tmp/climbing-ingest-backup-rehearsal.*)
      if [[ -n ${api_image_id} && -d ${rehearsal_root} ]] \
         && command -v docker >/dev/null 2>&1; then
        docker run --memory 512m --memory-swap 512m --cpus 1 --pids-limit 256 --rm --network none --user 0:0 \
          --cap-drop ALL --cap-add DAC_OVERRIDE --cap-add FOWNER \
          --security-opt no-new-privileges:true --pids-limit 32 \
          --volume "${rehearsal_root}:/cleanup:z" \
          "${api_image_id}" find /cleanup -mindepth 1 -depth -delete \
          >/dev/null 2>&1 || true
      fi
      find "${rehearsal_root}" -depth -delete >/dev/null 2>&1 || true
      ;;
    *)
      printf 'refusing unsafe rehearsal cleanup path: %s\n' "${rehearsal_root}" >&2
      ;;
  esac
  trap - EXIT
  exit "${status}"
}
trap cleanup EXIT

[[ -n ${api_image} ]] || {
  printf 'Set CLIMBING_INGEST_API_IMAGE to the exact rehearsed API image digest or local image ID\n' >&2
  exit 78
}

[[ ${database_image} == "${canonical_database_image}" || ${database_image} =~ ^(127\.0\.0\.1|169\.254\.74\.1):[0-9]+/topomare/rockingest-database@sha256:[a-f0-9]{64}$ ]] || {
  printf 'CLIMBING_INGEST_BACKUP_TEST_DATABASE_IMAGE must be the compatibility base or a digest-pinned local release database\n' >&2
  exit 78
}

case "${api_image}" in
  sha256:????????????????????????????????????????????????????????????????|*@sha256:????????????????????????????????????????????????????????????????)
    ;;
  *)
    printf 'CLIMBING_INGEST_API_IMAGE is not immutable: %s\n' "${api_image}" >&2
    exit 78
    ;;
esac

for command_name in docker tar sha256sum getfacl setfacl stat find awk grep; do
  command -v "${command_name}" >/dev/null || {
    printf 'required command is unavailable: %s\n' "${command_name}" >&2
    exit 78
  }
done

api_image_id=$(docker image inspect --format '{{.Id}}' "${api_image}")
database_image_id=$(docker image inspect --format '{{.Id}}' "${database_image}")
[[ ${api_image_id} =~ ^sha256:[0-9a-f]{64}$ ]] || {
  printf 'API image did not resolve to one immutable image ID\n' >&2
  exit 78
}
[[ ${database_image_id} =~ ^sha256:[0-9a-f]{64}$ ]] || {
  printf 'database image did not resolve to one immutable image ID\n' >&2
  exit 78
}
source_git_commit=$(docker image inspect --format '{{index .Config.Labels "org.opencontainers.image.revision"}}' "${api_image_id}")
[[ ${source_git_commit} =~ ^[0-9a-f]{40}$ ]] || {
  printf 'API image does not identify an exact source commit\n' >&2
  exit 78
}

mkdir -p -- \
  "${source_storage}" \
  "${restore_parent}" \
  "${backup_directory}" \
  "${fixture_directory}" \
  "${runtime_secrets_directory}"
chmod 0750 "${source_storage}"
setfacl -m "u:${operator_uid}:rwx,u:0:rx,u:62005:rwx,m:rwx,d:u:${operator_uid}:rwx,d:u:0:rx,d:u:62005:rwx,d:m:rwx" \
  "${source_storage}"

# The API image is deliberately fail-closed in production mode. Give every
# rehearsal API process valid, disposable boundary files with the same private
# runtime ownership shape as production; never disable the production checks.
docker run --memory 512m --memory-swap 512m --cpus 1 --pids-limit 256 --rm --network none --user 0:0 --read-only --cap-drop ALL \
  --cap-add CHOWN --cap-add DAC_OVERRIDE --cap-add FOWNER \
  --security-opt no-new-privileges:true --pids-limit 32 \
  --volume "${runtime_secrets_directory}:/secrets:z" \
  -i "${api_image_id}" node - <<'NODE'
const { chmodSync, chownSync, writeFileSync } = require("node:fs");

const files = new Map([
  ["/secrets/internal-mutation-token", "rehearsal-internal-mutation-token-xxxxxxxxxxxxxx"]
]);
for (const [path, value] of files) {
  writeFileSync(path, value, { flag: "wx", mode: 0o400 });
  chmodSync(path, 0o400);
  chownSync(path, 62005, 62005);
}
chmodSync("/secrets", 0o500);
chownSync("/secrets", 62005, 62005);
NODE
api_boundary_args=(
  --env INTERNAL_MUTATION_TOKEN_FILE=/run/rehearsal-secrets/internal-mutation-token
  --volume "${runtime_secrets_directory}:/run/rehearsal-secrets:ro,z"
)

cp -- "${repository_root}/ops/database/postgres-init.sh" "${init_script}"
for fixture in \
  backup-rehearsal-seed.mjs \
  verify-restored-migration-ledger.mjs \
  verify-restored-storage.mjs \
  verify-restored-catalog.sql; do
  cp -- "${repository_root}/scripts/tests/fixtures/${fixture}" "${fixture_directory}/${fixture}"
done
chmod 0555 "${init_script}"
chmod 0555 "${fixture_directory}"
chmod 0444 "${fixture_directory}"/*

network_options=(--internal)
if [[ -n ${ROCKINGEST_TEST_NETWORK_SUBNET:-} ]]; then
  network_options+=(--subnet "$ROCKINGEST_TEST_NETWORK_SUBNET")
fi
network_id=$(docker network create "${network_options[@]}" --label "${rehearsal_label}" "${network_name}")

start_database() {
  local container_name=$1
  shift
  local container_id
  container_id=$(docker run --memory 512m --memory-swap 512m --cpus 1 --pids-limit 256 --detach --name "${container_name}" \
    --label "${rehearsal_label}" \
    --network "${network_name}" \
    --tmpfs /var/lib/postgresql/data:rw,noexec,nosuid,nodev,size=256m \
    --entrypoint /usr/local/bin/docker-entrypoint.sh \
    --env POSTGRES_DB=climbing_guide_ingest \
    --env POSTGRES_USER=climbing \
    --env POSTGRES_PASSWORD="${bootstrap_password}" \
    --env CLIMBING_INGEST_MIGRATOR_PASSWORD="${migrator_password}" \
    --env CLIMBING_INGEST_RUNTIME_PASSWORD="${runtime_password}" \
    --env CLIMBING_INGEST_BACKUP_PASSWORD="${backup_role_password}" \
    --env CLIMBING_INGEST_API_PASSWORD="${api_password}" \
    --volume "${init_script}:/docker-entrypoint-initdb.d/010-rockingest-roles.sh:ro,z" \
    "$@" \
    "${database_image_id}" postgres)
  case "${container_name}" in
    "${source_database}") source_database_id=${container_id} ;;
    "${restore_database}") restore_database_id=${container_id} ;;
    *)
      printf 'unexpected database container name: %s\n' "${container_name}" >&2
      return 1
      ;;
  esac
  for attempt in {1..60}; do
    if docker exec "${container_name}" pg_isready -h 127.0.0.1 \
      -U climbing -d climbing_guide_ingest >/dev/null 2>&1; then
      return
    fi
    if [[ ${attempt} == 60 ]]; then
      printf 'database did not become ready: %s\n' "${container_name}" >&2
      return 1
    fi
    sleep 1
  done
}

run_api_tool() {
  local database_url=$1
  shift
  docker run --memory 512m --memory-swap 512m --cpus 1 --pids-limit 256 --rm \
    --label "${rehearsal_label}" \
    --network "${network_name}" \
    --read-only \
    --cap-drop ALL \
    --security-opt no-new-privileges:true \
    --pids-limit 64 \
    --tmpfs /tmp:rw,noexec,nosuid,nodev,size=32m,mode=1777 \
    --env DATABASE_URL="${database_url}" \
    --env PLATFORM_API_ORIGIN=https://platform.topomare.test \
    --env ROCKDB_API_ORIGIN=https://rockdb.topomare.test \
    --env PROVIDER_TIMEOUT_MS=5000 \
    "${api_boundary_args[@]}" \
    --volume "${fixture_directory}:/app/rehearsal:ro,z" \
    "${api_image_id}" "$@"
}

wait_for_api() {
  local api_hostname=$1
  for attempt in {1..60}; do
    if docker run --memory 512m --memory-swap 512m --cpus 1 --pids-limit 256 --rm --network "${network_name}" --read-only --cap-drop ALL \
      --security-opt no-new-privileges:true --pids-limit 32 \
      "${api_image_id}" node -e \
      'const response = await fetch(process.argv[1]); const body = await response.json(); if (response.status !== 200 || body.ok !== true) process.exit(1)' \
      "http://${api_hostname}:4100/health" >/dev/null 2>&1; then
      return
    fi
    if [[ ${attempt} == 60 ]]; then
      printf 'API did not become healthy: %s\n' "${api_hostname}" >&2
      return 1
    fi
    sleep 1
  done
}

source_migrator_url="postgresql://climbing_migrator:${migrator_password}@${source_database}:5432/climbing_guide_ingest"
source_api_url="postgresql://climbing_api:${api_password}@${source_database}:5432/climbing_guide_ingest"
start_database "${source_database}"
run_api_tool "${source_migrator_url}" sh -euc \
  'node apps/api/dist/migrate.js && node apps/api/dist/reconcileRuntimeAccess.js'

docker run --memory 512m --memory-swap 512m --cpus 1 --pids-limit 256 --rm \
  --label "${rehearsal_label}" \
  --network "${network_name}" \
  --read-only \
  --cap-drop ALL \
  --security-opt no-new-privileges:true \
  --pids-limit 64 \
  --tmpfs /tmp:rw,noexec,nosuid,nodev,size=32m,mode=1777 \
  --env DATABASE_URL="${source_api_url}" \
  --env STORAGE_DIR=/app/storage \
  --env PLATFORM_API_ORIGIN=https://platform.topomare.test \
  --env ROCKDB_API_ORIGIN=https://rockdb.topomare.test \
  "${api_boundary_args[@]}" \
  --volume "${source_storage}:/app/storage:z" \
  --volume "${fixture_directory}:/app/rehearsal:ro,z" \
  "${api_image_id}" node /app/rehearsal/backup-rehearsal-seed.mjs \
  >"${rehearsal_root}/seed-result.json"

source_api_id=$(docker run --memory 512m --memory-swap 512m --cpus 1 --pids-limit 256 --detach --name "${source_api}" \
  --label "${rehearsal_label}" \
  --network "${network_name}" \
  --user 62005:62005 \
  --read-only \
  --cap-drop ALL \
  --security-opt no-new-privileges:true \
  --pids-limit 128 \
  --tmpfs /tmp:rw,noexec,nosuid,nodev,size=64m,mode=1777 \
  --env DATABASE_URL="${source_api_url}" \
  --env STORAGE_DIR=/app/storage \
  --env PLATFORM_API_ORIGIN=https://platform.topomare.test \
  --env ROCKDB_API_ORIGIN=https://rockdb.topomare.test \
  --env TRAINING_CAMPAIGN_AUTONOMY_DISABLED=true \
  "${api_boundary_args[@]}" \
  --volume "${source_storage}:/app/storage:z" \
  "${api_image_id}")
wait_for_api "${source_api}"
docker stop --time 15 "${source_api_id}" >/dev/null
docker rm "${source_api_id}" >/dev/null
source_api_id=

running_rehearsal_containers=$(docker ps --filter "label=${rehearsal_label}" --format '{{.Names}}')
if [[ ${running_rehearsal_containers} != "${source_database}" ]]; then
  printf 'a rehearsal writer remained active during backup:\n%s\n' \
    "${running_rehearsal_containers}" >&2
  exit 1
fi
[[ ! -L ${source_upload_staging} && -d ${source_upload_staging} \
   && $(stat -c '%u:%g:%a' -- "${source_upload_staging}") == 62005:62005:700 ]] || {
  printf 'quiesced upload staging does not have the private API ownership shape\n' >&2
  exit 1
}
staging_entry=$(docker run --memory 512m --memory-swap 512m --cpus 1 --pids-limit 256 --rm --network none --user 62005:62005 \
  --read-only --cap-drop ALL --security-opt no-new-privileges:true --pids-limit 32 \
  --volume "${source_storage}:/app/storage:ro,z" \
  "${api_image_id}" find /app/storage/.upload-staging \
    -mindepth 1 -maxdepth 1 -print -quit)
[[ -z ${staging_entry} ]] || {
  printf 'quiesced upload staging is not empty\n' >&2
  exit 1
}
if find "${source_storage}" -xdev -mindepth 1 \
  -path "${source_upload_staging}" -prune -o \
  ! -type f ! -type d -print -quit | grep -q .; then
  printf 'source storage contains a symlink or non-regular entry\n' >&2
  exit 1
fi

database_partial=${backup_directory}/database.dump.partial
database_backup=${backup_directory}/database.dump
storage_partial=${backup_directory}/storage.tar.gz.partial
storage_backup=${backup_directory}/storage.tar.gz
docker exec -e "PGPASSWORD=${migrator_password}" "${source_database}" \
  pg_dump --username climbing_migrator --dbname climbing_guide_ingest \
    --format custom --no-owner --no-privileges \
    --exclude-schema=tiger --exclude-schema=tiger_data --exclude-schema=topology \
    --exclude-table-data=public.spatial_ref_sys >"${database_partial}"
mv -- "${database_partial}" "${database_backup}"
tar --acls --xattrs --numeric-owner --exclude='storage/.upload-staging' \
  -C "${source_parent}" -czf "${storage_partial}" storage
mv -- "${storage_partial}" "${storage_backup}"
{
  printf 'api_image_reference=%s\n' "${api_image}"
  printf 'api_image_id=%s\n' "${api_image_id}"
  printf 'database_image_reference=%s\n' "${database_image}"
  printf 'database_image_id=%s\n' "${database_image_id}"
  printf 'source_git_commit=%s\n' "${source_git_commit}"
} >"${backup_directory}/RELEASE-METADATA"
(
  cd -- "${backup_directory}"
  sha256sum database.dump storage.tar.gz RELEASE-METADATA >SHA256SUMS.partial
  mv -- SHA256SUMS.partial SHA256SUMS
  sha256sum --check SHA256SUMS
)

docker rm --force "${source_database_id}" >/dev/null
source_database_id=

(
  cd -- "${backup_directory}"
  sha256sum --check SHA256SUMS
)
tar -tzf "${storage_backup}" >"${rehearsal_root}/storage-entries.txt"
while IFS= read -r archive_entry; do
  case "${archive_entry}" in
    storage/.upload-staging|storage/.upload-staging/*)
      printf 'private upload staging leaked into storage archive: %s\n' "${archive_entry}" >&2
      exit 1
      ;;
  esac
  case "${archive_entry}" in
    storage|storage/|storage/*) ;;
    *)
      printf 'unsafe storage archive entry: %s\n' "${archive_entry}" >&2
      exit 1
      ;;
  esac
  case "/${archive_entry}/" in
    *'/../'*|*'/./'*)
      printf 'unsafe relative storage archive entry: %s\n' "${archive_entry}" >&2
      exit 1
      ;;
  esac
done <"${rehearsal_root}/storage-entries.txt"
if find "${restore_parent}" -mindepth 1 -print -quit | grep -q .; then
  printf 'restore target is not empty\n' >&2
  exit 1
fi

docker run --memory 512m --memory-swap 512m --cpus 1 --pids-limit 256 --rm --network none --user 0:0 \
  --cap-drop ALL --cap-add CHOWN --cap-add DAC_OVERRIDE --cap-add FOWNER \
  --security-opt no-new-privileges:true --pids-limit 32 \
  --volume "${backup_directory}:/backup:ro,z" \
  --volume "${restore_parent}:/restore:z" \
  "${api_image_id}" \
  tar --acls --xattrs --numeric-owner -C /restore -xzf /backup/storage.tar.gz

[[ ! -L ${restore_storage} && -d ${restore_storage} ]] || {
  printf 'restored storage root is absent or is a symlink\n' >&2
  exit 1
}
[[ $(stat -c '%a' "${restore_storage}") == 770 ]] || {
  printf 'restored storage root is not ACL-mask mode 0770\n' >&2
  exit 1
}
restored_acl=$(getfacl -cpn "${restore_storage}")
grep -Fx 'user:62005:rwx' <<<"${restored_acl}" >/dev/null
grep -Fx 'user:0:r-x' <<<"${restored_acl}" >/dev/null
grep -Fx 'default:user:62005:rwx' <<<"${restored_acl}" >/dev/null
grep -Fx 'default:user:0:r-x' <<<"${restored_acl}" >/dev/null

start_database "${restore_database}" \
  --volume "${backup_directory}:/backup:ro,z"
docker exec --user 0 "${restore_database}" pg_restore --list /backup/database.dump \
  >"${backup_directory}/restore.list.raw"
extensions='postgis pg_trgm uuid-ossp pgcrypto'
if [[ ${database_image} == "${canonical_database_image}" ]]; then
  extensions+=' postgis_topology postgis_tiger_geocoder fuzzystrmatch'
fi
awk -v extensions="${extensions}" -f "${repository_root}/scripts/lib/restore-extensions.awk" \
  "${backup_directory}/restore.list.raw" >"${backup_directory}/restore.list"

docker exec --user 0 -e "PGPASSWORD=${bootstrap_password}" "${restore_database}" \
  pg_restore --exit-on-error --no-owner --no-privileges \
    --role climbing_migrator --use-list /backup/restore.list \
    --username climbing --dbname climbing_guide_ingest /backup/database.dump

restore_migrator_url="postgresql://climbing_migrator:${migrator_password}@${restore_database}:5432/climbing_guide_ingest"
restore_api_url="postgresql://climbing_api:${api_password}@${restore_database}:5432/climbing_guide_ingest"
run_api_tool "${restore_migrator_url}" node /app/rehearsal/verify-restored-migration-ledger.mjs
run_api_tool "${restore_migrator_url}" sh -euc \
  'node apps/api/dist/migrate.js && node apps/api/dist/reconcileRuntimeAccess.js'
docker exec -i -e "PGPASSWORD=${migrator_password}" "${restore_database}" \
  psql --username climbing_migrator --dbname climbing_guide_ingest \
    --set ON_ERROR_STOP=1 <"${fixture_directory}/verify-restored-catalog.sql"

docker run --memory 512m --memory-swap 512m --cpus 1 --pids-limit 256 --rm \
  --label "${rehearsal_label}" \
  --network "${network_name}" \
  --user 62005:62005 \
  --read-only \
  --cap-drop ALL \
  --security-opt no-new-privileges:true \
  --pids-limit 64 \
  --tmpfs /tmp:rw,noexec,nosuid,nodev,size=32m,mode=1777 \
  --env DATABASE_URL="${restore_api_url}" \
  --env STORAGE_DIR=/app/storage \
  --env PLATFORM_API_ORIGIN=https://platform.topomare.test \
  --env ROCKDB_API_ORIGIN=https://rockdb.topomare.test \
  "${api_boundary_args[@]}" \
  --volume "${restore_storage}:/app/storage:ro,z" \
  --volume "${fixture_directory}:/app/rehearsal:ro,z" \
  "${api_image_id}" node /app/rehearsal/verify-restored-storage.mjs

docker run --memory 512m --memory-swap 512m --cpus 1 --pids-limit 256 --rm --network none --user 0:0 \
  --read-only --cap-drop ALL --security-opt no-new-privileges:true --pids-limit 32 \
  --tmpfs /tmp:rw,noexec,nosuid,nodev,size=16m,mode=1777 \
  --volume "${restore_storage}:/app/storage:ro,z" \
  "${api_image_id}" node -e \
  'const fs = await import("node:fs/promises"); const value = await fs.readFile("/app/storage/originals/rehearsal-source.bin", "utf8"); if (value !== "topomare climbing ingest backup rehearsal source v1\n") process.exit(1)'

docker run --memory 512m --memory-swap 512m --cpus 1 --pids-limit 256 --rm --network none --user 62005:62005 \
  --read-only --cap-drop ALL --security-opt no-new-privileges:true --pids-limit 32 \
  --tmpfs /tmp:rw,noexec,nosuid,nodev,size=16m,mode=1777 \
  --volume "${restore_storage}:/app/storage:z" \
  "${api_image_id}" node -e \
  'const fs = await import("node:fs/promises"); await fs.readFile("/app/storage/originals/rehearsal-source.bin"); await fs.writeFile("/app/storage/rehearsal-acl-probe", "ok\n", { flag: "wx" }); await fs.unlink("/app/storage/rehearsal-acl-probe")'

restore_api_id=$(docker run --memory 512m --memory-swap 512m --cpus 1 --pids-limit 256 --detach --name "${restore_api}" \
  --label "${rehearsal_label}" \
  --network "${network_name}" \
  --user 62005:62005 \
  --read-only \
  --cap-drop ALL \
  --security-opt no-new-privileges:true \
  --pids-limit 128 \
  --tmpfs /tmp:rw,noexec,nosuid,nodev,size=64m,mode=1777 \
  --env DATABASE_URL="${restore_api_url}" \
  --env STORAGE_DIR=/app/storage \
  --env PLATFORM_API_ORIGIN=https://platform.topomare.test \
  --env ROCKDB_API_ORIGIN=https://rockdb.topomare.test \
  --env TRAINING_CAMPAIGN_AUTONOMY_DISABLED=true \
  "${api_boundary_args[@]}" \
  --volume "${restore_storage}:/app/storage:z" \
  "${api_image_id}")
wait_for_api "${restore_api}"

printf 'climbing-ingest quiesced backup/restore rehearsal passed\n'
