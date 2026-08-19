import assert from "node:assert/strict";
import test from "node:test";

process.env.DATABASE_URL ??= "postgres://user:pass@localhost:5432/climbing_test";
process.env.TOPOMARE_API_ORIGIN ??= "https://api.topomare.test";
process.env.TOPOMARE_CLIMBING_INGEST_TAILSCALE_ORIGIN ??= "https://ingest.example-tailnet.ts.net";

const { CLIMBING_INGEST_CANONICAL_ORIGIN, parseApiConfig } = await import("./config.js");

const valid = {
  DATABASE_URL: "postgres://user:pass@localhost:5432/climbing_test",
  TOPOMARE_API_ORIGIN: "https://api.topomare.test",
  TOPOMARE_CLIMBING_INGEST_TAILSCALE_ORIGIN: "https://ingest.example-tailnet.ts.net"
};

test("requires exact canonical transport and Tailscale origins", () => {
  const parsed = parseApiConfig(valid);
  assert.equal(parsed.TOPOMARE_API_ORIGIN, valid.TOPOMARE_API_ORIGIN);
  assert.equal(
    parsed.TOPOMARE_CLIMBING_INGEST_TAILSCALE_ORIGIN,
    valid.TOPOMARE_CLIMBING_INGEST_TAILSCALE_ORIGIN
  );
  assert.equal(CLIMBING_INGEST_CANONICAL_ORIGIN, "https://rockingest.topomare.de");

  for (const TOPOMARE_API_ORIGIN of [
    "http://api.topomare.test",
    "https://user:secret@api.topomare.test",
    "https://api.topomare.test:8443",
    "https://api.topomare.test/path",
    CLIMBING_INGEST_CANONICAL_ORIGIN
  ]) {
    assert.throws(() => parseApiConfig({ ...valid, TOPOMARE_API_ORIGIN }));
  }
  for (const TOPOMARE_CLIMBING_INGEST_TAILSCALE_ORIGIN of [
    "https://ingest.example.com",
    "https://ingest.ts.net",
    "https://ingest.example-tailnet.ts.net/path",
    "https://*.example-tailnet.ts.net"
  ]) {
    assert.throws(() => parseApiConfig({ ...valid, TOPOMARE_CLIMBING_INGEST_TAILSCALE_ORIGIN }));
  }
  assert.throws(() => parseApiConfig({
    ...valid,
    TOPOMARE_API_ORIGIN: valid.TOPOMARE_CLIMBING_INGEST_TAILSCALE_ORIGIN
  }));
});
