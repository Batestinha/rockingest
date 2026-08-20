import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import {
  parseEnvironmentFile,
  validateComposeText,
  validateImageReference,
  validateProduction
} from "./validate.mjs";

const composeUrl = new URL("./compose.yaml", import.meta.url);

test("accepts only digest-qualified image identities", () => {
  assert.doesNotThrow(() => validateImageReference(
    `registry.example/topomare/rockingest-api@sha256:${"1a".repeat(32)}`,
    "API"
  ));
  for (const value of [
    "rockingest-api:latest",
    "registry.example/rockingest-api:1",
    `registry.invalid/rockingest-api@sha256:${"1a".repeat(32)}`,
    `registry.example/rockingest-api@sha256:${"a".repeat(64)}`
  ]) {
    assert.throws(() => validateImageReference(value, "API"));
  }
});

test("production Compose rejects builds, host/source mounts, ports, and merged providers", async () => {
  const source = await readFile(composeUrl, "utf8");
  assert.doesNotThrow(() => validateComposeText(source));
  for (const mutation of [
    `${source}\n# forbidden\nservices:\n  bad:\n    build: .\n`,
    source.replace("    networks: [app, database, providers]", "    ports: [\"4100:4100\"]"),
    source.replace("    networks: [app, database, providers]", "    volumes: [./apps/api:/app/apps/api]"),
    source.replace("ROCKDB_API_ORIGIN:", "PLATFORM_API_ORIGIN:")
  ]) {
    assert.throws(() => validateComposeText(mutation));
  }
});

test("documentation environment passes only in explicit placeholder mode", async () => {
  const environment = parseEnvironmentFile(await readFile(new URL("./.env.example", import.meta.url), "utf8"));
  assert.equal(environment.get("ROCKINGEST_PLATFORM_API_ORIGIN"), "https://platform.internal.example.invalid");
  await assert.doesNotReject(() => validateProduction({
    environmentPath: new URL("./.env.example", import.meta.url),
    allowDocumentationPlaceholders: true
  }));
  await assert.rejects(() => validateProduction({
    environmentPath: new URL("./.env.example", import.meta.url)
  }));
});
