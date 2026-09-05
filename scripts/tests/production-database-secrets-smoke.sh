#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

database_image=${CLIMBING_INGEST_PRODUCTION_DATABASE_IMAGE:-}
[[ $(id -u) == 0 ]] || {
  printf 'production database secret smoke test must run as root\n' >&2
  exit 77
}
[[ ${database_image} =~ ^[a-z0-9][a-z0-9./_-]*:[A-Za-z0-9][A-Za-z0-9._-]*$ ]] || {
  printf 'CLIMBING_INGEST_PRODUCTION_DATABASE_IMAGE must be one local tagged image\n' >&2
  exit 64
}

test_root=$(mktemp -d /tmp/rockingest-production-database-secrets-smoke.XXXXXX)
test_suffix=${test_root##*.}
container_name=rockingest-production-database-secrets-smoke-${test_suffix}
test_label_key=topomare.rockingest.production-database-secrets-smoke
test_label=${test_label_key}=${test_suffix}
data_root=${test_root}/data
secret_root=${test_root}/secrets
container_id=

bootstrap_password=bootstrap-smoke-password-xxxxxxxxxxxxxxxxxxxxxxxx
migrator_password=migrator-smoke-password-xxxxxxxxxxxxxxxxxxxxxxxxx
runtime_password=runtime-smoke-password-xxxxxxxxxxxxxxxxxxxxxxxxxxx
backup_password=backup-smoke-password-xxxxxxxxxxxxxxxxxxxxxxxxxxxx
api_password=api-smoke-password-xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
model_proxy_password=model-proxy-smoke-password-xxxxxxxxxxxxxxxxxxxx

cleanup() {
  status=$?
  if [[ -n ${container_id} ]]; then
    observed_label=$(docker inspect --format "{{index .Config.Labels \"${test_label_key}\"}}" \
      "${container_id}" 2>/dev/null || true)
    if [[ ${observed_label} == "${test_suffix}" ]]; then
      if (( status != 0 )); then
        docker logs "${container_id}" >&2 2>/dev/null || true
      fi
      docker rm --force "${container_id}" >/dev/null 2>&1 || true
    else
      printf 'refusing to remove a smoke-test container without its exact label\n' >&2
    fi
  fi
  case ${test_root} in
    /tmp/rockingest-production-database-secrets-smoke.*)
      rm -rf -- "${test_root}"
      ;;
    *)
      printf 'refusing unsafe smoke-test cleanup path: %s\n' "${test_root}" >&2
      ;;
  esac
  exit "${status}"
}
trap cleanup EXIT

install -d -m 0700 "${data_root}" "${secret_root}"
chown 999:999 "${data_root}"

write_secret() {
  local name=$1
  local value=$2
  local path=${secret_root}/${name}
  printf '%s\n' "${value}" >"${path}"
  chown 0:0 "${path}"
  chmod 0400 "${path}"
  [[ $(stat -c '%u:%g:%a' "${path}") == 0:0:400 ]]
}

write_secret bootstrap-password "${bootstrap_password}"
write_secret migrator-password "${migrator_password}"
write_secret runtime-password "${runtime_password}"
write_secret backup-password "${backup_password}"
write_secret api-password "${api_password}"
write_secret model-proxy-password "${model_proxy_password}"

container_id=$(docker run --detach \
  --name "${container_name}" \
  --label "${test_label}" \
  --network none \
  --env POSTGRES_DB=climbing_guide_ingest \
  --env POSTGRES_USER=climbing \
  --env POSTGRES_PASSWORD_FILE=/run/secrets/bootstrap-password \
  --env ROCKINGEST_DEFER_ROLE_RECONCILIATION=true \
  --env CLIMBING_INGEST_MIGRATOR_PASSWORD_FILE=/run/secrets/migrator-password \
  --env CLIMBING_INGEST_RUNTIME_PASSWORD_FILE=/run/secrets/runtime-password \
  --env CLIMBING_INGEST_BACKUP_PASSWORD_FILE=/run/secrets/backup-password \
  --env CLIMBING_INGEST_API_PASSWORD_FILE=/run/secrets/api-password \
  --env CLIMBING_INGEST_MODEL_PROXY_PASSWORD_FILE=/run/secrets/model-proxy-password \
  --mount "type=bind,source=${data_root},target=/var/lib/postgresql/data" \
  --mount "type=bind,source=${secret_root}/bootstrap-password,target=/run/secrets/bootstrap-password,readonly" \
  --mount "type=bind,source=${secret_root}/migrator-password,target=/run/secrets/migrator-password,readonly" \
  --mount "type=bind,source=${secret_root}/runtime-password,target=/run/secrets/runtime-password,readonly" \
  --mount "type=bind,source=${secret_root}/backup-password,target=/run/secrets/backup-password,readonly" \
  --mount "type=bind,source=${secret_root}/api-password,target=/run/secrets/api-password,readonly" \
  --mount "type=bind,source=${secret_root}/model-proxy-password,target=/run/secrets/model-proxy-password,readonly" \
  "${database_image}" postgres)
[[ ${container_id} =~ ^[a-f0-9]{64}$ ]]

wait_until_ready() {
  local ready=false
  for _attempt in $(seq 1 90); do
    if docker exec "${container_id}" \
      pg_isready -h 127.0.0.1 -U climbing -d climbing_guide_ingest >/dev/null 2>&1; then
      ready=true
      break
    fi
    [[ $(docker inspect --format '{{.State.Running}}' "${container_id}") == true ]] || break
    sleep 1
  done
  [[ ${ready} == true ]] || {
    printf 'production database smoke container did not become ready\n' >&2
    return 1
  }
}

wait_until_ready

# Prove that the first-boot postgres identity cannot read any role secret and
# that it neither created privileged roles nor blessed PGDATA prematurely.
docker exec --user 999:999 "${container_id}" bash -Eeuo pipefail -c '
  for path in "$@"; do
    [[ ! -r ${path} ]]
  done
' _ \
  /run/secrets/migrator-password \
  /run/secrets/runtime-password \
  /run/secrets/backup-password \
  /run/secrets/api-password \
  /run/secrets/model-proxy-password
docker exec --user 0:0 "${container_id}" \
  test ! -e /var/lib/postgresql/data/.rockingest-initialized
pending_marker=$(docker exec --user 0:0 "${container_id}" \
  cat /var/lib/postgresql/data/.rockingest-role-reconciliation-pending)
[[ ${pending_marker} == ROCKINGEST_POSTGRES_ROLE_RECONCILIATION_PENDING_V1 ]]
pending_metadata=$(docker exec --user 0:0 "${container_id}" \
  stat -c '%u:%g:%a' /var/lib/postgresql/data/.rockingest-role-reconciliation-pending)
[[ ${pending_metadata} == 999:999:600 ]]
role_count=$(docker exec --user 0:0 "${container_id}" \
  psql --username climbing --dbname climbing_guide_ingest --tuples-only --no-align \
  --command "SELECT count(*) FROM pg_roles WHERE rolname IN ('climbing_migrator','climbing_runtime','climbing_backup','climbing_api','climbing_model_proxy')")
[[ ${role_count} == 0 ]]

# The pending marker is restart-safe, but a PGDATA with no image-written marker
# remains outside the trust boundary.
docker stop --time 30 "${container_id}" >/dev/null
docker start "${container_id}" >/dev/null
wait_until_ready
docker exec --user 0:0 "${container_id}" bash -Eeuo pipefail -c '
  foreign_root=/tmp/rockingest-foreign-pgdata-smoke
  install -d -m 0700 "${foreign_root}"
  printf "%s\n" "${PG_MAJOR}" >"${foreign_root}/PG_VERSION"
  set +e
  rejection=$(PGDATA="${foreign_root}" ROCKINGEST_DEFER_ROLE_RECONCILIATION=true \
    /usr/local/bin/rockingest-database-entrypoint true 2>&1)
  rejection_status=$?
  set -e
  [[ ${rejection_status} == 70 ]]
  [[ ${rejection} == "refusing a foreign or unverified Rockingest PGDATA (marker absent)" ]]
  rm -rf -- "${foreign_root}"
'

postgres_defer_output=$(docker exec --user 999:999 "${container_id}" \
  /docker-entrypoint-initdb.d/010-rockingest-roles.sh 2>&1)
[[ ${postgres_defer_output} == \
  'deferring database role reconciliation to the root-only deployment phase' ]]
docker exec --user 0:0 "${container_id}" \
  test ! -e /var/lib/postgresql/data/.rockingest-initialized

root_reconcile_output=$(docker exec --user 0:0 "${container_id}" \
  /docker-entrypoint-initdb.d/010-rockingest-roles.sh 2>&1)
for password in \
  "${bootstrap_password}" "${migrator_password}" "${runtime_password}" \
  "${backup_password}" "${api_password}" "${model_proxy_password}"; do
  [[ ${root_reconcile_output} != *"${password}"* ]]
done

marker=$(docker exec --user 0:0 "${container_id}" \
  cat /var/lib/postgresql/data/.rockingest-initialized)
[[ ${marker} == ROCKINGEST_POSTGRES_INITIALIZED_V1 ]]
docker exec --user 0:0 "${container_id}" \
  test ! -e /var/lib/postgresql/data/.rockingest-role-reconciliation-pending
roles=$(docker exec --user 0:0 "${container_id}" \
  psql --username climbing --dbname climbing_guide_ingest --tuples-only --no-align \
  --command "SELECT string_agg(rolname, ',' ORDER BY rolname) FROM pg_roles WHERE rolname IN ('climbing_migrator','climbing_runtime','climbing_backup','climbing_api','climbing_model_proxy')")
[[ ${roles} == climbing_api,climbing_backup,climbing_migrator,climbing_model_proxy,climbing_runtime ]]

# A normal restart must accept only the marker written after root reconciliation.
docker stop --time 30 "${container_id}" >/dev/null
docker start "${container_id}" >/dev/null
wait_until_ready

container_environment=$(docker inspect --format '{{json .Config.Env}}' "${container_id}")
container_logs=$(docker logs "${container_id}" 2>&1)
for password in \
  "${bootstrap_password}" "${migrator_password}" "${runtime_password}" \
  "${backup_password}" "${api_password}" "${model_proxy_password}"; do
  [[ ${container_environment} != *"${password}"* ]]
  [[ ${container_logs} != *"${password}"* ]]
done

printf 'production database root-only secret handoff verified\n'
