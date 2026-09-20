import { spawnSync } from "node:child_process";
import { mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { requireValue, sha256 } from "../../scripts/lib/local-release-contract.mjs";

const root = fileURLToPath(new URL("../../", import.meta.url));
export async function checkedProcess(name, command, args, logs, options = {}) {
  const result = spawnSync(command, args, { encoding: "utf8", timeout: 3600000,
    maxBuffer: 32 * 1024 * 1024, ...options });
  const bytes = Buffer.from(`${result.stdout || ""}\n${result.stderr || ""}\n${result.error?.message || ""}`);
  const log = `${name}.log`;
  await writeFile(path.join(logs, log), bytes, { mode: 0o600 });
  return { name, ok: result.status === 0 && !result.error, exitCode: result.status, log, logSha256: sha256(bytes) };
}

export function verificationNetworkEnvironment(subnet) {
  if (subnet === undefined) return { ROCKINGEST_TEST_NETWORK_SUBNET: "" };
  const match = typeof subnet === "string"
    ? subnet.match(/^(10|172|192)\.(0|[1-9][0-9]{0,2})\.(0|[1-9][0-9]{0,2})\.(0|[1-9][0-9]{0,2})\/28$/u)
    : null;
  const octets = match?.slice(1).map(Number) ?? [];
  requireValue(match && octets.every(value => value <= 255) && octets[3] % 16 === 0 &&
    (octets[0] === 10 || (octets[0] === 172 && octets[1] >= 16 && octets[1] <= 31) ||
      (octets[0] === 192 && octets[1] === 168)), "verification network must be an aligned private /28 subnet");
  return { ROCKINGEST_TEST_NETWORK_SUBNET: subnet };
}

export async function integrationCheck(name, inventory, logs, config = {}) {
  const images = Object.fromEntries(inventory.artifacts.map(artifact => [artifact.role, artifact.reference]));
  const environment = { ...process.env, ...verificationNetworkEnvironment(config.verificationNetworkSubnet),
    CLIMBING_INGEST_API_IMAGE: images.api,
    CLIMBING_INGEST_PRODUCTION_DATABASE_IMAGE: images.database,
    CLIMBING_INGEST_AUTOMATION_IMAGE: images.automation, CLIMBING_INGEST_DATABASE_ROLE_TEST_IMAGE: images.database,
    CLIMBING_INGEST_BACKUP_TEST_DATABASE_IMAGE: images.database,
    ROCKINGEST_WEB_IMAGE: images.web, ROCKINGEST_GATEWAY_IMAGE: images.gateway, ROCKINGEST_NODE_IMAGE: images.api };
  const scripts = { "database-roles": "database-role-test.sh", "database-secrets": "production-database-secrets-smoke.sh",
    "backup-restore": "backup-restore-rehearsal.sh",
    "browser-runtime": "browser-boundary-smoke.sh", "codex-runtime-boundary": "codex-runtime-boundary-smoke.sh" };
  if (scripts[name]) {
    return checkedProcess(name, "bash", [path.join(root, "scripts/tests", scripts[name])], logs, { env: environment });
  }
  requireValue(name === "upload-memory", "unknown integration check");
  return checkedProcess(name, "docker", ["run", "--rm", "--pull=never", "--network", "none", "--read-only",
    "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--memory", "512m", "--cpus", "1", "--pids-limit", "64",
    "--tmpfs", "/tmp:rw,nosuid,nodev,size=320m,mode=1777", "--env", "ROCKINGEST_RUN_UPLOAD_LOAD_ACCEPTANCE=1",
    "--env", "PLATFORM_API_ORIGIN=https://platform.topomare.test", "--env", "ROCKDB_API_ORIGIN=https://rockdb.topomare.test",
    images.api, "node", "--test", "apps/api/dist/documentUpload.load.test.js"], logs);
}

export async function scanImage(config, artifact, imageDirectory, logs) {
  requireValue(/^aquasec\/trivy@sha256:[a-f0-9]{64}$/u.test(config.scannerImage), "scanner must be a retained immutable official image");
  const metadata = JSON.parse(await readFile(path.join(config.scannerCache, "db/metadata.json"), "utf8"));
  const age = Date.now() - Date.parse(metadata.UpdatedAt);
  requireValue(Number.isFinite(age) && age >= -3600000 && age < 7 * 86400000, "scanner database requires an explicit refresh");
  // Trivy accepts an OCI layout directory, not an OCI tar archive. Skopeo
  // validates and materializes the digest graph without contacting a registry.
  const layout = await mkdtemp(path.join(imageDirectory, ".scan-layout-"));
  try {
  const prepared = await checkedProcess(`image-layout-${artifact.role}`, "skopeo", ["copy", "--all", "--preserve-digests",
    `oci-archive:${path.join(imageDirectory, artifact.archive)}`, `oci:${layout}`], logs,
  { env: { ...process.env, GOMAXPROCS: "1", GOMEMLIMIT: "256MiB" } });
  requireValue(prepared.ok, `could not prepare the retained OCI graph for scanning: ${artifact.role}`);
  return await checkedProcess(`image-scan-${artifact.role}`, "docker", ["run", "--rm", "--pull=never",
    "--network", "none", "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
    "--memory", "1024m", "--cpus", "1", "--pids-limit", "96", "--tmpfs", "/tmp:rw,nosuid,nodev,size=512m",
    "--mount", `type=bind,source=${layout},target=/images,readonly`,
    "--mount", `type=bind,source=${config.scannerCache},target=/cache`, config.scannerImage,
    "image", "--cache-dir", "/cache", "--skip-db-update", "--skip-java-db-update", "--skip-check-update",
    "--offline-scan", "--scanners", "vuln", "--severity", "HIGH,CRITICAL", "--ignore-unfixed", "--exit-code", "1",
    "--format", "json", "--input", "/images"], logs);
  } finally { await rm(layout, { recursive: true, force: true }); }
}
