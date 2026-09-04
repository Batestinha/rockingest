#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

repository_root=$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
test_root=$(mktemp -d /tmp/climbing-ingest-database-role-test.XXXXXX)
test_suffix=${test_root##*.}
container_name="climbing-ingest-db-role-${test_suffix}"
legacy_container_name="climbing-ingest-db-role-legacy-${test_suffix}"
test_label_key=topomare.climbing-ingest.database-role-test
test_label="${test_label_key}=${test_suffix}"
database_image=${CLIMBING_INGEST_DATABASE_ROLE_TEST_IMAGE:-postgis/postgis@sha256:44126d872ac91993766c341e369c539e8196614321765d36a6f1bab0419a5fa5}
bootstrap_password=bootstrap-test-password-xxxxxxxxxxxxxxxx
migrator_password=migrator-test-password-xxxxxxxxxxxxxxxxx
runtime_password=runtime-test-password-xxxxxxxxxxxxxxxxxxx
backup_password=backup-test-password-xxxxxxxxxxxxxxxxxxxx
api_password=api-test-password-xxxxxxxxxxxxxxxxxxxxxxxx
model_proxy_password=model-proxy-test-password-xxxxxxxxxxxx
container_id=
legacy_container_id=

cleanup_container() {
  local container_id_to_remove=$1
  local report_logs=$2
  [[ -n ${container_id_to_remove} ]] || return 0
  local observed_label
  observed_label=$(docker inspect --format "{{index .Config.Labels \"${test_label_key}\"}}" \
    "${container_id_to_remove}" 2>/dev/null) || return 0
  if [[ ${observed_label} != "${test_suffix}" ]]; then
    printf 'refusing to clean a container without the exact database-role-test label: %s\n' \
      "${container_id_to_remove}" >&2
    return 0
  fi
  if [[ ${report_logs} == true ]]; then
    docker logs "${container_id_to_remove}" >&2 2>/dev/null || true
  fi
  docker rm --force "${container_id_to_remove}" >/dev/null 2>&1 || true
}

cleanup() {
  status=$?
  report_logs=false
  (( status == 0 )) || report_logs=true
  cleanup_container "${container_id}" "${report_logs}"
  cleanup_container "${legacy_container_id}" "${report_logs}"
  case "${test_root}" in
    /tmp/climbing-ingest-database-role-test.*)
      rm -rf -- "${test_root}"
      ;;
    *)
      printf 'refusing unsafe cleanup path: %s\n' "${test_root}" >&2
      ;;
  esac
  exit "${status}"
}
trap cleanup EXIT

set +e
POSTGRES_PASSWORD="${bootstrap_password}" \
CLIMBING_INGEST_MIGRATOR_PASSWORD="${bootstrap_password}" \
CLIMBING_INGEST_RUNTIME_PASSWORD="${runtime_password}" \
CLIMBING_INGEST_BACKUP_PASSWORD="${backup_password}" \
CLIMBING_INGEST_API_PASSWORD="${api_password}" \
CLIMBING_INGEST_MODEL_PROXY_PASSWORD="${model_proxy_password}" \
  bash "${repository_root}/ops/database/postgres-init.sh" >/dev/null 2>&1
invalid_init_status=$?
POSTGRES_BOOTSTRAP_PASSWORD="${bootstrap_password}" \
CLIMBING_INGEST_MIGRATOR_PASSWORD="${migrator_password}" \
CLIMBING_INGEST_RUNTIME_PASSWORD="${migrator_password}" \
CLIMBING_INGEST_BACKUP_PASSWORD="${backup_password}" \
CLIMBING_INGEST_API_PASSWORD="${api_password}" \
CLIMBING_INGEST_MODEL_PROXY_PASSWORD="${model_proxy_password}" \
  bash "${repository_root}/ops/database/adopt-existing-roles.sh" >/dev/null 2>&1
invalid_adoption_status=$?
set -e
[[ ${invalid_init_status} == 78 && ${invalid_adoption_status} == 78 ]] || {
  printf 'database role scripts accepted non-distinct credentials\n' >&2
  exit 1
}

container_id=$(docker run --detach --name "${container_name}" \
  --label "${test_label}" \
  --tmpfs /var/lib/postgresql/data:rw,noexec,nosuid,nodev \
  --publish 127.0.0.1::5432 \
  --env POSTGRES_DB=climbing_guide_ingest \
  --env POSTGRES_USER=climbing \
  --env POSTGRES_PASSWORD="${bootstrap_password}" \
  --env CLIMBING_INGEST_MIGRATOR_PASSWORD="${migrator_password}" \
  --env CLIMBING_INGEST_RUNTIME_PASSWORD="${runtime_password}" \
  --env CLIMBING_INGEST_BACKUP_PASSWORD="${backup_password}" \
  --env CLIMBING_INGEST_API_PASSWORD="${api_password}" \
  --env CLIMBING_INGEST_MODEL_PROXY_PASSWORD="${model_proxy_password}" \
  --volume "${repository_root}/ops/database/postgres-init.sh:/docker-entrypoint-initdb.d/010-climbing-ingest-roles.sh:ro,z" \
  "${database_image}")

for attempt in {1..60}; do
  if docker exec "${container_name}" pg_isready -h 127.0.0.1 \
    -U climbing -d climbing_guide_ingest >/dev/null 2>&1; then
    break
  fi
  if [[ ${attempt} == 60 ]]; then
    printf 'database did not become ready\n' >&2
    exit 1
  fi
  sleep 1
done

published_port=$(docker port "${container_name}" 5432/tcp)
published_port=${published_port##*:}
migrator_url="postgresql://climbing_migrator:${migrator_password}@127.0.0.1:${published_port}/climbing_guide_ingest"
api_url="postgresql://climbing_api:${api_password}@127.0.0.1:${published_port}/climbing_guide_ingest"
model_proxy_url="postgresql://climbing_model_proxy:${model_proxy_password}@127.0.0.1:${published_port}/climbing_guide_ingest"

(
  cd -- "${repository_root}"
  DATABASE_URL="${migrator_url}" \
  PLATFORM_API_ORIGIN=https://platform.topomare.test ROCKDB_API_ORIGIN=https://rockdb.topomare.test \
    npm --workspace @topomare/rockingest-api run db:migrate >/dev/null
  DATABASE_URL="${migrator_url}" \
  PLATFORM_API_ORIGIN=https://platform.topomare.test ROCKDB_API_ORIGIN=https://rockdb.topomare.test \
    npm --workspace @topomare/rockingest-api run db:runtime-access >/dev/null
)

admin_psql=(docker exec -i -e "PGPASSWORD=${bootstrap_password}" "${container_name}" \
  psql -U climbing -d climbing_guide_ingest --set=ON_ERROR_STOP=1)

# Model the supported upgrade from a volume that already has the original
# migrator/runtime/backup split but predates the dedicated API/proxy logins.
"${admin_psql[@]}" >/dev/null <<'SQL'
DROP OWNED BY climbing_api;
DROP ROLE climbing_api;
DROP OWNED BY climbing_model_proxy;
DROP ROLE climbing_model_proxy;
SQL
docker exec "${container_name}" \
  /docker-entrypoint-initdb.d/010-climbing-ingest-roles.sh >/dev/null
(
  cd -- "${repository_root}"
  DATABASE_URL="${migrator_url}" \
  PLATFORM_API_ORIGIN=https://platform.topomare.test ROCKDB_API_ORIGIN=https://rockdb.topomare.test \
    npm --workspace @topomare/rockingest-api run db:runtime-access >/dev/null
)

runtime_psql=(docker exec -i -e "PGPASSWORD=${runtime_password}" "${container_name}" \
  psql -U climbing_runtime -d climbing_guide_ingest --set=ON_ERROR_STOP=1)
backup_psql=(docker exec -i -e "PGPASSWORD=${backup_password}" "${container_name}" \
  psql -U climbing_backup -d climbing_guide_ingest --set=ON_ERROR_STOP=1)
api_psql=(docker exec -i -e "PGPASSWORD=${api_password}" "${container_name}" \
  psql -U climbing_api -d climbing_guide_ingest --set=ON_ERROR_STOP=1)
model_proxy_psql=(docker exec -i -e "PGPASSWORD=${model_proxy_password}" "${container_name}" \
  psql -U climbing_model_proxy -d climbing_guide_ingest --set=ON_ERROR_STOP=1)

role_contract=$("${admin_psql[@]}" -At <<'SQL'
SELECT bool_and(check_value)
FROM (VALUES
  ((SELECT rolcanlogin AND NOT rolsuper AND NOT rolcreatedb AND NOT rolcreaterole
                 AND NOT rolreplication AND NOT rolbypassrls
       FROM pg_roles WHERE rolname = 'climbing_migrator')),
  ((SELECT rolcanlogin AND NOT rolsuper AND NOT rolcreatedb AND NOT rolcreaterole
                 AND NOT rolreplication AND NOT rolbypassrls
       FROM pg_roles WHERE rolname = 'climbing_runtime')),
  ((SELECT rolcanlogin AND NOT rolsuper AND NOT rolcreatedb AND NOT rolcreaterole
                 AND NOT rolreplication AND NOT rolbypassrls
       FROM pg_roles WHERE rolname = 'climbing_backup')),
  ((SELECT rolcanlogin AND NOT rolsuper AND NOT rolcreatedb AND NOT rolcreaterole
                 AND NOT rolreplication AND NOT rolbypassrls
       FROM pg_roles WHERE rolname = 'climbing_api')),
  ((SELECT rolcanlogin AND NOT rolsuper AND NOT rolcreatedb AND NOT rolcreaterole
                 AND NOT rolreplication AND NOT rolbypassrls
       FROM pg_roles WHERE rolname = 'climbing_model_proxy')),
  (NOT has_database_privilege('climbing_runtime', current_database(), 'CREATE')),
  (NOT has_database_privilege('climbing_runtime', current_database(), 'TEMPORARY')),
  (has_schema_privilege('climbing_runtime', 'public', 'USAGE')),
  (NOT has_schema_privilege('climbing_runtime', 'public', 'CREATE')),
  (NOT has_table_privilege('climbing_runtime', 'public.schema_migrations', 'SELECT')),
  (has_table_privilege('climbing_runtime', 'public.runtime_settings', 'SELECT,INSERT,UPDATE,DELETE')),
  (has_table_privilege('climbing_runtime', 'public.catalog_proposal_snapshots', 'SELECT')),
  (NOT has_table_privilege('climbing_runtime', 'public.catalog_proposal_snapshots', 'INSERT')),
  (NOT has_table_privilege('climbing_runtime', 'public.model_budget_ledgers', 'SELECT')),
  (has_table_privilege('climbing_runtime', 'public.model_usage_reservations', 'SELECT')),
  (NOT has_table_privilege('climbing_runtime', 'public.model_usage_reservations', 'UPDATE')),
  (NOT has_table_privilege('climbing_runtime', 'public.model_credential_versions', 'SELECT')),
  (has_table_privilege('climbing_runtime', 'public.deployment_receipts', 'SELECT')),
  (NOT has_table_privilege('climbing_runtime', 'public.deployment_receipts', 'INSERT')),
  (has_table_privilege('climbing_backup', 'public.schema_migrations', 'SELECT')),
  (has_table_privilege('climbing_backup', 'public.backup_recovery_sets', 'SELECT,INSERT,UPDATE')),
  (NOT has_table_privilege('climbing_backup', 'public.backup_recovery_sets', 'DELETE')),
  (has_table_privilege('climbing_api', 'public.runtime_settings', 'SELECT,INSERT,UPDATE,DELETE')),
  (has_table_privilege('climbing_api', 'public.catalog_proposal_snapshots', 'SELECT,INSERT')),
  (NOT has_table_privilege('climbing_api', 'public.catalog_proposal_snapshots', 'UPDATE')),
  (has_table_privilege('climbing_api', 'public.model_credential_audit_events', 'SELECT')),
  (NOT has_table_privilege('climbing_api', 'public.model_credential_audit_events', 'INSERT')),
  (has_column_privilege('climbing_api', 'public.model_credential_audit_events', 'provider', 'INSERT')),
  (has_column_privilege('climbing_api', 'public.model_credential_audit_events', 'credential_version_id', 'INSERT')),
  (has_column_privilege('climbing_api', 'public.model_credential_audit_events', 'actor_user_id', 'INSERT')),
  (has_column_privilege('climbing_api', 'public.model_credential_audit_events', 'action', 'INSERT')),
  (has_column_privilege('climbing_api', 'public.model_credential_audit_events', 'credential_fingerprint', 'INSERT')),
  (NOT has_column_privilege('climbing_api', 'public.model_credential_audit_events', 'id', 'INSERT')),
  (NOT has_column_privilege('climbing_api', 'public.model_credential_audit_events', 'occurred_at', 'INSERT')),
  (NOT has_table_privilege('climbing_api', 'public.model_credential_audit_events', 'UPDATE')),
  (NOT EXISTS (
    SELECT 1 FROM information_schema.columns
    WHERE table_schema = 'public' AND table_name = 'model_credential_audit_events'
      AND column_name = 'details_json'
  )),
  (has_table_privilege('climbing_api', 'public.model_credential_versions', 'SELECT')),
  (NOT has_table_privilege('climbing_api', 'public.model_credential_versions', 'INSERT')),
  (has_column_privilege('climbing_api', 'public.model_credential_versions', 'provider', 'INSERT')),
  (has_column_privilege('climbing_api', 'public.model_credential_versions', 'ciphertext_envelope_json', 'INSERT')),
  (has_column_privilege('climbing_api', 'public.model_credential_versions', 'recipient_key_fingerprint', 'INSERT')),
  (has_column_privilege('climbing_api', 'public.model_credential_versions', 'credential_fingerprint', 'INSERT')),
  (has_column_privilege('climbing_api', 'public.model_credential_versions', 'status', 'INSERT')),
  (has_column_privilege('climbing_api', 'public.model_credential_versions', 'validation_status', 'INSERT')),
  (has_column_privilege('climbing_api', 'public.model_credential_versions', 'request_generation', 'INSERT')),
  (has_column_privilege('climbing_api', 'public.model_credential_versions', 'created_by_user_id', 'INSERT')),
  (NOT has_column_privilege('climbing_api', 'public.model_credential_versions', 'id', 'INSERT')),
  (NOT has_column_privilege('climbing_api', 'public.model_credential_versions', 'version', 'INSERT')),
  (NOT has_column_privilege('climbing_api', 'public.model_credential_versions', 'created_at', 'INSERT')),
  (NOT has_table_privilege('climbing_api', 'public.model_credential_versions', 'UPDATE')),
  (has_column_privilege('climbing_api', 'public.model_credential_versions', 'status', 'UPDATE')),
  (has_column_privilege('climbing_api', 'public.model_credential_versions', 'validation_status', 'UPDATE')),
  (has_column_privilege('climbing_api', 'public.model_credential_versions', 'validation_code', 'UPDATE')),
  (has_column_privilege('climbing_api', 'public.model_credential_versions', 'validated_at', 'UPDATE')),
  (has_column_privilege('climbing_api', 'public.model_credential_versions', 'activated_at', 'UPDATE')),
  (has_column_privilege('climbing_api', 'public.model_credential_versions', 'revoked_at', 'UPDATE')),
  (NOT has_column_privilege('climbing_api', 'public.model_credential_versions', 'ciphertext_envelope_json', 'UPDATE')),
  (NOT has_column_privilege('climbing_api', 'public.model_credential_versions', 'recipient_key_fingerprint', 'UPDATE')),
  (NOT has_column_privilege('climbing_api', 'public.model_credential_versions', 'credential_fingerprint', 'UPDATE')),
  (NOT has_column_privilege('climbing_api', 'public.model_credential_versions', 'request_generation', 'UPDATE')),
  (NOT has_column_privilege('climbing_api', 'public.model_credential_versions', 'created_by_user_id', 'UPDATE')),
  (has_table_privilege('climbing_api', 'public.model_budget_ledgers', 'SELECT')),
  (NOT has_table_privilege('climbing_api', 'public.model_budget_ledgers', 'UPDATE')),
  (has_table_privilege('climbing_api', 'public.model_usage_reservations', 'SELECT')),
  (NOT has_table_privilege('climbing_api', 'public.model_usage_reservations', 'INSERT')),
  (has_table_privilege('climbing_api', 'public.deployment_receipts', 'SELECT')),
  (NOT has_table_privilege('climbing_api', 'public.deployment_receipts', 'INSERT')),
  (has_table_privilege('climbing_model_proxy', 'public.model_provider_state', 'SELECT')),
  (NOT has_table_privilege('climbing_model_proxy', 'public.model_provider_state', 'UPDATE')),
  (has_column_privilege('climbing_model_proxy', 'public.model_provider_state', 'provider', 'UPDATE')),
  (NOT has_column_privilege('climbing_model_proxy', 'public.model_provider_state', 'paused', 'UPDATE')),
  (NOT has_column_privilege('climbing_model_proxy', 'public.model_provider_state', 'pause_reason', 'UPDATE')),
  (NOT has_column_privilege('climbing_model_proxy', 'public.model_provider_state', 'active_credential_version_id', 'UPDATE')),
  (NOT has_column_privilege('climbing_model_proxy', 'public.model_provider_state', 'mutation_generation', 'UPDATE')),
  (NOT has_column_privilege('climbing_model_proxy', 'public.model_provider_state', 'updated_at', 'UPDATE')),
  (has_table_privilege('climbing_model_proxy', 'public.model_credential_versions', 'SELECT')),
  (has_table_privilege('climbing_model_proxy', 'public.model_workload_assignments', 'SELECT')),
  (has_table_privilege('climbing_model_proxy', 'public.model_budget_ledgers', 'SELECT')),
  (NOT has_table_privilege('climbing_model_proxy', 'public.model_budget_ledgers', 'INSERT')),
  (NOT has_table_privilege('climbing_model_proxy', 'public.model_budget_ledgers', 'UPDATE')),
  ((SELECT bool_and(
      has_column_privilege(
        'climbing_model_proxy', 'public.model_budget_ledgers', column_name, 'INSERT'
      ) = (column_name = ANY (ARRAY[
        'period_kind', 'period_start', 'ceiling_micro_eur'
      ]::text[]))
    ) FROM information_schema.columns
      WHERE table_schema = 'public' AND table_name = 'model_budget_ledgers')),
  ((SELECT bool_and(
      has_column_privilege(
        'climbing_model_proxy', 'public.model_budget_ledgers', column_name, 'UPDATE'
      ) = (column_name = ANY (ARRAY[
        'reserved_micro_eur', 'spent_micro_eur', 'updated_at'
      ]::text[]))
    ) FROM information_schema.columns
      WHERE table_schema = 'public' AND table_name = 'model_budget_ledgers')),
  (NOT has_table_privilege('climbing_model_proxy', 'public.model_budget_ledgers', 'DELETE')),
  (has_table_privilege('climbing_model_proxy', 'public.model_usage_reservations', 'SELECT')),
  (NOT has_table_privilege('climbing_model_proxy', 'public.model_usage_reservations', 'INSERT')),
  (NOT has_table_privilege('climbing_model_proxy', 'public.model_usage_reservations', 'UPDATE')),
  ((SELECT bool_and(
      has_column_privilege(
        'climbing_model_proxy', 'public.model_usage_reservations', column_name, 'INSERT'
      ) = (column_name = ANY (ARRAY[
        'request_id', 'workload', 'run_id', 'model', 'credential_version_id',
        'price_catalog_version', 'price_catalog_sha256', 'reserved_input_tokens',
        'reserved_output_tokens', 'reserved_cost_micro_eur',
        'day_period_start', 'month_period_start'
      ]::text[]))
    ) FROM information_schema.columns
      WHERE table_schema = 'public' AND table_name = 'model_usage_reservations')),
  ((SELECT bool_and(
      has_column_privilege(
        'climbing_model_proxy', 'public.model_usage_reservations', column_name, 'UPDATE'
      ) = (column_name = ANY (ARRAY[
        'response_id', 'input_tokens', 'cached_input_tokens', 'cache_write_tokens',
        'output_tokens', 'reasoning_tokens', 'settled_cost_micro_eur', 'status',
        'raw_usage_sha256', 'settled_at'
      ]::text[]))
    ) FROM information_schema.columns
      WHERE table_schema = 'public' AND table_name = 'model_usage_reservations')),
  (NOT has_table_privilege('climbing_model_proxy', 'public.model_usage_reservations', 'DELETE')),
  (NOT has_table_privilege('climbing_model_proxy', 'public.runtime_settings', 'SELECT')),
  (NOT has_table_privilege('climbing_model_proxy', 'public.deployment_receipts', 'INSERT')),
  (NOT has_table_privilege('climbing_runtime', 'public.spatial_ref_sys', 'INSERT')),
  (NOT has_table_privilege('climbing_runtime', 'public.spatial_ref_sys', 'UPDATE')),
  (NOT has_table_privilege('climbing_runtime', 'public.spatial_ref_sys', 'DELETE')),
  (NOT EXISTS (
    SELECT 1 FROM pg_database database_record
    CROSS JOIN LATERAL aclexplode(COALESCE(database_record.datacl, acldefault('d', database_record.datdba))) acl
    WHERE database_record.datname = current_database() AND acl.grantee = 0
  )),
  (NOT EXISTS (
    SELECT 1 FROM pg_namespace namespace
    CROSS JOIN LATERAL aclexplode(COALESCE(namespace.nspacl, acldefault('n', namespace.nspowner))) acl
    WHERE namespace.nspname = 'public' AND acl.grantee = 0
  )),
  (NOT EXISTS (
    SELECT 1
      FROM pg_proc procedure
      JOIN pg_namespace namespace ON namespace.oid = procedure.pronamespace
     WHERE namespace.nspname = 'public'
       AND procedure.proowner = (SELECT oid FROM pg_roles WHERE rolname = 'climbing_migrator')
       AND procedure.prokind IN ('f', 'p')
       AND NOT EXISTS (
         SELECT 1 FROM pg_depend dependency
          WHERE dependency.classid = 'pg_proc'::regclass
            AND dependency.objid = procedure.oid
            AND dependency.deptype = 'e'
       )
       AND (
         has_function_privilege('climbing_runtime', procedure.oid, 'EXECUTE')
         OR has_function_privilege('climbing_backup', procedure.oid, 'EXECUTE')
         OR has_function_privilege('climbing_api', procedure.oid, 'EXECUTE')
         OR has_function_privilege('climbing_model_proxy', procedure.oid, 'EXECUTE')
       )
  )),
  ((SELECT pg_get_userbyid(extowner) = 'climbing' FROM pg_extension WHERE extname = 'postgis')),
  ((SELECT count(*) = 1 AND bool_and(t.tgenabled = 'O')
      FROM pg_trigger t
      JOIN pg_proc p ON p.oid = t.tgfoid
      JOIN pg_namespace n ON n.oid = p.pronamespace
      JOIN pg_language l ON l.oid = p.prolang
     WHERE t.tgrelid = 'public.catalog_proposal_snapshots'::regclass
       AND t.tgname = 'catalog_proposal_snapshots_require_final_reviewer_submitter'
       AND t.tgtype = 7 AND NOT t.tgisinternal
       AND p.proname = 'require_final_reviewer_catalog_submitter'
       AND n.nspname = 'public' AND l.lanname = 'plpgsql' AND NOT p.prosecdef)),
  ((SELECT count(*) = 1 AND bool_and(constraint_record.convalidated)
      FROM pg_constraint constraint_record
     WHERE constraint_record.conrelid = 'public.model_credential_versions'::regclass
       AND constraint_record.conname = 'model_credential_envelope_v1'
       AND constraint_record.contype = 'c')),
  ((SELECT count(*) = 1 AND bool_and(t.tgenabled = 'O')
      FROM pg_trigger t
      JOIN pg_proc p ON p.oid = t.tgfoid
      JOIN pg_namespace n ON n.oid = p.pronamespace
      JOIN pg_language l ON l.oid = p.prolang
     WHERE t.tgrelid = 'public.model_credential_versions'::regclass
       AND t.tgname = 'model_credential_versions_preserve_immutable_fields'
       AND t.tgtype = 19 AND NOT t.tgisinternal
       AND p.proname = 'preserve_model_credential_version_immutable_fields'
       AND n.nspname = 'public' AND l.lanname = 'plpgsql' AND NOT p.prosecdef)),
  ((SELECT count(*) = 1 AND bool_and(t.tgenabled = 'O')
      FROM pg_trigger t
      JOIN pg_proc p ON p.oid = t.tgfoid
      JOIN pg_namespace n ON n.oid = p.pronamespace
      JOIN pg_language l ON l.oid = p.prolang
     WHERE t.tgrelid = 'public.model_usage_reservations'::regclass
       AND t.tgname = 'model_usage_reservations_settlement_once'
       AND t.tgtype = 27 AND NOT t.tgisinternal
       AND p.proname = 'enforce_model_usage_settlement_transition'
       AND n.nspname = 'public' AND l.lanname = 'plpgsql' AND NOT p.prosecdef)),
  ((SELECT count(*) = 25 AND bool_and(sha256 ~ '^[0-9a-f]{64}$') FROM schema_migrations))
) AS checks(check_value);
SQL
)
[[ ${role_contract} == t ]] || {
  printf 'unexpected database role contract: %s\n' "${role_contract}" >&2
  exit 1
}

"${admin_psql[@]}" -c \
  'GRANT TEMPORARY ON DATABASE climbing_guide_ingest TO climbing_runtime' >/dev/null
set +e
(
  cd -- "${repository_root}"
  DATABASE_URL="${migrator_url}" \
  PLATFORM_API_ORIGIN=https://platform.topomare.test ROCKDB_API_ORIGIN=https://rockdb.topomare.test \
    npm --workspace @topomare/rockingest-api run db:runtime-access >/dev/null 2>&1
)
drift_status=$?
set -e
"${admin_psql[@]}" -c \
  'REVOKE TEMPORARY ON DATABASE climbing_guide_ingest FROM climbing_runtime' >/dev/null
[[ ${drift_status} != 0 ]] || {
  printf 'migrator-owned reconciliation accepted bootstrap-owned ACL drift\n' >&2
  exit 1
}

"${runtime_psql[@]}" >/dev/null <<'SQL'
BEGIN;
INSERT INTO runtime_settings (key, value_json, description)
VALUES ('database.role.rehearsal', 'true'::jsonb, 'least-privilege test');
UPDATE runtime_settings SET value_json = 'false'::jsonb
WHERE key = 'database.role.rehearsal';
DELETE FROM runtime_settings WHERE key = 'database.role.rehearsal';
SELECT ST_AsText(ST_GeogFromText('POINT(0 0)'));
ROLLBACK;
SQL

if "${runtime_psql[@]}" -c 'CREATE TABLE public.runtime_must_not_create (id integer)' >/dev/null 2>&1; then
  printf 'runtime role created a table\n' >&2
  exit 1
fi
if "${runtime_psql[@]}" -c 'CREATE TEMP TABLE runtime_must_not_create (id integer)' >/dev/null 2>&1; then
  printf 'runtime role created a temporary table\n' >&2
  exit 1
fi
if "${runtime_psql[@]}" -c 'SELECT count(*) FROM schema_migrations' >/dev/null 2>&1; then
  printf 'runtime role read the migration ledger\n' >&2
  exit 1
fi
if "${runtime_psql[@]}" -c 'ALTER TABLE runtime_settings ADD COLUMN runtime_must_not_alter boolean' >/dev/null 2>&1; then
  printf 'runtime role altered an application table\n' >&2
  exit 1
fi
if "${runtime_psql[@]}" -c 'UPDATE model_budget_ledgers SET spent_micro_eur = 0' >/dev/null 2>&1; then
  printf 'runtime role reset a model budget ledger\n' >&2
  exit 1
fi
if "${runtime_psql[@]}" -c 'INSERT INTO model_credential_versions DEFAULT VALUES' >/dev/null 2>&1; then
  printf 'runtime role inserted a model credential version\n' >&2
  exit 1
fi
if "${runtime_psql[@]}" -c 'INSERT INTO deployment_receipts DEFAULT VALUES' >/dev/null 2>&1; then
  printf 'runtime role forged a deployment receipt\n' >&2
  exit 1
fi

"${admin_psql[@]}" >/dev/null <<'SQL'
BEGIN;
INSERT INTO parser_gap_clusters (
  id, status, component, gap_key, summary, parser_version
) VALUES (
  '10000000-0000-4000-8000-000000000001', 'merged', 'route_parser',
  'database-role-test:deployment-receipt-binding', 'receipt binding rehearsal',
  'worker-heuristic-v1'
);
INSERT INTO auto_patch_runs (
  id, cluster_id, branch_name, status, commit_sha,
  deployment_status, deployment_commit_sha
) VALUES (
  '10000000-0000-4000-8000-000000000002',
  '10000000-0000-4000-8000-000000000001',
  'auto/parser-gap/database-role-test/receipt-binding', 'merged', repeat('a', 40),
  'queued', repeat('a', 40)
);
INSERT INTO deployment_receipts (
  id, release_inventory_sha256, source_commit, parser_version,
  image_digests_json, compose_sha256, deployed_at,
  health_gate_completed_at, status, receipt_sha256
) VALUES
  (
    '10000000-0000-4000-8000-000000000003', repeat('1', 64), repeat('b', 40),
    'worker-heuristic-v1', '{}'::jsonb, repeat('2', 64), now(), now(),
    'successful', repeat('3', 64)
  ),
  (
    '10000000-0000-4000-8000-000000000004', repeat('4', 64), repeat('a', 40),
    'worker-heuristic-v1', '{}'::jsonb, repeat('5', 64), now(), now(),
    'successful', repeat('6', 64)
  );
DO $$
DECLARE
  failure_message text;
BEGIN
  BEGIN
    UPDATE auto_patch_runs
       SET deployment_status = 'deployed',
           deployment_receipt_id = '10000000-0000-4000-8000-000000000003'
     WHERE id = '10000000-0000-4000-8000-000000000002';
    RAISE EXCEPTION 'mismatched deployment receipt was accepted';
  EXCEPTION WHEN raise_exception THEN
    GET STACKED DIAGNOSTICS failure_message = MESSAGE_TEXT;
    IF failure_message <> 'Parser patch and deployment receipt source commits must match exactly' THEN
      RAISE;
    END IF;
  END;
END;
$$;
UPDATE auto_patch_runs
   SET deployment_status = 'deployed',
       deployment_receipt_id = '10000000-0000-4000-8000-000000000004'
 WHERE id = '10000000-0000-4000-8000-000000000002';
DO $$
DECLARE
  failure_message text;
BEGIN
  BEGIN
    UPDATE auto_patch_runs
       SET deployment_status = 'failed'
     WHERE id = '10000000-0000-4000-8000-000000000002';
    RAISE EXCEPTION 'deployed parser receipt binding was mutable';
  EXCEPTION WHEN raise_exception THEN
    GET STACKED DIAGNOSTICS failure_message = MESSAGE_TEXT;
    IF failure_message <> 'Deployed parser patch receipt binding is immutable' THEN
      RAISE;
    END IF;
  END;
END;
$$;
ROLLBACK;
SQL

if "${api_psql[@]}" -c 'UPDATE model_budget_ledgers SET spent_micro_eur = 0' >/dev/null 2>&1; then
  printf 'API role reset a model budget ledger\n' >&2
  exit 1
fi
if "${api_psql[@]}" -c 'INSERT INTO deployment_receipts DEFAULT VALUES' >/dev/null 2>&1; then
  printf 'API role forged a deployment receipt\n' >&2
  exit 1
fi
"${api_psql[@]}" >/dev/null <<'SQL'
BEGIN;
INSERT INTO model_credential_versions (
  provider, ciphertext_envelope_json, recipient_key_fingerprint,
  credential_fingerprint, status, validation_status,
  request_generation, created_by_user_id
) VALUES (
  'openai',
  '{"schemaVersion":1,"algorithm":"X25519-HKDF-SHA256-AES-256-GCM","ephemeralPublicKey":"AAAA","salt":"AAAA","iv":"AAAA","ciphertext":"AAAA","authenticationTag":"AAAA","recipientKeyFingerprint":"sha256:0000000000000000000000000000000000000000000000000000000000000000"}'::jsonb,
  'sha256:0000000000000000000000000000000000000000000000000000000000000000',
  'sha256:0000000000000000', 'pending_validation', 'pending', 1,
  '00000000-0000-0000-0000-000000000001'
);
UPDATE model_credential_versions SET status = status WHERE false;
INSERT INTO model_credential_audit_events (
  provider, credential_version_id, actor_user_id, action, credential_fingerprint
) VALUES (
  'openai', NULL, '00000000-0000-0000-0000-000000000001',
  'credential_revoked', NULL
);
ROLLBACK;
SQL
if "${api_psql[@]}" >/dev/null 2>&1 <<'SQL'
INSERT INTO model_credential_versions (
  provider, ciphertext_envelope_json, recipient_key_fingerprint,
  credential_fingerprint, status, validation_status,
  request_generation, created_by_user_id
) VALUES (
  'openai',
  '{"schemaVersion":1,"algorithm":"X25519-HKDF-SHA256-AES-256-GCM","ephemeralPublicKey":"AAAA","salt":"AAAA","iv":"AAAA","ciphertext":"AAAA","authenticationTag":"AAAA","recipientKeyFingerprint":"sha256:0000000000000000000000000000000000000000000000000000000000000000","plaintext":"must-not-be-stored"}'::jsonb,
  'sha256:0000000000000000000000000000000000000000000000000000000000000000',
  'sha256:0000000000000000', 'pending_validation', 'pending', 1,
  '00000000-0000-0000-0000-000000000001'
);
SQL
then
  printf 'API role stored a non-V1 model credential envelope\n' >&2
  exit 1
fi
if "${api_psql[@]}" -c \
  "UPDATE model_credential_versions SET ciphertext_envelope_json = ciphertext_envelope_json WHERE false" \
  >/dev/null 2>&1; then
  printf 'API role could rewrite immutable credential ciphertext\n' >&2
  exit 1
fi
if "${api_psql[@]}" -c \
  "INSERT INTO model_credential_audit_events (provider, actor_user_id, action, occurred_at) VALUES ('openai', '00000000-0000-0000-0000-000000000001', 'credential_revoked', now())" \
  >/dev/null 2>&1; then
  printf 'API role supplied a credential audit timestamp\n' >&2
  exit 1
fi

if "${model_proxy_psql[@]}" -c 'SELECT count(*) FROM runtime_settings' >/dev/null 2>&1; then
  printf 'model-proxy role read general application state\n' >&2
  exit 1
fi
if "${model_proxy_psql[@]}" -c 'INSERT INTO deployment_receipts DEFAULT VALUES' >/dev/null 2>&1; then
  printf 'model-proxy role forged a deployment receipt\n' >&2
  exit 1
fi
"${model_proxy_psql[@]}" >/dev/null <<'SQL'
BEGIN;
SELECT provider
  FROM model_provider_state
 WHERE provider = 'openai'
 FOR UPDATE;
ROLLBACK;
SQL
if "${model_proxy_psql[@]}" -c \
  "UPDATE model_provider_state SET paused = false, pause_reason = NULL WHERE provider = 'openai'" \
  >/dev/null 2>&1; then
  printf 'model-proxy role mutated administrator-owned provider state\n' >&2
  exit 1
fi
if "${model_proxy_psql[@]}" -c \
  'UPDATE model_budget_ledgers SET ceiling_micro_eur = ceiling_micro_eur WHERE false' \
  >/dev/null 2>&1; then
  printf 'model-proxy role could rewrite a release-owned budget ceiling\n' >&2
  exit 1
fi
if "${model_proxy_psql[@]}" -c \
  'UPDATE model_usage_reservations SET created_at = created_at WHERE false' \
  >/dev/null 2>&1; then
  printf 'model-proxy role could rewrite an immutable usage reservation column\n' >&2
  exit 1
fi
if "${model_proxy_psql[@]}" -c \
  "INSERT INTO model_usage_reservations (status) VALUES ('uncertain')" \
  >/dev/null 2>&1; then
  printf 'model-proxy role could forge a terminal usage reservation\n' >&2
  exit 1
fi

"${backup_psql[@]}" >/dev/null <<'SQL'
BEGIN;
SELECT count(*) FROM schema_migrations;
INSERT INTO heavy_job_attempts (workload, run_id, state)
VALUES ('backup', 'database-role-test', 'started');
ROLLBACK;
SQL
if "${backup_psql[@]}" -c "UPDATE runtime_settings SET value_json = 'false'::jsonb" >/dev/null 2>&1; then
  printf 'backup role mutated general application state\n' >&2
  exit 1
fi
backup_epoch_id=$("${backup_psql[@]}" -Atq -c \
  "INSERT INTO backup_recovery_sets (status) VALUES ('capturing') RETURNING id")
if "${backup_psql[@]}" -c \
  "UPDATE backup_recovery_sets SET error_code = 'still_running' WHERE id = '${backup_epoch_id}'" \
  >/dev/null 2>&1; then
  printf 'backup recovery set accepted a non-terminal update\n' >&2
  exit 1
fi
if "${backup_psql[@]}" -c \
  "UPDATE backup_recovery_sets SET id = uuid_generate_v4(), status = 'failed', completed_at = now() WHERE id = '${backup_epoch_id}'" \
  >/dev/null 2>&1; then
  printf 'backup recovery set accepted an identity-changing terminal update\n' >&2
  exit 1
fi
[[ $("${backup_psql[@]}" -Atq -c \
  "UPDATE backup_recovery_sets SET status = 'failed', error_code = 'rehearsal', completed_at = now() WHERE id = '${backup_epoch_id}' RETURNING status") == failed ]] || {
  printf 'backup recovery set rejected its one valid terminal transition\n' >&2
  exit 1
}
if "${backup_psql[@]}" -c \
  "UPDATE backup_recovery_sets SET error_code = 'rewritten' WHERE id = '${backup_epoch_id}'" \
  >/dev/null 2>&1; then
  printf 'terminal backup recovery set was mutable\n' >&2
  exit 1
fi
docker exec -e "PGPASSWORD=${backup_password}" "${container_name}" \
  pg_dump -U climbing_backup -d climbing_guide_ingest --schema-only --no-owner \
  >/dev/null

(
  cd -- "${repository_root}"
  npm --workspace @topomare/rockingest-core run build >/dev/null
  npm --workspace @topomare/rockingest-api run build >/dev/null
  DATABASE_URL="${api_url}" \
  CATALOG_PUBLICATION_TEST_DATABASE_URL="${api_url}" \
  MODEL_CONTROL_PLANE_ADMIN_DATABASE_URL="${migrator_url}" \
  MODEL_CONTROL_PLANE_TEST_DATABASE_URL="${model_proxy_url}" \
  PLATFORM_API_ORIGIN=https://platform.topomare.test ROCKDB_API_ORIGIN=https://rockdb.topomare.test \
    node --test apps/api/dist/catalogPublication.integration.test.js \
      apps/api/dist/modelControlPlane.integration.test.js
)

printf 'climbing-ingest database role contract passed\n'

docker rm --force "${container_id}" >/dev/null
container_id=

legacy_password=legacy-bootstrap-password-xxxxxxxxxxxxxxx
legacy_container_id=$(docker run --detach --name "${legacy_container_name}" \
  --label "${test_label}" \
  --tmpfs /var/lib/postgresql/data:rw,noexec,nosuid,nodev \
  --publish 127.0.0.1::5432 \
  --env POSTGRES_DB=climbing_guide_ingest \
  --env POSTGRES_USER=climbing \
  --env POSTGRES_PASSWORD="${legacy_password}" \
  --env POSTGRES_BOOTSTRAP_PASSWORD="${bootstrap_password}" \
  --env CLIMBING_INGEST_MIGRATOR_PASSWORD="${migrator_password}" \
  --env CLIMBING_INGEST_RUNTIME_PASSWORD="${runtime_password}" \
  --env CLIMBING_INGEST_BACKUP_PASSWORD="${backup_password}" \
  --env CLIMBING_INGEST_API_PASSWORD="${api_password}" \
  --env CLIMBING_INGEST_MODEL_PROXY_PASSWORD="${model_proxy_password}" \
  --volume "${repository_root}/ops/database/adopt-existing-roles.sh:/usr/local/bin/adopt-climbing-ingest-roles:ro,z" \
  --volume "${repository_root}/ops/database/adopt-existing-roles.sql:/opt/climbing-ingest/database/adopt-existing-roles.sql:ro,z" \
  "${database_image}")

for attempt in {1..60}; do
  if docker exec "${legacy_container_name}" pg_isready -h 127.0.0.1 \
    -U climbing -d climbing_guide_ingest >/dev/null 2>&1; then
    break
  fi
  if [[ ${attempt} == 60 ]]; then
    printf 'legacy database did not become ready\n' >&2
    exit 1
  fi
  sleep 1
done

legacy_port=$(docker port "${legacy_container_name}" 5432/tcp)
legacy_port=${legacy_port##*:}
legacy_application_root=${test_root}/legacy-application
legacy_migrations=${legacy_application_root}/db/migrations
mkdir -p "${legacy_migrations}"
for migration_path in "${repository_root}"/db/migrations/*.sql; do
  migration_name=${migration_path##*/}
  [[ ${migration_name} == 023_* ]] && break
  cp -- "${migration_path}" "${legacy_migrations}/${migration_name}"
done
[[ $(find "${legacy_migrations}" -maxdepth 1 -type f -name '*.sql' | wc -l) == 22 ]] || {
  printf 'legacy upgrade fixture does not contain exactly migrations 001 through 022\n' >&2
  exit 1
}
(
  cd -- "${legacy_application_root}"
  DATABASE_URL="postgresql://climbing:${legacy_password}@127.0.0.1:${legacy_port}/climbing_guide_ingest" \
  PLATFORM_API_ORIGIN=https://platform.topomare.test ROCKDB_API_ORIGIN=https://rockdb.topomare.test \
    node "${repository_root}/apps/api/dist/migrate.js" >/dev/null
)

legacy_backup=${test_root}/legacy-before-role-adoption.dump
docker exec -e "PGPASSWORD=${legacy_password}" "${legacy_container_name}" \
  pg_dump --username climbing --dbname climbing_guide_ingest \
    --format=custom --no-owner --no-privileges \
    --exclude-schema=tiger --exclude-schema=tiger_data --exclude-schema=topology \
    --exclude-table-data=public.spatial_ref_sys >"${legacy_backup}.partial"
mv -- "${legacy_backup}.partial" "${legacy_backup}"
[[ -s ${legacy_backup} ]] \
  && pg_restore --list "${legacy_backup}" >/dev/null || {
  printf 'legacy pre-role-adoption database backup was not a valid custom archive\n' >&2
  exit 1
}

# Recreate the exact former filename-only ledger shape, then prove the only
# executable offline ordering: legacy owner plan/apply, role adoption, and
# finally migrations 023 through 025 under the new non-superuser migrator.
docker exec -i -e "PGPASSWORD=${legacy_password}" "${legacy_container_name}" \
  psql -U climbing -d climbing_guide_ingest --set=ON_ERROR_STOP=1 >/dev/null <<'SQL'
BEGIN;
DROP TRIGGER schema_migrations_reject_row_mutation ON public.schema_migrations;
DROP TRIGGER schema_migrations_reject_truncate ON public.schema_migrations;
ALTER TABLE public.schema_migrations DROP CONSTRAINT schema_migrations_sha256_format;
ALTER TABLE public.schema_migrations DROP COLUMN sha256;
COMMIT;
SQL

legacy_adoption_plan=${test_root}/legacy-migration-ledger-plan.json
legacy_adoption_approval=${test_root}/legacy-migration-ledger-approval.json
legacy_owner_url="postgresql://climbing:${legacy_password}@127.0.0.1:${legacy_port}/climbing_guide_ingest"
(
  cd -- "${repository_root}"
  CLIMBING_INGEST_MIGRATION_DATABASE_URL="${legacy_owner_url}" \
    node apps/api/dist/adoptMigrationLedger.js plan \
      --output "${legacy_adoption_plan}" >/dev/null
)
legacy_approval_sha=$(
  cd -- "${repository_root}"
  node --input-type=module - \
    "${legacy_adoption_plan}" "${legacy_adoption_approval}" <<'NODE'
import { readFileSync, writeFileSync } from "node:fs";
import {
  migrationAdoptionAcknowledgement,
  migrationAdoptionApprovalAction,
  parseMigrationAdoptionPlan
} from "./apps/api/dist/migrationAdoption.js";
import { canonicalJson, sha256Hex } from "./apps/api/dist/migrationLedger.js";

const plan = parseMigrationAdoptionPlan(readFileSync(process.argv[2]));
const approvalBytes = Buffer.from(canonicalJson({
  acknowledgement: migrationAdoptionAcknowledgement,
  action: migrationAdoptionApprovalAction,
  approvedAt: "2026-08-18T12:34:56.789Z",
  approvedPlanSha256: plan.sha256,
  formatVersion: 1,
  operator: "database-role-transition-test"
}));
writeFileSync(process.argv[3], approvalBytes, { flag: "wx", mode: 0o600 });
process.stdout.write(sha256Hex(approvalBytes));
NODE
)
(
  cd -- "${repository_root}"
  CLIMBING_INGEST_MIGRATION_DATABASE_URL="${legacy_owner_url}" \
    node apps/api/dist/adoptMigrationLedger.js apply \
      --plan "${legacy_adoption_plan}" \
      --approval "${legacy_adoption_approval}" \
      --approval-sha256 "${legacy_approval_sha}" >/dev/null
)

docker exec "${legacy_container_name}" /usr/local/bin/adopt-climbing-ingest-roles >/dev/null

(
  cd -- "${repository_root}"
  DATABASE_URL="postgresql://climbing_migrator:${migrator_password}@127.0.0.1:${legacy_port}/climbing_guide_ingest" \
  PLATFORM_API_ORIGIN=https://platform.topomare.test ROCKDB_API_ORIGIN=https://rockdb.topomare.test \
    node apps/api/dist/migrate.js >/dev/null
  DATABASE_URL="postgresql://climbing_migrator:${migrator_password}@127.0.0.1:${legacy_port}/climbing_guide_ingest" \
  PLATFORM_API_ORIGIN=https://platform.topomare.test ROCKDB_API_ORIGIN=https://rockdb.topomare.test \
    npm --workspace @topomare/rockingest-api run db:runtime-access >/dev/null
)

adopted_contract=$(docker exec -i -e "PGPASSWORD=${bootstrap_password}" "${legacy_container_name}" \
  psql -U climbing -d climbing_guide_ingest -At --set=ON_ERROR_STOP=1 <<'SQL'
SELECT
  pg_get_userbyid((SELECT datdba FROM pg_database WHERE datname = current_database())),
  pg_get_userbyid((SELECT nspowner FROM pg_namespace WHERE nspname = 'public')),
  (SELECT rolsuper FROM pg_roles WHERE rolname = 'climbing'),
  (SELECT NOT rolsuper AND NOT rolcreatedb AND NOT rolcreaterole
               AND NOT rolreplication AND NOT rolbypassrls
     FROM pg_roles WHERE rolname = 'climbing_migrator'),
  (SELECT NOT rolsuper AND NOT rolcreatedb AND NOT rolcreaterole
               AND NOT rolreplication AND NOT rolbypassrls
     FROM pg_roles WHERE rolname = 'climbing_backup'),
  (SELECT NOT rolsuper AND NOT rolcreatedb AND NOT rolcreaterole
               AND NOT rolreplication AND NOT rolbypassrls
     FROM pg_roles WHERE rolname = 'climbing_api'),
  (SELECT NOT rolsuper AND NOT rolcreatedb AND NOT rolcreaterole
               AND NOT rolreplication AND NOT rolbypassrls
     FROM pg_roles WHERE rolname = 'climbing_model_proxy'),
  (SELECT pg_get_userbyid(extowner) = 'climbing'
     FROM pg_extension WHERE extname = 'postgis'),
  (SELECT count(*) = 1 AND bool_and(t.tgenabled = 'O')
     FROM pg_trigger t
     JOIN pg_proc p ON p.oid = t.tgfoid
     JOIN pg_namespace n ON n.oid = p.pronamespace
     JOIN pg_language l ON l.oid = p.prolang
    WHERE t.tgrelid = 'public.catalog_proposal_snapshots'::regclass
      AND t.tgname = 'catalog_proposal_snapshots_require_final_reviewer_submitter'
      AND t.tgtype = 7
      AND NOT t.tgisinternal
      AND p.proname = 'require_final_reviewer_catalog_submitter'
      AND n.nspname = 'public'
      AND l.lanname = 'plpgsql'
      AND NOT p.prosecdef),
  (SELECT count(*) = 25 FROM schema_migrations),
  NOT has_table_privilege('climbing_runtime', 'public.schema_migrations', 'SELECT'),
  has_table_privilege('climbing_backup', 'public.schema_migrations', 'SELECT'),
  has_table_privilege('climbing_runtime', 'public.runtime_settings', 'SELECT,INSERT,UPDATE,DELETE'),
  (has_table_privilege('climbing_api', 'public.model_credential_versions', 'SELECT')
    AND NOT has_table_privilege('climbing_api', 'public.model_credential_versions', 'INSERT')
    AND has_column_privilege('climbing_api', 'public.model_credential_versions', 'provider', 'INSERT')
    AND has_column_privilege('climbing_api', 'public.model_credential_versions', 'ciphertext_envelope_json', 'INSERT')
    AND NOT has_table_privilege('climbing_api', 'public.model_credential_versions', 'UPDATE')
    AND has_column_privilege('climbing_api', 'public.model_credential_versions', 'status', 'UPDATE')
    AND NOT has_column_privilege('climbing_api', 'public.model_credential_versions', 'ciphertext_envelope_json', 'UPDATE')),
  NOT has_table_privilege('climbing_api', 'public.model_budget_ledgers', 'UPDATE'),
  has_table_privilege('climbing_model_proxy', 'public.model_provider_state', 'SELECT'),
  NOT has_table_privilege('climbing_model_proxy', 'public.model_provider_state', 'UPDATE'),
  has_column_privilege('climbing_model_proxy', 'public.model_provider_state', 'provider', 'UPDATE'),
  NOT has_column_privilege('climbing_model_proxy', 'public.model_provider_state', 'paused', 'UPDATE'),
  (has_table_privilege('climbing_model_proxy', 'public.model_budget_ledgers', 'SELECT')
    AND NOT has_table_privilege('climbing_model_proxy', 'public.model_budget_ledgers', 'INSERT')
    AND NOT has_table_privilege('climbing_model_proxy', 'public.model_budget_ledgers', 'UPDATE')
    AND (SELECT bool_and(
      has_column_privilege(
        'climbing_model_proxy', 'public.model_budget_ledgers', column_name, 'INSERT'
      ) = (column_name = ANY (ARRAY[
        'period_kind', 'period_start', 'ceiling_micro_eur'
      ]::text[]))
    ) FROM information_schema.columns
      WHERE table_schema = 'public' AND table_name = 'model_budget_ledgers')
    AND (SELECT bool_and(
      has_column_privilege(
        'climbing_model_proxy', 'public.model_budget_ledgers', column_name, 'UPDATE'
      ) = (column_name = ANY (ARRAY[
        'reserved_micro_eur', 'spent_micro_eur', 'updated_at'
      ]::text[]))
    ) FROM information_schema.columns
      WHERE table_schema = 'public' AND table_name = 'model_budget_ledgers')
    AND has_table_privilege('climbing_model_proxy', 'public.model_usage_reservations', 'SELECT')
    AND NOT has_table_privilege('climbing_model_proxy', 'public.model_usage_reservations', 'INSERT')
    AND NOT has_table_privilege('climbing_model_proxy', 'public.model_usage_reservations', 'UPDATE')
    AND (SELECT bool_and(
      has_column_privilege(
        'climbing_model_proxy', 'public.model_usage_reservations', column_name, 'INSERT'
      ) = (column_name = ANY (ARRAY[
        'request_id', 'workload', 'run_id', 'model', 'credential_version_id',
        'price_catalog_version', 'price_catalog_sha256', 'reserved_input_tokens',
        'reserved_output_tokens', 'reserved_cost_micro_eur',
        'day_period_start', 'month_period_start'
      ]::text[]))
    ) FROM information_schema.columns
      WHERE table_schema = 'public' AND table_name = 'model_usage_reservations')
    AND (SELECT bool_and(
      has_column_privilege(
        'climbing_model_proxy', 'public.model_usage_reservations', column_name, 'UPDATE'
      ) = (column_name = ANY (ARRAY[
        'response_id', 'input_tokens', 'cached_input_tokens', 'cache_write_tokens',
        'output_tokens', 'reasoning_tokens', 'settled_cost_micro_eur', 'status',
        'raw_usage_sha256', 'settled_at'
      ]::text[]))
    ) FROM information_schema.columns
      WHERE table_schema = 'public' AND table_name = 'model_usage_reservations')
    AND (SELECT count(*) = 1 AND bool_and(t.tgenabled = 'O')
      FROM pg_trigger t
      JOIN pg_proc p ON p.oid = t.tgfoid
      JOIN pg_namespace n ON n.oid = p.pronamespace
     WHERE t.tgrelid = 'public.model_usage_reservations'::regclass
       AND t.tgname = 'model_usage_reservations_settlement_once'
       AND t.tgtype = 27 AND NOT t.tgisinternal
       AND p.proname = 'enforce_model_usage_settlement_transition'
       AND n.nspname = 'public' AND NOT p.prosecdef)),
  NOT has_table_privilege('climbing_model_proxy', 'public.runtime_settings', 'SELECT');
SQL
)
[[ ${adopted_contract} == 'climbing|pg_database_owner|t|t|t|t|t|t|t|t|t|t|t|t|t|t|t|t|t|t|t' ]] || {
  printf 'unexpected existing-volume role adoption contract: %s\n' "${adopted_contract}" >&2
  exit 1
}

printf 'climbing-ingest existing-volume database role adoption passed\n'
