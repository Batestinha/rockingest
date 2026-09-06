import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import {
  parseEnvironment,
  renderCompose,
  validateImageReference,
  validateDatabaseSecretValues,
  validateReleaseEnvironment,
  validateResticRepository,
  validateRenderedCompose,
  validateModelPriceCatalogMetadata,
  validateSecretFileMetadata,
} from "./validate-deployment.mjs";

const environmentPath = new URL("./.env.example", import.meta.url);
const environment = parseEnvironment(await readFile(environmentPath, "utf8"));

test("documentation release renders only in explicit example mode", () => {
  const model = renderCompose(environmentPath.pathname);
  assert.doesNotThrow(() => validateRenderedCompose(model, environment, { allowExample: true }));
  assert.throws(() => validateReleaseEnvironment(environment), /image_documentation_only/u);
});

test("file-backed secrets use validated host metadata, not ignored Compose fields", () => {
  const model = renderCompose(environmentPath.pathname);
  for (const service of Object.values(model.services)) {
    for (const mount of [...(service.secrets ?? []), ...(service.configs ?? [])]) {
      if (typeof mount === "string") continue;
      assert.equal(Object.hasOwn(mount, "uid"), false);
      assert.equal(Object.hasOwn(mount, "gid"), false);
      assert.equal(Object.hasOwn(mount, "mode"), false);
    }
  }

  const secretMetadata = structuredClone(model);
  secretMetadata.services.api.secrets[0].mode = 0o440;
  assert.throws(() => validateRenderedCompose(secretMetadata, environment, { allowExample: true }),
    /compose_file_secret_metadata_forbidden:api:api_database_url/u);

  const configMetadata = structuredClone(model);
  configMetadata.services["model-budget-proxy"].configs[0].uid = "10001";
  assert.throws(() => validateRenderedCompose(configMetadata, environment, { allowExample: true }),
    /compose_file_config_metadata_forbidden:model-budget-proxy:model_price_catalog/u);
});

test("host secret metadata separates service-readable and root-only files", () => {
  const metadata = (gid, mode) => ({
    uid: 0,
    gid,
    mode,
    size: 32,
    isFile: () => true,
    isSymbolicLink: () => false,
  });
  assert.doesNotThrow(() => validateSecretFileMetadata(
    "ROCKINGEST_RUNTIME_DATABASE_URL_FILE", metadata(10001, 0o100440)
  ));
  assert.doesNotThrow(() => validateSecretFileMetadata(
    "ROCKINGEST_BACKUP_DATABASE_URL_FILE", metadata(0, 0o100400)
  ));
  assert.doesNotThrow(() => validateSecretFileMetadata(
    "ROCKINGEST_OPENAI_API_KEY_FILE", metadata(0, 0o100400)
  ));
  assert.throws(() => validateSecretFileMetadata(
    "ROCKINGEST_RUNTIME_DATABASE_URL_FILE", metadata(0, 0o100400)
  ), /secret_group_invalid:ROCKINGEST_RUNTIME_DATABASE_URL_FILE/u);
  assert.throws(() => validateSecretFileMetadata(
    "ROCKINGEST_RESTIC_PASSWORD_FILE", metadata(0, 0o100440)
  ), /secret_mode_invalid:ROCKINGEST_RESTIC_PASSWORD_FILE/u);
  assert.throws(() => validateSecretFileMetadata(
    "ROCKINGEST_OPENAI_API_KEY_FILE", metadata(10001, 0o100440)
  ), /secret_group_invalid:ROCKINGEST_OPENAI_API_KEY_FILE/u);
});

test("host catalog metadata is readable only by root and the service group", () => {
  const metadata = (uid, gid, mode, size = 1024) => ({
    uid,
    gid,
    mode,
    size,
    isFile: () => true,
    isSymbolicLink: () => false,
  });
  assert.doesNotThrow(() => validateModelPriceCatalogMetadata(metadata(0, 10001, 0o100440)));
  assert.throws(() => validateModelPriceCatalogMetadata(metadata(0, 0, 0o100400)),
    /model_price_catalog_permissions_invalid/u);
  assert.throws(() => validateModelPriceCatalogMetadata(metadata(0, 10001, 0o100444)),
    /model_price_catalog_permissions_invalid/u);
  assert.throws(() => validateModelPriceCatalogMetadata(metadata(0, 10001, 0o100440, 0)),
    /model_price_catalog_size_invalid/u);
});

test("images and automation Git are bound to one release source identity", () => {
  const reference = `ghcr.io/batestinha/rockingest-api@sha256:${"12".repeat(32)}`;
  assert.equal(validateImageReference(reference, "api"), reference);
  assert.throws(() => validateImageReference("rockingest-api:latest", "api"),
    /image_not_digest_pinned/u);
  assert.match(environment.get("ROCKINGEST_RELEASE_COMMIT") ?? "", /^[a-f0-9]{40}$/u);
  assert.match(environment.get("ROCKINGEST_RELEASE_TREE") ?? "", /^[a-f0-9]{40}$/u);
  assert.equal(environment.get("ROCKINGEST_AUTOMATION_GIT_VOLUME"),
    `rockingest-automation-git-${environment.get("ROCKINGEST_RELEASE_COMMIT")}`);
});

test("provider origins and names are exact runtime facts", () => {
  const candidate = new Map(environment);
  candidate.set("ROCKINGEST_PLATFORM_API_ORIGIN", "https://platform.example.invalid");
  assert.throws(() => validateReleaseEnvironment(candidate, { allowExample: true }),
    /platform_provider_origin_invalid/u);
});

test("Restic repository is the exact container-local backup volume path", () => {
  assert.equal(
    validateResticRepository("/var/lib/rockingest/restic-repository"),
    "/var/lib/rockingest/restic-repository"
  );
  for (const candidate of [
    "s3:https://s3.example.invalid/rockingest-production",
    "/srv/topomare-data/apps/rockingest/restic-repository",
    "/var/lib/rockingest/restic-repository/",
    "/var/lib/rockingest/../restic-repository",
    "restic-repository",
  ]) {
    assert.throws(() => validateResticRepository(candidate), /restic_repository_invalid/u);
  }
});

test("Rockingest resource identities are exact, not operator-selected aliases", () => {
  const candidate = new Map(environment);
  candidate.set("ROCKINGEST_DATABASE_NETWORK", "rockingest-database-network-copy");
  assert.throws(() => validateReleaseEnvironment(candidate, { allowExample: true }),
    /resource_identity_invalid:ROCKINGEST_DATABASE_NETWORK/u);
});

test("Compose keeps databases private and publishes only the gateway", () => {
  const model = renderCompose(environmentPath.pathname);
  const publicDatabase = structuredClone(model);
  publicDatabase.services.database.ports = [{ host_ip: "0.0.0.0", published: 5432, target: 5432 }];
  assert.throws(() => validateRenderedCompose(publicDatabase, environment, { allowExample: true }),
    /private_service_published:database/u);

  const providerWorker = structuredClone(model);
  providerWorker.services["ingestion-worker"].networks.providers = {};
  assert.throws(() => validateRenderedCompose(providerWorker, environment, { allowExample: true }),
    /service_networks_invalid:ingestion-worker/u);
});

test("backup keeps Restic local and has only the pinned compute egress boundary", () => {
  const model = renderCompose(environmentPath.pathname);
  assert.deepEqual(Object.keys(model.services.backup.networks), ["compute-egress", "database"]);
  assert.equal(model.services.backup.environment.RESTIC_REPOSITORY,
    "/var/lib/rockingest/restic-repository");
  assert.equal(model.services.backup.environment.AWS_ACCESS_KEY_ID_FILE, undefined);
  assert.equal(model.services.backup.environment.AWS_SECRET_ACCESS_KEY_FILE, undefined);
  assert.equal(model.secrets.restic_access_key_id, undefined);
  assert.equal(model.secrets.restic_secret_access_key, undefined);
  assert.equal(model.services.backup.environment.RESTORE_COMPUTE_MODE, "remote");
  assert.equal(model.services.backup.environment.RESTORE_COMPUTE_HOST, "192.168.8.163");
  assert.equal(model.services.backup.environment.RESTORE_COMPUTE_USER, "strongsidecar");
  assert.equal(model.services.backup.networks["compute-egress"].gw_priority, 1);
  assert.equal(model.secrets.restore_compute_registry_config, undefined);

  const missingRepositoryVolume = structuredClone(model);
  delete missingRepositoryVolume.volumes.backup_repository;
  assert.throws(() => validateRenderedCompose(missingRepositoryVolume, environment,
    { allowExample: true }), /durable_volumes_not_external/u);

  const wrongRepositoryMount = structuredClone(model);
  const repositoryMount = wrongRepositoryMount.services.backup.volumes.find(
    (mount) => mount.source === "backup_repository"
  );
  repositoryMount.target = "/var/lib/rockingest/other-repository";
  assert.throws(() => validateRenderedCompose(wrongRepositoryMount, environment,
    { allowExample: true }), /backup_mounts_invalid/u);

  const backupEgress = structuredClone(model);
  backupEgress.services.backup.networks["backup-egress"] = null;
  assert.throws(() => validateRenderedCompose(backupEgress, environment,
    { allowExample: true }), /service_networks_invalid:backup/u);

  const localFallback = structuredClone(model);
  localFallback.services.backup.environment.RESTORE_COMPUTE_MODE = "local";
  assert.throws(() => validateRenderedCompose(localFallback, environment,
    { allowExample: true }), /backup_restore_compute_boundary_invalid/u);

  const missingComputeEgress = structuredClone(model);
  delete missingComputeEgress.services.backup.networks["compute-egress"];
  assert.throws(() => validateRenderedCompose(missingComputeEgress, environment,
    { allowExample: true }), /service_networks_invalid:backup/u);

  const wrongComputeRoute = structuredClone(model);
  wrongComputeRoute.services.backup.networks["compute-egress"].gw_priority = 0;
  assert.throws(() => validateRenderedCompose(wrongComputeRoute, environment,
    { allowExample: true }), /backup_compute_route_invalid/u);

  const wrongComputeHost = new Map(environment);
  wrongComputeHost.set("ROCKINGEST_RESTORE_COMPUTE_HOST", "192.168.8.164");
  assert.throws(() => validateReleaseEnvironment(wrongComputeHost, { allowExample: true }),
    /restore_compute_host_invalid/u);

  const declaredBackupEgress = structuredClone(model);
  declaredBackupEgress.networks["backup-egress"] = {
    name: "rockingest-backup-egress-v1", external: true
  };
  assert.throws(() => validateRenderedCompose(declaredBackupEgress, environment,
    { allowExample: true }), /external_network_boundary_invalid/u);

  const cloudCredentialEnvironment = structuredClone(model);
  cloudCredentialEnvironment.services.backup.environment.AWS_ACCESS_KEY_ID_FILE =
    "/run/secrets/restic-access-key-id";
  assert.throws(() => validateRenderedCompose(cloudCredentialEnvironment, environment,
    { allowExample: true }), /backup_cloud_credentials_forbidden/u);

  const cloudCredentialSecret = structuredClone(model);
  cloudCredentialSecret.secrets.restic_access_key_id = { file: "/tmp/forbidden" };
  assert.throws(() => validateRenderedCompose(cloudCredentialSecret, environment,
    { allowExample: true }), /secret_declaration_set_invalid/u);
});

test("the sole production Compose input contains isolated automation profiles", () => {
  const model = renderCompose(environmentPath.pathname);
  assert.deepEqual(model.services["auto-patch"].profiles, ["auto-patch"]);
  assert.deepEqual(model.services["codex-runtime-review"].profiles, ["codex-review"]);
  assert.deepEqual(model.services["codex-candidate-review"].profiles, ["codex-review"]);
  assert.deepEqual(model.services.backup.profiles, ["backup"]);
  assert.deepEqual(Object.keys(model.services).sort(), [
    "api", "auto-patch", "backup", "codex-candidate-review", "codex-runtime-review",
    "database", "gateway", "ingestion-worker", "migration", "model-budget-proxy",
    "runtime-access", "web", "web-capture",
  ]);
  assert.doesNotThrow(() => validateRenderedCompose(model, environment, { allowExample: true }));

  const missingPrivateHome = structuredClone(model);
  missingPrivateHome.services["auto-patch"].command =
    missingPrivateHome.services["auto-patch"].command.map((part) =>
      part.replace('install -d -m 0700 -- "$$HOME"\n', ""));
  assert.throws(() => validateRenderedCompose(missingPrivateHome, environment,
    { allowExample: true }), /automation_private_home_missing/u);
});

test("scratch filesystems render as one exact portable mount per service", () => {
  const model = renderCompose(environmentPath.pathname);
  const expected = new Map([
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
  assert.equal(model.services.database.tmpfs, undefined);
  for (const [serviceName, mount] of expected) {
    assert.deepEqual(model.services[serviceName].tmpfs, [mount]);
  }
  assert.doesNotThrow(() => validateRenderedCompose(model, environment, { allowExample: true }));

  const splitOptions = structuredClone(model);
  splitOptions.services.migration.tmpfs = [
    "/tmp:rw", "noexec", "nosuid", "nodev", "size=32m", "uid=10001", "gid=10001", "mode=0700"
  ];
  assert.throws(() => validateRenderedCompose(splitOptions, environment, { allowExample: true }),
    /compose_tmpfs_invalid:migration/u);

  const wrongOwner = structuredClone(model);
  wrongOwner.services.api.tmpfs = [
    "/tmp:rw,noexec,nosuid,nodev,size=64m,uid=0,gid=0,mode=0700"
  ];
  assert.throws(() => validateRenderedCompose(wrongOwner, environment, { allowExample: true }),
    /compose_tmpfs_invalid:api/u);

  const databaseScratch = structuredClone(model);
  databaseScratch.services.database.tmpfs = ["/tmp:rw,noexec,nosuid,nodev,size=32m,mode=0700"];
  assert.throws(() => validateRenderedCompose(databaseScratch, environment, { allowExample: true }),
    /compose_tmpfs_invalid:database/u);
});

test("automation profiles reject host binds and network-boundary drift", () => {
  const model = renderCompose(environmentPath.pathname);
  const hostBind = structuredClone(model);
  hostBind.services["auto-patch"].volumes.push({
    type: "bind", source: "/tmp/source", target: "/app/source",
  });
  assert.throws(() => validateRenderedCompose(hostBind, environment, { allowExample: true }),
    /compose_source_bind:auto-patch/u);

  const directEgress = structuredClone(model);
  directEgress.services["codex-runtime-review"].networks["model-egress"] = {};
  assert.throws(() => validateRenderedCompose(directEgress, environment, { allowExample: true }),
    /service_networks_invalid:codex-runtime-review/u);

  const composeManagedInternal = structuredClone(model);
  composeManagedInternal.networks["model-client"].external = false;
  composeManagedInternal.networks["model-client"].internal = true;
  assert.throws(() => validateRenderedCompose(composeManagedInternal, environment, { allowExample: true }),
    /external_network_boundary_invalid/u);
});

test("only the proxy can decrypt credentials or reach model egress", () => {
  const model = renderCompose(environmentPath.pathname);
  const leakedKey = structuredClone(model);
  leakedKey.services["codex-runtime-review"].secrets.push({
    source: "model_credential_private_key",
    target: "private-key"
  });
  assert.throws(() => validateRenderedCompose(leakedKey, environment, { allowExample: true }),
    /secret_consumers_invalid:model_credential_private_key/u);

  const proxyWithoutEgress = structuredClone(model);
  delete proxyWithoutEgress.services["model-budget-proxy"].networks["model-egress"];
  assert.throws(() => validateRenderedCompose(proxyWithoutEgress, environment, { allowExample: true }),
    /service_networks_invalid:model-budget-proxy/u);
});

test("GitHub and backup credentials have one exact controller each", () => {
  const model = renderCompose(environmentPath.pathname);
  const leakedPat = structuredClone(model);
  leakedPat.services.api.secrets.push({ source: "github_automation_pat", target: "github-pat" });
  assert.throws(() => validateRenderedCompose(leakedPat, environment, { allowExample: true }),
    /secret_consumers_invalid:github_automation_pat/u);

  const leakedRestic = structuredClone(model);
  leakedRestic.services["auto-patch"].secrets.push({
    source: "restic_repository_password", target: "restic-password"
  });
  assert.throws(() => validateRenderedCompose(leakedRestic, environment, { allowExample: true }),
    /secret_consumers_invalid:restic_repository_password/u);

  const leakedBackupPassword = structuredClone(model);
  leakedBackupPassword.services.backup.secrets.push({
    source: "backup_password", target: "backup-role-password"
  });
  assert.throws(() => validateRenderedCompose(leakedBackupPassword, environment, { allowExample: true }),
    /secret_consumers_invalid:backup_password/u);
});

test("database role credentials have exact least-privilege consumers", () => {
  const model = renderCompose(environmentPath.pathname);

  const leakedApiPassword = structuredClone(model);
  leakedApiPassword.services.api.secrets.push({ source: "api_password", target: "api-password" });
  assert.throws(() => validateRenderedCompose(leakedApiPassword, environment, { allowExample: true }),
    /secret_consumers_invalid:api_password/u);

  const leakedProxyDatabase = structuredClone(model);
  leakedProxyDatabase.services["auto-patch"].secrets.push({
    source: "model_proxy_database_url", target: "model-proxy-database-url"
  });
  assert.throws(() => validateRenderedCompose(leakedProxyDatabase, environment, { allowExample: true }),
    /secret_consumers_invalid:model_proxy_database_url/u);

  const runtimeApi = structuredClone(model);
  runtimeApi.services.api.secrets = runtimeApi.services.api.secrets.filter(
    (secret) => secret.source !== "api_database_url"
  );
  runtimeApi.services.api.secrets.push({ source: "runtime_database_url", target: "runtime-database-url" });
  assert.throws(() => validateRenderedCompose(runtimeApi, environment, { allowExample: true }),
    /secret_declaration_set_invalid/u);
});

test("database role reconciliation is deferred only for the root deployment phase", () => {
  const model = renderCompose(environmentPath.pathname);
  assert.equal(model.services.database.environment.ROCKINGEST_DEFER_ROLE_RECONCILIATION, "true");
  assert.doesNotThrow(() => validateRenderedCompose(model, environment, { allowExample: true }));

  const missingDefer = structuredClone(model);
  delete missingDefer.services.database.environment.ROCKINGEST_DEFER_ROLE_RECONCILIATION;
  assert.throws(() => validateRenderedCompose(missingDefer, environment, { allowExample: true }),
    /database_role_reconciliation_defer_invalid/u);

  const falseDefer = structuredClone(model);
  falseDefer.services.database.environment.ROCKINGEST_DEFER_ROLE_RECONCILIATION = "false";
  assert.throws(() => validateRenderedCompose(falseDefer, environment, { allowExample: true }),
    /database_role_reconciliation_defer_invalid/u);

  const leakedDefer = structuredClone(model);
  leakedDefer.services.api.environment.ROCKINGEST_DEFER_ROLE_RECONCILIATION = "true";
  assert.throws(() => validateRenderedCompose(leakedDefer, environment, { allowExample: true }),
    /database_role_reconciliation_defer_scope_invalid:api/u);
});

test("database utilities do not receive provider configuration", () => {
  const model = renderCompose(environmentPath.pathname);
  for (const serviceName of ["migration", "runtime-access"]) {
    assert.equal(model.services[serviceName].environment?.PLATFORM_API_ORIGIN, undefined);
    assert.equal(model.services[serviceName].environment?.ROCKDB_API_ORIGIN, undefined);
  }
  assert.doesNotThrow(() => validateRenderedCompose(model, environment, { allowExample: true }));

  const providerConfigured = structuredClone(model);
  providerConfigured.services.migration.environment = {
    PLATFORM_API_ORIGIN: "http://platform-api:3200",
    ROCKDB_API_ORIGIN: "http://rockdb-api:3200"
  };
  assert.throws(() => validateRenderedCompose(providerConfigured, environment, { allowExample: true }),
    /database_utility_provider_configuration_forbidden:migration/u);
});

test("database URL files bind each distinct password to its exact role", () => {
  const password = (name) => `${name}-password-${"x".repeat(40)}`;
  const entries = [["MIGRATOR", "climbing_migrator"], ["RUNTIME", "climbing_runtime"],
    ["BACKUP", "climbing_backup"], ["API", "climbing_api"],
    ["MODEL_PROXY", "climbing_model_proxy"]];
  const values = new Map([[
    "ROCKINGEST_BOOTSTRAP_PASSWORD_FILE", `${password("bootstrap")}\n`
  ]]);
  for (const [key, role] of entries) {
    const value = password(key.toLowerCase());
    values.set(`ROCKINGEST_${key}_PASSWORD_FILE`, `${value}\n`);
    values.set(`ROCKINGEST_${key}_DATABASE_URL_FILE`,
      `postgresql://${role}:${value}@database:5432/climbing_guide_ingest\n`);
  }
  assert.doesNotThrow(() => validateDatabaseSecretValues(values));

  const wrongRole = new Map(values);
  wrongRole.set("ROCKINGEST_API_DATABASE_URL_FILE",
    `postgresql://climbing_runtime:${password("api")}@database:5432/climbing_guide_ingest\n`);
  assert.throws(() => validateDatabaseSecretValues(wrongRole), /database_url_invalid:climbing_api/u);

  const reusedPassword = new Map(values);
  reusedPassword.set("ROCKINGEST_API_PASSWORD_FILE", `${password("runtime")}\n`);
  reusedPassword.set("ROCKINGEST_API_DATABASE_URL_FILE",
    `postgresql://climbing_api:${password("runtime")}@database:5432/climbing_guide_ingest\n`);
  assert.throws(() => validateDatabaseSecretValues(reusedPassword), /database_passwords_not_distinct/u);
});

test("resource and loopback limits are release-locked", () => {
  const model = renderCompose(environmentPath.pathname);
  const sharedAutomationGit = new Map(environment);
  sharedAutomationGit.set("ROCKINGEST_AUTOMATION_GIT_VOLUME", "rockingest-automation-git-shared");
  assert.throws(() => validateReleaseEnvironment(sharedAutomationGit, { allowExample: true }),
    /automation_git_volume_not_release_bound/u);

  const wrongAutomationSource = structuredClone(model);
  wrongAutomationSource.services["auto-patch"].environment.ROCKINGEST_RELEASE_TREE = "f".repeat(40);
  assert.throws(() => validateRenderedCompose(wrongAutomationSource, environment, { allowExample: true }),
    /automation_source_identity_invalid/u);

  const excessMemory = structuredClone(model);
  excessMemory.services["ingestion-worker"].mem_limit = "3g";
  assert.throws(() => validateRenderedCompose(excessMemory, environment, { allowExample: true }),
    /compose_memory_limit_invalid:ingestion-worker/u);

  const publicMonitoring = structuredClone(model);
  publicMonitoring.services.api.ports[0].host_ip = "0.0.0.0";
  assert.throws(() => validateRenderedCompose(publicMonitoring, environment, { allowExample: true }),
    /monitoring_publication_invalid/u);

  const excessBackupCapability = structuredClone(model);
  excessBackupCapability.services.backup.cap_add.push("DAC_OVERRIDE");
  assert.throws(() => validateRenderedCompose(excessBackupCapability, environment, { allowExample: true }),
    /compose_cap_add_invalid:backup/u);

  const persistentResticCache = structuredClone(model);
  persistentResticCache.services.backup.environment.XDG_CACHE_HOME = "/root/.cache";
  assert.throws(() => validateRenderedCompose(persistentResticCache, environment, { allowExample: true }),
    /backup_cache_not_ephemeral/u);
});

test("upstream keys and legacy Codex auth mounts are structurally forbidden", () => {
  const model = renderCompose(environmentPath.pathname);
  const upstreamKey = structuredClone(model);
  upstreamKey.services["auto-patch"].environment.OPENAI_API_KEY = "forbidden";
  assert.throws(() => validateRenderedCompose(upstreamKey, environment, { allowExample: true }),
    /upstream_key_environment_forbidden/u);

  const codexAuth = structuredClone(model);
  codexAuth.services["codex-runtime-review"].environment.CODEX_AUTH_FILE = "/run/secrets/auth";
  assert.throws(() => validateRenderedCompose(codexAuth, environment, { allowExample: true }),
    /codex_auth_mount_forbidden/u);
});
