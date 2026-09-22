import { spawnSync, spawn } from "node:child_process";
import { mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { requireValue, sha256 } from "../../scripts/lib/local-release-contract.mjs";

const root = fileURLToPath(new URL("../../", import.meta.url));
export async function checkedProcess(name, command, args, logs, options = {}) {
  process.stderr.write(`release stage started: ${name}\n`);
  const started=Date.now(),chunks=[];
  let bytes=0, error;
  const child=spawn(command,args,{stdio:['ignore','pipe','pipe'],...options});
  const receive=chunk=>{bytes+=chunk.length;if(bytes>32*1024*1024){error=new Error('stage output limit');child.kill('SIGKILL');}else chunks.push(chunk);};
  child.stdout.on('data',receive);child.stderr.on('data',receive);
  const cancel=()=>{error=new Error('stage interrupted');child.kill('SIGTERM');};
  process.once('SIGTERM',cancel);process.once('SIGINT',cancel);
  const heartbeat=setInterval(()=>process.stderr.write(`release stage running: ${name} (${Math.round((Date.now()-started)/1000)}s)\n`),30000);
  const deadline=setTimeout(()=>{error=new Error('stage timeout');child.kill('SIGKILL');},options.timeout??3600000);
  let status;
  try{status=await new Promise(resolve=>{child.once('error',reason=>{error=reason;resolve(null);});child.once('close',resolve);});}
  finally{clearInterval(heartbeat);clearTimeout(deadline);process.removeListener('SIGTERM',cancel);process.removeListener('SIGINT',cancel);}
  const output=Buffer.concat([...chunks,Buffer.from(error?`\n${error.message}`:'')]);
  const log = `${name}.log`;
  await writeFile(path.join(logs, log), output, { mode: 0o600 });
  process.stderr.write(`release stage ${status===0&&!error?'passed':'failed'}: ${name}\n`);
  return { name, ok: status === 0 && !error, exitCode: status, log, logSha256: sha256(output) };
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
  return checkedProcess(name, "bash", [path.join(root, "scripts/tests/upload-memory-smoke.sh"), images.api, logs,
    String(config.retention?.minimumFreeGiB)], logs);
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
