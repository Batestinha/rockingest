import { createHash } from "node:crypto";
import { createReadStream } from "node:fs";
import { lstat, mkdir, open, readFile, rename } from "node:fs/promises";
import { spawn } from "node:child_process";
import { Readable } from "node:stream";
import { pipeline } from "node:stream/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { canonicalJson, requireValue, sha256, validateLocalInventory } from "../../scripts/lib/local-release-contract.mjs";
import { validateInventoryShape } from "../../scripts/release-build-contract.mjs";
import { atomicJson, readBoundedJson } from "../../scripts/lib/release-journal.mjs";

const root = fileURLToPath(new URL("../../", import.meta.url));
export function recoverySsh(profile) {
  const recovery = profile.recoveryExecutor;
  requireValue(recovery.mode === "pinned-ssh" && recovery.user === "topomare-recovery-executor" &&
    recovery.forcedCommand === "topomare-rockingest-recovery-executor-ssh" &&
    /^[0-9.]+$/u.test(recovery.endpoint) && Number.isInteger(recovery.port) && recovery.port >= 1024 && recovery.port <= 65535 &&
    recovery.hostKeyFile === "/etc/topomare/rockingest/secrets/rockingest-recovery-executor-ssh-known-hosts",
  "local image recovery requires the profiled pinned SSH boundary");
  return ["-T", "-F", "/dev/null", "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes", "-o", "StrictHostKeyChecking=yes",
    "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=2",
    "-o", `UserKnownHostsFile=${recovery.hostKeyFile}`, "-i",
    "/etc/topomare/rockingest/secrets/rockingest-recovery-executor-ssh-private-key", "-p", String(recovery.port),
    `${recovery.user}@${recovery.endpoint}`];
}
async function fileHash(filename) {
  const hasher = createHash("sha256");
  for await (const chunk of createReadStream(filename)) hasher.update(chunk);
  return hasher.digest("hex");
}
async function transfer(args, header, archive) {
  const child = spawn("ssh", args, { stdio: ["pipe", "pipe", "pipe"], timeout: 15 * 60000 });
  let output = "", errors = "";
  child.stdout.on("data", bytes => { output += bytes; if (output.length > 16384) child.kill("SIGTERM"); });
  child.stderr.on("data", bytes => { errors = (errors + bytes).slice(-4000); });
  const completion = new Promise((resolve, reject) => {
    child.on("error", reject);
    child.on("close", code => code === 0 ? resolve(output.trim()) : reject(new Error(`signed image transfer failed: ${errors}`)));
  });
  async function* payload() { yield Buffer.from(header); yield* createReadStream(archive); }
  const results = await Promise.allSettled([pipeline(Readable.from(payload()), child.stdin), completion]);
  for (const result of results) if (result.status === "rejected") throw result.reason;
  return results[1].value;
}
export async function stageRecovery(context, inventory, execute, signBlob) {
  const { config, profile, signer } = context;
  if (profile.recoveryExecutor.mode === "local") return { status: "local" };
  validateInventoryShape(inventory, { retainedLocal: true });
  const artifact = inventory.artifacts.find(image => image.role === "database");
  requireValue(artifact, "recovery requires a signed database artifact");
  const isLocal = inventory.schemaVersion.endsWith(".v4");
  if (isLocal) { validateLocalInventory(inventory); requireValue(inventory.registry === config.registry, "recovery registry differs"); }
  const args = recoverySsh(profile);
  const expected = [
    ["outer_sha256", "ops/production/recovery-executor-ssh"],
    ["launcher_sha256", "ops/production/recovery-executor-launcher"],
    ["image_helper_sha256", "ops/production/local-recovery-image.py"],
  ];
  let prefix = "";
  for (const [name, file] of expected) prefix += `${name}=${sha256(await readFile(path.join(root, file)))}\n`;
  const status = execute("ssh", [...args, `boundary-status ${artifact.reference}`], { input: "", timeout: 60000 });
  requireValue([`${prefix}staged_image=absent`, `${prefix}staged_image=${artifact.reference}`].includes(status),
    "recovery consumer differs from the installed reviewed release");
  if (status === `${prefix}staged_image=${artifact.reference}`) return { status: "staged", reference: artifact.reference };
  const inspected = JSON.parse(execute("docker", ["image", "inspect", artifact.reference]));
  requireValue(inspected.length === 1 && inspected[0].RepoDigests.includes(artifact.reference) && inspected[0].Os === "linux" &&
    inspected[0].Architecture === "amd64", "recovery source image is not the exact retained digest");
  const directory = path.join(config.artifactsRoot, "recovery", artifact.digest.slice(7));
  await mkdir(directory, { mode: 0o700, recursive: true });
  const archive = path.join(directory, "image.tar");
  if (!(await lstat(archive).catch(() => null))) {
    execute("docker", ["image", "save", "--output", `${archive}.partial`, inspected[0].Id]);
    await rename(`${archive}.partial`, archive);
  }
  const manifest = { schemaVersion: "rockingest.recovery-image.v1", reference: artifact.reference,
    source: inventory.source, imageId: inspected[0].Id, archiveSha256: await fileHash(archive),
    archiveBytes: (await lstat(archive)).size, kind: isLocal ? "local_build" : "retained_legacy" };
  requireValue(manifest.archiveBytes <= 2 * 1024 ** 3, "database recovery archive exceeds the receiver limit");
  const manifestFile = path.join(directory, "manifest.json");
  const previous = await readBoundedJson(manifestFile).catch(error => { if (error.code === "ENOENT") return null; throw error; });
  if (previous) requireValue(canonicalJson(previous) === canonicalJson(manifest), "retained recovery manifest differs");
  else await atomicJson(manifestFile, manifest);
  await signBlob(manifestFile, path.join(directory, "manifest.sig"), signer);
  const header = `${canonicalJson({ manifest, signature: await readFile(path.join(directory, "manifest.sig"), "utf8") })}\n`;
  const result = await transfer([...args, `stage-local-image ${artifact.reference}`], header, archive);
  requireValue(result === `staged_image=${artifact.reference}`, "recovery did not accept the signed database image");
  return { status: "staged", reference: artifact.reference, imageId: manifest.imageId };
}
