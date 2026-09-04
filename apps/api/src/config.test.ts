import assert from "node:assert/strict";
import test from "node:test";

process.env.DATABASE_URL ??= "postgres://user:pass@localhost:5432/climbing_test";
process.env.PLATFORM_API_ORIGIN ??= "https://platform.topomare.test";
process.env.ROCKDB_API_ORIGIN ??= "https://rockdb.topomare.test";

const { ROCKINGEST_CANONICAL_ORIGIN, parseApiConfig } = await import("./config.js");
const { PLATFORM_INTERNAL_API_ORIGIN, ROCKDB_INTERNAL_API_ORIGIN } = await import("./topomareBrowser.js");

const valid = {
  DATABASE_URL: "postgres://user:pass@localhost:5432/climbing_test",
  PLATFORM_API_ORIGIN: "https://platform.topomare.test",
  ROCKDB_API_ORIGIN: "https://rockdb.topomare.test"
};

test("requires exact distinct Platform and RockDB transports", () => {
  const parsed = parseApiConfig(valid);
  assert.equal(parsed.PLATFORM_API_ORIGIN, valid.PLATFORM_API_ORIGIN);
  assert.equal(parsed.ROCKDB_API_ORIGIN, valid.ROCKDB_API_ORIGIN);
  assert.equal(ROCKINGEST_CANONICAL_ORIGIN, "https://rockingest.topomare.de");
  assert.equal(
    parseApiConfig({ ...valid, PLATFORM_API_ORIGIN: PLATFORM_INTERNAL_API_ORIGIN }).PLATFORM_API_ORIGIN,
    PLATFORM_INTERNAL_API_ORIGIN
  );
  assert.equal(parseApiConfig({ ...valid, ROCKDB_API_ORIGIN: ROCKDB_INTERNAL_API_ORIGIN }).ROCKDB_API_ORIGIN,
    ROCKDB_INTERNAL_API_ORIGIN);

  for (const PLATFORM_API_ORIGIN of [
    "http://api.topomare.test",
    "http://platform-api",
    "http://platform-api:3201",
    "http://platform-api:3200/path",
    "https://user:secret@api.topomare.test",
    "https://api.topomare.test:8443",
    "https://api.topomare.test/path",
    ROCKINGEST_CANONICAL_ORIGIN
  ]) {
    assert.throws(() => parseApiConfig({ ...valid, PLATFORM_API_ORIGIN }));
  }
  assert.throws(() => parseApiConfig({ ...valid, ROCKDB_API_ORIGIN: valid.PLATFORM_API_ORIGIN }));
});

test("uses the same bounded provider timeout accepted by release validation", () => {
  assert.equal(parseApiConfig(valid).PROVIDER_TIMEOUT_MS, 5_000);
  assert.equal(parseApiConfig({ ...valid, PROVIDER_TIMEOUT_MS: "500" }).PROVIDER_TIMEOUT_MS, 500);
  assert.equal(parseApiConfig({ ...valid, PROVIDER_TIMEOUT_MS: "30000" }).PROVIDER_TIMEOUT_MS, 30_000);
  for (const PROVIDER_TIMEOUT_MS of ["499", "30001", "500.5", "not-a-timeout"]) {
    assert.throws(() => parseApiConfig({ ...valid, PROVIDER_TIMEOUT_MS }));
  }
});

test("requires the complete credential and internal-mutation boundary in production", () => {
  const production = {
    ...valid,
    NODE_ENV: "production",
    MODEL_CREDENTIAL_PUBLIC_KEY_FILE: "/run/secrets/model-public-key",
    MODEL_PROXY_CONTROL_TOKEN_FILE: "/run/secrets/model-control-token",
    INTERNAL_MUTATION_TOKEN_FILE: "/run/secrets/internal-mutation-token"
  };
  assert.equal(parseApiConfig(production).NODE_ENV, "production");

  for (const key of [
    "MODEL_CREDENTIAL_PUBLIC_KEY_FILE",
    "MODEL_PROXY_CONTROL_TOKEN_FILE",
    "INTERNAL_MUTATION_TOKEN_FILE"
  ] as const) {
    const missing = { ...production };
    delete missing[key];
    assert.throws(() => parseApiConfig(missing), new RegExp(key));
  }
});

test("permits credential administration to be absent in development but never half-configured", () => {
  assert.equal(parseApiConfig(valid).MODEL_CREDENTIAL_PUBLIC_KEY_FILE, undefined);
  assert.throws(() => parseApiConfig({
    ...valid,
    MODEL_CREDENTIAL_PUBLIC_KEY_FILE: "/run/secrets/model-public-key"
  }), /requires both the public key and proxy control token files/);
  assert.throws(() => parseApiConfig({
    ...valid,
    MODEL_PROXY_CONTROL_TOKEN_FILE: "/run/secrets/model-control-token"
  }), /requires both the public key and proxy control token files/);
});
