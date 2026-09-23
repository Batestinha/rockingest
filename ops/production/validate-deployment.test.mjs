import assert from "node:assert/strict";
import { mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { pendingHeavyWork } from "./pending-heavy-work.mjs";
import {
  parseEnvironment,
  renderCompose,
  validateCodexAuthDirectoryMetadata,
  validateCodexAuthDocument,
  validateCodexAuthFileMetadata,
  validateCatalogProviderBoundary,
  validateCatalogProviderSecretValues,
  validateComposeSourceContract,
  validateDatabaseSecretValues,
  validateImageReference,
  validateReleaseEnvironment,
  validateRenderedCompose,
  validateResticRepository,
  validateSecretFileMetadata,
} from "./validate-deployment.mjs";

const environmentPath = new URL("./.env.example", import.meta.url);
const environment = parseEnvironment(await readFile(environmentPath, "utf8"));
const composeSource = await readFile(new URL("./compose.yaml", import.meta.url), "utf8");

function metadata({ uid = 0, gid = 0, mode = 0o100400, size = 100, nlink = 1, directory = false, symlink = false } = {}) {
  return {
    uid, gid, mode, size, nlink,
    isFile: () => !directory,
    isDirectory: () => directory,
    isSymbolicLink: () => symlink,
  };
}

test("the documented subscription release renders and validates", () => {
  const model = renderCompose(environmentPath.pathname);
  assert.doesNotThrow(() => validateRenderedCompose(model, environment, { allowExample: true }));
  assert.throws(() => validateReleaseEnvironment(environment), /image_documentation_only/u);
  assert.deepEqual(Object.keys(model.services).sort(), [
    "api", "auto-patch", "backup", "codex-candidate-review", "codex-runtime-review",
    "database", "gateway", "ingestion-worker", "migration", "runtime-access", "web", "web-capture",
  ]);
  assert.equal(model.services["model-budget-proxy"], undefined);
});

test("Codex auth bind safety is explicit in the production Compose source", () => {
  assert.doesNotThrow(() => validateComposeSourceContract(composeSource));
  assert.throws(
    () => validateComposeSourceContract(composeSource.replace(
      "bind: { create_host_path: false, propagation: rprivate }",
      "bind: { create_host_path: true, propagation: rprivate }"
    )),
    /compose_codex_auth_bind_invalid:auto-patch/u
  );
  assert.throws(
    () => validateComposeSourceContract(composeSource.replace(
      "bind: { create_host_path: false, propagation: rprivate }",
      "bind: { create_host_path: false }"
    )),
    /compose_codex_auth_bind_invalid:auto-patch/u
  );
});

test("cutover phases reject a mismatched migration ceiling", () => {
  for (const [phase, ceiling] of [["local_parser_releases", "030_local_parser_releases.sql"], ["evidence_review", "039_codex_account_login.sql"], ["evidence_review", "043_required_document_review.sql"], ["evidence_review", "044_ocr_processing_generations.sql"], ["evidence_review", "045_source_queue_workflow.sql"]]) {
    const accepted = new Map(environment); accepted.set("ROCKINGEST_CUTOVER_PHASE", phase); accepted.set("ROCKINGEST_MIGRATION_CEILING", ceiling);
    assert.doesNotThrow(() => validateReleaseEnvironment(accepted, { allowExample: true }));
  }
  const mismatched = new Map(environment);
  mismatched.set("ROCKINGEST_CUTOVER_PHASE", "subscription_additive");
  mismatched.set("ROCKINGEST_MIGRATION_CEILING", "029_immutable_source_artifacts.sql");
  assert.throws(
    () => validateReleaseEnvironment(mismatched, { allowExample: true }),
    /migration_cutover_pair_invalid/u
  );

  const unknown = new Map(environment);
  unknown.set("ROCKINGEST_CUTOVER_PHASE", "unreviewed_phase");
  assert.throws(
    () => validateReleaseEnvironment(unknown, { allowExample: true }),
    /migration_cutover_pair_invalid/u
  );
});

test("the two Catalog machine credentials are exact API-only mounts with distinct protected values", () => {
  const model = renderCompose(environmentPath.pathname);
  assert.doesNotThrow(() => validateCatalogProviderBoundary(model, environment));
  for (const name of ["catalog_evidence_token", "catalog_source_token", "catalog_provider_tls_cert", "catalog_provider_tls_key"]) {
    const leaked = structuredClone(model); leaked.services["ingestion-worker"].secrets.push({ source: name, target: name });
    assert.throws(() => validateCatalogProviderBoundary(leaked, environment), /secret_scope_invalid/u);
    const missing = structuredClone(model); delete missing.secrets[name];
    assert.throws(() => validateCatalogProviderBoundary(missing, environment), /secret_file_invalid/u);
    const wrong = structuredClone(model); wrong.services.api.secrets.find(secret => secret.source === name).target = "internal-mutation-token";
    assert.throws(() => validateCatalogProviderBoundary(wrong, environment), /secret_mount_invalid/u);
  }
  for (const key of ["ROCKINGEST_CATALOG_EVIDENCE_TOKEN_FILE", "ROCKINGEST_CATALOG_SOURCE_TOKEN_FILE", "ROCKINGEST_CATALOG_PROVIDER_TLS_CERT_FILE", "ROCKINGEST_CATALOG_PROVIDER_TLS_KEY_FILE"]) {
    assert.doesNotThrow(() => validateSecretFileMetadata(key, metadata({ gid: 62005, mode: 0o100440 })));
    for (const bad of [{ gid: 0 }, { mode: 0o100444 }, { uid: 62005 }, { nlink: 2 }, { symlink: true }]) {
      assert.throws(() => validateSecretFileMetadata(key, metadata({ gid: 62005, mode: 0o100440, ...bad })));
    }
    const missing = new Map(environment); missing.delete(key);
    assert.throws(() => validateReleaseEnvironment(missing, { allowExample: true }), /environment_missing/u);
    const alias = new Map(environment); alias.set(key, environment.get("ROCKINGEST_INTERNAL_MUTATION_TOKEN_FILE"));
    assert.throws(() => validateReleaseEnvironment(alias, { allowExample: true }), /secret_paths_not_distinct/u);
  }
  const values = new Map([["ROCKINGEST_CATALOG_EVIDENCE_TOKEN_FILE", "e".repeat(40)],
    ["ROCKINGEST_CATALOG_SOURCE_TOKEN_FILE", "s".repeat(40)], ["ROCKINGEST_INTERNAL_MUTATION_TOKEN_FILE", "i".repeat(40)]]);
  assert.doesNotThrow(() => validateCatalogProviderSecretValues(values));
  for (const bad of ["short", "x".repeat(513), "i".repeat(40), "s".repeat(40)]) {
    const changed = new Map(values); changed.set("ROCKINGEST_CATALOG_EVIDENCE_TOKEN_FILE", bad);
    assert.throws(() => validateCatalogProviderSecretValues(changed));
  }
  const exposed = structuredClone(model); exposed.services.api.ports.push({ target: 4103, published: "4103" });
  assert.throws(() => validateCatalogProviderBoundary(exposed, environment), /tls_host_port_forbidden/u);
  const missingAlias = structuredClone(model); delete missingAlias.services.api.networks.providers.aliases;
  assert.throws(() => validateCatalogProviderBoundary(missingAlias, environment), /tls_alias_invalid/u);
});

test("only the three Codex controllers receive the auth mount and scoped restricted egress", () => {
  const model = renderCompose(environmentPath.pathname);
  const controllers = ["auto-patch", "codex-runtime-review", "codex-candidate-review"];
  for (const [name, service] of Object.entries(model.services)) {
    const authMounts = (service.volumes ?? []).filter((mount) =>
      typeof mount === "object" && mount.target === "/etc/topomare/rockingest/secrets/codex-subscription");
    if (controllers.includes(name)) {
      assert.equal(authMounts.length, 1);
      assert.equal(service.environment.CODEX_SUBSCRIPTION_AUTH_FILE,
        "/etc/topomare/rockingest/secrets/codex-subscription/auth.json");
      if (name === "auto-patch") {
        assert.deepEqual(Object.keys(service.networks).sort(), ["automation-egress", "database"]);
      } else {
        assert.deepEqual(Object.keys(service.networks).sort(), ["codex-subscription-egress", "database"]);
      }
    } else {
      assert.equal(authMounts.length, 0);
      assert.equal(service.environment?.CODEX_SUBSCRIPTION_AUTH_FILE, undefined);
      assert.ok(!Object.keys(service.networks ?? {}).includes("codex-subscription-egress"));
    }
  }

  const leakedMount = structuredClone(model);
  leakedMount.services.api.volumes.push(structuredClone(model.services["codex-runtime-review"].volumes[1]));
  assert.throws(() => validateRenderedCompose(leakedMount, environment, { allowExample: true }),
    /compose_source_bind:api/u);

  const arbitraryEgress = structuredClone(model);
  arbitraryEgress.services["codex-runtime-review"].networks.providers = {};
  assert.throws(() => validateRenderedCompose(arbitraryEgress, environment, { allowExample: true }),
    /service_networks_invalid:codex-runtime-review/u);

  const splitDefaultRoute = structuredClone(model);
  splitDefaultRoute.services["auto-patch"].networks["codex-subscription-egress"] = {};
  assert.throws(() => validateRenderedCompose(splitDefaultRoute, environment, { allowExample: true }),
    /service_networks_invalid:auto-patch/u);
});

test("proxy, API-key, pricing, and budget remnants fail validation", () => {
  for (const key of [
    "ROCKINGEST_MODEL_PROXY_CLIENT_TOKEN_FILE",
    "ROCKINGEST_OPENAI_API_KEY_FILE",
    "ROCKINGEST_MODEL_PRICE_CATALOG_FILE",
    "ROCKINGEST_MONTHLY_BUDGET_EUR",
  ]) {
    const candidate = new Map(environment);
    candidate.set(key, "/forbidden");
    assert.throws(() => validateReleaseEnvironment(candidate, { allowExample: true }),
      new RegExp(`retired_api_control_environment_forbidden:${key}`));
  }
  const model = renderCompose(environmentPath.pathname);
  const upstreamKey = structuredClone(model);
  upstreamKey.services["auto-patch"].environment.OPENAI_API_KEY = "forbidden";
  assert.throws(() => validateRenderedCompose(upstreamKey, environment, { allowExample: true }),
    /retired_api_control_compose_forbidden/u);
  const apiOrigin = structuredClone(model);
  apiOrigin.services["codex-runtime-review"].environment.UPSTREAM = "https://api.openai.com";
  assert.throws(() => validateRenderedCompose(apiOrigin, environment, { allowExample: true }),
    /retired_api_control_compose_forbidden/u);
});

test("Codex auth metadata and document validation fail closed", () => {
  assert.doesNotThrow(() => validateCodexAuthDirectoryMetadata(metadata({ directory: true, mode: 0o40700 })));
  assert.throws(() => validateCodexAuthDirectoryMetadata(metadata({ directory: true, mode: 0o40750 })),
    /codex_auth_directory_permissions_invalid/u);
  assert.doesNotThrow(() => validateCodexAuthFileMetadata(metadata()));
  assert.throws(() => validateCodexAuthFileMetadata(metadata({ mode: 0o100440 })),
    /codex_auth_permissions_invalid/u);
  assert.throws(() => validateCodexAuthFileMetadata(metadata({ nlink: 2 })),
    /codex_auth_link_count_invalid/u);
  assert.throws(() => validateCodexAuthFileMetadata(metadata({ symlink: true })),
    /codex_auth_file_invalid/u);

  const valid = { auth_mode: "chatgpt", tokens: { account_id: "stable-account" } };
  assert.doesNotThrow(() => validateCodexAuthDocument(valid));
  assert.throws(() => validateCodexAuthDocument({ ...valid, auth_mode: "apikey" }),
    /codex_auth_mode_invalid/u);
  assert.throws(() => validateCodexAuthDocument({ ...valid, OPENAI_API_KEY: "secret" }),
    /codex_auth_mode_invalid/u);
  assert.throws(() => validateCodexAuthDocument({ auth_mode: "chatgpt", tokens: {} }),
    /codex_auth_account_identity_invalid/u);
});

test("service-owned and catalog secret metadata have exact independent ownership boundaries", () => {
  const serviceOwned = [
    "ROCKINGEST_MIGRATOR_DATABASE_URL_FILE",
    "ROCKINGEST_RUNTIME_DATABASE_URL_FILE",
    "ROCKINGEST_API_DATABASE_URL_FILE",
    "ROCKINGEST_INTERNAL_MUTATION_TOKEN_FILE",
  ];
  for (const key of serviceOwned) {
    assert.doesNotThrow(() => validateSecretFileMetadata(
      key, metadata({ uid: 62005, gid: 62005, mode: 0o100400 })
    ));
    for (const invalid of [{ uid: 0 }, { gid: 0 }, { mode: 0o100440 }, { mode: 0o100600 },
      { nlink: 2 }, { symlink: true }]) {
      assert.throws(() => validateSecretFileMetadata(key,
        metadata({ uid: 62005, gid: 62005, mode: 0o100400, ...invalid })));
    }
  }
  assert.doesNotThrow(() => validateSecretFileMetadata(
    "ROCKINGEST_BACKUP_DATABASE_URL_FILE", metadata()
  ));
  assert.throws(() => validateSecretFileMetadata(
    "ROCKINGEST_OPENAI_API_KEY_FILE", metadata()
  ), /secret_key_invalid/u);

  const password = (name) => `${name}-${"x".repeat(40)}`;
  const roles = [
    ["MIGRATOR", "climbing_migrator"],
    ["RUNTIME", "climbing_runtime"],
    ["BACKUP", "climbing_backup"],
    ["API", "climbing_api"],
  ];
  const values = new Map([["ROCKINGEST_BOOTSTRAP_PASSWORD_FILE", `${password("bootstrap")}\n`]]);
  for (const [key, role] of roles) {
    const value = password(key.toLowerCase());
    values.set(`ROCKINGEST_${key}_PASSWORD_FILE`, `${value}\n`);
    values.set(`ROCKINGEST_${key}_DATABASE_URL_FILE`,
      `postgresql://${role}:${value}@database:5432/climbing_guide_ingest\n`);
  }
  assert.doesNotThrow(() => validateDatabaseSecretValues(values));
});

test("commissioned local registry images pass the complete deployment contract without accepting mutable or foreign references", async () => {
  const temporary = await mkdtemp(join(tmpdir(), "rockingest-local-deployment-"));
  try {
    for (const host of ["127.0.0.1", "169.254.74.1"]) {
      const selected = new Map(environment);
      for (const [key, value] of selected) {
        if (!key.endsWith("_IMAGE")) continue;
        const role = value.match(/rockingest-([^/@]+)@sha256:/u)?.[1];
        assert.ok(role, `missing image role for ${key}`);
        selected.set(key, `${host}:5055/topomare/rockingest-${role}@sha256:${"12".repeat(32)}`);
      }
      const selectedPath = join(temporary, `${host}.env`);
      await writeFile(selectedPath, [...selected].map(([key, value]) => `${key}=${value}`).join("\n") + "\n");
      const model = renderCompose(selectedPath);
      assert.doesNotThrow(() => validateRenderedCompose(model, selected, { allowExample: true }));
    }
  } finally { await rm(temporary, { recursive: true, force: true }); }
  for (const repository of [
    "169.254.74.1:5055/topomare/rockingest-api:latest", "169.254.74.1:5056/topomare/rockingest-api",
    "169.254.74.2:5055/topomare/rockingest-api", "169.254.74.1:5055/other/rockingest-api",
    "169.254.74.1:5055/topomare/rockdb-api", "ghcr.io/batestinha/rockingest-api:latest",
    "169.254.74.1:5055/topomare/rockingest-api/../automation",
  ]) assert.throws(() => validateImageReference(`${repository}@sha256:${"12".repeat(32)}`, "api"), /image_not_digest_pinned/u);
  assert.throws(() => validateImageReference("169.254.74.1:5055/topomare/rockingest-api:latest", "api"), /image_not_digest_pinned/u);
});

test("images, source binds, resources, and host limits remain release locked", () => {
  const reference = `ghcr.io/batestinha/rockingest-api@sha256:${"12".repeat(32)}`;
  assert.equal(validateImageReference(reference, "api"), reference);
  assert.throws(() => validateImageReference("rockingest-api:latest", "api"),
    /image_not_digest_pinned/u);
  assert.equal(validateResticRepository("/var/lib/topomare/rockingest/restic-repository"),
    "/var/lib/topomare/rockingest/restic-repository");
  const missingAutomationEgress = new Map(environment);
  missingAutomationEgress.delete("ROCKINGEST_AUTOMATION_EGRESS_NETWORK");
  assert.throws(() => validateReleaseEnvironment(missingAutomationEgress, { allowExample: true }),
    /environment_missing:ROCKINGEST_AUTOMATION_EGRESS_NETWORK/u);
  const wrongAutomationEgress = new Map(environment);
  wrongAutomationEgress.set("ROCKINGEST_AUTOMATION_EGRESS_NETWORK", "rockingest-github-egress-v1");
  assert.throws(() => validateReleaseEnvironment(wrongAutomationEgress, { allowExample: true }),
    /resource_names_not_distinct|resource_identity_invalid:ROCKINGEST_AUTOMATION_EGRESS_NETWORK/u);

  const model = renderCompose(environmentPath.pathname);
  assert.ok(model.services.backup.cap_add.includes("DAC_OVERRIDE"));
  for (const serviceName of ["codex-runtime-review", "codex-candidate-review"]) {
    assert.ok(model.services[serviceName].cap_add.includes("DAC_READ_SEARCH"));
    assert.ok(!model.services[serviceName].cap_add.includes("DAC_OVERRIDE"));
    const missingEvidenceRead = structuredClone(model);
    missingEvidenceRead.services[serviceName].cap_add = missingEvidenceRead.services[serviceName].cap_add
      .filter((capability) => capability !== "DAC_READ_SEARCH");
    assert.throws(
      () => validateRenderedCompose(missingEvidenceRead, environment, { allowExample: true }),
      new RegExp(`compose_cap_add_invalid:${serviceName}`, "u")
    );
  }
  for (const capabilities of [
    ["CHOWN", "DAC_READ_SEARCH"],
    ["CHOWN", "DAC_READ_SEARCH", "FOWNER"],
    ["CHOWN", "DAC_OVERRIDE", "DAC_READ_SEARCH", "FOWNER", "SYS_ADMIN"],
  ]) {
    const wrongBackupCapabilities = structuredClone(model);
    wrongBackupCapabilities.services.backup.cap_add = capabilities;
    assert.throws(() => validateRenderedCompose(wrongBackupCapabilities, environment, { allowExample: true }),
      /compose_cap_add_invalid:backup/u);
  }
  const sourceBind = structuredClone(model);
  sourceBind.services["auto-patch"].volumes.push({ type: "bind", source: "/tmp/source", target: "/app/source" });
  assert.throws(() => validateRenderedCompose(sourceBind, environment, { allowExample: true }),
    /compose_source_bind:auto-patch/u);
  const excessiveMemory = structuredClone(model);
  excessiveMemory.services["ingestion-worker"].mem_limit = "3g";
  assert.throws(() => validateRenderedCompose(excessiveMemory, environment, { allowExample: true }),
    /compose_memory_limit_invalid:ingestion-worker/u);
});

test("pending heavy work includes interrupted last items and retains due-time and read-only boundaries", async () => {
  const workClass = (queued) => ({ queued: queued ? 1 : 0, active: 0, oldestQueuedAt: null });
  const job = (foreground, background) => ({ foreground: workClass(foreground),
    background: workClass(background), lastCompletedAt: null });
  const queries = [];
  const database = { query: async (sql, values) => {
    queries.push({ sql, values });
    assert.match(sql, /^SELECT EXISTS /u);
    assert.doesNotMatch(sql, /\b(INSERT|UPDATE|DELETE|FOR UPDATE|SKIP LOCKED)\b/u);
    const interruptedIngestion = sql.includes("FROM ingestion_runs WHERE status IN ('queued','processing')");
    const interruptedCodex = sql.includes("FROM codex_jobs") && sql.includes("state = 'running' OR");
    return { rows: [{ pending: interruptedIngestion || interruptedCodex }] };
  } };
  const pending = await pendingHeavyWork(database);
  assert.deepEqual(pending, { "rockingest-capture": job(false, false),
    "rockingest-ingestion": job(true, true),
    "rockingest-runtime-review": job(false, true),
    "rockingest-candidate-review": job(false, true),
    "rockingest-automation": job(false, true) });
  for (const { sql, values } of queries.filter(({ sql }) => sql.includes("FROM codex_jobs"))) {
    assert.match(sql, /available_at <= now\(\)/u);
    assert.match(sql, /state = 'rate_limited' AND next_retry_at <= now\(\)/u);
    assert.ok(values[0].every((workload) => ["runtime_review", "candidate_review", "targeted_repair", "parser_patch"].includes(workload)));
  }
  const empty = await pendingHeavyWork({ query: async () => ({ rows: [{ pending: false }] }) });
  assert.ok(Object.values(empty).every((hint) => hint.foreground.queued === 0 && hint.background.queued === 0));
});
