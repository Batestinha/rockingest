import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { validateProviderRoutes } from "./lib/provider-route-contract.mjs";
import { pathToFileURL } from "node:url";
import { isAbsolute, resolve } from "node:path";
import {
  ClimbingIngestCatalogEnvelopeSchema,
  ROCKDB_CATALOG_PROPOSALS_V1_PATH
} from "../apps/api/src/rockdbProposalContract.js";
import {
  TOPOMARE_BROWSER_ROUTE_MAPPINGS,
  TOPOMARE_CSRF_COOKIE,
  TOPOMARE_CSRF_HEADER,
  TOPOMARE_LOGIN_COOKIE,
  TOPOMARE_SESSION_COOKIE,
  TopomareConfigurationAuthorizationSchema,
  TopomareOperationAuthorizationSchema,
  TopomareReviewAuthorizationSchema,
  TopomareSubmissionAuthorizationSchema
} from "../apps/api/src/topomareBrowser.js";

function requiredRoot(name: string): string {
  const value = process.env[name];
  if (!value || !isAbsolute(value)) {
    throw new Error(`${name} must be an absolute reviewed source-tree path.`);
  }
  return resolve(value);
}

const platformRoot = requiredRoot("TOPOMARE_PLATFORM_ROOT");
const rockdbRoot = requiredRoot("ROCKDB_ROOT");

const platform = await import(pathToFileURL(resolve(
  platformRoot,
  "packages/contracts/src/climbing-ingest.ts"
)).href) as {
  CLIMBING_INGEST_BROWSER_SESSION_BOUNDARY_V3: {
    schemaVersion: 3;
    canonicalOrigin: string;
    applicationKey: string;
    requestBinding: Record<string, unknown>;
    credentials: Record<string, string>;
    routes: Record<string, {
      provider: "platform" | "rockdb";
      method: "GET" | "POST";
      externalPath: string;
      centralPath: string;
    }>;
  };
  ClimbingIngestReviewAuthorizationV1Schema: { parse(value: unknown): unknown };
  ClimbingIngestOperationAuthorizationV1Schema: { parse(value: unknown): unknown };
  ClimbingIngestSubmissionAuthorizationV1Schema: { parse(value: unknown): unknown };
  ClimbingIngestConfigurationAuthorizationV1Schema: { parse(value: unknown): unknown };
};

const boundary = platform.CLIMBING_INGEST_BROWSER_SESSION_BOUNDARY_V3;
assert.equal(boundary.schemaVersion, 3);
assert.equal(boundary.canonicalOrigin, "https://rockingest.topomare.de");
assert.equal(boundary.applicationKey, "climbing-ingest");
const localRoutes = TOPOMARE_BROWSER_ROUTE_MAPPINGS
  .map(({ provider, method, externalPath, upstreamPath }) => ({
    provider,
    method,
    externalPath,
    centralPath: upstreamPath
  }));
validateProviderRoutes(localRoutes, Object.values(boundary.routes),
  await readFile(resolve(platformRoot, "services/api/src/server.ts"), "utf8"));
assert.deepEqual(boundary.requestBinding, {
  preserveExactHost: true,
  preserveOrigin: true,
  stripExternalApiPrefix: "/api",
  browserAuthorizationHeader: "FORBIDDEN"
});
assert.deepEqual(boundary.credentials, {
  sessionCookieName: TOPOMARE_SESSION_COOKIE,
  loginCookieName: TOPOMARE_LOGIN_COOKIE,
  csrfCookieName: TOPOMARE_CSRF_COOKIE,
  csrfHeaderName: TOPOMARE_CSRF_HEADER
});
const authorizationFixture = TopomareSubmissionAuthorizationSchema.parse({
  schemaVersion: 1,
  authorized: true,
  applicationKey: "climbing-ingest",
  permissionKey: "climbing_ingest.submit",
  topomareUserId: "11111111-1111-4111-8111-111111111111",
  accountStatus: "ACTIVE"
});
assert.deepEqual(
  platform.ClimbingIngestSubmissionAuthorizationV1Schema.parse(authorizationFixture),
  authorizationFixture
);
const reviewFixture = TopomareReviewAuthorizationSchema.parse({
  schemaVersion: 1,
  authorized: true,
  applicationKey: "climbing-ingest",
  permissionKey: "climbing_ingest.review",
  topomareUserId: "11111111-1111-4111-8111-111111111111",
  accountStatus: "ACTIVE"
});
assert.deepEqual(
  platform.ClimbingIngestReviewAuthorizationV1Schema.parse(reviewFixture),
  reviewFixture
);
const operationFixture = TopomareOperationAuthorizationSchema.parse({
  schemaVersion: 1,
  authorized: true,
  applicationKey: "climbing-ingest",
  permissionKey: "climbing_ingest.operate",
  topomareUserId: "11111111-1111-4111-8111-111111111111",
  accountStatus: "ACTIVE"
});
assert.deepEqual(
  platform.ClimbingIngestOperationAuthorizationV1Schema.parse(operationFixture),
  operationFixture
);
const configurationFixture = TopomareConfigurationAuthorizationSchema.parse({
  schemaVersion: 1,
  authorized: true,
  applicationKey: "climbing-ingest",
  permissionKey: "climbing_ingest.configure",
  topomareUserId: "11111111-1111-4111-8111-111111111111",
  accountStatus: "ACTIVE"
});
assert.deepEqual(
  platform.ClimbingIngestConfigurationAuthorizationV1Schema.parse(configurationFixture),
  configurationFixture
);

const rockdb = await import(pathToFileURL(resolve(
  rockdbRoot,
  "packages/contracts/src/catalog.ts"
)).href) as {
  CatalogProposalEnvelopeV1Schema: { parse(value: unknown): unknown };
};
const envelopeFixture = ClimbingIngestCatalogEnvelopeSchema.parse({
  schemaVersion: 1,
  sourceSystem: "CLIMBING_INGEST",
  sourceRecordId: "candidate:11111111-1111-4111-8111-111111111111",
  sourceVersion: `sha256:${"a".repeat(64)}`,
  idempotencyKey: `climbing-ingest:${"b".repeat(64)}`,
  submittedByUserId: "11111111-1111-4111-8111-111111111111",
  changes: [{
    entityKind: "PLACE",
    localRef: "candidate:11111111-1111-4111-8111-111111111111",
    placeKind: "AREA",
    name: "Fixture Area",
    aliases: [],
    visibility: "PRIVATE"
  }],
  provenance: [{
    kind: "SOURCE_DOCUMENT",
    reference: `sha256:${"c".repeat(64)}`,
    citation: "Contract fixture only.",
    observedAt: "2026-08-20T00:00:00.000000Z"
  }]
});
assert.deepEqual(rockdb.CatalogProposalEnvelopeV1Schema.parse(envelopeFixture), envelopeFixture);
assert.equal(ROCKDB_CATALOG_PROPOSALS_V1_PATH, "/v1/catalog/proposals");

console.log("Rockingest exactly matches the pinned Platform and RockDB producer contracts.");
