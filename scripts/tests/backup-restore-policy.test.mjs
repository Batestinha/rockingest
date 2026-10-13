import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";

const rehearsalUrl = new URL("./backup-restore-rehearsal.sh", import.meta.url);
const verifierUrl = new URL("./fixtures/verify-restored-storage.mjs", import.meta.url);
const productionBackupUrl = new URL("../../ops/backup/run-backup.sh", import.meta.url);
const restoreComputeUrl = new URL("../../ops/backup/verify-recovery-executor.sh", import.meta.url);
const computeLauncherUrl = new URL(
  "../../ops/production/recovery-executor-launcher",
  import.meta.url
);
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

test("recovery executor failures survive command substitution before response validation", async () => {
  const backup = await readFile(productionBackupUrl, "utf8");
  const consumer = backup.slice(backup.indexOf("run_recovery_executor() {"), backup.indexOf("\nrun_backup()"));
  assert.ok(consumer.startsWith("run_recovery_executor() {"));
  const work = await mkdtemp(join(tmpdir(), "recovery-exit-"));
  try {
    await Promise.all([
      writeFile(join(work, "dump"), "native boundary input fixture"),
      writeFile(join(work, "manifest"), ""),
      writeFile(join(work, "private-key"), "isolated test fixture, no credential"),
      writeFile(join(work, "known-hosts"), "[recovery.invalid]:2223 ssh-ed25519 AAAA\n"),
    ]);
    for (const code of [75, 42]) {
      const script = `set -euo pipefail
work_dir=$1
maximum_recovery_executor_input_bytes=536870912
maximum_recovery_executor_result_bytes=16384
RECOVERY_EXECUTOR_MODE=pinned-ssh
RECOVERY_EXECUTOR_HOST=recovery.invalid
RECOVERY_EXECUTOR_PORT=2223
RECOVERY_EXECUTOR_USER=topomare-recovery-executor
RECOVERY_EXECUTOR_SSH_PRIVATE_KEY_FILE=$work_dir/private-key
RECOVERY_EXECUTOR_SSH_KNOWN_HOSTS_FILE=$work_dir/known-hosts
ROCKINGEST_DATABASE_IMAGE=169.254.74.1:5055/topomare/rockingest-database@sha256:${"a".repeat(64)}
ROCKINGEST_RELEASE_COMMIT=${"b".repeat(40)}
require_file() { test -f "$1"; }
function /usr/bin/ssh { cat >/dev/null; return ${code}; }
${consumer}
result=$(run_recovery_executor 00000000-0000-4000-8000-000000000001 00000000-0000-4000-8000-000000000002 ${"c".repeat(64)} "$work_dir/dump" "$work_dir/manifest" ${"d".repeat(64)} ${"e".repeat(64)} 0 "$work_dir/result")
`;
      const result = spawnSync("bash", ["-c", script, "recovery-boundary-test", work], { encoding: "utf8" });
      assert.equal(result.status, code, result.stderr);
      assert.doesNotMatch(result.stderr, /fixed response boundary/u);
      assert.equal(result.stdout, "");
    }
  } finally {
    await rm(work, { recursive: true, force: true });
  }
});

test("backup restore verifies numeric ACL identities and only Rockingest-owned storage", async () => {
  const [rehearsal, verifier] = await Promise.all([
    readFile(rehearsalUrl, "utf8"),
    readFile(verifierUrl, "utf8"),
  ]);

  assert.match(rehearsal, /getfacl -cpn "\$\{restore_storage\}"/u);
  assert.match(rehearsal, /user:62005:rwx/u);
  assert.match(rehearsal, /user:0:r-x/u);
  assert.doesNotMatch(verifier, /\btopo_images\b/u);
  assert.match(verifier, /FROM source_documents/u);
  assert.match(verifier, /FROM extraction_artifacts/u);
});

test("backup rehearsal excludes only empty private upload staging", async () => {
  const rehearsal = await readFile(rehearsalUrl, "utf8");

  assert.match(rehearsal, /source_upload_staging=\$\{source_storage\}\/\.upload-staging/u);
  assert.match(rehearsal, /stat -c '%u:%g:%a'.+62005:62005:700/u);
  assert.match(
    rehearsal,
    /--user 62005:62005[\s\S]+find \/app\/storage\/\.upload-staging[\s\S]+-print -quit/u
  );
  assert.match(rehearsal, /-path "\$\{source_upload_staging\}" -prune/u);
  assert.match(rehearsal, /--exclude='storage\/\.upload-staging'/u);
  assert.match(rehearsal, /private upload staging leaked into storage archive/u);
  assert.doesNotMatch(rehearsal, /(?:chmod|setfacl)[^\n]*source_upload_staging/u);
});

test("production backup accepts only the exact root-only local Restic repository", async () => {
  const backup = await readFile(productionBackupUrl, "utf8");

  assert.match(backup, /repository_root == \/var\/lib\/topomare\/rockingest\/restic-repository/u);
  assert.match(backup, /stat -c %u -- "\$repository_root"\) == 0/u);
  assert.match(backup, /stat -c %g -- "\$repository_root"\) == 0/u);
  assert.match(backup, /stat -c %a -- "\$repository_root"\) == 700/u);
  assert.match(backup, /Restic repository root is not the exact root-only reviewed mount/u);
  assert.doesNotMatch(backup, /AWS_ACCESS_KEY_ID|AWS_SECRET_ACCESS_KEY/u);
});

test("backup rehearsal preserves production API secret-file fail-closed checks", async () => {
  const rehearsal = await readFile(rehearsalUrl, "utf8");

  assert.match(rehearsal, /INTERNAL_MUTATION_TOKEN_FILE=\/run\/rehearsal-secrets\/internal-mutation-token/u);
  assert.match(rehearsal, /--cap-add CHOWN --cap-add DAC_OVERRIDE --cap-add FOWNER/u);
  assert.match(rehearsal, /chmodSync\(path, 0o400\);[\s\S]+chownSync\(path, 62005, 62005\);/u);
  assert.match(rehearsal, /"\$\{api_boundary_args\[@\]\}"/u);
  assert.doesNotMatch(rehearsal, /MODEL_CREDENTIAL|MODEL_PROXY|OPENAI_API_KEY/u);
  assert.doesNotMatch(rehearsal, /NODE_ENV=(?:development|test)/u);
});

test("production restore proves the restored DB reference set matches the immutable manifest", async () => {
  const verifier = await readFile(restoreComputeUrl, "utf8");

  assert.match(verifier, /restored-database-evidence-paths\.txt/u);
  assert.match(verifier, /-f \/opt\/rockingest\/backup\/evidence-reference-paths\.sql/u);
  assert.ok(verifier.includes("sed -E 's/^[a-f0-9]{64}  //'"));
  assert.match(verifier, /cmp --silent "\$restored_references_file" "\$manifest_references_file"/u);
  assert.match(verifier, /restored database evidence references differ from the immutable manifest/u);
  assert.match(verifier, /relative =~ \^\[A-Za-z0-9\._\/-\]\+\$/u);
  assert.match(verifier, /restored database contains an unsafe evidence reference/u);
});

test("restored proposal receipts bind the central payload digest to the sealed envelope", async () => {
  const verifier = await readFile(restoredDatabaseVerifierUrl, "utf8");

  assert.match(
    verifier,
    /receipt\.central_payload_sha256 IS DISTINCT FROM snapshot\.envelope_sha256/u
  );
  assert.doesNotMatch(verifier, /receipt\.envelope_sha256/u);
});

test("isolated restore postgres exists only inside the recovery executor tmpfs", async () => {
  const [backup, verifier, launcher, databaseImage, provisionStorage] = await Promise.all([
    readFile(productionBackupUrl, "utf8"),
    readFile(restoreComputeUrl, "utf8"),
    readFile(computeLauncherUrl, "utf8"),
    readFile(databaseImageUrl, "utf8"),
    readFile(provisionStorageUrl, "utf8")
  ]);

  assert.match(databaseImage, /id -u postgres\).*999:999/u);
  assert.match(provisionStorage, /stat -c %a.*restore_path.*== 700/su);
  assert.doesNotMatch(provisionStorage, /restore_postgres_uid/u);
  assert.doesNotMatch(backup, /initdb|pg_restore|pg_ctl/u);
  assert.match(backup, /mode=\$\{RECOVERY_EXECUTOR_MODE:\?\}/u);
  assert.match(backup, /mode == local/u);
  assert.match(backup, /\$mode =~ \^\(local\|pinned-ssh\)\$/u);
  assert.match(backup, /local_executor=\/usr\/local\/bin\/rockingest-recovery-executor/u);
  assert.match(backup, /\/usr\/bin\/ssh "\$\{ssh_arguments\[@\]\}"/u);
  assert.doesNotMatch(backup, /local.*fallback/iu);
  const childDirectories = verifier.indexOf(
    'install -d -o postgres -g postgres -m 0700 -- "$pgdata" "$socket_dir"'
  );
  const initDb = verifier.indexOf('runuser -u postgres -- initdb');
  assert.ok(childDirectories > 0 && childDirectories < initDb);
  assert.match(verifier, /work_root == \/work/u);
  assert.match(launcher, /--network none/u);
  assert.match(launcher, /--read-only/u);
  assert.match(launcher, /--tmpfs \/work:rw,noexec,nosuid,nodev,size=2048m/u);
  assert.doesNotMatch(launcher, /--volume|-v\s/u);
  assert.equal(
    verifier.match(/\^\[a-f0-9\]\{8\}-\[a-f0-9\]\{4\}-\[a-f0-9\]\{4\}-\[a-f0-9\]\{4\}-\[a-f0-9\]\{12\}\$/gu)?.length,
    2
  );
  assert.doesNotMatch(verifier, /\^\[a-f0-9-\]\{36\}\$/u);
  assert.match(verifier, /\.evidenceObjectCount[\s\S]+?\. <= 536870912 and floor == \./u);
  assert.match(verifier, /recovery executor request is not valid JSON/u);
  assert.match(verifier, /recovery executor request schema is invalid/u);
});

test("runtime and restored ACL checks enforce the post-retirement role boundary", async () => {
  const [verifier, runtimeAccess] = await Promise.all([
    readFile(restoredDatabaseVerifierUrl, "utf8"),
    readFile(runtimeAccessUrl, "utf8")
  ]);

  assert.doesNotMatch(verifier, /has_function_privilege\('public',/u);
  for (const role of ["climbing_runtime", "climbing_backup", "climbing_api"]) {
    assert.match(verifier, new RegExp(
      `has_function_privilege\\('${role}', procedure\\.oid, 'EXECUTE'\\)`,
      "u"
    ));
  }
  assert.match(verifier, /restored application routines expose unreviewed execution privileges/u);
  assert.match(verifier, /retired API-control relation/u);
  assert.match(verifier, /reject_runtime_provider_secret/u);
  assert.match(verifier, /restored immutable evidence trigger is missing/u);
  assert.match(verifier, /count\(\*\) >= 26[\s\S]+count\(\*\) <= 91/u);
  assert.match(verifier, /count\(\*\) IN \(26,27,28,29,30,36,37,38,39,42,43,44,45,46,47,48,49,50,51,52,53,54,55,56,57,58,59,60,61,62,63,64,65,66,67,68,69,70,71,72,73,74,75,76,77,78,79,80,81,82,83,84,85,86,87,88,89,90,91\)/u);
  assert.match(verifier, /091_workflow_runtime_accounting\.sql/u);
  assert.match(verifier, /072_fair_stage_dispatch\.sql/u);
  assert.match(verifier, /074_runtime_review_units\.sql/u);
  assert.match(verifier, /075_preparation_claim_ownership\.sql/u);
  assert.match(verifier, /validate_runtime_review_unit_receipts/u);
  assert.match(verifier, /056_native_parser_release_receipts\.sql/u);
  assert.match(verifier, /057_source_bound_unlinked_image_labels\.sql/u);
  assert.match(verifier, /036_reconciliation_coordinator\.sql/u);
  assert.match(verifier, /037_qr_capture_requests\.sql/u);
  assert.match(verifier, /039_codex_account_login\.sql/u);
  assert.match(verifier, /qr_capture_attempts_immutable/u);
  assert.match(verifier, /rockingest_page_adjudications_complete\(uuid\)/u);
  assert.match(verifier, /acl\.grantee=0 AND acl\.privilege_type='EXECUTE'/u);
  assert.match(verifier, /restored subject receipt does not bind exactly one immutable publication/u);
  assert.match(verifier, /restored subject publication violates its immutable human stamp or evidence digest/u);
  assert.match(runtimeAccess, /current_setting\('rockingest\.cutover_phase'\)/u);
  assert.match(runtimeAccess, /retired climbing_model_proxy role still exists/u);
  assert.match(runtimeAccess, /workspace audit privileges are invalid/u);
  assert.match(runtimeAccess, /Codex job privileges are invalid/u);
  assert.match(runtimeAccess, /public\.model_budget_ledgers/u);
  assert.match(runtimeAccess, /public\.model_usage_reservations/u);
  assert.match(runtimeAccess,
    /REVOKE ALL ON TABLE %s FROM climbing_runtime, climbing_api/u);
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

test("production backup parses Restic JSON with portable separate jq flags", async (context) => {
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

  if (process.platform === "win32" && result.error?.code === "ENOENT") {
    context.diagnostic("jq execution is covered by Linux CI; this Windows host has no jq binary");
  } else {
    assert.equal(result.status, 0, result.stderr);
    assert.equal(result.stdout.trim(), snapshot);
  }
  assert.match(backup, /jq -r -s '\[\.\[\] \| select\(\.message_type == "summary"\)\]/u);
  assert.doesNotMatch(backup, /jq -rrs/u);
});

test("backup and restore attempts record every non-terminal failure", async () => {
  const backup = await readFile(productionBackupUrl, "utf8");

  assert.match(backup, /exec psql "\$database_url" -XAtq/u);
  assert.match(backup, /"\$scratch_root"\/run-\[0-9a-f-\]\*\) rm -rf -- "\$work_dir"/u);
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

test("immutable originals expose no deletion route while legacy tombstones stay excluded", async () => {
  const [backup, verifier, documentRoutes, references] = await Promise.all([
    readFile(productionBackupUrl, "utf8"),
    readFile(restoreComputeUrl, "utf8"),
    readFile(documentRoutesUrl, "utf8"),
    readFile(new URL('../../ops/backup/evidence-reference-paths.sql',import.meta.url),'utf8')
  ]);

  assert.doesNotMatch(documentRoutes, /app\.delete\(/u);
  assert.doesNotMatch(documentRoutes, /deleteStoredFiles|pg_try_advisory_lock_shared/u);
  assert.match(
    documentRoutes,
    /An immutable source document with this SHA-256 already exists, but its original file was deleted and cannot be replaced by upload\./u
  );
  assert.equal(
    references.match(/SELECT storage_path FROM source_documents WHERE NOT \(metadata \? 'originalDeletedAt'\)/gu)?.length,
    1
  );
  assert.match(backup,/\\i \/opt\/rockingest\/backup\/evidence-reference-paths\.sql/u);
  assert.match(verifier,/-f \/opt\/rockingest\/backup\/evidence-reference-paths\.sql/u);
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
