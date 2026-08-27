#!/usr/bin/env node

import { lstat, readFile } from "node:fs/promises";
import { isAbsolute, resolve } from "node:path";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";

export const schemaVersion = "topomare.deployment-validation.v1";
const productionDirectory = fileURLToPath(new URL(".", import.meta.url));
const composePath = resolve(productionDirectory, "compose.yaml");
const steadyServices = ["database", "api", "web", "gateway", "ingestion-worker", "web-capture"];
const profileServices = new Map([
  ["migration", "migration"],
  ["runtime-access", "runtime-access"],
  ["auto-patch", "auto-patch"],
  ["codex-runtime-review", "codex-review"],
  ["codex-candidate-review", "codex-review"],
]);
const allServices = [...steadyServices, ...profileServices.keys()];
const coreImageKeys = [
  "ROCKINGEST_DATABASE_IMAGE",
  "ROCKINGEST_API_IMAGE",
  "ROCKINGEST_WEB_IMAGE",
  "ROCKINGEST_GATEWAY_IMAGE",
  "ROCKINGEST_INGESTION_IMAGE",
  "ROCKINGEST_WEB_CAPTURE_IMAGE",
];
const imageKeys = [...coreImageKeys, "ROCKINGEST_AUTOMATION_IMAGE"];
const secretFileOwners = new Map([
  ["ROCKINGEST_BOOTSTRAP_PASSWORD_FILE", 999],
  ["ROCKINGEST_MIGRATOR_PASSWORD_FILE", 999],
  ["ROCKINGEST_RUNTIME_PASSWORD_FILE", 999],
  ["ROCKINGEST_MIGRATOR_DATABASE_URL_FILE", 10001],
  ["ROCKINGEST_RUNTIME_DATABASE_URL_FILE", 10001],
]);
const secretPathKeys = [...secretFileOwners.keys(), "ROCKINGEST_CODEX_AUTH_FILE"];
const resourceKeys = [
  "ROCKINGEST_DATABASE_VOLUME", "ROCKINGEST_EVIDENCE_VOLUME",
  "ROCKINGEST_AUTOMATION_GIT_VOLUME", "ROCKINGEST_AUTOMATION_WORK_VOLUME",
  "ROCKINGEST_APP_NETWORK", "ROCKINGEST_DATABASE_NETWORK", "ROCKINGEST_PROVIDER_NETWORK",
  "ROCKINGEST_EDGE_NETWORK", "ROCKINGEST_CAPTURE_EGRESS_NETWORK", "ROCKINGEST_MODEL_EGRESS_NETWORK",
];

function invariant(condition, code) {
  if (!condition) throw new Error(code);
}

export function parseEnvironment(text) {
  const environment = new Map();
  for (const [index, line] of text.split(/\n/u).entries()) {
    if (line === "" || line.startsWith("#")) continue;
    const separator = line.indexOf("=");
    invariant(separator > 0, `environment_line_invalid:${index + 1}`);
    const key = line.slice(0, separator);
    const value = line.slice(separator + 1);
    invariant(/^[A-Z][A-Z0-9_]*$/u.test(key), `environment_key_invalid:${index + 1}`);
    invariant(!environment.has(key), `environment_key_duplicate:${key}`);
    invariant(value.length > 0 && value === value.trim(), `environment_value_invalid:${key}`);
    environment.set(key, value);
  }
  return environment;
}

function requireEnvironment(environment, key) {
  const value = environment.get(key);
  invariant(value !== undefined && value.length > 0, `environment_missing:${key}`);
  return value;
}

export function validateImageReference(value, key, allowExample = false) {
  invariant(typeof value === "string", `image_missing:${key}`);
  const match = /^([^\s@]+)@sha256:([a-f0-9]{64})$/u.exec(value);
  invariant(match !== null && !match[1].includes(":"), `image_not_digest_pinned:${key}`);
  invariant(allowExample || !match[1].includes(".invalid"), `image_documentation_only:${key}`);
  return value;
}

export function validateReleaseEnvironment(environment, { allowExample = false } = {}) {
  for (const key of imageKeys) validateImageReference(requireEnvironment(environment, key), key, allowExample);
  invariant(requireEnvironment(environment, "ROCKINGEST_PROVIDER_NETWORK") === "topomare-providers-v1",
    "provider_network_invalid");
  invariant(requireEnvironment(environment, "ROCKINGEST_PLATFORM_API_ORIGIN") ===
    "http://platform-api:3200", "platform_provider_origin_invalid");
  invariant(requireEnvironment(environment, "ROCKINGEST_ROCKDB_API_ORIGIN") ===
    "http://rockdb-api:3200", "rockdb_provider_origin_invalid");
  invariant(requireEnvironment(environment, "ROCKINGEST_GATEWAY_LOOPBACK_PORT") === "3350",
    "gateway_loopback_port_invalid");
  const timeout = Number(requireEnvironment(environment, "ROCKINGEST_PROVIDER_TIMEOUT_MS"));
  invariant(Number.isInteger(timeout) && timeout >= 500 && timeout <= 30000,
    "provider_timeout_invalid");
  invariant(requireEnvironment(environment, "ROCKINGEST_WEB_CAPTURE_USER_AGENT").includes("Rockingest"),
    "capture_user_agent_invalid");
  const paths = [];
  for (const key of secretPathKeys) {
    const path = requireEnvironment(environment, key);
    invariant(isAbsolute(path) && !path.includes("/../"), `secret_path_invalid:${key}`);
    paths.push(path);
  }
  invariant(new Set(paths).size === paths.length, "secret_paths_not_distinct");
  const resources = resourceKeys.map((key) => requireEnvironment(environment, key));
  invariant(new Set(resources).size === resources.length, "resource_names_not_distinct");
}

function serviceNetworks(service) {
  if (Array.isArray(service.networks)) return service.networks;
  return Object.keys(service.networks ?? {});
}

export function validateRenderedCompose(model, environment, { allowExample = false } = {}) {
  invariant(model?.name === "rockingest", "compose_project_invalid");
  invariant(JSON.stringify(Object.keys(model.services ?? {}).sort()) ===
    JSON.stringify([...allServices].sort()), "compose_service_set_invalid");
  for (const serviceName of allServices) {
    const service = model.services?.[serviceName];
    invariant(service !== undefined, `compose_service_missing:${serviceName}`);
    invariant(service.build === undefined, `compose_build_forbidden:${serviceName}`);
    validateImageReference(service.image, `${serviceName}.image`, allowExample);
    invariant(service.privileged !== true, `compose_privileged:${serviceName}`);
    if (serviceName !== "database") {
      invariant(service.read_only === true, `compose_writable_root:${serviceName}`);
      invariant((service.cap_drop ?? []).includes("ALL"), `compose_capabilities:${serviceName}`);
    }
    invariant((service.security_opt ?? []).includes("no-new-privileges:true"),
      `compose_security_option:${serviceName}`);
    for (const mount of service.volumes ?? []) {
      const source = typeof mount === "string" ? mount : String(mount.source ?? "");
      invariant(!source.includes("docker.sock"), `compose_docker_socket:${serviceName}`);
      invariant(typeof mount !== "object" || mount.type !== "bind", `compose_source_bind:${serviceName}`);
    }
    const expectedProfile = profileServices.get(serviceName);
    if (expectedProfile) {
      invariant(JSON.stringify(service.profiles) === JSON.stringify([expectedProfile]),
        `compose_profile_invalid:${serviceName}`);
    } else invariant(service.profiles === undefined, `compose_steady_profiled:${serviceName}`);
  }
  const expectedNetworks = new Map([
    ["database", ["database"]],
    ["migration", ["database"]],
    ["runtime-access", ["database"]],
    ["api", ["app", "database", "providers"]],
    ["web", ["app"]],
    ["gateway", ["app", "edge"]],
    ["ingestion-worker", ["app", "database"]],
    ["web-capture", ["capture-egress", "database"]],
    ["auto-patch", ["database", "model-egress"]],
    ["codex-runtime-review", ["database", "model-egress"]],
    ["codex-candidate-review", ["database", "model-egress"]],
  ]);
  for (const [serviceName, expected] of expectedNetworks) {
    invariant(JSON.stringify(serviceNetworks(model.services[serviceName]).sort()) ===
      JSON.stringify([...expected].sort()), `service_networks_invalid:${serviceName}`);
  }
  invariant(model.networks?.providers?.external === true &&
    model.networks?.["capture-egress"]?.external === true &&
    model.networks?.["model-egress"]?.external === true, "external_network_boundary_invalid");
  invariant(model.volumes?.database_data?.external === true &&
    model.volumes?.immutable_evidence?.external === true &&
    model.volumes?.automation_git?.external === true &&
    model.volumes?.automation_work?.external === true, "durable_volumes_not_external");
  for (const serviceName of steadyServices) {
    invariant(!(model.services[serviceName].secrets ?? []).some((secret) =>
      (typeof secret === "string" ? secret : secret.source) === "codex_auth"),
    `core_service_automation_secret:${serviceName}`);
  }
  for (const [serviceName, service] of Object.entries(model.services)) {
    const ports = service.ports ?? [];
    if (serviceName === "gateway") {
      invariant(ports.length === 1 && ports[0].host_ip === "127.0.0.1" &&
        String(ports[0].published) === "3350", "gateway_publication_invalid");
    } else invariant(ports.length === 0, `private_service_published:${serviceName}`);
  }
  validateReleaseEnvironment(environment, { allowExample });
}

function command(commandName, arguments_, options = {}) {
  const result = spawnSync(commandName, arguments_, { encoding: "utf8", ...options });
  invariant(result.status === 0, `command_failed:${commandName}:${(result.stderr || "").trim()}`);
  return result.stdout;
}

export function renderCompose(environmentPath) {
  return JSON.parse(command("docker", ["compose", "--env-file", environmentPath,
    "--file", composePath, "--profile", "migration", "--profile", "runtime-access",
    "--profile", "codex-review", "--profile", "auto-patch",
    "config", "--format", "json"]));
}

async function validateSecretFiles(environment) {
  for (const [key, owner] of secretFileOwners) {
    const metadata = await lstat(requireEnvironment(environment, key));
    invariant(metadata.isFile() && !metadata.isSymbolicLink(), `secret_file_invalid:${key}`);
    invariant((metadata.mode & 0o777) === 0o400, `secret_mode_invalid:${key}`);
    invariant(metadata.uid === owner, `secret_owner_invalid:${key}`);
    invariant(metadata.size > 0 && metadata.size <= 4096, `secret_size_invalid:${key}`);
  }
}

function validateLocalImages(environment) {
  for (const key of coreImageKeys) {
    const reference = requireEnvironment(environment, key);
    const digests = JSON.parse(command("docker", ["image", "inspect", reference,
      "--format", "{{json .RepoDigests}}"]));
    invariant(Array.isArray(digests) && digests.includes(reference), `image_not_local_by_digest:${key}`);
  }
}

function parseComposePs(output) {
  const trimmed = output.trim();
  if (trimmed.startsWith("[")) return JSON.parse(trimmed);
  return trimmed === "" ? [] : trimmed.split("\n").map((line) => JSON.parse(line));
}

async function runLive(environmentPath, environment) {
  const containers = parseComposePs(command("docker", ["compose", "--env-file", environmentPath,
    "--file", composePath, "ps", "--format", "json"]));
  for (const service of steadyServices) {
    const container = containers.find((entry) => entry.Service === service);
    invariant(container?.State === "running", `container_not_running:${service}`);
    invariant(!container.Health || container.Health === "healthy", `container_unhealthy:${service}`);
  }
  const response = await fetch("http://127.0.0.1:3350/", { signal: AbortSignal.timeout(5000) });
  invariant(response.status < 500, "gateway_loopback_failed");
  const providerProbe = [
    "const origins=['http://platform-api:3200','http://rockdb-api:3200'];",
    "for(const origin of origins){const r=await fetch(origin+'/health/ready');if(r.status>=500)process.exit(1)}",
  ].join("");
  command("docker", ["compose", "--env-file", environmentPath, "--file", composePath,
    "exec", "--no-TTY", "api", "node", "--input-type=module", "--eval", providerProbe]);
  validateLocalImages(environment);
}

function parseArguments(arguments_) {
  const mode = arguments_[0];
  invariant(mode === "release" || mode === "live", "usage");
  let environmentPath;
  let allowExample = false;
  for (let index = 1; index < arguments_.length; index += 1) {
    if (arguments_[index] === "--env") environmentPath = arguments_[++index];
    else if (arguments_[index] === "--allow-example") allowExample = true;
    else throw new Error("usage");
  }
  invariant(environmentPath !== undefined && isAbsolute(environmentPath), "environment_path_invalid");
  invariant(!allowExample || mode === "release", "example_live_forbidden");
  return { mode, environmentPath, allowExample };
}

export async function validateDeployment({ mode, environmentPath, allowExample = false }) {
  const environment = parseEnvironment(await readFile(environmentPath, "utf8"));
  validateRenderedCompose(renderCompose(environmentPath), environment, { allowExample });
  if (!allowExample) {
    await validateSecretFiles(environment);
    validateLocalImages(environment);
  }
  if (mode === "live") await runLive(environmentPath, environment);
  return {
    schemaVersion,
    repository: "rockingest",
    mode,
    status: "passed",
    checks: mode === "live"
      ? ["release_configuration", "secret_files", "local_images", "containers", "provider_connectivity"]
      : ["release_configuration", ...(allowExample ? [] : ["secret_files", "local_images"])],
    checkedAt: new Date().toISOString(),
  };
}

async function main() {
  let result;
  try { result = await validateDeployment(parseArguments(process.argv.slice(2))); }
  catch (error) {
    result = {
      schemaVersion,
      repository: "rockingest",
      mode: process.argv[2] ?? "unknown",
      status: "failed",
      checks: [],
      failureCode: error instanceof Error ? error.message.split("\n", 1)[0] : "validation_failed",
      checkedAt: new Date().toISOString(),
    };
    process.exitCode = 1;
  }
  process.stdout.write(`${JSON.stringify(result)}\n`);
}

if (process.argv[1] && fileURLToPath(import.meta.url) === resolve(process.argv[1])) await main();
