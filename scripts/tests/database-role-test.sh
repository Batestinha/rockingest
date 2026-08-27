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
  bash "${repository_root}/ops/database/postgres-init.sh" >/dev/null 2>&1
invalid_init_status=$?
POSTGRES_BOOTSTRAP_PASSWORD="${bootstrap_password}" \
CLIMBING_INGEST_MIGRATOR_PASSWORD="${migrator_password}" \
CLIMBING_INGEST_RUNTIME_PASSWORD="${migrator_password}" \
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
runtime_psql=(docker exec -i -e "PGPASSWORD=${runtime_password}" "${container_name}" \
  psql -U climbing_runtime -d climbing_guide_ingest --set=ON_ERROR_STOP=1)

role_contract=$("${admin_psql[@]}" -At <<'SQL'
SELECT
  (SELECT NOT rolsuper AND NOT rolcreatedb AND NOT rolcreaterole
               AND NOT rolreplication AND NOT rolbypassrls
     FROM pg_roles WHERE rolname = 'climbing_migrator'),
  (SELECT NOT rolsuper AND NOT rolcreatedb AND NOT rolcreaterole
               AND NOT rolreplication AND NOT rolbypassrls
     FROM pg_roles WHERE rolname = 'climbing_runtime'),
  NOT has_database_privilege('climbing_runtime', current_database(), 'CREATE'),
  NOT has_database_privilege('climbing_runtime', current_database(), 'TEMPORARY'),
  has_schema_privilege('climbing_runtime', 'public', 'USAGE'),
  NOT has_schema_privilege('climbing_runtime', 'public', 'CREATE'),
  NOT has_table_privilege('climbing_runtime', 'public.schema_migrations', 'SELECT'),
  NOT has_table_privilege('climbing_runtime', 'public.schema_migrations', 'INSERT'),
  has_table_privilege('climbing_runtime', 'public.runtime_settings', 'SELECT,INSERT,UPDATE,DELETE'),
  has_table_privilege('climbing_runtime', 'public.catalog_proposal_snapshots', 'SELECT,INSERT'),
  NOT has_table_privilege('climbing_runtime', 'public.catalog_proposal_snapshots', 'UPDATE,DELETE,TRUNCATE'),
  NOT has_table_privilege('climbing_runtime', 'public.spatial_ref_sys', 'INSERT,UPDATE,DELETE,TRUNCATE'),
  NOT EXISTS (
    SELECT 1
      FROM pg_database database_record
      CROSS JOIN LATERAL aclexplode(
        COALESCE(database_record.datacl, acldefault('d', database_record.datdba))
      ) acl
     WHERE database_record.datname = current_database()
       AND acl.grantee = 0
  ),
  NOT EXISTS (
    SELECT 1
      FROM pg_namespace namespace
      CROSS JOIN LATERAL aclexplode(
        COALESCE(namespace.nspacl, acldefault('n', namespace.nspowner))
      ) acl
     WHERE namespace.nspname = 'public'
       AND acl.grantee = 0
  ),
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
  (SELECT count(*) = 24 AND bool_and(sha256 ~ '^[0-9a-f]{64}$') FROM schema_migrations);
SQL
)
[[ ${role_contract} == 't|t|t|t|t|t|t|t|t|t|t|t|t|t|t|t|t' ]] || {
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

(
  cd -- "${repository_root}"
  npm --workspace @topomare/rockingest-core run build >/dev/null
  npm --workspace @topomare/rockingest-api run build >/dev/null
  DATABASE_URL="postgresql://climbing_runtime:${runtime_password}@127.0.0.1:${published_port}/climbing_guide_ingest" \
  CATALOG_PUBLICATION_TEST_DATABASE_URL="postgresql://climbing_runtime:${runtime_password}@127.0.0.1:${published_port}/climbing_guide_ingest" \
  PLATFORM_API_ORIGIN=https://platform.topomare.test ROCKDB_API_ORIGIN=https://rockdb.topomare.test \
    node --test apps/api/dist/catalogPublication.integration.test.js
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
# finally migrations 023 and 024 under the new non-superuser migrator.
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
  (SELECT count(*) = 24 FROM schema_migrations),
  NOT has_table_privilege('climbing_runtime', 'public.schema_migrations', 'SELECT'),
  has_table_privilege('climbing_runtime', 'public.runtime_settings', 'SELECT,INSERT,UPDATE,DELETE');
SQL
)
[[ ${adopted_contract} == 'climbing|pg_database_owner|t|t|t|t|t|t|t' ]] || {
  printf 'unexpected existing-volume role adoption contract: %s\n' "${adopted_contract}" >&2
  exit 1
}

printf 'climbing-ingest existing-volume database role adoption passed\n'
