#!/usr/bin/env node

import { lstat, readFile } from "node:fs/promises";
import { isAbsolute, resolve } from "node:path";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { createHash, createPrivateKey, createPublicKey } from "node:crypto";

export const schemaVersion = "topomare.deployment-validation.v2";
const productionDirectory = fileURLToPath(new URL(".", import.meta.url));
const composePath = resolve(productionDirectory, "compose.yaml");
const steadyServices = [
  "database", "api", "model-budget-proxy", "web", "gateway", "ingestion-worker", "web-capture"
];
const profileServices = new Map([
  ["migration", "migration"],
  ["runtime-access", "runtime-access"],
  ["auto-patch", "auto-patch"],
  ["codex-runtime-review", "codex-review"],
  ["codex-candidate-review", "codex-review"],
  ["backup", "backup"],
]);
const allServices = [...steadyServices, ...profileServices.keys()];
const exactTmpfs = new Map([
  ["migration", "/tmp:rw,noexec,nosuid,nodev,size=32m,uid=10001,gid=10001,mode=0700"],
  ["runtime-access", "/tmp:rw,noexec,nosuid,nodev,size=32m,uid=10001,gid=10001,mode=0700"],
  ["api", "/tmp:rw,noexec,nosuid,nodev,size=64m,uid=10001,gid=10001,mode=0700"],
  ["model-budget-proxy", "/tmp:rw,noexec,nosuid,nodev,size=32m,uid=10001,gid=10001,mode=0700"],
  ["web", "/tmp:rw,noexec,nosuid,nodev,size=32m,uid=10001,gid=10001,mode=0700"],
  ["gateway", "/tmp:rw,noexec,nosuid,nodev,size=32m,uid=10001,gid=10001,mode=0700"],
  ["ingestion-worker", "/tmp:rw,noexec,nosuid,nodev,size=512m,uid=10001,gid=10001,mode=0700"],
  ["web-capture", "/tmp:rw,noexec,nosuid,nodev,size=128m,uid=10001,gid=10001,mode=0700"],
  ["auto-patch", "/tmp:rw,noexec,nosuid,nodev,size=512m,mode=0700"],
  ["codex-runtime-review", "/tmp:rw,noexec,nosuid,nodev,size=256m,mode=0700"],
  ["codex-candidate-review", "/tmp:rw,noexec,nosuid,nodev,size=256m,mode=0700"],
  ["backup", "/tmp:rw,noexec,nosuid,nodev,size=128m,mode=0700"],
]);
const imageKeys = [
  "ROCKINGEST_DATABASE_IMAGE",
  "ROCKINGEST_API_IMAGE",
  "ROCKINGEST_WEB_IMAGE",
  "ROCKINGEST_GATEWAY_IMAGE",
  "ROCKINGEST_INGESTION_IMAGE",
  "ROCKINGEST_WEB_CAPTURE_IMAGE",
  "ROCKINGEST_AUTOMATION_IMAGE",
];
const secretPathKeys = [
  "ROCKINGEST_BOOTSTRAP_PASSWORD_FILE",
  "ROCKINGEST_MIGRATOR_PASSWORD_FILE",
  "ROCKINGEST_RUNTIME_PASSWORD_FILE",
  "ROCKINGEST_BACKUP_PASSWORD_FILE",
  "ROCKINGEST_API_PASSWORD_FILE",
  "ROCKINGEST_MODEL_PROXY_PASSWORD_FILE",
  "ROCKINGEST_MIGRATOR_DATABASE_URL_FILE",
  "ROCKINGEST_RUNTIME_DATABASE_URL_FILE",
  "ROCKINGEST_API_DATABASE_URL_FILE",
  "ROCKINGEST_MODEL_PROXY_DATABASE_URL_FILE",
  "ROCKINGEST_BACKUP_DATABASE_URL_FILE",
  "ROCKINGEST_MODEL_CREDENTIAL_PUBLIC_KEY_FILE",
  "ROCKINGEST_MODEL_CREDENTIAL_PRIVATE_KEY_FILE",
  "ROCKINGEST_MODEL_PROXY_CONTROL_TOKEN_FILE",
  "ROCKINGEST_MODEL_PROXY_CLIENT_TOKEN_FILE",
  "ROCKINGEST_INTERNAL_MUTATION_TOKEN_FILE",
  "ROCKINGEST_OPENAI_API_KEY_FILE",
  "ROCKINGEST_GITHUB_AUTOMATION_PAT_FILE",
  "ROCKINGEST_RESTIC_PASSWORD_FILE",
  "ROCKINGEST_RESTORE_COMPUTE_SSH_PRIVATE_KEY_FILE",
  "ROCKINGEST_RESTORE_COMPUTE_SSH_KNOWN_HOSTS_FILE",
  "ROCKINGEST_RESTORE_COMPUTE_REGISTRY_CONFIG_FILE",
];
const serviceReadableSecretPathKeys = new Set([
  "ROCKINGEST_MIGRATOR_DATABASE_URL_FILE",
  "ROCKINGEST_RUNTIME_DATABASE_URL_FILE",
  "ROCKINGEST_API_DATABASE_URL_FILE",
  "ROCKINGEST_MODEL_PROXY_DATABASE_URL_FILE",
  "ROCKINGEST_MODEL_CREDENTIAL_PUBLIC_KEY_FILE",
  "ROCKINGEST_MODEL_CREDENTIAL_PRIVATE_KEY_FILE",
  "ROCKINGEST_MODEL_PROXY_CONTROL_TOKEN_FILE",
  "ROCKINGEST_MODEL_PROXY_CLIENT_TOKEN_FILE",
  "ROCKINGEST_INTERNAL_MUTATION_TOKEN_FILE",
]);
const resourceKeys = [
  "ROCKINGEST_DATABASE_VOLUME", "ROCKINGEST_EVIDENCE_VOLUME",
  "ROCKINGEST_AUTOMATION_GIT_VOLUME", "ROCKINGEST_AUTOMATION_WORK_VOLUME",
  "ROCKINGEST_APP_NETWORK", "ROCKINGEST_DATABASE_NETWORK", "ROCKINGEST_PROVIDER_NETWORK",
  "ROCKINGEST_EDGE_NETWORK", "ROCKINGEST_CAPTURE_EGRESS_NETWORK", "ROCKINGEST_MODEL_EGRESS_NETWORK",
  "ROCKINGEST_MODEL_CLIENT_NETWORK", "ROCKINGEST_GITHUB_EGRESS_NETWORK",
  "ROCKINGEST_COMPUTE_EGRESS_NETWORK",
  "ROCKINGEST_BACKUP_SCRATCH_VOLUME", "ROCKINGEST_BACKUP_REPOSITORY_VOLUME",
];
const exactResourceValues = new Map([
  ["ROCKINGEST_DATABASE_VOLUME", "rockingest-database-volume-v1"],
  ["ROCKINGEST_EVIDENCE_VOLUME", "rockingest-immutable-evidence-v1"],
  ["ROCKINGEST_AUTOMATION_WORK_VOLUME", "rockingest-automation-work-v1"],
  ["ROCKINGEST_BACKUP_SCRATCH_VOLUME", "rockingest-backup-scratch-v1"],
  ["ROCKINGEST_BACKUP_REPOSITORY_VOLUME", "rockingest-backup-repository-v1"],
  ["ROCKINGEST_APP_NETWORK", "rockingest-app-v1"],
  ["ROCKINGEST_DATABASE_NETWORK", "rockingest-database-network-v1"],
  ["ROCKINGEST_PROVIDER_NETWORK", "topomare-providers-v1"],
  ["ROCKINGEST_EDGE_NETWORK", "rockingest-edge-v1"],
  ["ROCKINGEST_CAPTURE_EGRESS_NETWORK", "rockingest-capture-egress-v1"],
  ["ROCKINGEST_MODEL_EGRESS_NETWORK", "rockingest-model-egress-v1"],
  ["ROCKINGEST_MODEL_CLIENT_NETWORK", "rockingest-model-client-v1"],
  ["ROCKINGEST_GITHUB_EGRESS_NETWORK", "rockingest-github-egress-v1"],
  ["ROCKINGEST_COMPUTE_EGRESS_NETWORK", "rockingest-compute-egress-v1"],
]);
const exactCatalogSha256 = "6110819b543d59386689753b01158c1a53e8e61383427bdc74fc8140277eddaa";
const exactResticRepository = "/var/lib/rockingest/restic-repository";
const exactRestoreComputeHost = "192.168.8.163";
const exactRestoreComputePort = "22";
const exactRestoreComputeUser = "strongsidecar";
const databaseRoleCredentials = [
  ["ROCKINGEST_MIGRATOR_PASSWORD_FILE", "ROCKINGEST_MIGRATOR_DATABASE_URL_FILE", "climbing_migrator"],
  ["ROCKINGEST_RUNTIME_PASSWORD_FILE", "ROCKINGEST_RUNTIME_DATABASE_URL_FILE", "climbing_runtime"],
  ["ROCKINGEST_BACKUP_PASSWORD_FILE", "ROCKINGEST_BACKUP_DATABASE_URL_FILE", "climbing_backup"],
  ["ROCKINGEST_API_PASSWORD_FILE", "ROCKINGEST_API_DATABASE_URL_FILE", "climbing_api"],
  ["ROCKINGEST_MODEL_PROXY_PASSWORD_FILE", "ROCKINGEST_MODEL_PROXY_DATABASE_URL_FILE", "climbing_model_proxy"],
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

export function validateResticRepository(value) {
  invariant(value === exactResticRepository, "restic_repository_invalid");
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
  invariant(requireEnvironment(environment, "ROCKINGEST_MONITORING_LOOPBACK_PORT") === "3351",
    "monitoring_loopback_port_invalid");
  invariant(requireEnvironment(environment, "ROCKINGEST_MODEL_PRICE_CATALOG_SHA256") === exactCatalogSha256,
    "model_price_catalog_digest_invalid");
  invariant(requireEnvironment(environment, "ROCKINGEST_MODEL_CLIENT_NETWORK") !==
    requireEnvironment(environment, "ROCKINGEST_MODEL_EGRESS_NETWORK"), "model_networks_not_isolated");
  const releaseCommit = requireEnvironment(environment, "ROCKINGEST_RELEASE_COMMIT");
  const releaseTree = requireEnvironment(environment, "ROCKINGEST_RELEASE_TREE");
  invariant(/^[a-f0-9]{40}$/u.test(releaseCommit) && /^[a-f0-9]{40}$/u.test(releaseTree),
    "release_source_identity_invalid");
  const automationGitVolume = requireEnvironment(environment, "ROCKINGEST_AUTOMATION_GIT_VOLUME");
  invariant(automationGitVolume === `rockingest-automation-git-${releaseCommit}`,
    "automation_git_volume_not_release_bound"
  );
  const timeout = Number(requireEnvironment(environment, "ROCKINGEST_PROVIDER_TIMEOUT_MS"));
  invariant(Number.isInteger(timeout) && timeout >= 500 && timeout <= 30000,
    "provider_timeout_invalid");
  invariant(requireEnvironment(environment, "ROCKINGEST_WEB_CAPTURE_USER_AGENT").includes("Rockingest"),
    "capture_user_agent_invalid");
  validateResticRepository(requireEnvironment(environment, "ROCKINGEST_RESTIC_REPOSITORY"));
  invariant(requireEnvironment(environment, "ROCKINGEST_RESTORE_COMPUTE_HOST") ===
    exactRestoreComputeHost, "restore_compute_host_invalid");
  invariant(requireEnvironment(environment, "ROCKINGEST_RESTORE_COMPUTE_PORT") ===
    exactRestoreComputePort, "restore_compute_port_invalid");
  invariant(requireEnvironment(environment, "ROCKINGEST_RESTORE_COMPUTE_USER") ===
    exactRestoreComputeUser, "restore_compute_user_invalid");
  const paths = [];
  for (const key of secretPathKeys) {
    const path = requireEnvironment(environment, key);
    invariant(isAbsolute(path) && !path.includes("/../"), `secret_path_invalid:${key}`);
    paths.push(path);
  }
  invariant(new Set(paths).size === paths.length, "secret_paths_not_distinct");
  const resources = resourceKeys.map((key) => requireEnvironment(environment, key));
  invariant(new Set(resources).size === resources.length, "resource_names_not_distinct");
  for (const [key, expected] of exactResourceValues) {
    invariant(requireEnvironment(environment, key) === expected, `resource_identity_invalid:${key}`);
  }
}

function singleLineSecret(raw, key) {
  const value = raw.endsWith("\n") ? raw.slice(0, -1) : raw;
  invariant(value.length > 0 && !/\s/u.test(value), `secret_value_invalid:${key}`);
  return value;
}

export function validateDatabaseSecretValues(values) {
  const passwords = [];
  const bootstrap = singleLineSecret(values.get("ROCKINGEST_BOOTSTRAP_PASSWORD_FILE") ?? "",
    "ROCKINGEST_BOOTSTRAP_PASSWORD_FILE");
  invariant(/^[A-Za-z0-9_-]{32,}$/u.test(bootstrap) && !bootstrap.startsWith("replace-"),
    "database_password_invalid:climbing");
  passwords.push(bootstrap);

  for (const [passwordKey, urlKey, role] of databaseRoleCredentials) {
    const password = singleLineSecret(values.get(passwordKey) ?? "", passwordKey);
    invariant(/^[A-Za-z0-9_-]{32,}$/u.test(password) && !password.startsWith("replace-"),
      `database_password_invalid:${role}`);
    passwords.push(password);
    const rawUrl = singleLineSecret(values.get(urlKey) ?? "", urlKey);
    let url;
    try { url = new URL(rawUrl); } catch { throw new Error(`database_url_invalid:${role}`); }
    invariant(url.protocol === "postgresql:" && url.username === role && url.password === password &&
      url.hostname === "database" && url.port === "5432" &&
      url.pathname === "/climbing_guide_ingest" && !url.search && !url.hash,
    `database_url_invalid:${role}`);
  }
  invariant(new Set(passwords).size === passwords.length, "database_passwords_not_distinct");
}

function serviceNetworks(service) {
  if (Array.isArray(service.networks)) return service.networks;
  return Object.keys(service.networks ?? {});
}

function serviceSecrets(service) {
  return (service.secrets ?? []).map((secret) => (
    typeof secret === "string" ? secret : String(secret.source ?? "")
  ));
}

function memoryBytes(value) {
  if (typeof value === "number") return value;
  const match = /^([0-9]+)([kmg])?$/iu.exec(String(value));
  invariant(match !== null, "compose_memory_invalid");
  const factors = { k: 1024, m: 1024 ** 2, g: 1024 ** 3 };
  return Number(match[1]) * (match[2] ? factors[match[2].toLowerCase()] : 1);
}

export function validateRenderedCompose(model, environment, { allowExample = false } = {}) {
  invariant(model?.name === "rockingest", "compose_project_invalid");
  invariant(JSON.stringify(Object.keys(model.services ?? {}).sort()) ===
    JSON.stringify([...allServices].sort()), "compose_service_set_invalid");
  for (const serviceName of allServices) {
    const service = model.services?.[serviceName];
    invariant(service !== undefined, `compose_service_missing:${serviceName}`);
    invariant(service.build === undefined, `compose_build_forbidden:${serviceName}`);
    const imageKey = serviceName === "database" || serviceName === "backup"
      ? "ROCKINGEST_DATABASE_IMAGE"
      : ["migration", "runtime-access", "api", "model-budget-proxy"].includes(serviceName)
        ? "ROCKINGEST_API_IMAGE"
        : serviceName === "web"
          ? "ROCKINGEST_WEB_IMAGE"
          : serviceName === "gateway"
            ? "ROCKINGEST_GATEWAY_IMAGE"
            : serviceName === "ingestion-worker"
              ? "ROCKINGEST_INGESTION_IMAGE"
              : serviceName === "web-capture"
                ? "ROCKINGEST_WEB_CAPTURE_IMAGE"
                : "ROCKINGEST_AUTOMATION_IMAGE";
    validateImageReference(service.image, `${serviceName}.image`, allowExample);
    invariant(service.image === requireEnvironment(environment, imageKey),
      `compose_image_mismatch:${serviceName}`);
    invariant(service.pull_policy === "never", `compose_pull_policy:${serviceName}`);
    invariant(service.privileged !== true, `compose_privileged:${serviceName}`);
    invariant(service.extra_hosts === undefined, `compose_host_alias_forbidden:${serviceName}`);
    if (serviceName !== "database") {
      invariant(service.read_only === true, `compose_writable_root:${serviceName}`);
      invariant((service.cap_drop ?? []).includes("ALL"), `compose_capabilities:${serviceName}`);
    }
    invariant((service.security_opt ?? []).includes("no-new-privileges:true"),
      `compose_security_option:${serviceName}`);
    const expectedTmpfs = exactTmpfs.get(serviceName);
    invariant(JSON.stringify(service.tmpfs ?? []) ===
      JSON.stringify(expectedTmpfs === undefined ? [] : [expectedTmpfs]),
    `compose_tmpfs_invalid:${serviceName}`);
    for (const mount of service.volumes ?? []) {
      const source = typeof mount === "string" ? mount : String(mount.source ?? "");
      invariant(!source.includes("docker.sock"), `compose_docker_socket:${serviceName}`);
      invariant(typeof mount !== "object" || mount.type !== "bind", `compose_source_bind:${serviceName}`);
    }
    for (const [kind, mounts] of [["secret", service.secrets ?? []], ["config", service.configs ?? []]]) {
      for (const mount of mounts) {
        if (typeof mount === "string") continue;
        invariant(mount.uid === undefined && mount.gid === undefined && mount.mode === undefined,
          `compose_file_${kind}_metadata_forbidden:${serviceName}:${String(mount.source ?? "unknown")}`);
      }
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
    ["api", ["app", "database", "model-client", "providers"]],
    ["model-budget-proxy", ["database", "model-client", "model-egress"]],
    ["web", ["app"]],
    ["gateway", ["app", "edge"]],
    ["ingestion-worker", ["app", "database"]],
    ["web-capture", ["capture-egress", "database"]],
    ["auto-patch", ["database", "github-egress", "model-client"]],
    ["codex-runtime-review", ["database", "model-client"]],
    ["codex-candidate-review", ["database", "model-client"]],
    ["backup", ["compute-egress", "database"]],
  ]);
  for (const [serviceName, expected] of expectedNetworks) {
    invariant(JSON.stringify(serviceNetworks(model.services[serviceName]).sort()) ===
      JSON.stringify([...expected].sort()), `service_networks_invalid:${serviceName}`);
  }
  const expectedNetworkDeclarations = [
    "app", "database", "providers", "edge", "capture-egress", "model-egress",
    "model-client", "github-egress", "compute-egress"
  ];
  invariant(JSON.stringify(Object.keys(model.networks ?? {}).sort()) ===
    JSON.stringify([...expectedNetworkDeclarations].sort()) &&
    expectedNetworkDeclarations.every((name) => model.networks[name].external === true),
  "external_network_boundary_invalid");
  const expectedVolumeDeclarations = [
    "database_data", "immutable_evidence", "automation_git", "automation_work",
    "backup_scratch", "backup_repository",
  ];
  invariant(JSON.stringify(Object.keys(model.volumes ?? {}).sort()) ===
    JSON.stringify([...expectedVolumeDeclarations].sort()) &&
    expectedVolumeDeclarations.every((name) => model.volumes[name].external === true),
  "durable_volumes_not_external");

  const backupMounts = (model.services.backup.volumes ?? []).map((mount) => ({
    type: mount.type,
    source: mount.source,
    target: mount.target,
    readOnly: mount.read_only === true,
  })).sort((left, right) => left.target.localeCompare(right.target));
  const expectedBackupMounts = [
    { type: "volume", source: "backup_scratch", target: "/var/lib/rockingest/backup-scratch", readOnly: false },
    { type: "volume", source: "immutable_evidence", target: "/var/lib/rockingest/evidence", readOnly: true },
    { type: "volume", source: "backup_repository", target: exactResticRepository, readOnly: false },
  ];
  invariant(JSON.stringify(backupMounts) === JSON.stringify(expectedBackupMounts),
    "backup_mounts_invalid");

  const secretConsumers = new Map();
  for (const [serviceName, service] of Object.entries(model.services)) {
    for (const secret of serviceSecrets(service)) {
      secretConsumers.set(secret, [...(secretConsumers.get(secret) ?? []), serviceName].sort());
    }
  }
  const exactSecretConsumers = new Map([
    ["bootstrap_password", ["database"]],
    ["migrator_password", ["database"]],
    ["runtime_password", ["database"]],
    ["backup_password", ["database"]],
    ["api_password", ["database"]],
    ["model_proxy_password", ["database"]],
    ["migrator_database_url", ["migration", "runtime-access"]],
    ["runtime_database_url", [
      "auto-patch", "codex-candidate-review", "codex-runtime-review",
      "ingestion-worker", "web-capture"
    ]],
    ["api_database_url", ["api"]],
    ["model_proxy_database_url", ["model-budget-proxy"]],
    ["model_credential_private_key", ["model-budget-proxy"]],
    ["model_credential_public_key", ["api"]],
    ["model_proxy_control_token", ["api", "model-budget-proxy"]],
    ["model_proxy_client_token", ["auto-patch", "codex-candidate-review", "codex-runtime-review", "model-budget-proxy"]],
    ["internal_mutation_token", ["api"]],
    ["github_automation_pat", ["auto-patch"]],
    ["backup_database_url", ["backup"]],
    ["restic_repository_password", ["backup"]],
    ["restore_compute_ssh_private_key", ["backup"]],
    ["restore_compute_ssh_known_hosts", ["backup"]],
  ]);
  invariant(JSON.stringify(Object.keys(model.secrets ?? {}).sort()) ===
    JSON.stringify([...exactSecretConsumers.keys()].sort()), "secret_declaration_set_invalid");
  invariant(JSON.stringify([...secretConsumers.keys()].sort()) ===
    JSON.stringify([...exactSecretConsumers.keys()].sort()), "secret_declaration_set_invalid");
  for (const [secret, consumers] of exactSecretConsumers) {
    invariant(JSON.stringify(secretConsumers.get(secret) ?? []) === JSON.stringify([...consumers].sort()),
      `secret_consumers_invalid:${secret}`);
  }
  invariant(!JSON.stringify(model).includes("OPENAI_API_KEY"), "upstream_key_environment_forbidden");
  invariant(!JSON.stringify(model).includes("CODEX_AUTH"), "codex_auth_mount_forbidden");

  const databaseEnvironment = model.services.database.environment ?? {};
  invariant(databaseEnvironment.ROCKINGEST_DEFER_ROLE_RECONCILIATION === "true",
    "database_role_reconciliation_defer_invalid");
  for (const [serviceName, service] of Object.entries(model.services)) {
    if (serviceName === "database") continue;
    invariant(service.environment?.ROCKINGEST_DEFER_ROLE_RECONCILIATION === undefined,
      `database_role_reconciliation_defer_scope_invalid:${serviceName}`);
  }
  for (const serviceName of ["migration", "runtime-access"]) {
    const serviceEnvironment = model.services[serviceName].environment ?? {};
    invariant(serviceEnvironment.PLATFORM_API_ORIGIN === undefined &&
      serviceEnvironment.ROCKDB_API_ORIGIN === undefined,
    `database_utility_provider_configuration_forbidden:${serviceName}`);
  }

  const exactCapabilities = new Map([
    ["auto-patch", ["CHOWN", "DAC_OVERRIDE", "KILL", "SETGID", "SETUID"]],
    ["codex-runtime-review", ["CHOWN", "KILL", "SETGID", "SETUID"]],
    ["codex-candidate-review", ["CHOWN", "KILL", "SETGID", "SETUID"]],
    ["backup", ["CHOWN", "DAC_READ_SEARCH"]],
  ]);
  for (const [serviceName, expected] of exactCapabilities) {
    invariant(JSON.stringify([...(model.services[serviceName].cap_add ?? [])].sort()) ===
      JSON.stringify([...expected].sort()), `compose_cap_add_invalid:${serviceName}`);
  }

  const apiEnvironment = model.services.api.environment ?? {};
  invariant(apiEnvironment.NODE_ENV === "production", "api_node_environment_invalid");
  invariant(apiEnvironment.MODEL_CREDENTIAL_PUBLIC_KEY_FILE === "/run/secrets/model-credential-public-key" &&
    apiEnvironment.MODEL_PROXY_CONTROL_TOKEN_FILE === "/run/secrets/model-proxy-control-token" &&
    apiEnvironment.INTERNAL_MUTATION_TOKEN_FILE === "/run/secrets/internal-mutation-token",
  "api_control_plane_files_invalid");
  invariant(model.services["model-budget-proxy"].environment?.OPENAI_API_ORIGIN ===
    "https://api.openai.com", "model_upstream_origin_invalid");
  const backupEnvironment = model.services.backup.environment ?? {};
  invariant(backupEnvironment.XDG_CACHE_HOME === "/tmp/restic-cache",
    "backup_cache_not_ephemeral");
  invariant(backupEnvironment.RESTIC_REPOSITORY === exactResticRepository,
    "backup_repository_environment_invalid");
  invariant(backupEnvironment.RESTORE_COMPUTE_MODE === "remote" &&
    backupEnvironment.RESTORE_COMPUTE_HOST === exactRestoreComputeHost &&
    String(backupEnvironment.RESTORE_COMPUTE_PORT) === exactRestoreComputePort &&
    backupEnvironment.RESTORE_COMPUTE_USER === exactRestoreComputeUser &&
    backupEnvironment.RESTORE_COMPUTE_SSH_PRIVATE_KEY_FILE ===
      "/run/secrets/restore-compute-ssh-private-key" &&
    backupEnvironment.RESTORE_COMPUTE_SSH_KNOWN_HOSTS_FILE ===
      "/run/secrets/restore-compute-ssh-known-hosts" &&
    backupEnvironment.ROCKINGEST_DATABASE_IMAGE ===
      requireEnvironment(environment, "ROCKINGEST_DATABASE_IMAGE") &&
    backupEnvironment.ROCKINGEST_RELEASE_COMMIT ===
      requireEnvironment(environment, "ROCKINGEST_RELEASE_COMMIT"),
  "backup_restore_compute_boundary_invalid");
  invariant(backupEnvironment.AWS_ACCESS_KEY_ID_FILE === undefined &&
    backupEnvironment.AWS_SECRET_ACCESS_KEY_FILE === undefined,
  "backup_cloud_credentials_forbidden");
  invariant(model.services.backup.networks?.["compute-egress"]?.gw_priority === 1 &&
    Object.keys(model.services.backup.networks?.database ?? {}).length === 0,
  "backup_compute_route_invalid");
  for (const [serviceName, expectedModel, modelKey] of [
    ["auto-patch", "gpt-5.6-sol", "AUTO_PATCH_MODEL"],
    ["codex-runtime-review", "gpt-5.6-luna", "CODEX_REVIEW_MODEL"],
    ["codex-candidate-review", "gpt-5.6-luna", "CODEX_CANDIDATE_AUTOMATION_MODEL"],
  ]) {
    const serviceEnvironment = model.services[serviceName].environment ?? {};
    invariant(serviceEnvironment[modelKey] === expectedModel,
      `model_assignment_invalid:${serviceName}`);
    invariant(serviceEnvironment.ROCKINGEST_MODEL_PROXY_BASE_URL ===
      "http://model-budget-proxy:4101/v1", `model_proxy_origin_invalid:${serviceName}`);
  }
  const autoPatchEnvironment = model.services["auto-patch"].environment ?? {};
  invariant(autoPatchEnvironment.ROCKINGEST_RELEASE_COMMIT ===
    requireEnvironment(environment, "ROCKINGEST_RELEASE_COMMIT") &&
    autoPatchEnvironment.ROCKINGEST_RELEASE_TREE ===
    requireEnvironment(environment, "ROCKINGEST_RELEASE_TREE"),
  "automation_source_identity_invalid");
  const autoPatchCommandValue = model.services["auto-patch"].command ?? [];
  const autoPatchCommand = Array.isArray(autoPatchCommandValue)
    ? autoPatchCommandValue.join("\n")
    : String(autoPatchCommandValue);
  const homePreparation = autoPatchCommand.indexOf('install -d -m 0700 -- "$$HOME"');
  const githubCredentialSetup = autoPatchCommand.indexOf("gh auth setup-git");
  invariant(homePreparation >= 0 && githubCredentialSetup > homePreparation,
    "automation_private_home_missing");
  invariant(autoPatchCommand.includes("git -C /app fetch") &&
    autoPatchCommand.includes("git -C /app update-ref refs/heads/main"),
  "automation_source_checkout_missing");

  const exactMemory = new Map([
    ["database", 1024 ** 3],
    ["api", 512 * 1024 ** 2],
    ["model-budget-proxy", 256 * 1024 ** 2],
    ["web", 128 * 1024 ** 2],
    ["gateway", 128 * 1024 ** 2],
    ["ingestion-worker", 2560 * 1024 ** 2],
    ["web-capture", 768 * 1024 ** 2],
    ["auto-patch", 1536 * 1024 ** 2],
    ["codex-runtime-review", 1536 * 1024 ** 2],
    ["codex-candidate-review", 1536 * 1024 ** 2],
  ]);
  for (const [serviceName, bytes] of exactMemory) {
    invariant(memoryBytes(model.services[serviceName].mem_limit) === bytes,
      `compose_memory_limit_invalid:${serviceName}`);
  }

  for (const [serviceName, service] of Object.entries(model.services)) {
    const ports = service.ports ?? [];
    if (serviceName === "gateway") {
      invariant(ports.length === 1 && ports[0].host_ip === "127.0.0.1" &&
        String(ports[0].published) === "3350", "gateway_publication_invalid");
    } else if (serviceName === "api") {
      invariant(ports.length === 1 && ports[0].host_ip === "127.0.0.1" &&
        String(ports[0].published) === "3351" && String(ports[0].target) === "4102",
      "monitoring_publication_invalid");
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
    "--profile", "codex-review", "--profile", "auto-patch", "--profile", "backup",
    "config", "--format", "json"]));
}

export function validateSecretFileMetadata(key, metadata) {
  invariant(secretPathKeys.includes(key), `secret_key_invalid:${key}`);
  invariant(metadata.isFile() && !metadata.isSymbolicLink(), `secret_file_invalid:${key}`);
  invariant(metadata.uid === 0, `secret_owner_invalid:${key}`);
  const serviceReadable = serviceReadableSecretPathKeys.has(key);
  invariant(metadata.gid === (serviceReadable ? 10001 : 0), `secret_group_invalid:${key}`);
  invariant((metadata.mode & 0o777) === (serviceReadable ? 0o440 : 0o400),
    `secret_mode_invalid:${key}`);
  invariant(metadata.size > 0 && metadata.size <= 16384, `secret_size_invalid:${key}`);
}

export function validateModelPriceCatalogMetadata(metadata) {
  invariant(metadata.isFile() && !metadata.isSymbolicLink(), "model_price_catalog_file_invalid");
  invariant(metadata.uid === 0 && metadata.gid === 10001 && (metadata.mode & 0o777) === 0o440,
    "model_price_catalog_permissions_invalid");
  invariant(metadata.size > 0 && metadata.size <= 16384, "model_price_catalog_size_invalid");
}

async function validatePrivateFiles(environment) {
  for (const key of secretPathKeys) {
    const metadata = await lstat(requireEnvironment(environment, key));
    validateSecretFileMetadata(key, metadata);
  }
  const databaseSecrets = new Map();
  for (const key of [
    "ROCKINGEST_BOOTSTRAP_PASSWORD_FILE",
    ...databaseRoleCredentials.flatMap(([passwordKey, urlKey]) => [passwordKey, urlKey])
  ]) {
    databaseSecrets.set(key, (await readFile(requireEnvironment(environment, key), "utf8")));
  }
  validateDatabaseSecretValues(databaseSecrets);
  const modelPrivateKey = createPrivateKey(await readFile(requireEnvironment(
    environment, "ROCKINGEST_MODEL_CREDENTIAL_PRIVATE_KEY_FILE"
  )));
  const modelPublicKey = createPublicKey(await readFile(requireEnvironment(
    environment, "ROCKINGEST_MODEL_CREDENTIAL_PUBLIC_KEY_FILE"
  )));
  invariant(modelPrivateKey.asymmetricKeyType === "x25519" &&
    modelPublicKey.asymmetricKeyType === "x25519",
    "model_credential_key_type_invalid");
  invariant(createPublicKey(modelPrivateKey).export({ type: "spki", format: "der" }).equals(
    modelPublicKey.export({ type: "spki", format: "der" })
  ), "model_credential_key_pair_mismatch");

  const computePrivateKey = createPrivateKey(await readFile(requireEnvironment(
    environment, "ROCKINGEST_RESTORE_COMPUTE_SSH_PRIVATE_KEY_FILE"
  )));
  invariant(computePrivateKey.asymmetricKeyType === "ed25519",
    "restore_compute_ssh_key_type_invalid");
  const knownHosts = await readFile(requireEnvironment(
    environment, "ROCKINGEST_RESTORE_COMPUTE_SSH_KNOWN_HOSTS_FILE"
  ), "utf8");
  invariant(/^192\.168\.8\.163 ssh-ed25519 [A-Za-z0-9+/]+={0,2}\n?$/u.test(knownHosts),
    "restore_compute_known_hosts_invalid");
  const registryConfig = JSON.parse(await readFile(requireEnvironment(
    environment, "ROCKINGEST_RESTORE_COMPUTE_REGISTRY_CONFIG_FILE"
  ), "utf8"));
  invariant(JSON.stringify(Object.keys(registryConfig).sort()) === JSON.stringify(["auths"]) &&
    JSON.stringify(Object.keys(registryConfig.auths ?? {}).sort()) === JSON.stringify(["ghcr.io"]) &&
    JSON.stringify(Object.keys(registryConfig.auths?.["ghcr.io"] ?? {}).sort()) ===
      JSON.stringify(["auth"]) &&
    /^[A-Za-z0-9+/]+={0,2}$/u.test(registryConfig.auths["ghcr.io"].auth),
  "restore_compute_registry_config_invalid");
  const decodedRegistryAuth = Buffer.from(registryConfig.auths["ghcr.io"].auth, "base64").toString("utf8");
  invariant(/^[^:\s]+:[^\s]+$/u.test(decodedRegistryAuth),
    "restore_compute_registry_auth_invalid");

  const catalogPath = requireEnvironment(environment, "ROCKINGEST_MODEL_PRICE_CATALOG_FILE");
  const catalogMetadata = await lstat(catalogPath);
  validateModelPriceCatalogMetadata(catalogMetadata);
  const catalog = await readFile(catalogPath);
  invariant(createHash("sha256").update(catalog).digest("hex") ===
    requireEnvironment(environment, "ROCKINGEST_MODEL_PRICE_CATALOG_SHA256"),
  "model_price_catalog_file_digest_invalid");
}

function validateLocalImages(environment) {
  for (const key of imageKeys) {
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
  const composeArguments = ["compose", "--env-file", environmentPath, "--file", composePath,
    "--profile", "codex-review", "--profile", "auto-patch"];
  const containers = parseComposePs(command("docker", [...composeArguments, "ps", "--format", "json"]));
  for (const service of [...steadyServices, "auto-patch", "codex-runtime-review", "codex-candidate-review"]) {
    const container = containers.find((entry) => entry.Service === service);
    invariant(container?.State === "running", `container_not_running:${service}`);
    invariant(!container.Health || container.Health === "healthy", `container_unhealthy:${service}`);
  }
  const response = await fetch("http://127.0.0.1:3350/", {
    headers: { host: "rockingest.topomare.de" },
    signal: AbortSignal.timeout(5000)
  });
  invariant(response.status < 500, "gateway_loopback_failed");
  const monitoring = await fetch("http://127.0.0.1:3351/ready", { signal: AbortSignal.timeout(5000) });
  invariant(monitoring.ok, "monitoring_readiness_failed");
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
    await validatePrivateFiles(environment);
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
