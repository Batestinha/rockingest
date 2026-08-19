import assert from "node:assert/strict";
import test from "node:test";

process.env.DATABASE_URL ??= "postgres://user:pass@localhost:5432/climbing_test";
process.env.TOPOMARE_API_ORIGIN ??= "https://api.topomare.test";

const { CLIMBING_INGEST_CANONICAL_ORIGIN, parseApiConfig } = await import("./config.js");
const { TOPOMARE_INTERNAL_API_ORIGIN } = await import("./topomareBrowser.js");

const valid = {
  DATABASE_URL: "postgres://user:pass@localhost:5432/climbing_test",
  TOPOMARE_API_ORIGIN: "https://api.topomare.test"
};

test("requires an exact Central transport distinct from the fixed public browser origin", () => {
  const parsed = parseApiConfig(valid);
  assert.equal(parsed.TOPOMARE_API_ORIGIN, valid.TOPOMARE_API_ORIGIN);
  assert.equal(CLIMBING_INGEST_CANONICAL_ORIGIN, "https://rockingest.topomare.de");
  assert.equal(
    parseApiConfig({ ...valid, TOPOMARE_API_ORIGIN: TOPOMARE_INTERNAL_API_ORIGIN }).TOPOMARE_API_ORIGIN,
    TOPOMARE_INTERNAL_API_ORIGIN
  );

  for (const TOPOMARE_API_ORIGIN of [
    "http://api.topomare.test",
    "http://topomare-central-api",
    "http://topomare-central-api:3201",
    "http://topomare-central-api:3200/path",
    "https://user:secret@api.topomare.test",
    "https://api.topomare.test:8443",
    "https://api.topomare.test/path",
    CLIMBING_INGEST_CANONICAL_ORIGIN
  ]) {
    assert.throws(() => parseApiConfig({ ...valid, TOPOMARE_API_ORIGIN }));
  }
});
