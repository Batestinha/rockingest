import { randomUUID } from "node:crypto";
import { constants } from "node:fs";
import { chmod, lstat, mkdir, open, opendir, readFile, realpath } from "node:fs/promises";
import path from "node:path";
import { atomicBytes, atomicJson, readBoundedJson } from "../../scripts/lib/release-journal.mjs";
import { canonicalJson, COMMIT, DIGEST, exactKeys, HASH, requireValue, sha256,
  validateLocalImageReceipt, validateLocalInventory } from "../../scripts/lib/local-release-contract.mjs";
import { validateVerification } from "../../scripts/lib/local-verification.mjs";

const UUID = /^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/u;
const ID = /^[a-f0-9]{64}$/u;
const PROFILE = "/etc/topomare/host-profile.json";
const CURRENT = "/opt/topomare/rockingest/current";
const SECRET = "/etc/topomare/rockingest/secrets/rockingest-runtime-database-url";
const VOLUME = "topomare-rockingest-evidence-v1";
const NETWORK = "topomare-rockingest-database-v1";
const OWNER_LABEL = "topomare.rockingest.retained-assets-owner";
const TIMEOUT_MS = 120_000;
const LOG_BYTES = 128 * 1024;
const JSON_BYTES = 64 * 1024;
const TMPFS = "/tmp:rw,noexec,nosuid,nodev,size=256m,uid=62005,gid=62005,mode=0700";
const COMPOSE = ["compose", "--project-name", "rockingest", "--env-file", "/etc/topomare/rockingest/runtime.env",
  "--env-file", "/etc/topomare/rockingest/release.env", "--file", `${CURRENT}/ops/production/compose.yaml`,
  "--file", "/etc/topomare/rockingest/compose.security.yaml"];
// Only the installed module receives inputs. The secret is read inside the
// unprivileged container; neither its value nor a caller command enters argv.
const COMMAND = 'exec 2>&1\nDATABASE_URL="$(cat /run/secrets/runtime-database-url)"\nexport DATABASE_URL\nexec timeout --signal=KILL 120s python -m climbing_ingest_worker.promote_retained_assets "$@"';
const ENVIRONMENT = ["STORAGE_DIR=/var/lib/rockingest/evidence", "PYTHONDONTWRITEBYTECODE=1",
  "OMP_NUM_THREADS=1", "OPENBLAS_NUM_THREADS=1", "MKL_NUM_THREADS=1", "NUMEXPR_NUM_THREADS=1", "MALLOC_ARENA_MAX=2"];

function check(condition, code) { requireValue(condition, `retained_assets_${code}`); }
function json(raw, maximum = 2 * 1024 * 1024) {
  check(typeof raw === "string" && Buffer.byteLength(raw) > 0 && Buffer.byteLength(raw) <= maximum, "output_bound");
  return JSON.parse(raw);
}
function one(raw) { const rows = json(raw); check(Array.isArray(rows) && rows.length === 1, "inspect_count"); return rows[0]; }
function canonicalIds(runId, pageId) { check(typeof runId === "string" && UUID.test(runId) && typeof pageId === "string" && UUID.test(pageId), "input_uuid"); }

export function validateRetainedAssetInputs(input) {
  check(exactKeys(input, ["config", "profile", "signer", "runId", "pageId", "execute", "signBlob"]), "input_keys");
  canonicalIds(input.runId, input.pageId);
  check(typeof input.execute === "function" && typeof input.signBlob === "function", "executor");
  check(input.config?.schemaVersion === "rockingest.local-release-authority.v1" &&
    typeof input.config.artifactsRoot === "string" && input.config.artifactsRoot.startsWith("/srv/topomare-data/release-authority/") &&
    path.resolve(input.config.artifactsRoot) === input.config.artifactsRoot, "artifacts_root");
  check(input.profile?.storage?.bulk?.mountPoint === "/srv/topomare-data" &&
    UUID.test(input.profile.storage.bulk.filesystemUuid) && UUID.test(input.profile.storage.bulk.luksUuid), "encrypted_storage_profile");
  check(input.signer?.namespace === "topomare-local-release-v1" && input.signer.privateKeyFile &&
    /^[a-z0-9][a-z0-9._-]{2,79}$/u.test(input.signer.principal) && HASH.test(input.signer.allowedSignersSha256) &&
    canonicalJson(input.signer) === canonicalJson(input.profile.security?.localReleaseSigner), "signer_profile");
  return input;
}

export function validateRetainedAssetInventory(inventory, registry, verifiedService) {
  validateLocalInventory(inventory);
  check(inventory.cutoverPhase === "evidence_review" && ["039_codex_account_login.sql","043_required_document_review.sql","044_ocr_processing_generations.sql"].includes(inventory.migrationCeiling) &&
    inventory.providerContracts.catalogProposalVersion === 2 && inventory.registry === registry, "active_phase");
  check(verifiedService?.ok === true && verifiedService.service === "rockingest" &&
    verifiedService.commit === inventory.source.commit && HASH.test(verifiedService.releaseSetSha256), "active_service");
  return inventory.artifacts.find(artifact => artifact.role === "ingestion");
}

export function validateRetainedAssetImage(inventory, receipt, image, signer) {
  validateLocalImageReceipt(receipt, inventory, "ingestion", signer.principal);
  const artifact = inventory.artifacts.find(item => item.role === "ingestion");
  check(image?.Id === receipt.imageId && DIGEST.test(image.Id) && image.Os === "linux" && image.Architecture === "amd64" &&
    image.RepoDigests?.includes(artifact.reference) && image.Config?.User === "62005:62005" &&
    image.Config.Labels?.["org.opencontainers.image.revision"] === inventory.source.commit &&
    image.Config.Labels?.["de.topomare.source.tree"] === inventory.source.tree, "image_binding");
  return { reference: artifact.reference, digest: artifact.digest, imageId: image.Id };
}

export function validateRetainedAssetRuntime(model, database, network, inventory) {
  const worker = model?.services?.["ingestion-worker"];
  const ingestion = inventory.artifacts.find(item => item.role === "ingestion");
  const databaseImage = inventory.artifacts.find(item => item.role === "database");
  check(model?.name === "rockingest" && worker?.image === ingestion.reference && worker.user === "62005:62005" &&
    !worker.build && canonicalJson(Object.keys(worker.networks ?? {})) === '["database"]' &&
    worker.secrets?.length === 1 && worker.secrets[0].source === "runtime_database_url" && worker.secrets[0].target === "runtime-database-url" &&
    worker.volumes?.length === 1 && worker.volumes[0].type === "volume" && worker.volumes[0].source === "immutable_evidence" &&
    worker.volumes[0].target === "/var/lib/rockingest/evidence" && worker.volumes[0].read_only !== true &&
    model.secrets?.runtime_database_url?.file === SECRET && model.volumes?.immutable_evidence?.name === VOLUME &&
    model.volumes.immutable_evidence.external === true && model.networks?.database?.name === NETWORK && model.networks.database.external === true &&
    model.services.database?.image === databaseImage.reference &&
    canonicalJson(Object.keys(model.services.database.networks ?? {})) === '["database"]', "compose_binding");
  check(ID.test(database?.Id) && database.State?.Running === true && database.State?.OOMKilled === false &&
    database.Config?.Labels?.["com.docker.compose.project"] === "rockingest" &&
    database.Config.Labels["com.docker.compose.service"] === "database" && database.Config.Image === databaseImage.reference &&
    canonicalJson(Object.keys(database.NetworkSettings?.Networks ?? {})) === canonicalJson([NETWORK]), "database_binding");
  check(ID.test(network?.Id) && network.Id === database.NetworkSettings.Networks[NETWORK].NetworkID && network.Name === NETWORK &&
    network.Internal === true && network.Driver === "bridge" && network.Scope === "local" &&
    network.Containers?.[database.Id], "database_network");
  return { secret: SECRET, volume: VOLUME, network: NETWORK, networkId: network.Id, databaseId: database.Id };
}

export function retainedAssetContainerArgs({ owner, runId, pageId, image, runtime }) {
  canonicalIds(runId, pageId);
  check(UUID.test(owner) && DIGEST.test(image?.imageId) && DIGEST.test(image?.digest) &&
    /^(?:127\.0\.0\.1|169\.254\.74\.1):[1-9][0-9]{0,4}\/topomare\/rockingest-ingestion@sha256:[a-f0-9]{64}$/u.test(image.reference) &&
    image.reference.endsWith(`@${image.digest}`), "container_image");
  check(runtime?.secret === SECRET && runtime.volume === VOLUME && runtime.network === NETWORK && ID.test(runtime.networkId) &&
    ID.test(runtime.databaseId), "container_runtime");
  return ["run", "--detach", "--pull=never", "--name", `rockingest-retained-assets-${owner}`,
    "--label", `${OWNER_LABEL}=${owner}`, "--label", `topomare.rockingest.retained-run=${runId}`,
    "--label", `topomare.rockingest.retained-page=${pageId}`, "--network", runtime.networkId,
    "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--user", "62005:62005",
    "--cpus", "1", "--memory", "1024m", "--memory-swap", "1024m", "--pids-limit", "64", "--stop-timeout", "1",
    "--restart", "no", "--log-driver", "local", "--log-opt", "max-size=128k", "--log-opt", "max-file=1",
    "--tmpfs", TMPFS, ...ENVIRONMENT.flatMap(value => ["--env", value]),
    "--mount", `type=bind,source=${SECRET},target=/run/secrets/runtime-database-url,readonly,bind-propagation=rprivate`,
    "--mount", `type=volume,source=${VOLUME},target=/var/lib/rockingest/evidence,volume-nocopy`,
    "--entrypoint", "/bin/sh", image.reference, "-euc", COMMAND, "retained-assets",
    "--ingestion-run-id", runId, "--source-page-id", pageId];
}

export function validateRetainedAssetContainer(container, { owner, image, runtime, runId, pageId }) {
  check(ID.test(container?.Id) && container.Name === `/rockingest-retained-assets-${owner}` &&
    container.Config?.Labels?.[OWNER_LABEL] === owner && container.Config.Labels["topomare.rockingest.retained-run"] === runId &&
    container.Config.Labels["topomare.rockingest.retained-page"] === pageId && container.Image === image.imageId &&
    container.Config.Image === image.reference && container.Config.User === "62005:62005", "container_owner");
  const host = container.HostConfig;
  check(host?.ReadonlyRootfs === true && host.Privileged === false && !host.CapAdd?.length &&
    canonicalJson(host.CapDrop) === '["ALL"]' && host.SecurityOpt?.some(value => ["no-new-privileges", "no-new-privileges:true"].includes(value)) &&
    host.NanoCpus === 1_000_000_000 && host.Memory === 1024 ** 3 && host.MemorySwap === 1024 ** 3 && host.PidsLimit === 64 &&
    host.NetworkMode === runtime.networkId && Object.keys(host.PortBindings ?? {}).length === 0 && !host.ExtraHosts?.length && !host.Binds?.length &&
    !host.Devices?.length && !host.DeviceRequests?.length && !host.VolumesFrom?.length &&
    ["", "private"].includes(host.PidMode) && host.RestartPolicy?.Name === "no" &&
    canonicalJson(host.Tmpfs) === canonicalJson({ "/tmp": TMPFS.slice(5) }) && host.LogConfig?.Type === "local" &&
    host.LogConfig.Config?.["max-size"] === "128k" && host.LogConfig.Config?.["max-file"] === "1", "container_limits");
  const networks = container.NetworkSettings?.Networks ?? {};
  check(canonicalJson(Object.keys(networks)) === canonicalJson([NETWORK]) && networks[NETWORK].NetworkID === runtime.networkId, "container_network");
  const mounts = (container.Mounts ?? []).filter(mount => mount.Type !== "tmpfs");
  check((container.Mounts ?? []).filter(mount => mount.Type === "tmpfs").every(mount => mount.Destination === "/tmp"), "container_tmpfs");
  check(mounts.length === 2 && mounts.some(mount => mount.Type === "bind" && mount.Source === SECRET &&
    mount.Destination === "/run/secrets/runtime-database-url" && mount.RW === false && mount.Propagation === "rprivate") &&
    mounts.some(mount => mount.Type === "volume" && mount.Name === VOLUME && mount.Destination === "/var/lib/rockingest/evidence" && mount.RW === true), "container_mounts");
  check(canonicalJson(container.Config.Entrypoint) === '["/bin/sh"]' &&
    canonicalJson(container.Config.Cmd) === canonicalJson(["-euc", COMMAND, "retained-assets", "--ingestion-run-id", runId, "--source-page-id", pageId]), "container_command");
  return container;
}

export function validateRetainedAssetResult(output, exitCode, runId, pageId) {
  canonicalIds(runId, pageId);
  const result = json(output, JSON_BYTES);
  if (exitCode === 75) {
    check(exactKeys(result, ["state", "reason"]) && result.state === "paused" &&
      typeof result.reason === "string" && result.reason.length > 0 && result.reason.length <= 500 &&
      !/[\u0000-\u001f]/u.test(result.reason), "pause_result");
  } else {
    check(exitCode === 0 && exactKeys(result, ["state", "artifactId", "sourceDocumentId", "ingestionRunId", "sourcePageId", "assetIds", "humanStampCreated"]) &&
      result.state === "completed" && UUID.test(result.artifactId) && UUID.test(result.sourceDocumentId) &&
      result.ingestionRunId === runId && result.sourcePageId === pageId && result.humanStampCreated === false &&
      Array.isArray(result.assetIds) && result.assetIds.length <= 1024 && result.assetIds.every(id => typeof id === "string" && UUID.test(id)), "result_binding");
  }
  return result;
}

export function validateRetainedAssetSecretMetadata(stat) {
  // The established runtime secret is private to the service UID. Never
  // broaden its permissions or substitute a different database credential.
  check(stat.isFile() && !stat.isSymbolicLink() && stat.nlink === 1 && stat.uid === 62005 && stat.gid === 62005 &&
    (stat.mode & 0o777) === 0o400 && stat.size > 0 && stat.size <= 16 * 1024, "secret_metadata");
  return stat;
}

async function protectedFile(filename, maximum, { secret = false } = {}) {
  const stat = await lstat(filename);
  if (secret) validateRetainedAssetSecretMetadata(stat);
  else check(stat.isFile() && !stat.isSymbolicLink() && stat.nlink === 1 && stat.uid === 0 &&
    stat.gid === 0 && (stat.mode & 0o022) === 0 && stat.size > 0 && stat.size <= maximum, "file_metadata");
  check(await realpath(filename) === filename, "file_path");
  return stat;
}
async function protectedDirectory(directory) {
  const stat = await lstat(directory);
  check(stat.isDirectory() && !stat.isSymbolicLink() && stat.uid === 0 && stat.gid === 0 &&
    (stat.mode & 0o022) === 0 && await realpath(directory) === directory, "directory_metadata");
}
async function bytes(filename, maximum = 2 * 1024 * 1024) {
  const metadata = await protectedFile(filename, maximum);
  const handle = await open(filename, constants.O_RDONLY | constants.O_NOFOLLOW);
  try {
    const before = await handle.stat();
    check(before.ino === metadata.ino && before.dev === metadata.dev && before.size === metadata.size && before.nlink === 1, "file_changed");
    const data = Buffer.alloc(before.size);
    let offset = 0;
    while (offset < data.length) {
      const { bytesRead } = await handle.read(data, offset, data.length - offset, offset);
      check(bytesRead > 0, "file_changed"); offset += bytesRead;
    }
    const after = await handle.stat();
    check(before.size === after.size && before.mtimeMs === after.mtimeMs && before.ctimeMs === after.ctimeMs && after.nlink === 1, "file_changed");
    return data;
  } finally { await handle.close(); }
}

export function validateRetainedAssetRecord(record, retainedBytes, activeBytes, verificationBytes, inventory) {
  check(exactKeys(record, ["source", "inventorySha256", "envelopeSha256", "verifiedAt"]) &&
    canonicalJson(record.source) === canonicalJson(inventory.source) && record.inventorySha256 === sha256(activeBytes) &&
    HASH.test(record.envelopeSha256) && typeof record.verifiedAt === "string" && Number.isFinite(Date.parse(record.verifiedAt)) &&
    Buffer.compare(retainedBytes, activeBytes) === 0 && sha256(verificationBytes) === inventory.verificationSha256, "retained_record");
  validateVerification(JSON.parse(verificationBytes), inventory.source);
}

// Discovery is restricted to the authority's immediate immutable release
// attempts. Older parser releases may be named by request UUID, not commit.
async function retainedSignature({ config, inventory, activeBytes, signer, execute }) {
  const deadline = Date.now() + 30_000;
  let tried = 0;
  async function candidate(name) {
    check(++tried <= 4096 && Date.now() < deadline, "discovery_bound");
    const directory = path.join(config.artifactsRoot, name);
    try {
      await protectedDirectory(directory);
      const recordFile = path.join(directory, "candidate-release.json");
      await protectedFile(recordFile, 16 * 1024);
      const record = await readBoundedJson(recordFile, 16 * 1024);
      if (record.inventorySha256 !== sha256(activeBytes)) return null;
      const retainedBytes = await bytes(path.join(directory, "images/inventory.json"));
      const verificationBytes = await bytes(path.join(directory, "verification.json"));
      validateRetainedAssetRecord(record, retainedBytes, activeBytes, verificationBytes, inventory);
      const signature = path.join(directory, "inventory.bundle");
      const signatureBytes = await bytes(signature, 16 * 1024);
      execute("ssh-keygen", ["-Y", "verify", "-f", signer.allowedSignersFile, "-I", signer.principal,
        "-n", signer.namespace, "-s", signature], { input: activeBytes, timeout: Math.min(15_000, Math.max(1, deadline - Date.now())), maxBuffer: 16 * 1024 });
      check(sha256(await bytes(signature, 16 * 1024)) === sha256(signatureBytes), "signature_changed");
      return { attempt: name, inventorySha256: sha256(activeBytes), signatureSha256: sha256(signatureBytes),
        candidateReceiptSha256: sha256(await bytes(recordFile, 16 * 1024)), verificationSha256: sha256(verificationBytes) };
    } catch (error) {
      if (error.code === "ENOENT") return null;
      // A malformed direct matching attempt must fail closed. Unrelated
      // release nodes are screened before this function is called.
      throw error;
    }
  }
  const manual = `release-${inventory.source.commit}`;
  const direct = await candidate(manual);
  if (direct) return direct;
  const names = [], directory = await opendir(config.artifactsRoot);
  let entries = 0;
  for await (const entry of directory) {
    check(++entries <= 8192 && Date.now() < deadline, "discovery_bound");
    if (entry.name !== manual && entry.isDirectory() && !entry.isSymbolicLink() &&
      entry.name.startsWith("release-") && (COMMIT.test(entry.name.slice(8)) || UUID.test(entry.name.slice(8)))) names.push(entry.name);
  }
  for (const name of names.sort()) { const found = await candidate(name); if (found) return found; }
  throw new Error("retained_assets_signed_attempt_missing");
}

export function validateRetainedAssetCleanup(container, { owner, image }) {
  check(ID.test(container?.Id) && container.Name === `/rockingest-retained-assets-${owner}` &&
    container.Config?.Labels?.[OWNER_LABEL] === owner && container.Config.Image === image.reference &&
    container.Image === image.imageId, "cleanup_owner");
  return container.Id;
}
async function finishOwned(execute, owner, image) {
  const ids = execute("docker", ["container", "ls", "--all", "--no-trunc", "--filter", `name=^/rockingest-retained-assets-${owner}$`,
    "--format", "{{.ID}}"], { timeout: 10_000, maxBuffer: 1024 }).split("\n").filter(Boolean);
  check(ids.length <= 1 && ids.every(id => ID.test(id)), "cleanup_lookup");
  if (!ids.length) return { cleaned: true, output: null, logError: null };
  const container = one(execute("docker", ["inspect", ids[0]], { timeout: 10_000, maxBuffer: 128 * 1024 }));
  const id = validateRetainedAssetCleanup(container, { owner, image });
  check(id === ids[0], "cleanup_identity");
  if (container.State?.Running) execute("docker", ["kill", "--signal", "KILL", id], { timeout: 5000, maxBuffer: 1024 });
  let output = null, logError = null;
  try { output = execute("docker", ["logs", id], { timeout: 5000, maxBuffer: LOG_BYTES }); }
  catch (error) { logError = error; }
  finally { execute("docker", ["rm", "--force", id], { timeout: 10_000, maxBuffer: 1024 }); }
  return { cleaned: true, output, logError };
}

/** Root authority supplies its established host admission and heavy-work lock. */
export async function promoteRetainedAssets(input) {
  const { config, profile, signer, runId, pageId, execute, signBlob } = validateRetainedAssetInputs(input);
  check(process.platform === "linux" && process.getuid?.() === 0, "root_controller");
  await protectedDirectory(config.artifactsRoot);
  // The installed guard binds the filesystem UUID and Docker data root. Also
  // require that the profiled bulk filesystem remains on its LUKS mapping.
  execute("/usr/local/libexec/topomare-host-portability/storage-guard.mjs", ["--profile", PROFILE], { timeout: 30_000, maxBuffer: 16 * 1024 });
  const mount = execute("findmnt", ["--noheadings", "--raw", "--output", "TARGET,SOURCE,UUID", "--target", config.artifactsRoot], { timeout: 10_000, maxBuffer: 1024 }).split(/\s+/u);
  check(canonicalJson(mount) === canonicalJson([profile.storage.bulk.mountPoint, "/dev/mapper/topomare-data", profile.storage.bulk.filesystemUuid]), "encrypted_artifacts_mount");
  const encryption = execute("cryptsetup", ["status", "topomare-data"], { timeout: 10_000, maxBuffer: 4096 });
  check(/^\s*type:\s+LUKS2\s*$/mu.test(encryption), "encrypted_artifacts_type");
  const parent = path.join(config.artifactsRoot, "retained-assets");
  await mkdir(parent, { mode: 0o700, recursive: true }); await protectedDirectory(parent);
  const owner = randomUUID(), attempt = path.join(parent, owner);
  await mkdir(attempt, { mode: 0o700 });
  const startedAt = new Date().toISOString(), receiptPath = path.join(attempt, "attempt.json");
  let stage = "preflight", error, result = null, image = null, active = null, runtime = null;
  let output = "", appExitCode = null, launched = false, cleaned = false, cleanupError = null;
  await atomicJson(path.join(attempt, "request.json"), { schemaVersion: "rockingest.retained-assets-request.v1", attemptId: owner,
    startedAt, ingestionRunId: runId, sourcePageId: pageId });
  await signBlob(path.join(attempt, "request.json"), path.join(attempt, "request.sig"), signer);
  try {
    const verified = json(execute("/usr/local/libexec/topomare-host-portability/cli.mjs",
      ["verify-service", "--profile", PROFILE, "--service", "rockingest"], { timeout: 60_000, maxBuffer: 16 * 1024 }));
    const current = await realpath(CURRENT);
    check(current.startsWith("/opt/topomare/rockingest/releases/") && COMMIT.test(path.basename(current)) &&
      current === `/opt/topomare/rockingest/releases/${verified.commit}`, "active_directory");
    await protectedDirectory(current);
    const inventoryBytes = await bytes(path.join(current, "inventory.json"));
    const inventory = JSON.parse(inventoryBytes);
    const artifact = validateRetainedAssetInventory(inventory, config.registry, verified);
    active = { source: inventory.source, reference: artifact.reference, digest: artifact.digest,
      inventorySha256: sha256(inventoryBytes), releaseSetSha256: verified.releaseSetSha256, verified: false };
    const verificationBytes = await bytes(path.join(current, "verification.json"));
    check(sha256(verificationBytes) === inventory.verificationSha256, "verification_binding");
    validateVerification(JSON.parse(verificationBytes), inventory.source);
    check(sha256(await bytes(signer.allowedSignersFile, 64 * 1024)) === signer.allowedSignersSha256, "signer_trust");
    const signature = await retainedSignature({ config, inventory, activeBytes: inventoryBytes, signer, execute });
    active = { ...active, ...signature, verified: true };
    const publication = JSON.parse(await bytes(path.join(current, "publication/ingestion.publication.json"), 64 * 1024));
    image = validateRetainedAssetImage(inventory, publication, one(execute("docker", ["image", "inspect", artifact.reference], { timeout: 20_000, maxBuffer: 256 * 1024 })), signer);
    const model = json(execute("docker", [...COMPOSE, "--profile", "heavy", "config", "--format", "json"], { timeout: 20_000, maxBuffer: 512 * 1024 }));
    const databaseId = execute("docker", [...COMPOSE, "ps", "-q", "database"], { timeout: 20_000, maxBuffer: 1024 });
    check(/^[a-f0-9]{12,64}$/u.test(databaseId), "database_id");
    const database = one(execute("docker", ["inspect", databaseId], { timeout: 20_000, maxBuffer: 128 * 1024 }));
    runtime = validateRetainedAssetRuntime(model, database, one(execute("docker", ["network", "inspect", NETWORK], { timeout: 20_000, maxBuffer: 128 * 1024 })), inventory);
    await protectedFile(SECRET, 16 * 1024, { secret: true });
    execute("/usr/local/libexec/topomare-host-portability/cli.mjs", ["verify-volumes", "--profile", PROFILE, "--service", "rockingest"], { timeout: 30_000, maxBuffer: 16 * 1024 });
    check(await realpath(CURRENT) === current && sha256(await bytes(path.join(current, "inventory.json"))) === active.inventorySha256, "active_changed");
    stage = "container";
    const deadline = Date.now() + TIMEOUT_MS;
    launched = true; // Docker can create a container before its client fails.
    const id = execute("docker", retainedAssetContainerArgs({ owner, runId, pageId, image, runtime }), { timeout: 20_000, maxBuffer: 1024 });
    check(ID.test(id), "container_id");
    validateRetainedAssetContainer(one(execute("docker", ["inspect", id], { timeout: 10_000, maxBuffer: 128 * 1024 })), { owner, runId, pageId, image, runtime });
    const exit = execute("docker", ["wait", id], { timeout: Math.max(1, deadline - Date.now()), maxBuffer: 1024 });
    check(/^(?:0|[1-9][0-9]{0,2})$/u.test(exit) && Number(exit) <= 255, "exit_code");
    appExitCode = Number(exit);
    output = execute("docker", ["logs", id], { timeout: 10_000, maxBuffer: LOG_BYTES });
    check(Buffer.byteLength(output) <= LOG_BYTES, "log_bound");
    result = validateRetainedAssetResult(output, appExitCode, runId, pageId);
    stage = "result";
  } catch (caught) { error = caught; }
  finally {
    if (launched) {
      try {
        const finished = await finishOwned(execute, owner, image);
        cleaned = finished.cleaned;
        if (finished.output !== null) output = finished.output;
        if (finished.logError) error ??= finished.logError;
      }
      catch (caught) { cleanupError = caught; }
    }
  }
  if (cleanupError) error = cleanupError;
  const state = error ? "failed" : result.state;
  await atomicBytes(path.join(attempt, "stdout.log"), Buffer.from(output || "(no application stdout retained)\n"));
  const log = await readFile(path.join(attempt, "stdout.log"));
  // External diagnostics can contain secret-bearing connection details. The
  // signed receipt retains their digest, never exception text or environment.
  const failure = error ? { stage, code: /^retained_assets_[a-z_]+$/u.test(error.message) ? error.message : "retained_assets_operation_failed",
    diagnosticSha256: sha256(String(error.message)), cleanupFailed: cleanupError !== null } : null;
  const receipt = { schemaVersion: "rockingest.retained-assets-attempt.v1", attemptId: owner, startedAt,
    completedAt: new Date().toISOString(), state, ingestionRunId: runId, sourcePageId: pageId,
    active, image, runtime, appExitCode, result, humanStampCreated: false, launched, cleaned,
    limits: { cpus: 1, memoryMiB: 1024, memorySwapMiB: 1024, pids: 64, tmpfsMiB: 256, timeoutMs: TIMEOUT_MS },
    logSha256: sha256(log), logBytes: log.length, failure };
  await atomicJson(receiptPath, receipt);
  await signBlob(receiptPath, path.join(attempt, "attempt.sig"), signer);
  for (const file of ["request.json", "stdout.log", "attempt.json"]) await chmod(path.join(attempt, file), 0o400);
  if (error || state === "paused") {
    const failureError = new Error(error ? `Retained asset promotion failed; signed receipt: ${receiptPath}` : `Retained asset promotion paused; signed receipt: ${receiptPath}`);
    failureError.exitCode = error ? 1 : 75; failureError.receiptPath = receiptPath;
    throw failureError;
  }
  return { state, exitCode: 0, attemptId: owner, receiptPath, result };
}
