#!/usr/bin/env node
// Reviewed host launcher: candidate code executes only in disposable containers.
import { constants, statfsSync } from "node:fs";
import { chmod, copyFile, cp, lstat, mkdir, open, readFile, realpath, readdir, rename, rm, writeFile } from "node:fs/promises";
import { spawnSync } from "node:child_process";
import path from "node:path";
import os from "node:os";
import { fileURLToPath } from "node:url";
import { setTimeout as delay } from "node:timers/promises";
import { atomicJson, atomicBytes, readBoundedJson, runPromotion } from "../../scripts/lib/release-journal.mjs";
import { validateVerification } from "../../scripts/lib/local-verification.mjs";
import { stageRecovery } from "./recovery.mjs";
import { promoteRetainedAssets } from "./retained-assets.mjs";
import { applicationRuntimeForInventory, assertActivationOwner, assertPreparedActivationRebase,
  assertRollbackHead } from "../../scripts/lib/release-activation.mjs";
import { checkedProcess, integrationCheck, scanImage, verificationNetworkEnvironment } from "./checks.mjs";
import { validateReleaseCapacity } from "../../scripts/lib/local-release-capacity.mjs";
import { randomUUID } from "node:crypto";
import { stageComponentEvidence } from "./component-evidence.mjs";
import { validateRegistry } from "./validate-registry.mjs";
import { withMaintenance } from './maintenance.mjs';
import { waitForAdmission } from "./admission-wait.mjs";
import { retainedAutomationImage } from "./early-checks.mjs";
import { canonicalJson, sha256, COMMIT, DIGEST, requireValue, validateLocalInventory } from "../../scripts/lib/local-release-contract.mjs";
import { assertCurrentBase, importCandidate, git, promoteVerifiedCandidate, validatePromotionRequest } from "../../scripts/lib/parser-promotion.mjs";

const installedRoot = fileURLToPath(new URL("../../", import.meta.url));
const configFile = "/etc/topomare/rockingest/local-release.json";
const profileFile = "/etc/topomare/host-profile.json";
const releaseManager = "/usr/local/libexec/topomare-release-manager";
const coreRoot = "/opt/topomare/rockingest/current";
const coreCompose = ["compose", "--project-name", "rockingest", "--env-file", "/etc/topomare/rockingest/runtime.env",
  "--env-file", "/etc/topomare/rockingest/release.env", "--file", `${coreRoot}/ops/production/compose.yaml`,
  "--file", "/etc/topomare/rockingest/compose.security.yaml"];

export function releaseManagerActivationArgs(releaseFile) {
  return ["activate", "--profile", profileFile, "--release", releaseFile, "--services", "rockingest"];
}

export function rebasedReleaseFile(attempt, baseDigest) {
  requireValue(path.isAbsolute(attempt) && /^[a-f0-9]{16}$/u.test(baseDigest), "invalid coordinated release rebase path");
  return path.join(attempt, `release-set-rebased-${baseDigest}`, "release.json");
}

export function coordinatedReleaseSigning(prior, signer) {
  const expected = { method: "ssh-verify-blob", principal: signer.principal, namespace: signer.namespace,
    allowedSignersSha256: signer.allowedSignersSha256 };
  const selected = prior?.signing;
  requireValue(selected && Object.entries(expected).every(([key, value]) => selected[key] === value) &&
    typeof selected.bundleFile === "string", "active coordinated release does not use the configured local signer");
  return structuredClone(selected);
}

export function validatedRollbackAdmissionWaiver(state, commit) {
  const waiver = state?.rollbackAdmissionWaiver;
  if (!waiver) return null;
  requireValue(Object.keys(waiver).sort().join(",") ===
    "approvalId,approvalSha256,requestedAt,schemaVersion,targetCommit" &&
    waiver.schemaVersion === "rockingest.rollback-admission-waiver.v1" &&
    waiver.targetCommit === commit && COMMIT.test(waiver.targetCommit) &&
    /^[a-z0-9][a-z0-9._-]{2,127}$/u.test(waiver.approvalId) &&
    /^[a-f0-9]{64}$/u.test(waiver.approvalSha256) &&
    typeof waiver.requestedAt === "string" && Number.isFinite(Date.parse(waiver.requestedAt)),
  "invalid rollback admission waiver");
  return waiver;
}

export function execute(command, args, options = {}) {
  const result = spawnSync(command, args, { encoding: "utf8", timeout: 8 * 3600000,
    maxBuffer: 32 * 1024 * 1024, ...options });
  requireValue(result.status === 0 && !result.error, `${path.basename(command)} failed: ${(result.stderr || result.error?.message || "").slice(-4000)}`);
  return result.stdout.trim();
}
async function privateFile(filename, { key = false } = {}) {
  const info = await lstat(filename);
  requireValue(info.isFile() && !info.isSymbolicLink() && info.nlink === 1 && info.uid === 0 && info.gid === 0 &&
    (info.mode & (key ? 0o077 : 0o022)) === 0 && await realpath(filename) === filename, `unsafe authority file: ${filename}`);
}
async function configuration() {
  requireValue(process.platform === "linux" && process.getuid() === 0, "local release authority requires Linux root");
  await privateFile(configFile, { key: true });
  await privateFile(profileFile);
  const config = JSON.parse(await readFile(configFile, "utf8"));
  requireValue(config.schemaVersion === "rockingest.local-release-authority.v1", "invalid local authority configuration");
  for (const key of ["repository", "sourcesRoot", "providersRoot", "artifactsRoot", "buildInputs", "registryStorage", "scannerCache"]) {
    requireValue(typeof config[key] === "string" && config[key].startsWith("/srv/topomare-data/release-authority/") &&
      path.resolve(config[key]) === config[key], `invalid authority storage: ${key}`);
  }
  requireValue(/^(?:127\.0\.0\.1|169\.254\.74\.1):[1-9][0-9]{0,4}\/topomare$/u.test(config.registry), "invalid authority registry");
  if (config.registry.startsWith("169.254.74.1:")) {
    execute("systemctl", ["is-active", "--quiet", "topomare-rockingest-registry-loopback.service"]);
    const unit = "/etc/systemd/system/topomare-rockingest-registry-loopback.service";
    await privateFile(unit);
    requireValue(sha256(await readFile(unit)) === sha256(await readFile(path.join(installedRoot, "ops/local-release/topomare-rockingest-registry-loopback.service"))), "registry loopback startup unit differs from reviewed source");
    execute("bash", [path.join(installedRoot, "ops/local-release/registry-loopback.sh"), "check"]);
    const registry = JSON.parse(execute("docker", ["container", "inspect", "topomare-local-registry"]));
    requireValue(registry.length === 1, "expected one local registry");
    validateRegistry(registry[0], config);
  }
  requireValue(/^rockingest-[a-z0-9-]+$/u.test(config.builder), "invalid dedicated builder");
  requireValue(Number.isInteger(config.buildMemoryMiB) && config.buildMemoryMiB >= 1024 && config.buildMemoryMiB <= 4096 &&
    Number.isInteger(config.verificationMemoryMiB) && config.verificationMemoryMiB >= 1024 && config.verificationMemoryMiB <= 4096,
  "invalid release resource limits");
  verificationNetworkEnvironment(config.verificationNetworkSubnet);
  const profile = JSON.parse(await readFile(profileFile, "utf8"));
  const signer = profile.security.localReleaseSigner;
  requireValue(signer?.namespace === "topomare-local-release-v1" && signer.privateKeyFile, "local signer is not provisioned");
  await privateFile(signer.privateKeyFile, { key: true });
  await privateFile(signer.allowedSignersFile);
  requireValue(sha256(await readFile(signer.allowedSignersFile)) === signer.allowedSignersSha256, "local trust file changed");
  return { config, profile, signer };
}
function admission(profile, memoryMiB) {
  const busy = spawnSync("systemctl", ["is-active", "--quiet", "topomare-heavy-job.service"]);
  if (busy.status === 0) { const error = new Error("another heavy job is active"); error.exitCode = 75; throw error; }
  const memory = execute("awk", ["/MemAvailable:/ {print $2}", "/proc/meminfo"]);
  const required = memoryMiB + Math.max(profile.resources.hostReserveMiB, profile.resources.heavyWork.minimumHeadroomMiB);
  if (Number(memory) / 1024 <= required || os.loadavg()[0] >= profile.resources.heavyWork.maximumLoad1) {
    const error = new Error("local release deferred by host resource limits"); error.exitCode = 75; throw error;
  }
}
function storageAdmission(config, profile, reserveGiB = 12) {
  const free = directory => { const value = statfsSync(directory); return value.bavail * value.bsize; };
  const roots = [config.artifactsRoot, config.registryStorage, config.repository, config.providersRoot, config.buildInputs];
  const retainedBytes = execute("du", ["--summarize", "--block-size=1", "--one-file-system", ...roots])
    .split("\n").reduce((total, line) => total + Number(line.split(/\s/u)[0]), 0);
  return validateReleaseCapacity({ stateFree: free(profile.storage.state.mountPoint), bulkFree: free(profile.storage.bulk.mountPoint),
    retainedBytes, policy: config.retention, stateMinimumGiB: profile.storage.state.minimumFreeAfterGiB, reserveGiB });
}
async function signBlob(filename, signature, signer) {
  const data = await readFile(filename);
  if (!(await lstat(signature).catch(() => null))) {
    const environment = { ...process.env };
    for (const key of ["SSH_AUTH_SOCK", "SSH_ASKPASS", "DISPLAY"]) delete environment[key];
    const result = execute("ssh-keygen", ["-Y", "sign", "-f", signer.privateKeyFile, "-n", signer.namespace],
      { input: data, env: environment, timeout: 15000 });
    requireValue(result.startsWith("-----BEGIN SSH SIGNATURE-----"), "signer produced no SSH signature");
    await atomicBytes(signature, `${result}\n`);
    await chmod(signature, 0o400);
  }
  execute("ssh-keygen", ["-Y", "verify", "-f", signer.allowedSignersFile, "-I", signer.principal,
    "-n", signer.namespace, "-s", signature], { input: data, timeout: 15000 });
  requireValue(sha256(await readFile(filename)) === sha256(data), "signed artifact changed");
}
function database(sql, parameters = {}) {
  const container = execute("docker", [...coreCompose, "ps", "-q", "database"]);
  requireValue(/^[a-f0-9]{12,64}$/u.test(container), "Rockingest database identity unavailable");
  // COPY supplies a parameter row over stdin. No database credential or patch
  // text enters command arguments, and no untrusted value is interpolated SQL.
  const encoded = JSON.stringify(parameters).replaceAll("\\", "\\\\").replaceAll("\t", "\\t").replaceAll("\n", "\\n");
  const input = `BEGIN;\nCREATE TEMP TABLE local_release_parameters (value jsonb) ON COMMIT DROP;\nCOPY local_release_parameters FROM STDIN;\n${encoded}\n\\.\n${sql}\nCOMMIT;\n`;
  return execute("docker", ["exec", "-i", container, "psql", "-XqAt", "-v", "ON_ERROR_STOP=1", "-U", "climbing",
    "-d", "climbing_guide_ingest"], { input, timeout: 30000 });
}
const parameter = key => `(SELECT value->>'${key}' FROM local_release_parameters)`;
export async function checkout(config, commit, destination) {
  requireValue(COMMIT.test(commit), "release commit must be exact");
  // The checkout stays private through its outer directory. Git-tracked files
  // need their normal read/execute modes: Docker COPY retains those modes, and
  // runtime users must be able to read source configuration and init scripts.
  await mkdir(destination, { mode: 0o700 });
  const previousMask = process.umask(0o022);
  try {
    execute("git", ["clone", "--no-hardlinks", "--no-checkout", config.repository, destination]);
    git(destination, ["checkout", "--detach", commit]);
  } finally {
    process.umask(previousMask);
  }
  git(destination, ["config", "topomare.repository", "https://github.com/Batestinha/rockingest"]);
  return { commit, tree: git(destination, ["rev-parse", "HEAD^{tree}"]) };
}
async function writeJson(filename, value) {
  await atomicJson(filename, value);
}
export async function checkContainer({ config, signer, image, workspace, protectedRoot, triggers, name, logs }) {
  const componentEvidence = ["protected-tests", "trigger-eval"].includes(name)
    ? await stageComponentEvidence({ config, signer, installedRoot, triggers: name === "trigger-eval" ? triggers : null,
        protectedRoot: name === "protected-tests" ? protectedRoot : null, attempt: path.dirname(logs), execute })
    : null;
  const owner = randomUUID();
  const containerName = `topomare-rockingest-release-check-${owner}`;
  const args = ["run", "--detach", "--pull=never", "--name", containerName,
    "--label", `topomare.rockingest.check-owner=${owner}`, "--log-driver", "none",
    "--label", "topomare.rockingest.local-release=true", "--network", "none", "--read-only",
    "--cap-drop", "ALL", "--cap-add", "CHOWN", "--cap-add", "SETUID", "--cap-add", "SETGID", "--cap-add", "KILL",
    "--security-opt", "no-new-privileges", "--memory", `${config.verificationMemoryMiB}m`,
    "--memory-swap", `${config.verificationMemoryMiB}m`, "--cpus", "1", "--pids-limit", "192",
    "--tmpfs", "/tmp:rw,exec,nosuid,nodev,size=512m", "--tmpfs", "/workspace:rw,exec,nosuid,nodev,size=512m,mode=0700",
    "--mount", `type=bind,source=${workspace},target=/source,readonly`,
    "--mount", `type=bind,source=${config.providersRoot},target=/providers,readonly`,
    "--mount", `type=bind,source=${installedRoot}/ops/local-release/verify.sh,target=/verify.sh,readonly`,
    "--tmpfs", "/results:rw,nosuid,nodev,size=8m,mode=0700"];
  if (name === "worker-tests") {
    // Unit fixtures create and clean child-owned private trees. The separate
    // runtime-boundary check exercises the production capability set.
    args.push("--tmpfs", "/opt/rockingest-tests:rw,nosuid,nodev,size=64m,mode=0755",
      "--cap-add", "DAC_OVERRIDE", "--cap-add", "FOWNER");
  }
  if (["build", "js-tests"].includes(name)) {
    args.push("--tmpfs", "/app/apps/web/node_modules/.vite-temp:rw,nosuid,nodev,size=32m,mode=0700",
      "--tmpfs", "/app/node_modules/.vite:rw,nosuid,nodev,size=32m,mode=0700");
  }
  const tools = {};
  if (name === "js-tests") {
    // Compose configuration validation needs the CLI, never a Docker socket.
    // Retain the exact reviewed host tool bytes in the verification evidence.
    for (const filename of ["/usr/bin/docker", "/usr/libexec/docker/cli-plugins/docker-compose"]) {
      await privateFile(filename);
      tools[filename] = sha256(await readFile(filename));
      args.push("--mount", `type=bind,source=${filename},target=${filename},readonly`);
    }
    args.push("--env", "DOCKER_HOST=unix:///run/unavailable-docker.sock");
  }
  if (protectedRoot) args.push("--mount", `type=bind,source=${protectedRoot},target=/protected,readonly`);
  if (triggers) args.push("--mount", `type=bind,source=${triggers},target=/triggers,readonly`);
  if (componentEvidence) args.push("--mount", "type=bind,source=" + componentEvidence.directory + ",target=/component-evidence,readonly");
  args.push("--entrypoint", "/bin/sleep", image, "infinity");
  try {
    const container = execute("docker", args, { timeout: 120000 });
    requireValue(/^[a-f0-9]{64}$/u.test(container), "verification container identity unavailable");
    const result = await checkedProcess(name, "docker", ["exec", container, "bash", "/verify.sh", name], logs);
    for (const [filename, digest] of Object.entries(tools)) {
      requireValue(sha256(await readFile(filename)) === digest, "verification tooling changed during the check");
    }
    if (Object.keys(tools).length) result.tools = tools;
    if (componentEvidence) result.componentEvidence = componentEvidence.evidence;
    if (name === "trigger-eval") {
      const report = execute("docker", ["exec", container, "cat", "/results/trigger-report.json"],
        { timeout: 30000, maxBuffer: 2 * 1024 * 1024 });
      result.details = JSON.parse(report);
    }
    return result;
  } finally {
    const observed = spawnSync("docker", ["inspect", containerName], { encoding: "utf8", timeout: 30000 });
    if (observed.status === 0) {
      const [container] = JSON.parse(observed.stdout);
      requireValue(container.Config.Labels["topomare.rockingest.check-owner"] === owner, "verification container owner changed");
      execute("docker", ["rm", "--force", container.Id], { timeout: 30000 });
    }
    if (componentEvidence) await rm(componentEvidence.parent, { recursive: true, force: true });
  }
}
export async function protectedCorpus(base, directory) {
  await mkdir(directory, { mode: 0o700, recursive: true });
  await mkdir(path.join(directory, "tests"), { mode: 0o700, recursive: true });
  for (const file of ["test_candidates.py", "test_parsers.py", "test_rendered_tables.py", "test_eval_parser.py",
    "test_ocr_regions.py", "test_topo_extraction.py", "test_topo_refinement_bounds.py", "test_map_extraction.py", "test_guidebook_observations.py",
    "test_visual_observations.py", "test_component_evaluation.py", "test_georeference.py", "test_pdf_objects.py",
    "test_evidence_pipeline.py", "test_topo_matching.py", "test_model_provenance.py", "test_release_component_staging.py", "test_retained_assets.py", "test_pdf_page_input.py", "test_large_pdf.py", "test_native_extraction.py"]) {
    // Older bases do not contain the extraction component test suites.
    if (!(await lstat(path.join(base, "workers/ingestion/tests", file)).catch(() => null))) continue;
    await copyFile(path.join(base, "workers/ingestion/tests", file), path.join(directory, "tests", file));
  }
  for (const name of ["fixtures", "generated"]) {
    const from = path.join(base, "workers/ingestion/evals", name);
    if (await lstat(from).catch(() => null)) await cp(from, path.join(directory, name), { recursive: true });
    else await mkdir(path.join(directory, name), { mode: 0o700, recursive: true });
  }
}
function releaseEnvironment(config, signer, workspace, output, verification, sourceBundle) {
  return { ...process.env, ROCKINGEST_LOCAL_REGISTRY: config.registry, ROCKINGEST_LOCAL_SIGNER: signer.principal,
    ROCKINGEST_BUILD_INPUTS: config.buildInputs, ROCKINGEST_BUILDER: config.builder,
    ROCKINGEST_SOURCE_BUNDLE_DIRECTORY: sourceBundle, ROCKINGEST_RELEASE_VERIFICATION: verification,
    TOPOMARE_PLATFORM_CONTRACT_COMMIT: git(path.join(config.providersRoot, "platform"), ["rev-parse", "HEAD"]),
    ROCKDB_CONTRACT_COMMIT: git(path.join(config.providersRoot, "rockdb"), ["rev-parse", "HEAD"]) };
}
async function buildRelease(context, commit, candidate) {
  const { config, profile, signer } = context;
  admission(profile, config.buildMemoryMiB);
  await mkdir(config.artifactsRoot, { recursive: true, mode: 0o700 });
  const attempt = path.join(config.artifactsRoot, `release-${candidate?.request.runId ?? commit}`);
  await mkdir(attempt, { recursive: true, mode: 0o700 });
  const retained = await lstat(path.join(attempt, "candidate-release.json")).catch(() => null);
  await writeJson(path.join(attempt, "capacity.json"), storageAdmission(config, profile, retained ? 0 : 12));
  if (retained) return loadBuilt(attempt);
  if (await lstat(path.join(attempt, "release.tar.gz")).catch(() => null)) {
    const inventory = validateLocalInventory(await readBoundedJson(path.join(attempt, "images/inventory.json")));
    const verificationBytes = await readFile(path.join(attempt, "verification.json"));
    requireValue(inventory.source.commit === commit && sha256(verificationBytes) === inventory.verificationSha256,
      "retained verification differs from the frozen release");
    const verification = validateVerification(JSON.parse(verificationBytes), inventory.source, { parser: Boolean(candidate) });
    return finishBuild(context, { attempt, inventory, verification, source: inventory.source, workspace: path.join(attempt, "source") });
  }
  const workspace = path.join(attempt, "source");
  const source = await lstat(workspace).catch(() => null)
    ? { commit: git(workspace, ["rev-parse", "HEAD"]), tree: git(workspace, ["rev-parse", "HEAD^{tree}"]) }
    : await checkout(config, commit, workspace);
  requireValue(source.commit === commit, "retained workspace differs from the requested source");
  const output = path.join(attempt, "images"), logs = path.join(attempt, "logs"), sourceBundle = path.join(attempt, "bundle-source");
  await mkdir(logs, { recursive: true }); await mkdir(sourceBundle, { recursive: true });
  git(workspace, ["update-ref", "refs/heads/main", commit]);
  git(workspace, ["bundle", "create", path.join(sourceBundle, "source.bundle"), "refs/heads/main"]);
  if (!(await lstat(path.join(output, "inventory.json")).catch(() => null))) {
    const image = await retainedAutomationImage({ workspace, commit, registry: config.registry, installedRoot });
    if (image) {
      const earlyLogs = path.join(attempt, "early-checks");
      await mkdir(earlyLogs, { recursive: true });
      const checks = [];
      for (const name of ["js-tests", "worker-tests"]) {
        await waitForAdmission(() => admission(profile, config.verificationMemoryMiB));
        const result = await checkContainer({ config, signer, image, workspace, protectedRoot: null,
          triggers: null, name, logs: earlyLogs });
        checks.push(result);
        await writeJson(path.join(earlyLogs, "result.json"), { source, image, checks });
        requireValue(result.ok, `early release check failed: ${name}; see ${path.join(earlyLogs, result.log)}`);
      }
    } else process.stderr.write("early release checks skipped: no compatible retained automation image\n");
  }
  const buildRequestFile = path.join(attempt, "build-request.json");
  const request = { schemaVersion: "rockingest.local-build-request.v1", source, purpose: "build-unverified-candidate" };
  const existingRequest = await readBoundedJson(buildRequestFile).catch(error => { if (error.code === "ENOENT") return null; throw error; });
  if (existingRequest) requireValue(canonicalJson(existingRequest) === canonicalJson(request), "retained build request changed");
  else await writeJson(buildRequestFile, request);
  const verificationFile = path.join(attempt, "verification.json");
  const verification = { schemaVersion: "rockingest.local-verification.v1", source, ok: true,
    checks: [], baseCommit: candidate?.request.baseCommit ?? commit,
    protectedBaseline: false, triggerFixed: !candidate };
  const environment = releaseEnvironment(config, signer, workspace, output, buildRequestFile, sourceBundle);
  const runScript = async (name, args) => {
    const result=await checkedProcess(name,"node",[path.join(workspace,"scripts",name),...args],logs,{cwd:workspace,env:environment,timeout:8*3600000});
    requireValue(result.ok,`release stage failed: ${name}; see ${path.join(logs,result.log)}`);
  };
  if (!(await lstat(path.join(output, "inventory.json")).catch(() => null))) {
    await runScript("build-production-release.mjs", ["--output", output]);
  }
  await runScript("publish-production-release.mjs", ["--inventory", path.join(output, "inventory.json"), "--receipts", path.join(attempt, "publication")]);
  let inventory = validateLocalInventory(JSON.parse(await readFile(path.join(output, "inventory.json"), "utf8")));
  const image = inventory.artifacts.find(a => a.role === "automation").reference;
  const baseline = path.join(attempt, "baseline");
  if (!(await lstat(baseline).catch(() => null))) await checkout(config, verification.baseCommit, baseline);
  const protectedRoot = path.join(attempt, "protected"); await protectedCorpus(baseline, protectedRoot);
  const common = { config, signer, image, workspace, protectedRoot, logs, triggers: candidate && path.join(candidate.staging, "fixtures") };
  if (candidate) {
    const before = await checkContainer({ ...common, workspace: baseline, name: "trigger-eval" });
    await copyFile(path.join(logs, "trigger-eval.log"), path.join(logs, "trigger-baseline.log"));
    const triggerFailures = before.details?.fixtures?.filter(fixture => fixture.partition !== "held_out" && fixture.ok === false) ?? [];
    requireValue(!before.ok && before.exitCode === 1 && before.details.ok === false && before.details.fixtureCount > 0 && triggerFailures.length > 0,
      "trigger fixture does not reproduce a parser failure on the tested base");
    delete before.details;
    verification.checks.push({ ...before, name: "trigger-baseline", ok: true, exitCode: 0,
      observedExitCode: 1, log: "trigger-baseline.log" });
    const after = await checkContainer({ ...common, name: "trigger-eval" });
    verification.triggerFixed = after.ok && after.details.ok === true && after.details.fixtureCount === candidate.request.fixtures.length;
    delete after.details;
    verification.checks.push(after);
  }
  for (const name of ["typecheck", "lint", "build", "js-tests", "worker-tests", "capture-tests", "provider-contracts", "protected-tests"]) {
    await waitForAdmission(() => admission(profile, config.verificationMemoryMiB));
    const selectedImage = name === "capture-tests" ? inventory.artifacts.find(a => a.role === "web-capture").reference : image;
    const result = await checkContainer({ ...common, image: selectedImage, name }); verification.checks.push(result);
    requireValue(result.ok, `local release check failed: ${name}; see ${path.join(logs, result.log)}`);
  }
  for (const name of ["database-roles", "database-secrets", "backup-restore", "browser-runtime", "codex-runtime-boundary", "upload-memory"]) {
    await waitForAdmission(() => admission(profile, config.verificationMemoryMiB));
    const result = await integrationCheck(name, inventory, logs, config); verification.checks.push(result);
    requireValue(result.ok, `local integration check failed: ${name}`);
  }
  for (const artifact of inventory.artifacts) {
    await waitForAdmission(() => admission(profile, 1024));
    const result = await scanImage(config, artifact, output, logs); verification.checks.push(result);
    requireValue(result.ok, `image vulnerability gate failed: ${artifact.role}`);
  }
  verification.protectedBaseline = true;
  requireValue(git(workspace, ["diff", "HEAD", "--"]) === "" && git(workspace, ["rev-parse", "HEAD^{tree}"]) === source.tree,
    "verification changed the candidate source");
  verification.ok = verification.triggerFixed && verification.checks.every(check => check.ok);
  validateVerification(verification, source, { parser: Boolean(candidate) });
  await writeJson(verificationFile, verification);
  await copyFile(verificationFile, path.join(output, "verification.json"));
  inventory.verificationSha256 = sha256(await readFile(verificationFile));
  await writeJson(path.join(output, "inventory.json"), inventory);
  return finishBuild(context, { attempt, source, inventory, verification, workspace });
}
async function finishBuild(context, built) {
  const { attempt, source, inventory, verification, workspace } = built;
  const { signer } = context;
  validateVerification(verification, source);
  const output = path.join(attempt, "images");
  const releaseArchive = path.join(attempt, "release.tar.gz");
  if (!(await lstat(releaseArchive).catch(() => null))) {
    const delivery = path.join(attempt, "delivery");
    if (await lstat(delivery).catch(() => null)) await rm(delivery, { recursive: true });
    execute("node", [path.join(workspace, "scripts/assemble-production-bundle.mjs"),
      "--inventory", path.join(output, "inventory.json"), "--receipts", path.join(attempt, "publication"),
      "--output", delivery, "--retained-local-signer", signer.principal], { cwd: workspace });
    execute("tar", ["--create", "--gzip", "--file", `${releaseArchive}.partial`, "--directory", delivery,
      ...(await readdir(delivery)).sort()]);
    await rename(`${releaseArchive}.partial`, releaseArchive);
  }
  await signBlob(path.join(output, "inventory.json"), path.join(attempt, "inventory.bundle"), signer);
  await signBlob(releaseArchive, path.join(attempt, "release.bundle"), signer);
  const envelope = path.join(attempt, "envelope.tar.gz");
  execute("tar", ["--create", "--gzip", "--file", `${envelope}.partial`, "--directory", attempt,
    "inventory.bundle", "release.bundle", "release.tar.gz"]);
  await rename(`${envelope}.partial`, envelope);
  await writeJson(path.join(attempt, "candidate-release.json"), { source,
    inventorySha256: sha256(await readFile(path.join(output, "inventory.json"))),
    envelopeSha256: sha256(await readFile(envelope)), verifiedAt: new Date().toISOString() });
  return { ...built, envelope };
}
async function loadBuilt(attempt) {
  const record = await readBoundedJson(path.join(attempt, "candidate-release.json"));
  const inventoryBytes = await readFile(path.join(attempt, "images/inventory.json"));
  const inventory = validateLocalInventory(JSON.parse(inventoryBytes));
  const envelope = path.join(attempt, "envelope.tar.gz");
  const verificationBytes = await readFile(path.join(attempt, "verification.json"));
  requireValue(sha256(inventoryBytes) === record.inventorySha256 && sha256(await readFile(envelope)) === record.envelopeSha256 &&
    sha256(verificationBytes) === inventory.verificationSha256, "retained signed release was altered");
  const verification = validateVerification(JSON.parse(verificationBytes), inventory.source);
  return { attempt, inventory, envelope, source: inventory.source, verification, workspace: path.join(attempt, "source") };
}
async function healthWindow() {
  const deadline = Date.now() + 120000;
  while (true) {
    const ready = spawnSync("curl", ["--fail", "--silent", "--max-time", "5", "http://127.0.0.1:3351/ready"]);
    if (ready.status === 0) break;
    requireValue(Date.now() < deadline, "core readiness did not arrive within two minutes");
    await delay(2000);
  }
  const ids = execute("docker", [...coreCompose, "ps", "-q", "database", "api", "web", "gateway"]).split("\n").filter(Boolean).sort();
  requireValue(ids.length === 4, "core health requires exactly four containers");
  const initial = JSON.parse(execute("docker", ["inspect", ...ids]));
  const started = Date.now();
  while (true) {
    execute("curl", ["--fail", "--silent", "--show-error", "--max-time", "10", "http://127.0.0.1:3351/ready"]);
    const current = JSON.parse(execute("docker", ["inspect", ...ids]));
    for (const container of current) {
      const before = initial.find(item => item.Id === container.Id);
      requireValue(before && container.State.Running && !container.State.OOMKilled &&
        (!container.State.Health || container.State.Health.Status === "healthy") &&
        container.RestartCount === before.RestartCount, "core container failed the continuous health gate");
    }
    const nowIds = execute("docker", [...coreCompose, "ps", "-q", "database", "api", "web", "gateway"]).split("\n").filter(Boolean).sort();
    requireValue(canonicalJson(ids) === canonicalJson(nowIds), "core containers changed during health verification");
    if (Date.now() - started >= 600000) break;
    await delay(10000);
  }
}
async function activate(context, built) {
  const { config, signer } = context;
  const activationFile = path.join(built.attempt, "activation.json");
  let state = await readBoundedJson(activationFile).catch(error => { if (error.code === "ENOENT") return null; throw error; });
  if (state?.status === "succeeded") {
    requireValue(JSON.parse(await readFile("/etc/topomare/enabled-release-set.json", "utf8")).services
      .find(service => service.name === "rockingest").source.commit === built.source.commit,
      "completed release is no longer active");
    return readBoundedJson(path.join(built.attempt, "deployment-receipt.json"));
  }
  requireValue(state?.status !== "rolled_back", "this release was rolled back");
  const currentReleaseFile = await realpath("/etc/topomare/enabled-release-set.json");
  if (state?.status === "prepared" && state.previousReleaseFile !== currentReleaseFile) {
    const [current, previous, oldTarget] = await Promise.all([
      readBoundedJson(currentReleaseFile), readBoundedJson(state.previousReleaseFile), readBoundedJson(state.releaseFile),
    ]);
    assertPreparedActivationRebase(current, previous, oldTarget, built.source.commit);
    const baseDigest = sha256(await readFile(currentReleaseFile)).slice(0, 16);
    state = { ...state, previousReleaseFile: currentReleaseFile,
      releaseFile: rebasedReleaseFile(built.attempt, baseDigest),
      supersededReleaseFile: state.releaseFile, rebasedAt: new Date().toISOString() };
    await writeJson(activationFile, state);
  }
  const priorFile = state?.previousReleaseFile ?? await realpath("/etc/topomare/enabled-release-set.json");
  const prior = await readBoundedJson(priorFile);
  let releaseFile = state?.releaseFile ?? path.join(built.attempt, "release-set.json");
  const existingRelease = await readBoundedJson(releaseFile).catch(error => {
    if (error.code === "ENOENT") return null;
    throw error;
  });
  if (existingRelease && canonicalJson(existingRelease.signing) !== canonicalJson(prior.signing)) {
    requireValue(state && ["prepared", "starting"].includes(state.status),
      "signed release changed the coordinated signing contract");
    assertPreparedActivationRebase(prior, prior, existingRelease, built.source.commit);
    const replacement = rebasedReleaseFile(built.attempt, sha256(await readFile(priorFile)).slice(0, 16));
    state = { ...state, releaseFile: replacement, supersededReleaseFile: releaseFile,
      signingContractRebasedAt: new Date().toISOString() };
    releaseFile = replacement;
    await writeJson(activationFile, state);
  }
  if (!(await lstat(releaseFile).catch(() => null))) {
    await mkdir(path.dirname(releaseFile), { recursive: true, mode: 0o700 });
    const release = structuredClone(prior);
    release.releaseSetId = `rockingest-local-${built.source.commit}`;
    release.createdAt = new Date().toISOString();
    const app = release.services.find(service => service.name === "rockingest");
    app.source.commit = built.source.commit; app.source.tree = built.source.tree;
    app.applicationInventorySchema = built.inventory.schemaVersion;
    app.applicationRuntime = applicationRuntimeForInventory(built.inventory);
    app.images = built.inventory.artifacts.map(artifact => ({ name: artifact.runtimeKey, reference: artifact.reference,
      digest: artifact.digest, platform: "linux/amd64" })).sort((a, b) => a.name.localeCompare(b.name));
    // The platform treats the complete signing object as coordinated host
    // policy. Keep it byte-for-byte equivalent and isolate rebased manifests
    // in separate directories so their conventional signature names cannot
    // collide.
    release.signing = coordinatedReleaseSigning(prior, signer);
    await writeJson(releaseFile, release);
  }
  state ??= { status: "prepared", previousReleaseFile: priorFile, releaseFile, startedAt: new Date().toISOString() };
  await writeJson(activationFile, state);
  const rollbackWaiver = validatedRollbackAdmissionWaiver(state, built.source.commit);
  const target = await readBoundedJson(releaseFile);
  const checkOwner = async () => assertActivationOwner(
    await readBoundedJson(await realpath("/etc/topomare/enabled-release-set.json")), prior, target);
  await checkOwner();
  // Give the restricted deployer a regular file for stdin. Node's synchronous
  // input pipe can report EPIPE after the deployer has successfully consumed a
  // larger envelope, which prevents the durable activation checkpoint from
  // advancing even though staging completed.
  execute("bash", ["-c", 'exec /usr/local/libexec/topomare-rockingest-restricted-deploy < "$1"',
    "rockingest-stage-local", built.envelope],
  { env: { ...process.env, SSH_ORIGINAL_COMMAND: "rockingest-stage-local" } });
  const localSource = path.join(config.sourcesRoot, "rockingest");
  // This is an authority-owned disposable staging checkout, never a retained snapshot.
  if (await lstat(localSource).catch(() => null)) await rm(localSource, { recursive: true });
  await checkout(config, built.source.commit, localSource);
  execute(releaseManager, ["stage", "--profile", profileFile, "--release", releaseFile, "--sources-root", config.sourcesRoot]);
  if (!rollbackWaiver) await stageRecovery(context, built.inventory, execute, signBlob);
  if (state.status === "prepared") {
    execute("/usr/local/libexec/topomare-rockingest-container-launcher", ["backup"]);
    // Rehearse the actual pre-deployment snapshot using the candidate's
    // verified recovery code before any application or migration changes.
    // Restic preserves application-owned directory permissions. Cleanup needs
    // write access to those scratch copies; immutable evidence stays read-only.
    if (!rollbackWaiver) {
      await stageRecovery(context, built.inventory, execute, signBlob);
      execute("docker", [...coreCompose, "--profile", "backup", "run", "--rm", "--no-deps",
        "--cap-add", "DAC_OVERRIDE", "--cap-add", "FOWNER", "-e", "BACKUP_MODE=restore-rehearsal", "backup"], {
        env: { ...process.env, ROCKINGEST_DATABASE_IMAGE: built.inventory.artifacts.find(item => item.role === "database").reference,
          ROCKINGEST_RELEASE_COMMIT: built.source.commit },
      });
      execute("python3", [path.join(installedRoot, "ops/local-release/artifact-recovery.py"), "backup", built.attempt]);
    } else {
      state.rollbackAdmissionWaiverConsumedAt = new Date().toISOString();
    }
    state.status = "starting"; await writeJson(activationFile, state);
  }
  const startedAt = state.startedAt;
  if (state.status !== "health_passed") {
  try {
    await checkOwner();
    execute(releaseManager, releaseManagerActivationArgs(releaseFile));
    execute("docker", [...coreCompose, "--profile", "migration", "run", "--rm", "migration"]);
    execute("docker", [...coreCompose, "--profile", "runtime-access", "run", "--rm", "runtime-access"]);
    execute("systemctl", ["reload", "topomare-rockingest.service"]);
    execute("/usr/local/libexec/topomare-host-portability/cli.mjs", ["verify-containers", "--profile", profileFile, "--service", "rockingest"]);
    await healthWindow();
    state.status = "health_passed";
    state.healthGateCompletedAt = new Date().toISOString();
    await writeJson(activationFile, state);
  } catch (error) {
    try {
      await checkOwner();
      execute(releaseManager, releaseManagerActivationArgs(priorFile));
      execute("systemctl", ["reload", "topomare-rockingest.service"]);
      await healthWindow();
      await writeJson(activationFile, { status: "rolled_back", previousReleaseFile: priorFile, releaseFile });
    } catch (rollbackError) {
      await writeJson(path.join(config.artifactsRoot, "PAUSED.json"), { reason: "rollback_failed", releaseFile, previousReleaseFile: priorFile });
      throw new AggregateError([error, rollbackError], "deployment and rollback failed; local releases paused");
    }
    throw error;
  }
  }
  requireValue(await checkOwner() === "target", "verified release is no longer active");
  try {
    const receipt = await readBoundedJson(path.join(built.attempt, "deployment-receipt.json"))
      .catch(error => { if (error.code === "ENOENT") return null; throw error; }) ?? { inventorySha256: sha256(await readFile(path.join(built.attempt, "images/inventory.json"))),
      sourceCommit: built.source.commit, parserVersion: (await readFile(path.join(built.workspace,
        "workers/ingestion/src/climbing_ingest_worker/parser_version.py"), "utf8")).match(/^DETERMINISTIC_PARSER_VERSION = "([^"]+)"/mu)?.[1],
      imageDigests: Object.fromEntries(built.inventory.artifacts.map(a => [a.runtimeKey, a.reference])),
      composeSha256: built.inventory.composeSha256, deployedAt: startedAt, healthGateCompletedAt: state.healthGateCompletedAt, status: "successful" };
    requireValue(receipt.parserVersion, "deployed parser version unavailable");
    await writeJson(path.join(built.attempt, "deployment-receipt.json"), receipt);
    await signBlob(path.join(built.attempt, "deployment-receipt.json"), path.join(built.attempt, "deployment-receipt.sig"), signer);
    const receiptSha256 = sha256(canonicalJson(receipt));
    database(`INSERT INTO deployment_receipts (release_inventory_sha256, source_commit, parser_version, image_digests_json,
        compose_sha256, deployed_at, health_gate_completed_at, status, receipt_sha256)
      SELECT ${parameter("inventory")}, ${parameter("commit")}, ${parameter("parser")}, ${parameter("images")}::jsonb,
        ${parameter("compose")}, ${parameter("started")}::timestamptz, ${parameter("completed")}::timestamptz, 'successful', ${parameter("receipt")}
      ON CONFLICT (receipt_sha256) DO NOTHING;
      UPDATE auto_patch_runs SET deployment_status='deployed', deployment_commit_sha=${parameter("commit")},
        deployment_receipt_id=(SELECT id FROM deployment_receipts WHERE receipt_sha256=${parameter("receipt")}),
        deployment_completed_at=now(), updated_at=now()
      WHERE status='merged' AND commit_sha=${parameter("commit")} AND deployment_status <> 'deployed';
      UPDATE parser_gap_clusters SET status='merged', updated_at=now() WHERE id IN
        (SELECT cluster_id FROM auto_patch_runs WHERE commit_sha=${parameter("commit")} AND deployment_status='deployed');`,
    { inventory: receipt.inventorySha256, commit: receipt.sourceCommit, parser: receipt.parserVersion,
      images: JSON.stringify(receipt.imageDigests), compose: receipt.composeSha256, started: startedAt,
      completed: receipt.healthGateCompletedAt, receipt: receiptSha256 });
    await writeJson(path.join(built.attempt, "deployment-receipt.json"), receipt);
    await signBlob(path.join(built.attempt, "deployment-receipt.json"), path.join(built.attempt, "deployment-receipt.sig"), signer);
    if (!rollbackWaiver) {
      execute("python3", [path.join(installedRoot, "ops/local-release/artifact-recovery.py"), "receipts", built.attempt]);
    }
    await writeJson(path.join(built.attempt, "activation.json"),
      { ...state, status: "succeeded", previousReleaseFile: priorFile, releaseFile, receiptSha256 });
    return receipt;
  } catch (error) {
    // The health gate succeeded. Retry persistence from its durable checkpoint;
    // a transient database failure must not undo an already healthy deployment.
    error.exitCode = 75;
    throw error;
  }
}
async function rollbackPromotion(context, job, save) {
  const { config } = context;
  assertRollbackHead(git(config.repository, ["rev-parse", "main"]), job.request.candidateCommit, job.revertCommit);
  const built = await loadBuilt(job.built.attempt);
  const activationFile = path.join(built.attempt, "activation.json");
  const activation = await readBoundedJson(activationFile).catch(error => { if (error.code === "ENOENT") return null; throw error; });
  if (activation && activation.status !== "rolled_back") {
    assertActivationOwner(await readBoundedJson(await realpath("/etc/topomare/enabled-release-set.json")),
      await readBoundedJson(activation.previousReleaseFile), await readBoundedJson(activation.releaseFile));
    execute(releaseManager, releaseManagerActivationArgs(activation.previousReleaseFile));
    execute("systemctl", ["reload", "topomare-rockingest.service"]);
    await healthWindow();
    await writeJson(activationFile, { ...activation, status: "rolled_back" });
  }
  if (!job.revertCommit) {
    requireValue(git(config.repository, ["rev-parse", "main"]) === job.request.candidateCommit,
      "rollback cannot overwrite a newer canonical commit");
    const baseTree = git(config.repository, ["rev-parse", `${job.request.baseCommit}^{tree}`]);
    const environment = { ...process.env, GIT_AUTHOR_NAME: "Rockingest release authority",
      GIT_AUTHOR_EMAIL: "rockingest-automation@invalid", GIT_COMMITTER_NAME: "Rockingest release authority",
      GIT_COMMITTER_EMAIL: "rockingest-automation@invalid", GIT_AUTHOR_DATE: job.createdAt, GIT_COMMITTER_DATE: job.createdAt };
    job.revertCommit = git(config.repository, ["commit-tree", baseTree, "-p", job.request.candidateCommit],
      { env: environment, input: `Revert parser release ${job.request.candidateCommit}\n` });
    await save(job);
  }
  const revert = await buildRelease(context, job.revertCommit);
  const head = git(config.repository, ["rev-parse", "main"]);
  if (head !== job.revertCommit) {
    requireValue(head === job.request.candidateCommit, "rollback base changed while verifying");
    git(config.repository, ["update-ref", "refs/heads/main", job.revertCommit, job.request.candidateCommit]);
  }
  await activate(context, revert);
  const report = { status: "succeeded", reason: job.error ?? "Rollback requested in Operations.",
    revertedCommit: job.request.candidateCommit, revertCommit: job.revertCommit, releaseId: path.basename(revert.attempt) };
  database(`UPDATE auto_patch_runs SET rollback_commit_sha=${parameter("commit")}, rollback_report_json=${parameter("report")}::jsonb,
    updated_at=now() WHERE id=${parameter("id")}::uuid;
    UPDATE auto_patch_runs SET status='rolled_back', deployment_status='failed', completed_at=now(), updated_at=now()
      WHERE id=${parameter("id")}::uuid AND deployment_status <> 'deployed';
    UPDATE parser_gap_clusters SET status='rejected', updated_at=now()
      WHERE id=(SELECT cluster_id FROM auto_patch_runs WHERE id=${parameter("id")}::uuid);`,
  { id: job.runId, commit: job.revertCommit, report: JSON.stringify(report) });
  if (job.rollbackId) database(`UPDATE parser_release_rollbacks SET status='succeeded', report_json=${parameter("report")}::jsonb,
    completed_at=now() WHERE id=${parameter("id")}::uuid;`, { id: job.rollbackId, report: JSON.stringify(report) });
}
async function consume(context) {
  const { config, profile } = context;
  await mkdir(config.artifactsRoot, { recursive: true, mode: 0o700 });
  requireValue(!(await lstat(path.join(config.artifactsRoot, "PAUSED.json")).catch(() => null)), "local releases are paused");
  if (database("SELECT COALESCE((SELECT value_json::text FROM runtime_settings WHERE key='automation.safeModeEnabled'),'false');") === "true") {
    return { status: "paused", reason: "automation_safe_mode" };
  }
  admission(profile, Math.max(config.buildMemoryMiB, config.verificationMemoryMiB));
  const activeFile = path.join(config.artifactsRoot, "active-promotion.json");
  let active = await readBoundedJson(activeFile).catch(error => { if (error.code === "ENOENT") return null; throw error; });
  let job;
  if (active) {
    requireValue(/^(?:promotion|rollback)-[a-f0-9-]{36}\.json$/u.test(active.journal), "invalid active promotion journal");
    job = await readBoundedJson(path.join(config.artifactsRoot, active.journal), 4 * 1024 * 1024);
  } else {
    const rollback = database(`SELECT row_to_json(candidate) FROM (
      SELECT id::text, patch_run_id::text FROM parser_release_rollbacks WHERE status IN ('queued','running')
      ORDER BY requested_at,id LIMIT 1) candidate;`);
    if (rollback) {
      const row = JSON.parse(rollback);
      let original;
      try {
        original = await readBoundedJson(path.join(config.artifactsRoot, `promotion-${row.patch_run_id}.json`), 4 * 1024 * 1024);
        requireValue(original.phase === "deployed", "rollback requires a completed local parser release");
        assertRollbackHead(git(config.repository, ["rev-parse", "main"]), original.request.candidateCommit);
        const activation = await readBoundedJson(path.join(original.built.attempt, "activation.json"));
        assertActivationOwner(await readBoundedJson(await realpath("/etc/topomare/enabled-release-set.json")),
          await readBoundedJson(activation.previousReleaseFile), await readBoundedJson(activation.releaseFile));
      } catch (error) {
        database(`UPDATE parser_release_rollbacks SET status='failed', report_json=${parameter("report")}::jsonb,
          completed_at=now() WHERE id=${parameter("id")}::uuid;`,
        { id: row.id, report: JSON.stringify({ status: "rejected", reason: error.message }) });
        return { status: "rollback_rejected", rollbackId: row.id, reason: error.message };
      }
      job = { ...original, phase: "rolling_back", rollbackId: row.id, createdAt: new Date().toISOString() };
      delete job.revertCommit;
      active = { journal: `rollback-${row.id}.json` };
      database(`UPDATE parser_release_rollbacks SET status='running' WHERE id=${parameter("id")}::uuid;`, { id: row.id });
    } else {
      const raw = database(`SELECT row_to_json(candidate) FROM (
        SELECT id::text, base_sha, commit_sha, candidate_tree, promotion_bundle_sha256, risk_level
        FROM auto_patch_runs WHERE status IN ('promotion_queued','promotion_verifying') ORDER BY created_at,id LIMIT 1
      ) candidate;`);
      if (!raw) return { status: "empty" };
      const row = JSON.parse(raw);
      const volume = execute("docker", ["volume", "inspect", "--format", "{{.Mountpoint}}", "topomare-rockingest-automation-work-v1"]);
      requireValue(path.isAbsolute(volume), "automation work volume unavailable");
      const directory = path.join(volume, "promotions", row.id);
      let request, changes, staging;
      try {
        requireValue(await realpath(directory) === directory && await realpath(path.join(directory, "fixtures")) === path.join(directory, "fixtures"),
          "promotion paths must be direct directories");
        request = validatePromotionRequest(await readBoundedJson(path.join(directory, "request.json"), 65536));
        requireValue(request.runId === row.id && request.baseCommit === row.base_sha && request.candidateCommit === row.commit_sha &&
          request.candidateTree === row.candidate_tree && request.bundleSha256 === row.promotion_bundle_sha256,
          "promotion request differs from the recorded parser run");
        staging = path.join(config.artifactsRoot, `promotion-input-${row.id}-${randomUUID()}`);
        changes = await importCandidate({ repository: config.repository, directory, request, staging });
      } catch (error) {
        database(`UPDATE auto_patch_runs SET status='failed', error_message=${parameter("reason")}, completed_at=now(), updated_at=now()
          WHERE id=${parameter("id")}::uuid;`, { id: row.id, reason: error.message });
        throw error;
      }
      job = { schemaVersion: "rockingest.promotion-journal.v1", phase: "queued", runId: row.id,
        request, changes, staging, riskLevel: row.risk_level, createdAt: new Date().toISOString() };
      active = { journal: `promotion-${row.id}.json` };
    }
    await writeJson(path.join(config.artifactsRoot, active.journal), job);
    await writeJson(activeFile, active);
  }
  const save = value => writeJson(path.join(config.artifactsRoot, active.journal), value);
  const result = await runPromotion(job, {
    save,
    head: async () => git(config.repository, ["rev-parse", "main"]),
    checkBase: async current => {
      assertCurrentBase(config.repository, current.request);
      const enabled = await readBoundedJson("/etc/topomare/enabled-release-set.json").catch(async error => {
        if (error.code !== "ELOOP") throw error;
        return readBoundedJson(await realpath("/etc/topomare/enabled-release-set.json"));
      });
      requireValue(enabled.services.find(service => service.name === "rockingest").source.commit === current.request.baseCommit,
        "canonical parser base is not the active verified release");
    },
    verify: async current => {
      requireValue(database(`UPDATE auto_patch_runs SET status='promotion_verifying', updated_at=now() WHERE id=${parameter("id")}::uuid
        AND status IN ('promotion_queued','promotion_verifying') RETURNING id::text;`, { id: current.runId }) === current.runId,
      "parser promotion was cancelled before verification");
      const built = await buildRelease(context, current.request.candidateCommit, current);
      return { attempt: built.attempt };
    },
    checkCancellation: async current => requireValue(database(`UPDATE auto_patch_runs SET status='promotion_committing', updated_at=now()
      WHERE id=${parameter("id")}::uuid AND commit_sha=${parameter("commit")} AND candidate_tree=${parameter("tree")}
        AND status IN ('promotion_verifying','promotion_committing') RETURNING id::text;`,
      { id: current.runId, commit: current.request.candidateCommit, tree: current.request.candidateTree }) === current.runId,
      "parser promotion was cancelled or its recorded source changed"),
    merge: async current => promoteVerifiedCandidate(config.repository, current.request, (await loadBuilt(current.built.attempt)).verification),
    recordMerged: async current => {
      const built = await loadBuilt(current.built.attempt);
      const recorded = database(`UPDATE auto_patch_runs SET status='merged', deployment_status='queued', deployment_commit_sha=commit_sha,
        deployment_requested_at=COALESCE(deployment_requested_at,now()), local_release_id=${parameter("release")},
        local_eligibility_json=${parameter("eligibility")}::jsonb, local_release_report_json=${parameter("report")}::jsonb, updated_at=now()
        WHERE id=${parameter("id")}::uuid AND commit_sha=${parameter("commit")} AND candidate_tree=${parameter("tree")}
          AND status IN ('promotion_committing','merged') AND deployment_status <> 'deployed' RETURNING id::text;`,
      { id: current.runId, commit: current.request.candidateCommit, tree: current.request.candidateTree, release: path.basename(built.attempt),
        eligibility: JSON.stringify({ status: "eligible", riskLevel: current.riskLevel, reason: "Independent local checks passed." }),
        report: JSON.stringify({ ...built.verification, diff: current.changes.diff, changedFiles: current.changes.files }) });
      requireValue(recorded === current.runId, "merged parser run changed before its receipt was recorded");
    },
    deploy: async current => activate(context, await loadBuilt(current.built.attempt)),
    rollback: async current => {
      try { await rollbackPromotion(context, current, save); }
      catch (error) {
        if (error.exitCode !== 75) await writeJson(path.join(config.artifactsRoot, "PAUSED.json"),
          { reason: "rollback_failed", runId: current.runId, error: error.message });
        throw error;
      }
    },
    reject: async (current, error) => {
      database(`UPDATE auto_patch_runs SET status=CASE WHEN status='cancelled' THEN 'cancelled' ELSE 'failed' END,
        error_message=${parameter("error")}, local_eligibility_json=${parameter("eligibility")}::jsonb, completed_at=now(), updated_at=now()
        WHERE id=${parameter("id")}::uuid AND deployment_status <> 'deployed';
        UPDATE parser_gap_clusters SET status=CASE WHEN ${parameter("stale")}='true' THEN 'eligible' ELSE 'rejected' END,
        updated_at=now() WHERE id=(SELECT cluster_id FROM auto_patch_runs WHERE id=${parameter("id")}::uuid);`,
      { id: current.runId, error: error.message, stale: String(error.message === "stale_parser_base"),
        eligibility: JSON.stringify({ status: "rejected", reason: error.message }) });
    },
  });
  if (["deployed", "rejected", "rolled_back"].includes(result.phase)) await rm(activeFile);
  return { status: result.phase, runId: result.runId, sourceCommit: result.revertCommit ?? result.request.candidateCommit };
}
export function parseAuthorityArguments(args) {
  const usage = "usage: launcher consume | build EXACT_COMMIT | release EXACT_COMMIT | stage-recovery | promote-retained-assets RUN_UUID PAGE_UUID";
  requireValue(Array.isArray(args) && args.every(value => typeof value === "string"), usage);
  const [action, first, second] = args;
  if (["consume", "stage-recovery"].includes(action) && args.length === 1) return { action };
  if (["build", "release"].includes(action) && args.length === 2 && COMMIT.test(first)) return { action, commit: first };
  const uuid = /^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/u;
  if (action === "promote-retained-assets" && args.length === 3 && uuid.test(first) && uuid.test(second)) {
    return { action, runId: first, pageId: second };
  }
  requireValue(false, usage);
}
async function main() {
  // Reject user inputs before reading configuration, invoking host admission,
  // or entering any release or maintenance path.
  const { action, commit, runId, pageId } = parseAuthorityArguments(process.argv.slice(2));
  const context = await configuration();
  return withMaintenance({directory:path.join(context.config.artifactsRoot,'maintenance'),intent:{action,...(commit?{commit}:{})},
    scheduler:{enabled:async()=>spawnSync('systemctl',['is-enabled','--quiet','topomare-heavy-work.timer']).status===0,
      start:async()=>execute('systemctl',['start','topomare-heavy-work.timer'])},
    recover:async()=>{
      const ids=execute('docker',['ps','-aq','--filter','label=topomare.rockingest.local-release=true','--filter','name=topomare-rockingest-release-check-']).split(/\s+/u).filter(Boolean);
      requireValue(ids.length<=20&&ids.every(id=>/^[a-f0-9]{12,64}$/u.test(id)),'interrupted verification container bounds');
      if(ids.length)execute('docker',['rm','--force',...ids],{timeout:60000});
    }},async()=>{
  if (action === "promote-retained-assets") {
    admission(context.profile, 1024);
    return promoteRetainedAssets({ config: context.config, profile: context.profile, signer: context.signer,
      runId, pageId, execute, signBlob });
  }
  if (action === "consume") return consume(context);
  if (action === "stage-recovery") {
    execute("/usr/local/libexec/topomare-host-portability/cli.mjs", ["verify-service", "--profile", profileFile, "--service", "rockingest"]);
    return stageRecovery(context, await readBoundedJson(await realpath(`${coreRoot}/inventory.json`)), execute, signBlob);
  }
  const built = await buildRelease(context, commit);
  if (action === "build") return { status: "verified", source: built.source, artifacts: built.attempt };
  return activate(context, built);
  });
}
if (process.argv[1] && await realpath(process.argv[1]) === fileURLToPath(import.meta.url)) {
  main().then(value => process.stdout.write(`${JSON.stringify(value)}\n`)).catch(error => {
    process.stderr.write(`${error.message}\n`); process.exitCode = error.exitCode ?? 1;
  });
}
