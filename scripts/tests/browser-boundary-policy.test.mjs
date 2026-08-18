import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const caddyfile = await readFile(new URL("../../ops/caddy/Caddyfile", import.meta.url), "utf8");
const compose = await readFile(new URL("../../docker-compose.yml", import.meta.url), "utf8");

const exactRoutes = [
  "/api/v1/auth/login",
  "/api/v1/auth/callback",
  "/api/v1/auth/session",
  "/api/v1/auth/logout",
  "/api/v1/integrations/climbing-ingest/submission-authorization",
  "/api/v1/catalog/search",
  "/api/v1/catalog/tree",
  "/api/v1/catalog/proposals",
  "/api/review/catalog-proposals",
  "/api/review/source-pages/"
];

test("Caddy exposes only the reviewed browser API boundary", () => {
  for (const route of exactRoutes) assert.match(caddyfile, new RegExp(route.replaceAll("/", "\\/"), "u"));
  assert.match(caddyfile, /handle \/api\/\* \{\s+respond [^\n]+ 404/u);
  assert.doesNotMatch(caddyfile, /handle \/api\/\* \{\s+reverse_proxy/u);
  assert.match(caddyfile, /header_up -Authorization/u);
  assert.match(caddyfile, /reverse_proxy web:8080/u);
});

test("public runtime does not publish Postgres or run its browser-facing services as root", () => {
  const dbBlock = compose.slice(compose.indexOf("  db:"), compose.indexOf("\n  api:"));
  const apiBlock = compose.slice(compose.indexOf("  api:"), compose.indexOf("\n  console:"));
  const consoleBlock = compose.slice(compose.indexOf("  console:"), compose.indexOf("\n  web:"));
  const workerBlock = compose.slice(compose.indexOf("  worker:"), compose.indexOf("\n  web_capture:"));
  assert.doesNotMatch(dbBlock, /\n\s+ports:/u);
  assert.doesNotMatch(compose, /climbing:climbing/u);
  for (const block of [apiBlock, consoleBlock, workerBlock]) {
    assert.match(block, /user: "10001:10001"/u);
    assert.match(block, /read_only: true/u);
    assert.match(block, /cap_drop:\s+- ALL/u);
    assert.match(block, /no-new-privileges:true/u);
  }
});
