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

test("Catalog V2 accepts only the two exact owner read aliases with pinned declarations", () => {
  const reads = ["search", "tree"].map(name => ({ provider: "rockdb", method: "GET",
    externalPath: `/api/v1/catalog/${name}`, centralPath: `/v1/catalog/${name}` }));
  const routes = [...reads, ...ingestion];
  const local = [...shared, ...reads.map(route => ({ ...route, centralPath: route.centralPath.replace("/v1/", "/v2/") })), ...ingestion];
  const owner = 'server.get("/v2/catalog/search", handler); server.get("/v2/catalog/tree", handler); ' +
    'server.get("/v2/catalog/capabilities", handler); server.post("/v2/catalog/proposals", handler);';
  assert.doesNotThrow(() => validateProviderRoutes(local, routes, source, owner));
  for (const invalid of ["// " + owner, owner + owner, owner.replace('get("/v2/catalog/tree"', 'post("/v2/catalog/tree"'),
    owner.replace("/v2/catalog/capabilities", "/v1/catalog/capabilities")]) {
    assert.throws(() => validateProviderRoutes(local, routes, source, invalid), /pinned RockDB source must declare/u);
  }
  assert.throws(() => validateProviderRoutes([...shared, ...routes], routes, source, owner));
  assert.throws(() => validateProviderRoutes(local.map(route => route.method === "POST" && route.provider === "rockdb"
    ? { ...route, centralPath: "/v2/catalog/proposals" } : route), routes, source, owner));
  assert.throws(() => validateProviderRoutes([...local, { provider: "rockdb", method: "POST",
    externalPath: "/api/v2/catalog/proposals", centralPath: "/v2/catalog/proposals" }], routes, source, owner));
  assert.throws(() => validateProviderRoutes(local.map(route => route.externalPath === "/api/v1/catalog/search"
    ? { ...route, externalPath: "/api/v2/catalog/search" } : route), routes, source, owner));
});
