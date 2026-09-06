import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { readFile } from "node:fs/promises";
import test from "node:test";

const rehearsalUrl = new URL("./backup-restore-rehearsal.sh", import.meta.url);
const verifierUrl = new URL("./fixtures/verify-restored-storage.mjs", import.meta.url);
const productionBackupUrl = new URL("../../ops/backup/run-backup.sh", import.meta.url);
const restoredDatabaseVerifierUrl = new URL("../../ops/backup/verify-restored.sql", import.meta.url);
const runtimeAccessUrl = new URL("../../ops/database/provision-runtime-access.sql", import.meta.url);
const databaseImageUrl = new URL("../../ops/images/Dockerfile.database", import.meta.url);
const provisionStorageUrl = new URL("../../ops/production/provision-storage.sh", import.meta.url);
const documentRoutesUrl = new URL("../../apps/api/src/routes/documents.ts", import.meta.url);
const backupServiceUrl = new URL(
  "../../ops/production/systemd/topomare-rockingest-backup.service",
  import.meta.url
);
const restoreServiceUrl = new URL(
  "../../ops/production/systemd/topomare-rockingest-restore-rehearsal.service",
  import.meta.url
);

test("backup restore verifies numeric ACL identities and only Rockingest-owned storage", async () => {
  const [rehearsal, verifier] = await Promise.all([
    readFile(rehearsalUrl, "utf8"),
    readFile(verifierUrl, "utf8"),
  ]);

  assert.match(rehearsal, /getfacl -cpn "\$\{restore_storage\}"/u);
  assert.match(rehearsal, /user:10001:rwx/u);
  assert.match(rehearsal, /user:0:r-x/u);
  assert.doesNotMatch(verifier, /\btopo_images\b/u);
  assert.match(verifier, /FROM source_documents/u);
  assert.match(verifier, /FROM extraction_artifacts/u);
});

test("production backup accepts only the exact root-only local Restic repository", async () => {
  const backup = await readFile(productionBackupUrl, "utf8");

  assert.match(backup, /repository_root == \/var\/lib\/rockingest\/restic-repository/u);
  assert.match(backup, /stat -c %u -- "\$repository_root"\) == 0/u);
  assert.match(backup, /stat -c %g -- "\$repository_root"\) == 0/u);
  assert.match(backup, /stat -c %a -- "\$repository_root"\) == 700/u);
  assert.match(backup, /Restic repository root is not the exact root-only reviewed mount/u);
  assert.doesNotMatch(backup, /AWS_ACCESS_KEY_ID|AWS_SECRET_ACCESS_KEY/u);
});

test("backup rehearsal preserves production API secret-file fail-closed checks", async () => {
  const rehearsal = await readFile(rehearsalUrl, "utf8");

  assert.match(rehearsal, /generateKeyPairSync\("x25519"\)/u);
  assert.match(rehearsal, /MODEL_CREDENTIAL_PUBLIC_KEY_FILE=\/run\/rehearsal-secrets\/model-credential-public-key\.pem/u);
  assert.match(rehearsal, /MODEL_PROXY_CONTROL_TOKEN_FILE=\/run\/rehearsal-secrets\/model-proxy-control-token/u);
  assert.match(rehearsal, /INTERNAL_MUTATION_TOKEN_FILE=\/run\/rehearsal-secrets\/internal-mutation-token/u);
  assert.match(rehearsal, /--cap-add CHOWN --cap-add DAC_OVERRIDE --cap-add FOWNER/u);
  assert.match(rehearsal, /chmodSync\(path, 0o400\);[\s\S]+chownSync\(path, 10001, 10001\);/u);
  assert.match(rehearsal, /"\$\{api_boundary_args\[@\]\}"/u);
  assert.doesNotMatch(rehearsal, /NODE_ENV=(?:development|test)/u);
});

test("production restore proves the restored DB reference set matches the immutable manifest", async () => {
  const backup = await readFile(productionBackupUrl, "utf8");

  assert.match(backup, /restored-database-evidence-paths\.txt/u);
  assert.match(backup, /SELECT DISTINCT storage_path[\s\S]+FROM source_documents/u);
  assert.ok(backup.includes("sed -E 's/^[a-f0-9]{64}  //'"));
  assert.match(backup, /cmp --silent "\$restored_references_file" "\$manifest_references_file"/u);
  assert.match(backup, /restored database evidence references differ from the immutable manifest/u);
  assert.match(backup, /relative =~ \^\[A-Za-z0-9\._\/-\]\+\$/u);
  assert.match(backup, /database contains an unsafe evidence path/u);
});

test("restored proposal receipts bind the central payload digest to the sealed envelope", async () => {
  const verifier = await readFile(restoredDatabaseVerifierUrl, "utf8");

  assert.match(
    verifier,
    /receipt\.central_payload_sha256 IS DISTINCT FROM snapshot\.envelope_sha256/u
  );
  assert.doesNotMatch(verifier, /receipt\.envelope_sha256/u);
});

test("isolated restore postgres can traverse only its pinned scratch parents", async () => {
  const [backup, databaseImage, provisionStorage] = await Promise.all([
    readFile(productionBackupUrl, "utf8"),
    readFile(databaseImageUrl, "utf8"),
    readFile(provisionStorageUrl, "utf8")
  ]);

  assert.match(databaseImage, /id -u postgres\).*999:999/u);
  assert.match(provisionStorage, /user:\$\{restore_postgres_uid\}:--x/u);
  assert.match(provisionStorage, /stat -c %a.*restore_path.*== 710/su);
  const workAcl = backup.indexOf('setfacl --modify "user:${restore_postgres_uid}:--x" -- "$work_dir"');
  const workDirectory = backup.indexOf('install -d -m 0700 -- "$work_dir"');
  const restoreDirectory = backup.indexOf('install -d -m 0700 -- "$restore_root"', workDirectory);
  const resticRestore = backup.indexOf('restic restore "$restic_snapshot"', restoreDirectory);
  const childDirectories = backup.indexOf(
    'install -d -o postgres -g postgres -m 0700 -- "$pgdata" "$socket_dir"'
  );
  const initDb = backup.indexOf('runuser -u postgres -- initdb');
  assert.ok(workDirectory > 0 && workDirectory < restoreDirectory && restoreDirectory < resticRestore);
  assert.ok(workAcl > 0 && workAcl < childDirectories && childDirectories < initDb);
  assert.match(backup, /restore run parent does not have the exact traverse-only postgres ACL/u);
});

test("runtime and restored ACL checks preserve exact proxy column grants", async () => {
  const [verifier, runtimeAccess] = await Promise.all([
    readFile(restoredDatabaseVerifierUrl, "utf8"),
    readFile(runtimeAccessUrl, "utf8")
  ]);

  assert.doesNotMatch(verifier, /has_function_privilege\('public',/u);
  for (const role of [
    "climbing_runtime", "climbing_backup", "climbing_api", "climbing_model_proxy"
  ]) {
    assert.match(verifier, new RegExp(
      `has_function_privilege\\('${role}', procedure\\.oid, 'EXECUTE'\\)`,
      "u"
    ));
  }
  assert.match(verifier, /restored application routines expose unreviewed execution privileges/u);
  assert.match(verifier,
    /NOT has_column_privilege\(\s*'climbing_model_proxy', 'public\.model_provider_state', 'provider', 'UPDATE'/u);
  for (const column of [
    "paused", "pause_reason", "active_credential_version_id", "mutation_generation", "updated_at"
  ]) {
    assert.match(verifier, new RegExp(
      `has_column_privilege\\(\\s*'climbing_model_proxy', 'public\\.model_provider_state', '${column}', 'UPDATE'`,
      "u"
    ));
  }
  for (const sql of [verifier, runtimeAccess]) {
    assert.match(sql, /'period_kind', 'period_start', 'ceiling_micro_eur'/u);
    assert.match(sql, /'reserved_micro_eur', 'spent_micro_eur', 'updated_at'/u);
    assert.match(sql,
      /'request_id', 'workload', 'run_id', 'model',[\s\S]+?'day_period_start', 'month_period_start'/u);
    assert.match(sql,
      /'response_id', 'input_tokens', 'cached_input_tokens',[\s\S]+?'raw_usage_sha256',[\s\S]+?'settled_at'/u);
  }
  assert.match(verifier, /enforce_model_usage_settlement_transition/u);
  assert.match(verifier, /restored model usage settlement immutability invariant is incomplete/u);
  assert.match(verifier, /require_auto_patch_deployment_receipt/u);
  assert.match(verifier, /NEW\.commit_sha IS DISTINCT FROM receipt_source_commit/u);
  assert.match(verifier, /restored parser deployment receipt binding invariant is incomplete/u);
});

test("fresh empty recovery sets remain valid without weakening non-empty hash checks", async () => {
  const backup = await readFile(productionBackupUrl, "utf8");

  assert.match(backup, /if \(\( object_count == 0 \)\)/u);
  assert.match(backup, /zero-object evidence manifest is not empty/u);
  assert.match(backup, /non-empty evidence manifest has no restored evidence root/u);
  assert.match(backup, /sha256sum --check --strict "\$manifest"/u);
  assert.match(backup, /verify_evidence_manifest "\$restored_evidence" "\$manifest_path" "\$actual_object_count"/u);
});

test("backup host-pressure gate is portable across awk implementations", async () => {
  const backup = await readFile(productionBackupUrl, "utf8");

  assert.match(backup, /awk -v load_value="\$load_one" -v memory_value="\$memory_kib"/u);
  assert.match(backup, /load_value < max_load_value && memory_value >= min_memory_value/u);
  assert.doesNotMatch(backup, /awk -v load=/u);
});

test("production backup parses Restic JSON with portable separate jq flags", async () => {
  const backup = await readFile(productionBackupUrl, "utf8");
  const snapshot = "a".repeat(64);
  const result = spawnSync("jq", [
    "-r",
    "-s",
    '[.[] | select(.message_type == "summary")][-1].snapshot_id // empty'
  ], {
    encoding: "utf8",
    input: `${JSON.stringify({ message_type: "status" })}\n${JSON.stringify({
      message_type: "summary",
      snapshot_id: snapshot
    })}\n`
  });

  assert.equal(result.status, 0, result.stderr);
  assert.equal(result.stdout.trim(), snapshot);
  assert.match(backup, /jq -r -s '\[\.\[\] \| select\(\.message_type == "summary"\)\]/u);
  assert.doesNotMatch(backup, /jq -rrs/u);
});

test("backup and restore attempts record every non-terminal failure", async () => {
  const backup = await readFile(productionBackupUrl, "utf8");

  assert.match(backup, /exec psql "\$database_url" -XAtq/u);
  const stopRestore = backup.indexOf("stop_restore_postgres || restore_stopped=false");
  const removeScratch = backup.indexOf('rm -rf -- "$work_dir"', stopRestore);
  assert.ok(stopRestore > 0 && removeScratch > stopRestore);
  assert.match(backup, /temporary restore PostgreSQL process did not stop; preserving scratch/u);
  assert.match(backup, /active_attempt_terminal=false/u);
  assert.match(backup, /record_attempt "\$active_attempt_workload" "\$active_attempt_run_id" failed job_failed/u);
  assert.match(backup, /INSERT INTO backup_recovery_sets \(id, status\)/u);
  assert.match(backup, /VALUES \(:'run_id', 'capturing'\)/u);
  assert.match(backup, /finish_attempt completed/u);
});

test("a replacement backup reconciles a crash-abandoned capture only under the exclusive lease", async () => {
  const backup = await readFile(productionBackupUrl, "utf8");
  const backupStart = backup.indexOf("run_backup() {");
  const leaseAcquired = backup.indexOf("if ! start_snapshot_keeper", backupStart);
  const recovery = backup.indexOf("recover_interrupted_backup_capture", leaseAcquired);
  const newCapture = backup.indexOf("INSERT INTO backup_recovery_sets (id, status)", recovery);

  assert.match(backup, /SET status = 'failed', error_code = 'capture_interrupted', completed_at = now\(\)/u);
  assert.match(backup, /WHERE status = 'capturing'/u);
  assert.ok(backupStart >= 0 && leaseAcquired > backupStart);
  assert.ok(recovery > leaseAcquired);
  assert.ok(newCapture > recovery);
});

test("snapshot keeper explicitly releases its session lease without a server-side sleep", async () => {
  const backup = await readFile(productionBackupUrl, "utf8");
  const cleanupStart = backup.indexOf("cleanup() {");
  const rollback = backup.indexOf("'ROLLBACK;'", cleanupStart);
  const unlock = backup.indexOf('"SELECT pg_advisory_unlock(${heavy_lease_id});"', rollback);
  const quit = backup.indexOf("'\\q'", unlock);
  const wait = backup.indexOf('wait "$snapshot_keeper_pid"', quit);

  assert.match(backup, /snapshot_keeper_input_fd=\$\{SNAPSHOT_KEEPER\[1\]\}/u);
  assert.match(backup, /snapshot_keeper_output_fd=\$\{SNAPSHOT_KEEPER\[0\]\}/u);
  assert.match(backup, /exec psql "\$database_url" -XAtq -v ON_ERROR_STOP=1/u);
  assert.doesNotMatch(backup, /pg_sleep\(86400\)/u);
  assert.ok(cleanupStart >= 0 && rollback > cleanupStart);
  assert.ok(unlock > rollback && quit > unlock && wait > quit);
});

test("evidence deletion holds the session gate through file removal and excludes tombstones", async () => {
  const [backup, documentRoutes] = await Promise.all([
    readFile(productionBackupUrl, "utf8"),
    readFile(documentRoutesUrl, "utf8")
  ]);

  assert.match(documentRoutes, /pg_try_advisory_lock_shared\(731058197222968115\)/u);
  assert.match(documentRoutes, /pg_advisory_unlock_shared\(731058197222968115\)/u);
  assert.doesNotMatch(documentRoutes, /pg_try_advisory_xact_lock_shared/u);
  const gateAcquiredAt = documentRoutes.indexOf("pg_try_advisory_lock_shared(731058197222968115)");
  const originalRemovalAt = documentRoutes.indexOf("await deleteStoredFiles", gateAcquiredAt);
  const fullRemovalAt = documentRoutes.indexOf("await deleteStoredFiles", originalRemovalAt + 1);
  const gateReleasedAt = documentRoutes.indexOf("pg_advisory_unlock_shared(731058197222968115)", gateAcquiredAt);
  assert.ok(gateAcquiredAt >= 0);
  assert.ok(originalRemovalAt > gateAcquiredAt);
  assert.ok(fullRemovalAt > originalRemovalAt);
  assert.ok(gateReleasedAt > fullRemovalAt);
  assert.equal(
    backup.match(/SELECT storage_path FROM source_documents WHERE NOT \(metadata \? 'originalDeletedAt'\)/gu)?.length,
    2
  );
});

test("container-only backup and restore jobs retry bounded transient failures", async () => {
  const services = await Promise.all([
    readFile(backupServiceUrl, "utf8"),
    readFile(restoreServiceUrl, "utf8")
  ]);

  for (const service of services) {
    assert.match(service, /^ExecStart=\/usr\/local\/libexec\/topomare-rockingest-container-launcher /mu);
    assert.match(service, /^Restart=on-failure$/mu);
    assert.match(service, /^RestartSec=15min$/mu);
    assert.match(service, /^StartLimitBurst=4$/mu);
  }
});
