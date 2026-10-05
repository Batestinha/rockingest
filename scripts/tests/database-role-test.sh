#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

repository_root=$(CDPATH='' cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
test_root=$(mktemp -d /tmp/rockingest-database-role-test.XXXXXX)
test_suffix=${test_root##*.}
container_name=rockingest-database-role-${test_suffix}
test_label_key=topomare.rockingest.database-role-test
test_label=${test_label_key}=${test_suffix}
database_image=${CLIMBING_INGEST_DATABASE_ROLE_TEST_IMAGE:-postgis/postgis@sha256:44126d872ac91993766c341e369c539e8196614321765d36a6f1bab0419a5fa5}
bootstrap_password=bootstrap-test-password-xxxxxxxxxxxxxxxx
migrator_password=migrator-test-password-xxxxxxxxxxxxxxxxx
runtime_password=runtime-test-password-xxxxxxxxxxxxxxxxxxx
backup_password=backup-test-password-xxxxxxxxxxxxxxxxxxxx
api_password=api-test-password-xxxxxxxxxxxxxxxxxxxxxxxx
legacy_proxy_password=legacy-proxy-test-password-xxxxxxxxxxxx
container_id=

cleanup() {
  local status=$?
  if [[ -n ${container_id} ]] && command -v docker >/dev/null 2>&1; then
    local observed_label
    observed_label=$(docker inspect --format \
      "{{index .Config.Labels \"${test_label_key}\"}}" "${container_id}" 2>/dev/null) || true
    if [[ ${observed_label} == "${test_suffix}" ]]; then
      if (( status != 0 )); then
        docker logs "${container_id}" >&2 2>/dev/null || true
      fi
      docker rm --force "${container_id}" >/dev/null 2>&1 || true
    else
      printf 'refusing to clean a container without the exact database-role-test label\n' >&2
    fi
  fi
  case ${test_root} in
    /tmp/rockingest-database-role-test.*)
      find "${test_root}" -depth -delete >/dev/null 2>&1 || true
      ;;
    *) printf 'refusing unsafe database-role-test cleanup path\n' >&2 ;;
  esac
  exit "${status}"
}
trap cleanup EXIT

for command_name in docker; do
  command -v "${command_name}" >/dev/null || {
    printf 'required command is unavailable: %s\n' "${command_name}" >&2
    exit 78
  }
done

# Both role entry points must reject reused credentials before contacting a
# database. There are exactly five passwords: bootstrap plus four app roles.
set +e
POSTGRES_PASSWORD=${bootstrap_password} \
CLIMBING_INGEST_MIGRATOR_PASSWORD=${bootstrap_password} \
CLIMBING_INGEST_RUNTIME_PASSWORD=${runtime_password} \
CLIMBING_INGEST_BACKUP_PASSWORD=${backup_password} \
CLIMBING_INGEST_API_PASSWORD=${api_password} \
  bash "${repository_root}/ops/database/postgres-init.sh" >/dev/null 2>&1
invalid_init_status=$?
POSTGRES_BOOTSTRAP_PASSWORD=${bootstrap_password} \
CLIMBING_INGEST_MIGRATOR_PASSWORD=${migrator_password} \
CLIMBING_INGEST_RUNTIME_PASSWORD=${migrator_password} \
CLIMBING_INGEST_BACKUP_PASSWORD=${backup_password} \
CLIMBING_INGEST_API_PASSWORD=${api_password} \
  bash "${repository_root}/ops/database/adopt-existing-roles.sh" >/dev/null 2>&1
invalid_adoption_status=$?
set -e
[[ ${invalid_init_status} == 78 && ${invalid_adoption_status} == 78 ]] || {
  printf 'database role scripts accepted non-distinct credentials\n' >&2
  exit 1
}

container_id=$(docker run --detach --name "${container_name}" \
  --network "${ROCKINGEST_TEST_NETWORK:-bridge}" \
  --memory 768m --cpus 1 --pids-limit 128 \
  --label "${test_label}" \
  --tmpfs /var/lib/postgresql/data:rw,noexec,nosuid,nodev \
  --publish 127.0.0.1::5432 \
  --env POSTGRES_DB=climbing_guide_ingest \
  --env POSTGRES_USER=climbing \
  --env POSTGRES_PASSWORD="${bootstrap_password}" \
  --env ROCKINGEST_CUTOVER_PHASE=subscription_additive \
  --env CLIMBING_INGEST_MIGRATOR_PASSWORD="${migrator_password}" \
  --env CLIMBING_INGEST_RUNTIME_PASSWORD="${runtime_password}" \
  --env CLIMBING_INGEST_BACKUP_PASSWORD="${backup_password}" \
  --env CLIMBING_INGEST_API_PASSWORD="${api_password}" \
  --volume "${repository_root}/ops/database/postgres-init.sh:/docker-entrypoint-initdb.d/010-rockingest-roles.sh:ro,z" \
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

database_host=$(docker inspect --format '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "${container_name}")
[[ ${database_host} =~ ^[0-9.]+$ ]] || exit 65
migrator_url=postgresql://climbing_migrator:${migrator_password}@${database_host}:5432/climbing_guide_ingest

admin_psql=(docker exec -i -e "PGPASSWORD=${bootstrap_password}" "${container_name}" \
  psql -X -U climbing -d climbing_guide_ingest --set=ON_ERROR_STOP=1)
runtime_psql=(docker exec -i -e "PGPASSWORD=${runtime_password}" "${container_name}" \
  psql -X -U climbing_runtime -d climbing_guide_ingest --set=ON_ERROR_STOP=1)
api_psql=(docker exec -i -e "PGPASSWORD=${api_password}" "${container_name}" \
  psql -X -U climbing_api -d climbing_guide_ingest --set=ON_ERROR_STOP=1)

run_migrations() {
  local ceiling=$1
  if [[ -n ${CLIMBING_INGEST_API_IMAGE:-} ]]; then
    docker run --rm --pull=never --network "${ROCKINGEST_TEST_NETWORK:-bridge}" \
      --memory 512m --cpus 1 --pids-limit 64 --read-only --cap-drop ALL --security-opt no-new-privileges \
      --env DATABASE_URL="${migrator_url}" --env ROCKINGEST_MIGRATION_CEILING="${ceiling}" \
      --env PLATFORM_API_ORIGIN=https://platform.topomare.test --env ROCKDB_API_ORIGIN=https://rockdb.topomare.test \
      "${CLIMBING_INGEST_API_IMAGE}" node apps/api/dist/migrate.js >/dev/null
    return
  fi
  (
    cd -- "${repository_root}"
    DATABASE_URL=${migrator_url} ROCKINGEST_MIGRATION_CEILING=${ceiling} \
      npm --workspace @topomare/rockingest-api run db:migrate >/dev/null
  )
}

reconcile_access() {
  local phase=$1
  if [[ -n ${CLIMBING_INGEST_API_IMAGE:-} ]]; then
    docker run --rm --pull=never --network "${ROCKINGEST_TEST_NETWORK:-bridge}" \
      --memory 512m --cpus 1 --pids-limit 64 --read-only --cap-drop ALL --security-opt no-new-privileges \
      --env DATABASE_URL="${migrator_url}" --env ROCKINGEST_CUTOVER_PHASE="${phase}" \
      --env PLATFORM_API_ORIGIN=https://platform.topomare.test --env ROCKDB_API_ORIGIN=https://rockdb.topomare.test \
      "${CLIMBING_INGEST_API_IMAGE}" node apps/api/dist/reconcileRuntimeAccess.js >/dev/null
    return
  fi
  (
    cd -- "${repository_root}"
    DATABASE_URL=${migrator_url} ROCKINGEST_CUTOVER_PHASE=${phase} \
      npm --workspace @topomare/rockingest-api run db:runtime-access >/dev/null
  )
}

expect_sql_failure() {
  local label=$1 user=$2 password=$3 statement=$4
  set +e
  docker exec -e "PGPASSWORD=${password}" "${container_name}" \
    psql -X -U "${user}" -d climbing_guide_ingest --set=ON_ERROR_STOP=1 \
      --command "${statement}" >"${test_root}/${label}.stdout" 2>"${test_root}/${label}.stderr"
  local status=$?
  set -e
  if (( status == 0 )); then
    printf 'expected SQL operation to fail: %s\n' "${label}" >&2
    exit 1
  fi
}

# Simulate the rollback-only principal left by the preceding API-control
# release. The additive role reconciliation must preserve it, while keeping
# every current runtime identity out of the old tables.
"${admin_psql[@]}" >/dev/null <<SQL
CREATE ROLE climbing_model_proxy LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE
  INHERIT NOREPLICATION NOBYPASSRLS PASSWORD '${legacy_proxy_password}';
GRANT CONNECT ON DATABASE climbing_guide_ingest TO climbing_model_proxy;
GRANT USAGE ON SCHEMA public TO climbing_model_proxy;
SQL
docker exec -e ROCKINGEST_CUTOVER_PHASE=subscription_additive "${container_name}" \
  /docker-entrypoint-initdb.d/010-rockingest-roles.sh >/dev/null

run_migrations 027_workspace_and_codex_subscription.sql
reconcile_access subscription_additive

phase_one_contract=$("${admin_psql[@]}" -At <<'SQL'
SELECT
  (SELECT count(*) = 27 AND count(sha256) = 27 FROM schema_migrations)
  AND EXISTS (SELECT 1 FROM schema_migrations
              WHERE filename = '027_workspace_and_codex_subscription.sql')
  AND NOT EXISTS (SELECT 1 FROM schema_migrations
                  WHERE filename = '028_retire_model_api_control.sql')
  AND to_regclass('public.workspace_audit_events') IS NOT NULL
  AND to_regclass('public.codex_jobs') IS NOT NULL
  AND to_regclass('public.codex_runtime_events') IS NOT NULL
  AND to_regclass('public.model_provider_state') IS NOT NULL
  AND to_regclass('public.model_credential_versions') IS NOT NULL
  AND to_regclass('public.model_budget_ledgers') IS NOT NULL
  AND EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'climbing_model_proxy')
  AND NOT has_table_privilege('climbing_runtime', 'public.model_provider_state', 'SELECT')
  AND NOT has_table_privilege('climbing_api', 'public.model_provider_state', 'SELECT')
  AND has_table_privilege('climbing_backup', 'public.model_provider_state', 'SELECT')
  AND has_table_privilege('climbing_runtime', 'public.codex_jobs', 'SELECT,INSERT,UPDATE')
  AND NOT has_table_privilege('climbing_runtime', 'public.codex_jobs', 'DELETE')
  AND has_table_privilege('climbing_api', 'public.codex_jobs', 'SELECT,INSERT')
  AND NOT has_table_privilege('climbing_api', 'public.codex_jobs', 'UPDATE')
  AND has_table_privilege('climbing_api', 'public.workspace_audit_events', 'SELECT,INSERT')
  AND NOT has_table_privilege('climbing_api', 'public.workspace_audit_events', 'UPDATE')
  AND NOT has_table_privilege('climbing_runtime', 'public.schema_migrations', 'SELECT')
  AND has_table_privilege('climbing_backup', 'public.schema_migrations', 'SELECT');
SQL
)
[[ ${phase_one_contract} == t ]] || {
  printf 'additive database role or schema contract failed\n' >&2
  exit 1
}

"${admin_psql[@]}" >/dev/null <<'SQL'
INSERT INTO runtime_settings (key, value_json, description)
VALUES ('test.preserved', 'true'::jsonb, 'retirement preservation sentinel');
INSERT INTO heavy_job_attempts (workload, run_id, state, reason_code)
VALUES ('ingestion', 'retirement-preservation-sentinel', 'completed', 'test');
SQL

# The destructive phase first removes the old login, then applies only the
# signed retirement ceiling and reconciles the reduced role boundary.
docker exec -e ROCKINGEST_CUTOVER_PHASE=api_control_retirement "${container_name}" \
  /docker-entrypoint-initdb.d/010-rockingest-roles.sh >/dev/null
run_migrations 029_immutable_source_artifacts.sql
reconcile_access api_control_retirement

# A compatible additive release can restart against the later ledger without
# reversing or reapplying anything beyond its own signed ceiling.
run_migrations 027_workspace_and_codex_subscription.sql

phase_two_contract=$("${admin_psql[@]}" -At <<'SQL'
SELECT
  (SELECT count(*) = 29 AND count(sha256) = 29 FROM schema_migrations)
  AND EXISTS (SELECT 1 FROM schema_migrations
              WHERE filename = '029_immutable_source_artifacts.sql')
  AND NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'climbing_model_proxy')
  AND to_regclass('public.model_provider_state') IS NULL
  AND to_regclass('public.model_credential_versions') IS NULL
  AND to_regclass('public.model_credential_audit_events') IS NULL
  AND to_regclass('public.model_workload_assignments') IS NULL
  AND to_regclass('public.model_budget_ledgers') IS NULL
  AND to_regclass('public.model_usage_reservations') IS NULL
  AND to_regclass('public.codex_usage_cross_checks') IS NULL
  AND to_regclass('public.llm_usage_events') IS NULL
  AND (SELECT value_json = 'true'::jsonb FROM runtime_settings WHERE key = 'test.preserved')
  AND EXISTS (SELECT 1 FROM heavy_job_attempts
              WHERE run_id = 'retirement-preservation-sentinel')
  AND to_regclass('public.catalog_proposal_snapshots') IS NOT NULL
  AND to_regclass('public.catalog_proposal_submission_receipts') IS NOT NULL
  AND to_regclass('public.backup_recovery_sets') IS NOT NULL
  AND to_regclass('public.deployment_receipts') IS NOT NULL
  AND to_regclass('public.workspace_audit_events') IS NOT NULL
  AND to_regclass('public.codex_jobs') IS NOT NULL
  AND NOT EXISTS (
    SELECT 1 FROM pg_roles
    WHERE rolname IN ('climbing_migrator', 'climbing_runtime', 'climbing_backup', 'climbing_api')
      AND (NOT rolcanlogin OR rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls)
  )
  AND (SELECT count(*) = 4 FROM pg_roles
       WHERE rolname IN ('climbing_migrator', 'climbing_runtime', 'climbing_backup', 'climbing_api'));
SQL
)
[[ ${phase_two_contract} == t ]] || {
  printf 'retired database role, preservation, or schema contract failed\n' >&2
  exit 1
}

# Seed representative immutable evidence after the cutover. Workflow status is
# mutable; original identity, rendered evidence, and source containers are not.
"${admin_psql[@]}" >/dev/null <<'SQL'
INSERT INTO source_documents (
  id, original_filename, media_type, sha256, storage_path, source_rights,
  status, metadata, source_kind, captured_at
) VALUES (
  '11111111-1111-4111-8111-111111111111', 'guide.pdf', 'application/pdf',
  repeat('a', 64), '/evidence/guide.pdf', 'personal_use', 'queued',
  '{"sizeBytes":42}'::jsonb, 'file_upload', now()
);
INSERT INTO ingestion_runs (id, source_document_id, status, parser_plan)
VALUES (
  '22222222-2222-4222-8222-222222222222',
  '11111111-1111-4111-8111-111111111111', 'queued', '{}'::jsonb
);
INSERT INTO source_pages (
  id, source_document_id, ingestion_run_id, page_number, text_content, artifact
) VALUES (
  '33333333-3333-4333-8333-333333333333',
  '11111111-1111-4111-8111-111111111111',
  '22222222-2222-4222-8222-222222222222', 1, 'immutable page', '{}'::jsonb
);
INSERT INTO extraction_artifacts (
  id, ingestion_run_id, source_page_id, artifact_type, extractor_name, payload
) VALUES (
  '44444444-4444-4444-8444-444444444444',
  '22222222-2222-4222-8222-222222222222',
  '33333333-3333-4333-8333-333333333333', 'text', 'test', '{}'::jsonb
);
INSERT INTO web_sources (
  id, display_name, start_url, normalized_url, check_interval_minutes,
  crawl_config_json, source_rights
) VALUES (
  '55555555-5555-4555-8555-555555555555', 'Test source',
  'https://example.test/', 'https://example.test/', 1440, '{}', 'unknown'
);
UPDATE source_documents
SET status = 'processing', updated_at = now()
WHERE id = '11111111-1111-4111-8111-111111111111';
UPDATE source_pages SET text_content = text_content
WHERE id = '33333333-3333-4333-8333-333333333333';
SQL

expect_sql_failure source-original-update climbing "${bootstrap_password}" \
  "UPDATE source_documents SET original_filename = 'changed.pdf' WHERE id = '11111111-1111-4111-8111-111111111111'"
expect_sql_failure source-delete climbing "${bootstrap_password}" \
  "DELETE FROM source_documents WHERE id = '11111111-1111-4111-8111-111111111111'"
expect_sql_failure page-update climbing "${bootstrap_password}" \
  "UPDATE source_pages SET text_content = 'changed' WHERE id = '33333333-3333-4333-8333-333333333333'"
expect_sql_failure artifact-delete climbing "${bootstrap_password}" \
  "DELETE FROM extraction_artifacts WHERE id = '44444444-4444-4444-8444-444444444444'"
expect_sql_failure web-source-delete climbing "${bootstrap_password}" \
  "DELETE FROM web_sources WHERE id = '55555555-5555-4555-8555-555555555555'"
expect_sql_failure provider-secret-api climbing_api "${api_password}" \
  "INSERT INTO runtime_settings (key, value_json) VALUES ('openai.api-key', '\"forbidden\"'::jsonb)"
expect_sql_failure runtime-ledger-read climbing_runtime "${runtime_password}" \
  "SELECT * FROM schema_migrations"

"${api_psql[@]}" >/dev/null <<'SQL'
INSERT INTO workspace_audit_events (
  topomare_user_id, action, resource_type, resource_id, details_json
) VALUES (
  '66666666-6666-4666-8666-666666666666', 'source.created',
  'source', '11111111-1111-4111-8111-111111111111', '{}'
);
INSERT INTO codex_jobs (workload, resource_type, resource_id)
VALUES (
  'candidate_review', 'candidate', '77777777-7777-4777-8777-777777777777'
);
SQL
"${runtime_psql[@]}" >/dev/null <<'SQL'
INSERT INTO codex_runtime_events (workload, event_type, status, details_json)
VALUES ('runtime_review', 'readiness', 'ready', '{"source":"database-role-test"}');
SQL
expect_sql_failure audit-update climbing_api "${api_password}" \
  "UPDATE workspace_audit_events SET action = 'source.changed'"
expect_sql_failure codex-event-delete climbing_runtime "${runtime_password}" \
  "DELETE FROM codex_runtime_events"

run_migrations 030_local_parser_releases.sql
reconcile_access local_parser_releases
parser_rollback_contract=$("${admin_psql[@]}" -At <<'SQL'
SELECT (SELECT count(*) = 30 FROM schema_migrations)
  AND has_column_privilege('climbing_api', 'parser_release_rollbacks', 'patch_run_id', 'INSERT')
  AND NOT has_column_privilege('climbing_api', 'parser_release_rollbacks', 'status', 'INSERT')
  AND NOT has_table_privilege('climbing_api', 'parser_release_rollbacks', 'UPDATE')
  AND NOT has_table_privilege('climbing_runtime', 'parser_release_rollbacks', 'INSERT')
  AND has_table_privilege('climbing_backup', 'parser_release_rollbacks', 'SELECT');
SQL
)
[[ ${parser_rollback_contract} == t ]] || { printf 'parser rollback permissions failed\n' >&2; exit 1; }
expect_sql_failure forged-rollback climbing_api "${api_password}" \
  "INSERT INTO parser_release_rollbacks (patch_run_id, status) VALUES (uuid_generate_v4(), 'succeeded')"
run_migrations 045_source_queue_workflow.sql
reconcile_access evidence_review
capture_review_contract=$("${admin_psql[@]}" -At <<'SQL'
SELECT (SELECT count(*) = 45 FROM schema_migrations)
  AND has_table_privilege('climbing_api','source_captures','SELECT,INSERT,UPDATE')
  AND NOT has_table_privilege('climbing_api','source_captures','DELETE')
  AND has_table_privilege('climbing_runtime','source_cleanup_receipts','SELECT,INSERT')
  AND NOT has_table_privilege('climbing_api','source_cleanup_receipts','INSERT')
  AND NOT has_table_privilege('climbing_runtime','source_cleanup_receipts','UPDATE,DELETE')
  AND has_column_privilege('climbing_runtime','workspace_documents','id','UPDATE')
  AND NOT has_table_privilege('climbing_runtime','workspace_documents','UPDATE,DELETE')
  AND has_table_privilege('climbing_api','document_final_stamps','SELECT,INSERT')
  AND NOT has_table_privilege('climbing_api','document_final_stamps','UPDATE,DELETE')
  AND NOT has_table_privilege('climbing_runtime','document_final_stamps','INSERT')
  AND has_table_privilege('climbing_api','submission_batch_seals','SELECT,INSERT')
  AND NOT has_table_privilege('climbing_api','submission_batch_seals','UPDATE,DELETE')
  AND has_function_privilege('climbing_api','rockingest_document_prerequisites(uuid)','EXECUTE')
  AND has_function_privilege('climbing_runtime','rockingest_document_prerequisites(uuid)','EXECUTE')
  AND NOT EXISTS(SELECT 1 FROM pg_proc p CROSS JOIN LATERAL
    aclexplode(COALESCE(p.proacl,acldefault('f',p.proowner))) a
    WHERE p.oid='rockingest_document_prerequisites(uuid)'::regprocedure AND a.grantee=0 AND a.privilege_type='EXECUTE')
  AND has_function_privilege('climbing_api','rockingest_cycle_allowed(uuid)','EXECUTE')
  AND has_function_privilege('climbing_runtime','rockingest_cycle_allowed(uuid)','EXECUTE')
  AND NOT has_function_privilege('climbing_backup','rockingest_cycle_allowed(uuid)','EXECUTE')
  AND has_function_privilege('climbing_api','rockingest_automation_allowed()','EXECUTE')
  AND has_function_privilege('climbing_runtime','rockingest_automation_allowed()','EXECUTE')
  AND NOT has_function_privilege('climbing_backup','rockingest_automation_allowed()','EXECUTE')
  AND has_table_privilege('climbing_backup','source_cleanup_receipts','SELECT')
  AND has_table_privilege('climbing_backup','submission_batch_seals','SELECT')
  AND has_table_privilege('climbing_runtime','processing_generations','SELECT,INSERT')
  AND has_column_privilege('climbing_runtime','processing_generations','state','UPDATE')
  AND has_table_privilege('climbing_api','processing_generations','SELECT,INSERT')
  AND has_column_privilege('climbing_api','processing_generations','state','UPDATE')
  AND NOT has_table_privilege('climbing_api','processing_generations','UPDATE,DELETE')
  AND has_table_privilege('climbing_api','verified_extraction_expectations','SELECT,INSERT')
  AND NOT has_table_privilege('climbing_api','verified_extraction_expectations','UPDATE,DELETE')
  AND has_table_privilege('climbing_runtime','quality_attempts','SELECT,INSERT')
  AND has_column_privilege('climbing_runtime','quality_attempts','state','UPDATE')
  AND NOT has_table_privilege('climbing_api','quality_attempts','INSERT,UPDATE,DELETE')
  AND has_table_privilege('climbing_backup','ocr_improvement_receipts','SELECT');
SQL
)
[[ ${capture_review_contract} == t ]] || { printf 'capture and document review permissions failed\n' >&2; exit 1; }
run_migrations 061_account_configuration_checks.sql
reconcile_access evidence_review
agent_account_contract=$("${admin_psql[@]}" -At <<'SQL'
SELECT (SELECT count(*) = 61 FROM schema_migrations)
  AND has_column_privilege('climbing_runtime','agent_connections','cooldown_until','UPDATE')
  AND has_column_privilege('climbing_runtime','agent_connection_tests','request_id','SELECT')
  AND has_column_privilege('climbing_runtime','agent_connection_tests','request_id','INSERT')
  AND has_column_privilege('climbing_runtime','agent_connection_tests','request_id','UPDATE')
  AND NOT has_column_privilege('climbing_runtime','agent_connections','name','UPDATE');
SQL
)
[[ ${agent_account_contract} == t ]] || { printf 'agent account runtime permissions failed\n' >&2; exit 1; }
"${runtime_psql[@]}" >/dev/null <<'SQL'
UPDATE agent_connections SET cooldown_until=now()
WHERE id='d6974104-d413-4cae-8ff5-80930f3a5a77';
INSERT INTO agent_connection_tests(connection_id,model,reasoning_effort,request_id,connection_revision)
VALUES('d6974104-d413-4cae-8ff5-80930f3a5a77','permission-fixture','high',
  '99999999-9999-4999-8999-999999999999',1);
UPDATE agent_connection_tests SET state='running',lease_expires_at=now()+interval '1 minute'
WHERE request_id='99999999-9999-4999-8999-999999999999';
SQL
expect_sql_failure agent-account-name-update climbing_runtime "${runtime_password}" \
  "UPDATE agent_connections SET name='forbidden' WHERE id='d6974104-d413-4cae-8ff5-80930f3a5a77'"
"${runtime_psql[@]}" >/dev/null <<'SQL'
BEGIN;
UPDATE source_documents SET status='processing' WHERE id='11111111-1111-4111-8111-111111111111';
DO $$ BEGIN
  IF NOT EXISTS(SELECT 1 FROM document_review_epochs WHERE source_document_id='11111111-1111-4111-8111-111111111111' AND epoch>0)
  THEN RAISE EXCEPTION 'runtime revision fence failed'; END IF;
END $$;
ROLLBACK;
SQL
if [[ -n ${CLIMBING_INGEST_API_IMAGE:-} ]]; then
  docker run --rm --pull=never --network "${ROCKINGEST_TEST_NETWORK:-bridge}" \
    --memory 512m --cpus 1 --pids-limit 128 --read-only --cap-drop ALL --security-opt no-new-privileges \
    --tmpfs /tmp:rw,nosuid,nodev,size=128m \
    --env DATABASE_URL="postgresql://climbing_api:${api_password}@${database_host}:5432/climbing_guide_ingest" \
    --env ROCKINGEST_DOCUMENT_DB_TEST_REQUIRED=1 \
    --env INTERNAL_MUTATION_TOKEN_FILE=/tmp/internal-mutation-token \
    --env PLATFORM_API_ORIGIN=https://platform.topomare.test --env ROCKDB_API_ORIGIN=https://rockdb.topomare.test \
    --entrypoint /bin/sh "${CLIMBING_INGEST_API_IMAGE}" -c \
    'umask 077; printf %s fixture-internal-mutation-token > /tmp/internal-mutation-token; exec node --test apps/api/dist/documentReview.integration.test.js'
fi
if [[ -n ${CLIMBING_INGEST_AUTOMATION_IMAGE:-} ]]; then
  docker run --rm --pull=never --network "${ROCKINGEST_TEST_NETWORK:-bridge}" \
    --memory 1536m --cpus 1 --pids-limit 192 --read-only --cap-drop ALL --security-opt no-new-privileges \
    --tmpfs /tmp:rw,nosuid,nodev,size=512m \
    --env CAPTURE_TEST_DATABASE_URL="postgresql://climbing_runtime:${runtime_password}@${database_host}:5432/climbing_guide_ingest" \
    --env PYTHONDONTWRITEBYTECODE=1 \
    "${CLIMBING_INGEST_AUTOMATION_IMAGE}" /app/.venv/bin/python -m unittest discover \
    -s workers/ingestion/tests -p test_capture_preparation.py
fi
printf 'Database roles, staged migration ceilings, retirement preservation, and immutable evidence passed.\n'
