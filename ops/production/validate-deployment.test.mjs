import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import {
  parseEnvironment,
  renderCompose,
  validateImageReference,
  validateReleaseEnvironment,
  validateRenderedCompose,
} from "./validate-deployment.mjs";

const environmentPath = new URL("./.env.example", import.meta.url);
const environment = parseEnvironment(await readFile(environmentPath, "utf8"));

test("documentation release renders only in explicit example mode", () => {
  const model = renderCompose(environmentPath.pathname);
  assert.doesNotThrow(() => validateRenderedCompose(model, environment, { allowExample: true }));
  assert.throws(() => validateReleaseEnvironment(environment), /image_documentation_only/u);
});

test("images are immutable without requiring source-history metadata", () => {
  const reference = `ghcr.io/batestinha/rockingest-api@sha256:${"12".repeat(32)}`;
  assert.equal(validateImageReference(reference, "api"), reference);
  assert.throws(() => validateImageReference("rockingest-api:latest", "api"),
    /image_not_digest_pinned/u);
  assert.equal(environment.has("ROCKINGEST_SOURCE_COMMIT"), false);
});

test("provider origins and names are exact runtime facts", () => {
  const candidate = new Map(environment);
  candidate.set("ROCKINGEST_PLATFORM_API_ORIGIN", "https://platform.example.invalid");
  assert.throws(() => validateReleaseEnvironment(candidate, { allowExample: true }),
    /platform_provider_origin_invalid/u);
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

test("the sole production Compose input contains isolated automation profiles", () => {
  const model = renderCompose(environmentPath.pathname);
  assert.deepEqual(model.services["auto-patch"].profiles, ["auto-patch"]);
  assert.deepEqual(model.services["codex-runtime-review"].profiles, ["codex-review"]);
  assert.deepEqual(model.services["codex-candidate-review"].profiles, ["codex-review"]);
  assert.deepEqual(Object.keys(model.services).sort(), [
    "api", "auto-patch", "codex-candidate-review", "codex-runtime-review", "database",
    "gateway", "ingestion-worker", "migration", "runtime-access", "web", "web-capture",
  ]);
});

test("automation profiles reject host binds and network-boundary drift", () => {
  const model = renderCompose(environmentPath.pathname);
  const hostBind = structuredClone(model);
  hostBind.services["auto-patch"].volumes.push({
    type: "bind", source: "/tmp/source", target: "/app/source",
  });
  assert.throws(() => validateRenderedCompose(hostBind, environment, { allowExample: true }),
    /compose_source_bind:auto-patch/u);

  const providerAccess = structuredClone(model);
  providerAccess.services["codex-runtime-review"].networks.providers = {};
  assert.throws(() => validateRenderedCompose(providerAccess, environment, { allowExample: true }),
    /service_networks_invalid:codex-runtime-review/u);
});
