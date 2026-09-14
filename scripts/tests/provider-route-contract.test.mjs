import assert from "node:assert/strict";
import test from "node:test";
import { validateProviderRoutes } from "../lib/provider-route-contract.mjs";

const source = 'server.get("/v1/auth/hub", {}, handler); server.post("/v1/auth/logout/workspace", {}, handler);';
const shared = [
  { provider: "platform", method: "GET", externalPath: "/api/v1/auth/hub", centralPath: "/v1/auth/hub" },
  { provider: "platform", method: "POST", externalPath: "/api/v1/auth/logout/workspace", centralPath: "/v1/auth/logout/workspace" },
];
const ingestion = [{ provider: "rockdb", method: "POST", externalPath: "/api/v1/catalog/proposals", centralPath: "/v1/catalog/proposals" }];

test("shared routes need real declarations in the pinned provider while ingestion stays exact", () => {
  assert.doesNotThrow(() => validateProviderRoutes([...shared, ...ingestion], ingestion, source));
  for (const invalid of ["// " + source, source.replace("server.get", "server.post"), source.replace("/v1/auth/hub", "/v1/auth/other"), source + source]) {
    assert.throws(() => validateProviderRoutes([...shared, ...ingestion], ingestion, invalid), /pinned Platform source must declare/u);
  }
  assert.throws(() => validateProviderRoutes(shared, ingestion, source));
  assert.throws(() => validateProviderRoutes([...shared, ...ingestion, ...ingestion], ingestion, source));
  assert.throws(() => validateProviderRoutes([...shared, ...ingestion.map(route => ({ ...route, method: "GET" }))], ingestion, source));
});
