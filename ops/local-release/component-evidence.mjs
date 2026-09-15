import { createHash, randomUUID } from "node:crypto";
import { createReadStream } from "node:fs";
import { chmod, lstat, mkdir, mkdtemp, readFile, readdir, realpath, rm } from "node:fs/promises";
import path from "node:path";
import { canonicalJson, COMMIT, DIGEST, HASH, requireValue, sha256 } from "../../scripts/lib/local-release-contract.mjs";

export const IMMUTABLE_SOURCE_STORAGE = "/var/lib/topomare/docker/volumes/topomare-rockingest-evidence-v1/_data";
const CONTAINER_STORAGE = "/var/lib/rockingest/evidence";
const SCHEMA = "extraction-component-fixture.v1";

async function protectedFile(filename) {
  const info = await lstat(filename);
  requireValue(info.isFile() && !info.isSymbolicLink() && info.nlink === 1 && info.uid === 0 && info.gid === 0
    && (info.mode & 0o022) === 0 && await realpath(filename) === filename, "unsafe installed component authority input");
  return info;
}

export function validateControllerBinding(config, inventory) {
  const binding = config.componentEvidence;
  requireValue(binding && binding.storageRoot === IMMUTABLE_SOURCE_STORAGE
    && HASH.test(binding.controllerInventorySha256) && typeof binding.controllerInventory === "string"
    && typeof binding.controllerInventorySignature === "string", "component evidence controller is not commissioned");
  for (const filename of [binding.controllerInventory, binding.controllerInventorySignature]) {
    requireValue(path.isAbsolute(filename) && path.resolve(filename) === filename && !filename.includes(",")
      && (filename.startsWith("/srv/topomare-data/release-authority/") || filename.startsWith("/opt/topomare/rockingest/releases/")),
    "controller inventory must be an authority-owned exact path");
  }
  // An earlier qualified release remains a valid controller. Its signed bytes
  // and automation role are authoritative, independently of migration ceiling.
  requireValue(inventory?.schemaVersion === "rockingest.oci-release-inventory.v4"
    && COMMIT.test(inventory.source?.commit) && COMMIT.test(inventory.source?.tree)
    && Array.isArray(inventory.artifacts), "controller needs a signed Inventory V4");
  const images = inventory.artifacts.filter(artifact => artifact.role === "automation");
  requireValue(images.length === 1 && DIGEST.test(images[0].digest)
    && images[0].reference === config.registry + "/rockingest-automation@" + images[0].digest
    && binding.controllerImage === images[0].reference, "controller image differs from the signed automation role");
  return images[0].reference;
}

export async function componentCropRequirements(roots) {
  const crops = new Map(), fixtures = [];
  let totalBytes = 0;
  async function visit(directory) {
    if (!directory) return;
    const info = await lstat(directory).catch(error => { if (error.code === "ENOENT") return null; throw error; });
    if (!info) return;
    requireValue(info.isDirectory() && !info.isSymbolicLink(), "fixture tree must not follow links");
    for (const entry of await readdir(directory, { withFileTypes: true })) {
      const filename = path.join(directory, entry.name);
      requireValue(!entry.isSymbolicLink(), "fixture tree must not follow links");
      if (entry.isDirectory()) { await visit(filename); continue; }
      if (!entry.name.endsWith(".json")) continue;
      const stat = await lstat(filename);
      totalBytes += stat.size;
      requireValue(stat.isFile() && stat.size <= 2 * 1024 ** 2 && totalBytes <= 16 * 1024 ** 2 && fixtures.length < 4096,
        "component fixture metadata exceeds bounds");
      const bytes = await readFile(filename);
      const fixture = JSON.parse(bytes);
      fixtures.push({ filename, sha256: sha256(bytes) });
      if (fixture.schemaVersion !== SCHEMA || !fixture.sourceCrop) continue;
      const crop = fixture.sourceCrop;
      requireValue(HASH.test(crop.sha256) && Array.isArray(crop.sourcePixelBox) && crop.sourcePixelBox.length === 4
        && crop.sourcePixelBox.every(value => Number.isSafeInteger(value) && value >= 0), "invalid protected crop metadata");
      const [left, top, right, bottom] = crop.sourcePixelBox;
      requireValue(right > left && bottom > top && (right - left) * (bottom - top) <= 16_000_000, "protected crop exceeds pixel bounds");
      crops.set(crop.sha256, crop.sha256 + ".png");
      requireValue(crops.size <= 128, "protected crop count exceeds bounds");
    }
  }
  for (const root of roots) await visit(root);
  return { fixtures, crops: [...crops].map(([digest, name]) => ({ sha256: digest, name })) };
}

export function stagingContainerArgs({ binding, controllerImage, installedRoot, destination, triggers, protectedRoot, memoryMiB, owner }) {
  requireValue(Number.isInteger(memoryMiB) && memoryMiB >= 1024 && memoryMiB <= 4096, "invalid staging memory bound");
  const args = ["run", "--detach", "--pull=never", "--name", "rockingest-component-stage-" + owner,
    "--label", "topomare.rockingest.component-owner=" + owner, "--network", "none", "--read-only", "--log-driver", "none",
    "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--user", "0:0",
    "--cpus", "1", "--memory", memoryMiB + "m", "--memory-swap", memoryMiB + "m", "--pids-limit", "64",
    "--tmpfs", "/tmp:rw,nosuid,nodev,size=256m", "--env", "PYTHONDONTWRITEBYTECODE=1",
    "--mount", "type=bind,source=" + binding.storageRoot + ",target=" + CONTAINER_STORAGE + ",readonly",
    "--mount", "type=bind,source=" + installedRoot + "/workers/ingestion/src,target=/controller-worker,readonly",
    "--mount", "type=bind,source=" + installedRoot + "/ops/local-release/stage-component-evidence.py,target=/stage.py,readonly",
    "--mount", "type=bind,source=" + destination + ",target=/staged"];
  if (triggers) args.push("--mount", "type=bind,source=" + triggers + ",target=/fixtures/triggers,readonly");
  if (protectedRoot) args.push("--mount", "type=bind,source=" + protectedRoot + ",target=/fixtures/protected,readonly");
  args.push("--entrypoint", "/bin/sleep", controllerImage, "infinity");
  return args;
}

async function hashFile(filename) {
  const hash = createHash("sha256");
  for await (const bytes of createReadStream(filename)) hash.update(bytes);
  return hash.digest("hex");
}

export async function stageComponentEvidence({ config, signer, installedRoot, triggers, protectedRoot, attempt, execute }) {
  const roots = [triggers, protectedRoot && path.join(protectedRoot, "fixtures"), protectedRoot && path.join(protectedRoot, "generated")];
  const required = await componentCropRequirements(roots);
  if (!required.crops.length) return null;
  const binding = config.componentEvidence;
  requireValue(binding, "component evidence controller is not commissioned");
  const info = await protectedFile(binding.controllerInventory);
  requireValue(info.size <= 2 * 1024 ** 2, "controller inventory is oversized");
  await protectedFile(binding.controllerInventorySignature);
  const inventoryBytes = await readFile(binding.controllerInventory);
  requireValue(sha256(inventoryBytes) === binding.controllerInventorySha256, "controller inventory bytes changed");
  const controllerImage = validateControllerBinding(config, JSON.parse(inventoryBytes));
  execute("ssh-keygen", ["-Y", "verify", "-f", signer.allowedSignersFile, "-I", signer.principal,
    "-n", signer.namespace, "-s", binding.controllerInventorySignature], { input: inventoryBytes, timeout: 15000 });
  const [image] = JSON.parse(execute("docker", ["image", "inspect", controllerImage], { timeout: 30000 }));
  requireValue(image?.RepoDigests?.includes(controllerImage) && DIGEST.test(image.Id) && image.Os === "linux"
    && image.Architecture === "amd64", "trusted component controller image is unavailable");
  const storage = await lstat(binding.storageRoot);
  requireValue(storage.isDirectory() && !storage.isSymbolicLink() && await realpath(binding.storageRoot) === binding.storageRoot,
    "immutable source storage is not the commissioned directory");
  const helperFiles = ["ops/local-release/stage-component-evidence.py", "workers/ingestion/src/climbing_ingest_worker/component_evaluation.py",
    "workers/ingestion/src/climbing_ingest_worker/codex_environment.py", "workers/ingestion/src/climbing_ingest_worker/evidence.py",
    "workers/ingestion/src/climbing_ingest_worker/__init__.py"];
  const helpers = {};
  for (const file of helperFiles) {
    await protectedFile(path.join(installedRoot, file));
    helpers[file] = sha256(await readFile(path.join(installedRoot, file)));
  }
  await mkdir(attempt, { recursive: true, mode: 0o700 });
  const destination = await mkdtemp(path.join(attempt, ".component-evidence-"));
  const owner = randomUUID(), containerName = "rockingest-component-stage-" + owner;
  let started = false, completed = false;
  try {
    const container = execute("docker", stagingContainerArgs({ binding, controllerImage, installedRoot, destination,
      triggers, protectedRoot, memoryMiB: config.verificationMemoryMiB, owner }), { timeout: 120000 });
    started = true;
    requireValue(/^[a-f0-9]{64}$/u.test(container), "trusted staging container identity unavailable");
    execute("docker", ["exec", container, "/app/.venv/bin/python", "-I", "/stage.py"], { timeout: 300000, maxBuffer: 1024 * 1024 });
    const receiptPath = path.join(destination, "receipt.json"), receiptInfo = await lstat(receiptPath);
    requireValue(receiptInfo.isFile() && !receiptInfo.isSymbolicLink() && receiptInfo.nlink === 1
      && receiptInfo.size <= 1024 * 1024, "invalid staging receipt file");
    const receipt = JSON.parse(await readFile(receiptPath, "utf8"));
    requireValue(receipt.schemaVersion === "rockingest-component-staging.v1" && Array.isArray(receipt.crops), "invalid staging receipt");
    const expected = required.crops.map(item => item.name).sort();
    const cropRoot = path.join(destination, "source-evidence");
    requireValue(canonicalJson((await readdir(cropRoot)).sort()) === canonicalJson(expected), "staging produced an unexpected crop set");
    let byteCount = 0;
    for (const crop of required.crops) {
      const filename = path.join(cropRoot, crop.name), stat = await lstat(filename);
      byteCount += stat.size;
      requireValue(stat.isFile() && !stat.isSymbolicLink() && stat.nlink === 1 && stat.size <= 64 * 1024 ** 2
        && byteCount <= 128 * 1024 ** 2 && await hashFile(filename) === crop.sha256, "staged crop failed independent digest verification");
      await chmod(filename, 0o444);
    }
    for (const fixture of required.fixtures) requireValue(sha256(await readFile(fixture.filename)) === fixture.sha256, "fixture changed during component staging");
    for (const [file, digest] of Object.entries(helpers)) requireValue(sha256(await readFile(path.join(installedRoot, file))) === digest, "installed staging helper changed");
    completed = true;
    return { directory: cropRoot, parent: destination, evidence: { controllerImage, imageId: image.Id,
      controllerInventorySha256: binding.controllerInventorySha256, helpers, crops: required.crops, byteCount } };
  } finally {
    if (started) {
      const [container] = JSON.parse(execute("docker", ["inspect", containerName], { timeout: 30000 }));
      requireValue(container.Config.Labels["topomare.rockingest.component-owner"] === owner, "staging container owner changed");
      execute("docker", ["rm", "--force", container.Id], { timeout: 30000 });
    }
    if (!completed) await rm(destination, { recursive: true, force: true });
  }
}
