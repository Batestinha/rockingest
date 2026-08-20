import assert from "node:assert/strict";
import { readFile, readdir } from "node:fs/promises";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const productionDirectory = dirname(fileURLToPath(import.meta.url));
const repositoryRoot = resolve(productionDirectory, "../..");

const expectedImages = new Map([
  ["database", "ROCKINGEST_DATABASE_IMAGE"],
  ["migration", "ROCKINGEST_API_IMAGE"],
  ["runtime-access", "ROCKINGEST_API_IMAGE"],
  ["api", "ROCKINGEST_API_IMAGE"],
  ["web", "ROCKINGEST_WEB_IMAGE"],
  ["gateway", "ROCKINGEST_GATEWAY_IMAGE"],
  ["ingestion-worker", "ROCKINGEST_INGESTION_IMAGE"],
  ["web-capture", "ROCKINGEST_WEB_CAPTURE_IMAGE"],
  ["auto-patch", "ROCKINGEST_AUTOMATION_IMAGE"],
  ["codex-runtime-review", "ROCKINGEST_AUTOMATION_IMAGE"],
  ["codex-candidate-review", "ROCKINGEST_AUTOMATION_IMAGE"]
]);

const oneShotProfiles = new Map([
  ["migration", "migration"],
  ["runtime-access", "runtime-access"],
  ["auto-patch", "auto-patch"],
  ["codex-runtime-review", "codex-review"],
  ["codex-candidate-review", "codex-review"]
]);

const secretPathVariables = [
  "ROCKINGEST_BOOTSTRAP_PASSWORD_FILE",
  "ROCKINGEST_MIGRATOR_PASSWORD_FILE",
  "ROCKINGEST_RUNTIME_PASSWORD_FILE",
  "ROCKINGEST_MIGRATOR_DATABASE_URL_FILE",
  "ROCKINGEST_RUNTIME_DATABASE_URL_FILE",
  "ROCKINGEST_CODEX_AUTH_FILE"
];

const resourceVariables = [
  "ROCKINGEST_DATABASE_VOLUME",
  "ROCKINGEST_EVIDENCE_VOLUME",
  "ROCKINGEST_AUTOMATION_GIT_VOLUME",
  "ROCKINGEST_AUTOMATION_WORK_VOLUME",
  "ROCKINGEST_APP_NETWORK",
  "ROCKINGEST_DATABASE_NETWORK",
  "ROCKINGEST_PROVIDER_NETWORK",
  "ROCKINGEST_EDGE_NETWORK",
  "ROCKINGEST_CAPTURE_EGRESS_NETWORK",
  "ROCKINGEST_MODEL_EGRESS_NETWORK"
];

function fail(message) {
  throw new Error(message);
}

export function parseEnvironmentFile(text) {
  const values = new Map();
  for (const [index, rawLine] of text.split(/\r?\n/u).entries()) {
    const line = rawLine.trim();
    if (!line || line.startsWith("#")) continue;
    const separator = line.indexOf("=");
    assert(separator > 0, `invalid environment assignment on line ${index + 1}`);
    const key = line.slice(0, separator);
    const value = line.slice(separator + 1);
    assert(/^[A-Z][A-Z0-9_]*$/u.test(key), `invalid environment key on line ${index + 1}`);
    assert(!values.has(key), `duplicate environment key: ${key}`);
    values.set(key, value);
  }
  return values;
}

export function validateImageReference(value, label, allowPlaceholder = false) {
  const match = /^([a-z0-9.-]+(?::[0-9]+)?\/[a-z0-9._/-]+)@sha256:([a-f0-9]{64})$/u.exec(value);
  assert(match, `${label} must be registry/repository@sha256:<64 lowercase hex>`);
  assert(!match[1].includes("//"), `${label} has an invalid repository path`);
  if (!allowPlaceholder) {
    assert(!match[1].includes(".invalid"), `${label} uses a documentation-only registry`);
    assert(!/^(.)\1{63}$/u.test(match[2]), `${label} uses a placeholder digest`);
  }
}

function serviceBlocks(composeText) {
  const lines = composeText.split(/\r?\n/u);
  const servicesIndex = lines.findIndex((line) => line === "services:");
  assert(servicesIndex >= 0, "production Compose must contain services");
  const blocks = new Map();
  let current;
  for (let index = servicesIndex + 1; index < lines.length; index += 1) {
    const line = lines[index];
    if (/^[a-z]/u.test(line)) break;
    const heading = /^  ([a-z][a-z0-9-]*):$/u.exec(line);
    if (heading) {
      current = heading[1];
      blocks.set(current, []);
    } else if (current) {
      blocks.get(current).push(line);
    }
  }
  return new Map([...blocks].map(([name, linesForService]) => [name, linesForService.join("\n")]));
}

export function validateComposeText(composeText) {
  for (const [pattern, message] of [
    [/^\s*build:/mu, "build is forbidden"],
    [/^\s*develop:/mu, "develop is forbidden"],
    [/^\s*ports:/mu, "published host ports are forbidden"],
    [/^\s*privileged:\s*true\s*$/mu, "privileged containers are forbidden"],
    [/^\s*(?:network_mode|pid|ipc):\s*host\s*$/mu, "host namespaces are forbidden"],
    [/docker\.sock|host\.docker\.internal|host-gateway|\.\/|\.\.\//u,
      "host sockets, aliases, relative paths, and source mounts are forbidden"],
    [/^\s*type:\s*bind\s*$/mu, "bind mounts are forbidden outside Compose secrets"],
    [/node_modules|PYTHONPATH|\/home\/sidecar|\/workspace|\/src(?:\/|\s|$)/u,
      "source trees and host runtime paths are forbidden"],
    [/^\s*DATABASE_URL\s*:/mu, "database URLs must be mounted as secret files"]
  ]) {
    assert(!pattern.test(composeText), message);
  }

  const blocks = serviceBlocks(composeText);
  assert.deepEqual(new Set(blocks.keys()), new Set(expectedImages.keys()),
    "production Compose service set must be exact");
  for (const [service, imageVariable] of expectedImages) {
    const block = blocks.get(service) ?? fail(`missing service ${service}`);
    assert(block.includes(`image: \"\${${imageVariable}:?`), `${service} must use ${imageVariable}`);
    assert(/\bpull_policy: never\b/u.test(block) || block.includes("<<: *hardened"),
      `${service} must refuse pulls`);
    assert(block.includes("security_opt: [no-new-privileges:true]") || block.includes("<<: *hardened"),
      `${service} must disable privilege escalation`);
    assert(/\bpids_limit:\s*[1-9][0-9]*\b/u.test(block), `${service} needs a PID limit`);
    assert(/\bmem_limit:\s*[^\s]+/u.test(block), `${service} needs a memory limit`);
    assert(/\bcpus:\s*[0-9.]+/u.test(block), `${service} needs a CPU limit`);
    const expectedProfile = oneShotProfiles.get(service);
    if (expectedProfile) {
      assert(block.includes(`profiles: [${expectedProfile}]`), `${service} profile must be exact`);
    } else {
      assert(!block.includes("profiles:"), `${service} must be steady-state`);
    }
  }
  for (const service of ["api", "web", "gateway", "ingestion-worker", "web-capture"]) {
    const block = blocks.get(service);
    assert(block?.includes('user: "10001:10001"'), `${service} must run as the Rockingest non-root UID`);
  }
  assert(/^\s+PLATFORM_API_ORIGIN:/mu.test(blocks.get("api") ?? ""), "API must wire Platform separately");
  assert(/^\s+ROCKDB_API_ORIGIN:/mu.test(blocks.get("api") ?? ""), "API must wire RockDB separately");
  assert(blocks.get("web-capture")?.includes("capture-egress"), "web capture needs restricted egress");
  assert(!blocks.get("ingestion-worker")?.includes("capture-egress"), "parser worker must not have web egress");
  return blocks;
}

function exactHttpsOrigin(value, label) {
  let parsed;
  try {
    parsed = new URL(value);
  } catch {
    fail(`${label} must be an exact HTTPS origin`);
  }
  assert(parsed.protocol === "https:" && parsed.origin === value && !parsed.username && !parsed.password,
    `${label} must be an exact credential-free HTTPS origin`);
}

export function validateReleaseEnvironment(environment, composeText, allowPlaceholder = false) {
  const required = new Set(
    [...composeText.matchAll(/\$\{([A-Z][A-Z0-9_]*):\?[^}]+\}/gu)].map((match) => match[1])
  );
  for (const key of required) {
    assert(environment.get(key), `release environment is missing ${key}`);
  }
  const imageValues = [];
  for (const imageVariable of new Set(expectedImages.values())) {
    const imageValue = environment.get(imageVariable);
    validateImageReference(imageValue, imageVariable, allowPlaceholder);
    imageValues.push(imageValue);
  }
  assert(new Set(imageValues).size === imageValues.length,
    "database, API, web, gateway, ingestion, capture, and automation images must be distinct");
  const secretPaths = secretPathVariables.map((key) => {
    const value = environment.get(key) ?? "";
    assert(value.startsWith("/") && !value.includes("/../") && !value.endsWith("/.."),
      `${key} must be a non-traversing absolute path`);
    return value;
  });
  assert(new Set(secretPaths).size === secretPaths.length, "secret files must be pairwise distinct");
  const resources = resourceVariables.map((key) => {
    const value = environment.get(key) ?? "";
    assert(/^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$/u.test(value), `${key} must be one exact resource name`);
    return value;
  });
  assert(new Set(resources).size === resources.length, "networks and volumes must be pairwise distinct");
  exactHttpsOrigin(environment.get("ROCKINGEST_PLATFORM_API_ORIGIN"), "ROCKINGEST_PLATFORM_API_ORIGIN");
  exactHttpsOrigin(environment.get("ROCKINGEST_ROCKDB_API_ORIGIN"), "ROCKINGEST_ROCKDB_API_ORIGIN");
  assert(environment.get("ROCKINGEST_PLATFORM_API_ORIGIN") !== environment.get("ROCKINGEST_ROCKDB_API_ORIGIN"),
    "Platform and RockDB origins must be distinct");
  assert(/Rockingest/i.test(environment.get("ROCKINGEST_WEB_CAPTURE_USER_AGENT") ?? ""),
    "web capture user agent must identify Rockingest");
}

async function validateRepositoryBoundary() {
  const [publication, migration, sourceDockerfiles] = await Promise.all([
    readFile(resolve(repositoryRoot, "apps/api/src/rockdbProposalContract.ts"), "utf8"),
    readFile(resolve(repositoryRoot, "db/migrations/024_retire_local_catalog_ownership.sql"), "utf8"),
    readdir(resolve(repositoryRoot, "ops/images"))
  ]);
  assert(publication.includes('ROCKDB_CATALOG_PROPOSALS_V1_PATH = "/v1/catalog/proposals"'),
    "RockDB v1 proposal route is not pinned");
  assert(publication.includes('sourceSystem: z.literal("CLIMBING_INGEST")'),
    "RockDB compatibility source identifier drifted");
  for (const table of ["areas", "crags", "sectors", "walls", "routes", "pitches", "topo_images"] ) {
    assert(migration.includes(`DROP TABLE IF EXISTS ${table}`), `legacy Catalog table ${table} is not retired`);
  }
  assert(sourceDockerfiles.includes("Dockerfile.database") && sourceDockerfiles.includes("Dockerfile.gateway"),
    "production-owned database/gateway build definitions are missing");
}

export async function validateProduction(input = {}) {
  const composeText = await readFile(resolve(productionDirectory, "compose.yaml"), "utf8");
  validateComposeText(composeText);
  if (input.environmentPath) {
    const environmentPath = input.environmentPath instanceof URL
      ? input.environmentPath
      : resolve(input.environmentPath);
    const environment = parseEnvironmentFile(await readFile(environmentPath, "utf8"));
    validateReleaseEnvironment(environment, composeText, input.allowDocumentationPlaceholders);
  }
  await validateRepositoryBoundary();
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const args = process.argv.slice(2);
  const allowDocumentationPlaceholders = args.includes("--allow-documentation-placeholders");
  const environmentPath = args.find((value) => !value.startsWith("--"));
  await validateProduction({ environmentPath, allowDocumentationPlaceholders });
  process.stdout.write("Rockingest production contract is valid.\n");
}
