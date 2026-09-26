import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFile } from "node:fs/promises";
import { validateProviderRoutes } from "./lib/provider-route-contract.mjs";
import { catalogV2ProviderFixtures } from "./lib/provider-catalog-fixtures.mjs";
import { CatalogClimbingIngestIntakeV1Schema } from "../apps/api/src/rockdb-contract/catalog.js";
import { CatalogProposalEnvelopeV2Schema, CatalogCapabilitiesV2Schema, CATALOG_V2_FAMILY_CONTRACTS,
  catalogProposalFamiliesV2, requireCatalogCapabilitiesV2 } from "../apps/api/src/rockdb-contract/catalog-v2.js";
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
  TopomareSubmissionAuthorizationSchema,
  TopomareViewAuthorizationSchema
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
  ClimbingIngestViewAuthorizationV1Schema: { parse(value: unknown): unknown };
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
  await readFile(resolve(platformRoot, "services/api/src/server.ts"), "utf8"),
  await readFile(resolve(rockdbRoot, "services/api/src/server.ts"), "utf8"));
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
const viewFixture = TopomareViewAuthorizationSchema.parse({
  schemaVersion: 1,
  authorized: true,
  applicationKey: "climbing-ingest",
  permissionKey: "climbing_ingest.view",
  topomareUserId: "11111111-1111-4111-8111-111111111111",
  accountStatus: "ACTIVE"
});
assert.deepEqual(
  platform.ClimbingIngestViewAuthorizationV1Schema.parse(viewFixture),
  viewFixture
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
  CatalogClimbingIngestIntakeV1Schema: { parse(value: unknown): unknown };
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
const reconciledV1 = { ...envelopeFixture, sourceRecordId: "cluster:11111111-1111-4111-8111-111111111111",
  changes: [{ ...envelopeFixture.changes[0], localRef: "cluster:11111111-1111-4111-8111-111111111111" }],
  provenance: [...envelopeFixture.provenance, { kind: "SOURCE_DOCUMENT", reference: `sha256:${"d".repeat(64)}` }] };
assert.deepEqual(rockdb.CatalogClimbingIngestIntakeV1Schema.parse(reconciledV1), CatalogClimbingIngestIntakeV1Schema.parse(reconciledV1));
assert.equal(ROCKDB_CATALOG_PROPOSALS_V1_PATH, "/v1/catalog/proposals");

// Verify the selected immutable owner source against every vendored byte, not
// merely a compatible example accepted by a wider or drifted schema.
const projectionRoot = new URL("../apps/api/src/rockdb-contract/", import.meta.url);
const pin = JSON.parse(await readFile(new URL("upstream.json", projectionRoot), "utf8")) as {
  owner: string; revision: string; sourceDirectory: string; files: Record<string, string>;
  additionalOwnerRevisions?: Record<string, Record<string, string>>;
  pixelDecoder: { source: string; sha256: string };
};
assert.equal(pin.owner, "rockdb");
assert.match(pin.revision, /^[a-f0-9]{40}$/);
assert.equal(pin.sourceDirectory, "packages/contracts/src");
const pinnedFiles = new Map<string, { digest: string; revision: string }>();
for (const [revision, files] of Object.entries({ [pin.revision]: pin.files, ...pin.additionalOwnerRevisions })) {
  assert.match(revision, /^[a-f0-9]{40}$/);
  for (const [name, digest] of Object.entries(files)) {
    assert.equal(pinnedFiles.has(name), false, `${name} is pinned to more than one owner revision`);
    pinnedFiles.set(name, { digest, revision });
  }
}
assert.deepEqual([...pinnedFiles.keys()].sort(), ["canonical-json.ts", "catalog-shared.ts", "catalog-v2.ts", "catalog.ts",
  "common.ts", "rockingest-providers.ts", "source-evidence-v2.ts", "source-geography-v2.ts"].sort());
for (const [name, { digest, revision }] of pinnedFiles) {
  const projectionBytes = await readFile(new URL(name, projectionRoot));
  assert.equal(createHash("sha256").update(projectionBytes).digest("hex"), digest, `pinned projection ${name}`);
  // The deployed owner expanded catalog.ts for V3/V4 after the V1/V2
  // consumer pin. The V1 fixture above checks its live compatibility.
  if (revision === pin.revision && name === "catalog.ts") continue;
  const ownerBytes = await readFile(resolve(rockdbRoot, pin.sourceDirectory, name));
  assert.equal(createHash("sha256").update(ownerBytes).digest("hex"), digest, `pinned owner ${name}`);
  assert.deepEqual(projectionBytes, ownerBytes, `exact consumer projection ${name}`);
}
assert.equal(pin.pixelDecoder.source, "packages/pixel-decoder/src/index.ts");
assert.equal(createHash("sha256").update(await readFile(resolve(rockdbRoot, pin.pixelDecoder.source))).digest("hex"),
  pin.pixelDecoder.sha256, "pinned owner native pixel decoder");

const ownerV2 = await import(pathToFileURL(resolve(rockdbRoot, "packages/contracts/src/catalog-v2.ts")).href) as {
  CatalogProposalEnvelopeV2Schema: typeof CatalogProposalEnvelopeV2Schema;
  CatalogCapabilitiesV2Schema: typeof CatalogCapabilitiesV2Schema;
  CATALOG_V2_FAMILY_CONTRACTS: typeof CATALOG_V2_FAMILY_CONTRACTS;
  catalogProposalFamiliesV2: typeof catalogProposalFamiliesV2;
  requireCatalogCapabilitiesV2: typeof requireCatalogCapabilitiesV2;
};
assert.deepEqual(ownerV2.CATALOG_V2_FAMILY_CONTRACTS, CATALOG_V2_FAMILY_CONTRACTS);
const capabilities = CatalogCapabilitiesV2Schema.parse({ schemaVersion: 2,
  contract: "topomare.rockdb.catalog-capabilities.v2", proposalContract: "topomare.rockdb.catalog-proposal.v2",
  families: Object.entries(CATALOG_V2_FAMILY_CONTRACTS).map(([family, contract]) => ({ family, contract })) });
assert.deepEqual(ownerV2.CatalogCapabilitiesV2Schema.parse(capabilities), capabilities);
for (const { family, envelope } of catalogV2ProviderFixtures()) {
  const parsed = CatalogProposalEnvelopeV2Schema.parse(envelope);
  assert.deepEqual(ownerV2.CatalogProposalEnvelopeV2Schema.parse(envelope), parsed, family);
  assert.deepEqual(catalogProposalFamiliesV2(parsed), [family]);
  assert.deepEqual(ownerV2.catalogProposalFamiliesV2(parsed), [family]);
  assert.deepEqual(ownerV2.requireCatalogCapabilitiesV2(parsed, capabilities), requireCatalogCapabilitiesV2(parsed, capabilities));
  const missing = { ...capabilities, families: capabilities.families.filter(item => item.family !== family) };
  assert.throws(() => requireCatalogCapabilitiesV2(parsed, missing), /does not advertise/);
  assert.throws(() => ownerV2.requireCatalogCapabilitiesV2(parsed, missing), /does not advertise/);
  if ("review" in parsed.changes[0]!) {
    const publicEvidence = { ...parsed, changes: [{ ...parsed.changes[0], visibility: "PUBLIC" }] };
    assert.throws(() => CatalogProposalEnvelopeV2Schema.parse(publicEvidence));
    assert.throws(() => ownerV2.CatalogProposalEnvelopeV2Schema.parse(publicEvidence));
    const wrongHuman = { ...parsed, submittedByUserId: "22222222-2222-4222-8222-222222222222" };
    assert.throws(() => ownerV2.CatalogProposalEnvelopeV2Schema.parse(wrongHuman));
  }
}

console.log("Rockingest matches the exact Platform V3 boundary, explicit Catalog V2 read aliases, retained V1 and all nine pinned V2 families.");
