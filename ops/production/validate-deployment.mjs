#!/usr/bin/env node

import { lstat, readFile, readdir, realpath } from "node:fs/promises";
import { readFileSync } from "node:fs";
import { isAbsolute, join, posix, resolve } from "node:path";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";

export const schemaVersion = "topomare.deployment-validation.v3";
const productionDirectory = fileURLToPath(new URL(".", import.meta.url));
const composePath = resolve(productionDirectory, "compose.yaml");
const heavyComposePath = resolve(productionDirectory, "compose.heavy.yaml");
const composeSource = readFileSync(composePath, "utf8").replaceAll("\r\n", "\n");
const steadyServices = ["database", "api", "web", "gateway"];
const profileServices = new Map([
  ["migration", "migration"],
  ["runtime-access", "runtime-access"],
  ["ingestion-worker", "heavy"],
  ["web-capture", "heavy"],
  ["auto-patch", "heavy"],
  ["codex-runtime-review", "heavy"],
  ["codex-candidate-review", "heavy"],
  ["backup", "backup"],
]);
const allServices = [...steadyServices, ...profileServices.keys()];
const codexControllers = ["auto-patch", "codex-runtime-review", "codex-candidate-review"];
const codexAuthTarget = "/etc/topomare/rockingest/secrets/codex-subscription";
const exactTmpfs = new Map([
  ["migration", "/tmp:rw,noexec,nosuid,nodev,size=32m,uid=62005,gid=62005,mode=0700"],
  ["runtime-access", "/tmp:rw,noexec,nosuid,nodev,size=32m,uid=62005,gid=62005,mode=0700"],
  ["api", "/tmp:rw,noexec,nosuid,nodev,size=64m,uid=62005,gid=62005,mode=0700"],
  ["web", "/tmp:rw,noexec,nosuid,nodev,size=32m,uid=62005,gid=62005,mode=0700"],
  ["gateway", "/tmp:rw,noexec,nosuid,nodev,size=32m,uid=62005,gid=62005,mode=0700"],
  ["ingestion-worker", "/tmp:rw,noexec,nosuid,nodev,size=512m,uid=62005,gid=62005,mode=0700"],
  ["web-capture", "/tmp:rw,noexec,nosuid,nodev,size=128m,uid=62005,gid=62005,mode=0700"],
  ["auto-patch", "/tmp:rw,noexec,nosuid,nodev,size=512m,mode=0711"],
  ["codex-runtime-review", "/tmp:rw,noexec,nosuid,nodev,size=256m,mode=0711"],
  ["codex-candidate-review", "/tmp:rw,noexec,nosuid,nodev,size=256m,mode=0711"],
  ["backup", [
    "/tmp:rw,noexec,nosuid,nodev,size=128m,mode=0700",
    "/work:rw,noexec,nosuid,nodev,size=3072m,mode=0700",
  ]],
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
  "ROCKINGEST_MIGRATOR_DATABASE_URL_FILE",
  "ROCKINGEST_RUNTIME_DATABASE_URL_FILE",
  "ROCKINGEST_API_DATABASE_URL_FILE",
  "ROCKINGEST_BACKUP_DATABASE_URL_FILE",
  "ROCKINGEST_INTERNAL_MUTATION_TOKEN_FILE",
  "ROCKINGEST_CATALOG_EVIDENCE_TOKEN_FILE",
  "ROCKINGEST_CATALOG_SOURCE_TOKEN_FILE",
  "ROCKINGEST_ROCKDB_SOURCE_COPY_TOKEN_FILE",
  "ROCKINGEST_CATALOG_PROVIDER_TLS_CERT_FILE",
  "ROCKINGEST_CATALOG_PROVIDER_TLS_KEY_FILE",
  "ROCKINGEST_RESTIC_PASSWORD_FILE",
  "ROCKINGEST_RECOVERY_EXECUTOR_SSH_PRIVATE_KEY_FILE",
  "ROCKINGEST_RECOVERY_EXECUTOR_SSH_KNOWN_HOSTS_FILE",
];
const serviceOwnedSecretPathKeys = new Set([
  "ROCKINGEST_MIGRATOR_DATABASE_URL_FILE",
  "ROCKINGEST_RUNTIME_DATABASE_URL_FILE",
  "ROCKINGEST_API_DATABASE_URL_FILE",
  "ROCKINGEST_INTERNAL_MUTATION_TOKEN_FILE",
]);
const catalogServiceReadableSecretPathKeys = new Set([
  "ROCKINGEST_CATALOG_EVIDENCE_TOKEN_FILE",
  "ROCKINGEST_CATALOG_SOURCE_TOKEN_FILE",
  "ROCKINGEST_ROCKDB_SOURCE_COPY_TOKEN_FILE",
  "ROCKINGEST_CATALOG_PROVIDER_TLS_CERT_FILE",
  "ROCKINGEST_CATALOG_PROVIDER_TLS_KEY_FILE",
]);
const resourceKeys = [
  "ROCKINGEST_DATABASE_VOLUME", "ROCKINGEST_EVIDENCE_VOLUME",
  "ROCKINGEST_AUTOMATION_GIT_VOLUME", "ROCKINGEST_AUTOMATION_WORK_VOLUME",
  "ROCKINGEST_APP_NETWORK", "ROCKINGEST_DATABASE_NETWORK", "ROCKINGEST_PROVIDER_NETWORK",
  "ROCKINGEST_EDGE_NETWORK", "ROCKINGEST_CAPTURE_EGRESS_NETWORK",
  "ROCKINGEST_CODEX_SUBSCRIPTION_EGRESS_NETWORK", "ROCKINGEST_AUTOMATION_EGRESS_NETWORK",
  "ROCKINGEST_RECOVERY_EGRESS_NETWORK",
  "ROCKINGEST_BACKUP_SCRATCH_VOLUME", "ROCKINGEST_BACKUP_REPOSITORY_VOLUME",
];
const exactResourceValues = new Map([
  ["ROCKINGEST_DATABASE_VOLUME", "topomare-rockingest-postgres-v1"],
  ["ROCKINGEST_EVIDENCE_VOLUME", "topomare-rockingest-evidence-v1"],
  ["ROCKINGEST_AUTOMATION_GIT_VOLUME", "topomare-rockingest-automation-git-v1"],
  ["ROCKINGEST_AUTOMATION_WORK_VOLUME", "topomare-rockingest-automation-work-v1"],
  ["ROCKINGEST_BACKUP_SCRATCH_VOLUME", "topomare-rockingest-backup-scratch-v1"],
  ["ROCKINGEST_BACKUP_REPOSITORY_VOLUME", "topomare-rockingest-restic-v1"],
  ["ROCKINGEST_APP_NETWORK", "topomare-rockingest-app-v1"],
  ["ROCKINGEST_DATABASE_NETWORK", "topomare-rockingest-database-v1"],
  ["ROCKINGEST_PROVIDER_NETWORK", "topomare-providers-v1"],
  ["ROCKINGEST_EDGE_NETWORK", "topomare-rockingest-edge-v1"],
  ["ROCKINGEST_CAPTURE_EGRESS_NETWORK", "topomare-rockingest-capture-egress-v1"],
  ["ROCKINGEST_CODEX_SUBSCRIPTION_EGRESS_NETWORK", "topomare-rockingest-codex-subscription-egress-v1"],
  ["ROCKINGEST_AUTOMATION_EGRESS_NETWORK", "topomare-rockingest-automation-egress-v1"],
  ["ROCKINGEST_RECOVERY_EGRESS_NETWORK", "topomare-rockingest-recovery-egress-v1"],
]);
const exactResticRepository = "/var/lib/topomare/rockingest/restic-repository";
const migrationCeilings = new Map([
  ["subscription_additive", "027_workspace_and_codex_subscription.sql"],
  ["api_control_retirement", "029_immutable_source_artifacts.sql"],
  ["local_parser_releases", "030_local_parser_releases.sql"],
  ["evidence_review", "045_source_queue_workflow.sql"],
]);
const databaseRoleCredentials = [
  ["ROCKINGEST_MIGRATOR_PASSWORD_FILE", "ROCKINGEST_MIGRATOR_DATABASE_URL_FILE", "climbing_migrator"],
  ["ROCKINGEST_RUNTIME_PASSWORD_FILE", "ROCKINGEST_RUNTIME_DATABASE_URL_FILE", "climbing_runtime"],
  ["ROCKINGEST_BACKUP_PASSWORD_FILE", "ROCKINGEST_BACKUP_DATABASE_URL_FILE", "climbing_backup"],
  ["ROCKINGEST_API_PASSWORD_FILE", "ROCKINGEST_API_DATABASE_URL_FILE", "climbing_api"],
];

function invariant(condition, code) {
  if (!condition) throw new Error(code);
}

export function validateComposeSourceContract(source) {
  const normalizedSource = source.replaceAll("\r\n", "\n");
  const exactAuthBind = [
    "      - type: bind",
    "        source: \"${ROCKINGEST_CODEX_SUBSCRIPTION_AUTH_DIR:?set installed Codex subscription auth directory}\"",
    "        target: /etc/topomare/rockingest/secrets/codex-subscription",
    "        bind: { create_host_path: false, propagation: rprivate }",
  ].join("\n");
  for (const serviceName of codexControllers) {
    const marker = `\n  ${serviceName}:\n`;
    const start = normalizedSource.indexOf(marker);
    invariant(start >= 0, `compose_service_source_missing:${serviceName}`);
    const remainder = normalizedSource.slice(start + marker.length);
    const nextService = remainder.search(/\n  [a-z0-9][a-z0-9-]*:\n/u);
    const block = nextService >= 0 ? remainder.slice(0, nextService) : remainder;
    invariant(block.includes(exactAuthBind), `compose_codex_auth_bind_invalid:${serviceName}`);
  }
}

export function parseEnvironment(text) {
  const environment = new Map();
  for (const [index, line] of text.split(/\r?\n/u).entries()) {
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
  const localRepository = /^(?:127\.0\.0\.1|169\.254\.74\.1):5055\/topomare\/rockingest-(?:database|api|web|gateway|ingestion|web-capture|automation)$/u;
  invariant(match !== null && (!match[1].includes(":") || localRepository.test(match[1])),
    `image_not_digest_pinned:${key}`);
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
  invariant(requireEnvironment(environment, "ROCKINGEST_CODEX_SUBSCRIPTION_AUTH_DIR") ===
    "/etc/topomare/rockingest/secrets/codex-subscription", "codex_auth_directory_invalid");
  const cutoverPhase = requireEnvironment(environment, "ROCKINGEST_CUTOVER_PHASE");
  invariant((cutoverPhase === "evidence_review" && ["038_priority_ingestion_checkpoints.sql","039_codex_account_login.sql","043_required_document_review.sql","044_ocr_processing_generations.sql"].includes(requireEnvironment(environment,"ROCKINGEST_MIGRATION_CEILING"))) || migrationCeilings.get(cutoverPhase) ===
    requireEnvironment(environment, "ROCKINGEST_MIGRATION_CEILING"),
  "migration_cutover_pair_invalid");
  for (const key of environment.keys()) {
    invariant(!/(?:OPENAI_API|MODEL_PROXY|MODEL_CREDENTIAL|MODEL_PRICE|PRICE_CATALOG|MONETARY|BUDGET)/u.test(key),
      `retired_api_control_environment_forbidden:${key}`);
  }
  const releaseCommit = requireEnvironment(environment, "ROCKINGEST_RELEASE_COMMIT");
  const releaseTree = requireEnvironment(environment, "ROCKINGEST_RELEASE_TREE");
  invariant(/^[a-f0-9]{40}$/u.test(releaseCommit) && /^[a-f0-9]{40}$/u.test(releaseTree),
    "release_source_identity_invalid");
  invariant(requireEnvironment(environment, "ROCKINGEST_AUTOMATION_GIT_VOLUME") ===
    "topomare-rockingest-automation-git-v1", "automation_git_volume_invalid");
  const timeout = Number(requireEnvironment(environment, "ROCKINGEST_PROVIDER_TIMEOUT_MS"));
  invariant(Number.isInteger(timeout) && timeout >= 500 && timeout <= 30000,
    "provider_timeout_invalid");
  invariant(requireEnvironment(environment, "ROCKINGEST_WEB_CAPTURE_USER_AGENT").includes("Rockingest"),
    "capture_user_agent_invalid");
  validateResticRepository(requireEnvironment(environment, "ROCKINGEST_RESTIC_REPOSITORY"));
  invariant(["local", "pinned-ssh"].includes(requireEnvironment(
    environment, "ROCKINGEST_RECOVERY_EXECUTOR_MODE")), "recovery_executor_mode_invalid");
  invariant(/^(?:[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?|(?:[0-9]{1,3}\.){3}[0-9]{1,3})$/u.test(
    requireEnvironment(environment, "ROCKINGEST_RECOVERY_EXECUTOR_HOST")),
  "recovery_executor_host_invalid");
  const recoveryPort = Number(requireEnvironment(environment, "ROCKINGEST_RECOVERY_EXECUTOR_PORT"));
  invariant(Number.isInteger(recoveryPort) && recoveryPort >= 1 && recoveryPort <= 65535,
    "recovery_executor_port_invalid");
  invariant(requireEnvironment(environment, "ROCKINGEST_RECOVERY_EXECUTOR_USER") ===
    "topomare-recovery-executor", "recovery_executor_user_invalid");
  const paths = [];
  for (const key of secretPathKeys) {
    const path = requireEnvironment(environment, key);
    invariant(posix.isAbsolute(path) && posix.normalize(path) === path,
      `secret_path_invalid:${key}`);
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
  // Compose v2.38 omits create_host_path:false from rendered JSON while newer
  // Compose versions preserve it. Validate the reviewed source explicitly,
  // then accept either normalized representation below.
  validateComposeSourceContract(composeSource);
  invariant(model?.name === "rockingest", "compose_project_invalid");
  invariant(JSON.stringify(Object.keys(model.services ?? {}).sort()) ===
    JSON.stringify([...allServices].sort()), "compose_service_set_invalid");
  for (const serviceName of allServices) {
    const service = model.services?.[serviceName];
    invariant(service !== undefined, `compose_service_missing:${serviceName}`);
    invariant(service.build === undefined, `compose_build_forbidden:${serviceName}`);
    const imageKey = serviceName === "database" || serviceName === "backup"
      ? "ROCKINGEST_DATABASE_IMAGE"
      : ["migration", "runtime-access", "api"].includes(serviceName)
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
    const expectedTmpfsList = Array.isArray(expectedTmpfs)
      ? expectedTmpfs
      : expectedTmpfs === undefined ? [] : [expectedTmpfs];
    invariant(JSON.stringify(service.tmpfs ?? []) ===
      JSON.stringify(expectedTmpfsList),
    `compose_tmpfs_invalid:${serviceName}`);
    for (const mount of service.volumes ?? []) {
      const source = typeof mount === "string" ? mount : String(mount.source ?? "");
      invariant(!source.includes("docker.sock"), `compose_docker_socket:${serviceName}`);
      if (typeof mount === "object" && mount.type === "bind") {
        invariant(
          codexControllers.includes(serviceName)
          && source === requireEnvironment(environment, "ROCKINGEST_CODEX_SUBSCRIPTION_AUTH_DIR")
          && mount.target === codexAuthTarget
          && mount.read_only !== true
          && [undefined, false].includes(mount.bind?.create_host_path)
          && mount.bind?.propagation === "rprivate",
          `compose_source_bind:${serviceName}`
        );
      }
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
  for (const [serviceName, key] of [
    ["ingestion-worker", "WORKER_RUN_ONCE"],
    ["web-capture", "WEB_CAPTURE_RUN_ONCE"],
    ["auto-patch", "AUTO_PATCH_RUN_ONCE"],
    ["codex-candidate-review", "CODEX_CANDIDATE_AUTOMATION_RUN_ONCE"],
  ]) {
    const service = model.services[serviceName];
    invariant(service.restart === "no" && service.environment?.[key] === "true",
      `heavy_run_once_invalid:${serviceName}`);
  }
  const runtimeReviewCommand = Array.isArray(model.services["codex-runtime-review"].command)
    ? model.services["codex-runtime-review"].command.join("\n")
    : String(model.services["codex-runtime-review"].command ?? "");
  invariant(model.services["codex-runtime-review"].restart === "no" &&
    runtimeReviewCommand.includes("codex_review auto --run-once"),
  "heavy_run_once_invalid:codex-runtime-review");
  const expectedNetworks = new Map([
    ["database", ["database"]],
    ["migration", ["database"]],
    ["runtime-access", ["database"]],
    ["api", ["app", "database", "providers"]],
    ["web", ["app"]],
    ["gateway", ["app", "edge"]],
    ["ingestion-worker", ["database"]],
    ["web-capture", ["capture-egress", "database"]],
    ["auto-patch", ["automation-egress", "database"]],
    ["codex-runtime-review", ["codex-subscription-egress", "database"]],
    ["codex-candidate-review", ["codex-subscription-egress", "database"]],
    ["backup", ["recovery-egress", "database"]],
  ]);
  for (const [serviceName, expected] of expectedNetworks) {
    invariant(JSON.stringify(serviceNetworks(model.services[serviceName]).sort()) ===
      JSON.stringify([...expected].sort()), `service_networks_invalid:${serviceName}`);
  }
  const expectedNetworkDeclarations = [
    "app", "database", "providers", "edge", "capture-egress",
    "codex-subscription-egress", "automation-egress", "recovery-egress"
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
    ["migrator_database_url", ["migration", "runtime-access"]],
    ["runtime_database_url", [
      "auto-patch", "codex-candidate-review", "codex-runtime-review",
      "ingestion-worker", "web-capture"
    ]],
    ["api_database_url", ["api"]],
    ["internal_mutation_token", ["api"]],
    ["catalog_evidence_token", ["api"]],
    ["catalog_source_token", ["api"]],
    ["rockdb_source_copy_token", ["api"]],
    ["catalog_provider_tls_cert", ["api"]],
    ["catalog_provider_tls_key", ["api"]],
    ["backup_database_url", ["backup"]],
    ["restic_repository_password", ["backup"]],
    ["recovery_executor_ssh_private_key", ["backup"]],
    ["recovery_executor_ssh_known_hosts", ["backup"]],
  ]);
  invariant(JSON.stringify(Object.keys(model.secrets ?? {}).sort()) ===
    JSON.stringify([...exactSecretConsumers.keys()].sort()), "secret_declaration_set_invalid");
  invariant(JSON.stringify([...secretConsumers.keys()].sort()) ===
    JSON.stringify([...exactSecretConsumers.keys()].sort()), "secret_declaration_set_invalid");
  for (const [secret, consumers] of exactSecretConsumers) {
    invariant(JSON.stringify(secretConsumers.get(secret) ?? []) === JSON.stringify([...consumers].sort()),
      `secret_consumers_invalid:${secret}`);
  }
  const serializedCompose = JSON.stringify(model);
  invariant(!/(?:OPENAI_API|api\.openai\.com|model-budget-proxy|model_proxy|model-client|model-egress|price.catalog|monetary.budget)/iu.test(serializedCompose),
    "retired_api_control_compose_forbidden");
  for (const [serviceName, service] of Object.entries(model.services)) {
    const environment = service.environment ?? {};
    const authMounts = (service.volumes ?? []).filter((mount) => (
      typeof mount === "object" && mount.target === codexAuthTarget
    ));
    if (codexControllers.includes(serviceName)) {
      invariant(environment.CODEX_SUBSCRIPTION_AUTH_FILE === `${codexAuthTarget}/auth.json` &&
        String(environment.CODEX_CHILD_UID) === "62010" &&
        String(environment.CODEX_CHILD_GID) === "62010" &&
        authMounts.length === 1,
      `codex_auth_consumer_invalid:${serviceName}`);
    } else {
      invariant(environment.CODEX_SUBSCRIPTION_AUTH_FILE === undefined && authMounts.length === 0,
        `codex_auth_consumer_invalid:${serviceName}`);
    }
  }

  const databaseEnvironment = model.services.database.environment ?? {};
  invariant(databaseEnvironment.ROCKINGEST_DEFER_ROLE_RECONCILIATION === "true",
    "database_role_reconciliation_defer_invalid");
  invariant(databaseEnvironment.ROCKINGEST_CUTOVER_PHASE ===
    requireEnvironment(environment, "ROCKINGEST_CUTOVER_PHASE"),
  "database_cutover_phase_invalid");
  invariant(model.services["runtime-access"].environment?.ROCKINGEST_CUTOVER_PHASE ===
    requireEnvironment(environment, "ROCKINGEST_CUTOVER_PHASE"),
  "runtime_access_cutover_phase_invalid");
  invariant(model.services.migration.environment?.ROCKINGEST_MIGRATION_CEILING ===
    requireEnvironment(environment, "ROCKINGEST_MIGRATION_CEILING"),
  "migration_ceiling_invalid");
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
    ["codex-runtime-review", ["CHOWN", "DAC_READ_SEARCH", "KILL", "SETGID", "SETUID"]],
    ["codex-candidate-review", ["CHOWN", "DAC_READ_SEARCH", "KILL", "SETGID", "SETUID"]],
    ["backup", ["CHOWN", "DAC_OVERRIDE", "DAC_READ_SEARCH", "FOWNER"]],
  ]);
  for (const [serviceName, expected] of exactCapabilities) {
    invariant(JSON.stringify([...(model.services[serviceName].cap_add ?? [])].sort()) ===
      JSON.stringify([...expected].sort()), `compose_cap_add_invalid:${serviceName}`);
  }

  const apiEnvironment = model.services.api.environment ?? {};
  invariant(apiEnvironment.NODE_ENV === "production", "api_node_environment_invalid");
  invariant(apiEnvironment.INTERNAL_MUTATION_TOKEN_FILE === "/run/secrets/internal-mutation-token",
    "api_internal_mutation_token_invalid");
  validateCatalogProviderBoundary(model, environment);
  const backupEnvironment = model.services.backup.environment ?? {};
  invariant(backupEnvironment.RESTIC_CACHE_DIR === "/tmp/restic-cache",
    "backup_cache_not_ephemeral");
  invariant(backupEnvironment.RESTIC_REPOSITORY === exactResticRepository,
    "backup_repository_environment_invalid");
  invariant(backupEnvironment.RECOVERY_EXECUTOR_MODE ===
      requireEnvironment(environment, "ROCKINGEST_RECOVERY_EXECUTOR_MODE") &&
    backupEnvironment.RECOVERY_EXECUTOR_HOST ===
      requireEnvironment(environment, "ROCKINGEST_RECOVERY_EXECUTOR_HOST") &&
    String(backupEnvironment.RECOVERY_EXECUTOR_PORT) ===
      requireEnvironment(environment, "ROCKINGEST_RECOVERY_EXECUTOR_PORT") &&
    backupEnvironment.RECOVERY_EXECUTOR_USER ===
      requireEnvironment(environment, "ROCKINGEST_RECOVERY_EXECUTOR_USER") &&
    backupEnvironment.RECOVERY_EXECUTOR_SSH_PRIVATE_KEY_FILE ===
      "/run/secrets/recovery-executor-ssh-private-key" &&
    backupEnvironment.RECOVERY_EXECUTOR_SSH_KNOWN_HOSTS_FILE ===
      "/run/secrets/recovery-executor-ssh-known-hosts" &&
    backupEnvironment.ROCKINGEST_DATABASE_IMAGE ===
      requireEnvironment(environment, "ROCKINGEST_DATABASE_IMAGE") &&
    backupEnvironment.ROCKINGEST_RELEASE_COMMIT ===
      requireEnvironment(environment, "ROCKINGEST_RELEASE_COMMIT"),
  "backup_recovery_executor_boundary_invalid");
  invariant(backupEnvironment.AWS_ACCESS_KEY_ID_FILE === undefined &&
    backupEnvironment.AWS_SECRET_ACCESS_KEY_FILE === undefined,
  "backup_cloud_credentials_forbidden");
  invariant(model.services.backup.networks?.["recovery-egress"]?.gw_priority === 1 &&
    Object.keys(model.services.backup.networks?.database ?? {}).length === 0,
  "backup_compute_route_invalid");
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
  invariant(homePreparation >= 0,
    "automation_private_home_missing");
  invariant(autoPatchCommand.includes("git -C /app fetch --no-tags /opt/rockingest-source.bundle refs/heads/main") &&
    !/github|GH_TOKEN|gh auth/u.test(autoPatchCommand) &&
    autoPatchCommand.includes("git -C /app update-ref refs/heads/main"),
  "automation_source_checkout_missing");

  const exactMemory = new Map([
    ["database", 1024 ** 3],
    ["api", 512 * 1024 ** 2],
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
    "--file", composePath, "--file", heavyComposePath,
    "--profile", "migration", "--profile", "runtime-access", "--profile", "heavy",
    "--profile", "backup",
    "config", "--format", "json"]));
}

export function validateSecretFileMetadata(key, metadata) {
  invariant(secretPathKeys.includes(key), `secret_key_invalid:${key}`);
  invariant(metadata.isFile() && !metadata.isSymbolicLink(), `secret_file_invalid:${key}`);
  const serviceOwned = serviceOwnedSecretPathKeys.has(key);
  const catalogServiceReadable = catalogServiceReadableSecretPathKeys.has(key);
  invariant(metadata.uid === (serviceOwned ? 62005 : 0), `secret_owner_invalid:${key}`);
  invariant(metadata.gid === ((serviceOwned || catalogServiceReadable) ? 62005 : 0), `secret_group_invalid:${key}`);
  invariant((metadata.mode & 0o777) === (catalogServiceReadable ? 0o440 : 0o400),
    `secret_mode_invalid:${key}`);
  invariant(metadata.nlink === 1, `secret_link_count_invalid:${key}`);
  invariant(metadata.size > 0 && metadata.size <= 16384, `secret_size_invalid:${key}`);
}

export function validateCatalogProviderBoundary(model, environment) {
  for (const [name, key, target] of [
    ["catalog_evidence_token", "CATALOG_EVIDENCE_TOKEN_FILE", "catalog-evidence-token"],
    ["catalog_source_token", "CATALOG_SOURCE_TOKEN_FILE", "catalog-source-token"],
    ["catalog_provider_tls_cert", "CATALOG_PROVIDER_TLS_CERT_FILE", "catalog-provider-tls-cert"],
    ["catalog_provider_tls_key", "CATALOG_PROVIDER_TLS_KEY_FILE", "catalog-provider-tls-key"],
  ]) {
    invariant(model.secrets?.[name]?.file === requireEnvironment(environment, `ROCKINGEST_${key}`), `catalog_provider_secret_file_invalid:${name}`);
    const mounts = (model.services.api.secrets ?? []).filter(secret => typeof secret === "object" && secret.source === name);
    invariant(mounts.length === 1 && mounts[0].target === target && mounts[0].uid === undefined && mounts[0].gid === undefined && mounts[0].mode === undefined,
      `catalog_provider_secret_mount_invalid:${name}`);
    for (const [serviceName, service] of Object.entries(model.services)) {
      invariant(service.environment?.[key] === (serviceName === "api" ? `/run/secrets/${target}` : undefined),
        `catalog_provider_environment_invalid:${serviceName}:${key}`);
      invariant(serviceName === "api" || !serviceSecrets(service).includes(name), `catalog_provider_secret_scope_invalid:${serviceName}:${name}`);
      invariant(service.environment?.[key.replace(/_FILE$/u, "")] === undefined, `catalog_provider_plaintext_forbidden:${serviceName}`);
    }
  }
  invariant(JSON.stringify(model.services.api.networks?.providers?.aliases) === JSON.stringify(["rockingest-provider"]), "catalog_provider_tls_alias_invalid");
  for (const [name, service] of Object.entries(model.services)) {
    invariant(name === "api" || !(service.networks?.providers?.aliases ?? []).includes("rockingest-provider"), "catalog_provider_tls_alias_scope_invalid");
    invariant(!(service.ports ?? []).some(port => Number(port.target) === 4103), "catalog_provider_tls_host_port_forbidden");
  }
}

export function validateCatalogProviderSecretValues(secrets) {
  const keys = ["ROCKINGEST_CATALOG_EVIDENCE_TOKEN_FILE", "ROCKINGEST_CATALOG_SOURCE_TOKEN_FILE"];
  const tokens = keys.map(key => singleLineSecret(secrets.get(key) ?? "", key));
  for (const token of tokens) invariant(/^[A-Za-z0-9_-]{32,512}$/u.test(token) && !token.startsWith("replace-"), "catalog_provider_token_invalid");
  const internal = singleLineSecret(secrets.get("ROCKINGEST_INTERNAL_MUTATION_TOKEN_FILE") ?? "", "ROCKINGEST_INTERNAL_MUTATION_TOKEN_FILE");
  invariant(new Set([...tokens, internal]).size === 3, "catalog_provider_tokens_not_distinct");
}

export function validateCodexAuthDirectoryMetadata(metadata) {
  invariant(metadata.isDirectory() && !metadata.isSymbolicLink(), "codex_auth_directory_type_invalid");
  invariant(metadata.uid === 0 && metadata.gid === 0 && (metadata.mode & 0o777) === 0o700,
    "codex_auth_directory_permissions_invalid");
}

export function validateCodexAuthFileMetadata(metadata) {
  invariant(metadata.isFile() && !metadata.isSymbolicLink(), "codex_auth_file_invalid");
  invariant(metadata.uid === 0 && metadata.gid === 0 && (metadata.mode & 0o777) === 0o400,
    "codex_auth_permissions_invalid");
  invariant(metadata.nlink === 1, "codex_auth_link_count_invalid");
  invariant(metadata.size > 0 && metadata.size <= 1024 * 1024, "codex_auth_size_invalid");
}

export function validateCodexAuthDocument(document) {
  invariant(document !== null && typeof document === "object" && !Array.isArray(document),
    "codex_auth_document_invalid");
  invariant(document.auth_mode === "chatgpt" &&
    (document.OPENAI_API_KEY === undefined || document.OPENAI_API_KEY === null || document.OPENAI_API_KEY === ""),
  "codex_auth_mode_invalid");
  const accountId = document.tokens?.account_id;
  invariant(typeof accountId === "string" && /^[\x21-\x7e]{1,200}$/u.test(accountId),
    "codex_auth_account_identity_invalid");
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
  const providerSecrets = new Map();
  for (const key of ["ROCKINGEST_CATALOG_EVIDENCE_TOKEN_FILE", "ROCKINGEST_CATALOG_SOURCE_TOKEN_FILE", "ROCKINGEST_INTERNAL_MUTATION_TOKEN_FILE"]) {
    providerSecrets.set(key, await readFile(requireEnvironment(environment, key), "utf8"));
  }
  validateCatalogProviderSecretValues(providerSecrets);
  const authDirectory = requireEnvironment(environment, "ROCKINGEST_CODEX_SUBSCRIPTION_AUTH_DIR");
  invariant(await realpath(authDirectory) === authDirectory, "codex_auth_directory_canonical_invalid");
  validateCodexAuthDirectoryMetadata(await lstat(authDirectory));
  invariant(JSON.stringify(await readdir(authDirectory)) === JSON.stringify(["auth.json"]),
    "codex_auth_directory_entries_invalid");
  const authPath = join(authDirectory, "auth.json");
  invariant(await realpath(authPath) === authPath, "codex_auth_path_canonical_invalid");
  validateCodexAuthFileMetadata(await lstat(authPath));
  let authDocument;
  try {
    authDocument = JSON.parse(await readFile(authPath, "utf8"));
  } catch {
    throw new Error("codex_auth_document_invalid");
  }
  validateCodexAuthDocument(authDocument);

  const computePublicKey = command("ssh-keygen", ["-y", "-P", "", "-f", requireEnvironment(
    environment, "ROCKINGEST_RECOVERY_EXECUTOR_SSH_PRIVATE_KEY_FILE"
  )], { input: "", timeout: 10000 }).trim();
  invariant(/^ssh-ed25519 [A-Za-z0-9+/]+={0,2}(?: .*|)$/u.test(computePublicKey),
    "recovery_executor_ssh_key_type_invalid");
  const knownHosts = await readFile(requireEnvironment(
    environment, "ROCKINGEST_RECOVERY_EXECUTOR_SSH_KNOWN_HOSTS_FILE"
  ), "utf8");
  const recoveryHost = requireEnvironment(environment, "ROCKINGEST_RECOVERY_EXECUTOR_HOST");
  const recoveryPort = requireEnvironment(environment, "ROCKINGEST_RECOVERY_EXECUTOR_PORT");
  const knownHostName = recoveryPort === "22" ? recoveryHost : `[${recoveryHost}]:${recoveryPort}`;
  const knownHostParts = knownHosts.trimEnd().split(/\s+/u);
  invariant(knownHostParts.length === 3 && knownHostParts[0] === knownHostName &&
    knownHostParts[1] === "ssh-ed25519" && /^[A-Za-z0-9+/]+={0,2}$/u.test(knownHostParts[2]),
  "recovery_executor_known_hosts_invalid");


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
    "--file", heavyComposePath, "--profile", "core"];
  const containers = parseComposePs(command("docker", [...composeArguments, "ps", "--format", "json"]));
  for (const service of steadyServices) {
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
