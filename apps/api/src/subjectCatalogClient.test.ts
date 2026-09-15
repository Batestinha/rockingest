import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import test from "node:test";
import { SubjectCatalogClient } from "./subjectCatalogClient.js";
import { CatalogClimbingIngestIntakeV1Schema } from "./rockdb-contract/catalog.js";
import { CatalogProposalEnvelopeV2Schema } from "./rockdb-contract/catalog-v2.js";
import { canonicalJson } from "./rockdb-contract/canonical-json.js";
import { evidenceHash } from "./evidenceReviewStore.js";
import type { TopomareBrowserRequestContext, TopomareBrowserUpstream } from "./topomareBrowser.js";

const actorId = randomUUID(), clusterId = randomUUID(), context: TopomareBrowserRequestContext = {
  host: "ingest.example.invalid", expectedOrigin: "https://ingest.example.invalid", origin: "https://ingest.example.invalid",
  cookie: "__Host-topomare-session=exact-session; __Host-topomare-csrf=exact-csrf", csrf: "exact-csrf", browserAuthorizationPresent: false };
const legacy = () => CatalogClimbingIngestIntakeV1Schema.parse({ schemaVersion: 1, sourceSystem: "CLIMBING_INGEST", sourceRecordId: `cluster:${clusterId}`,
  sourceVersion: "revision:1", idempotencyKey: randomUUID(), submittedByUserId: actorId, provenance: [{ kind: "SOURCE_DOCUMENT", reference: `source:${randomUUID()}` }],
  changes: [{ entityKind: "PLACE", localRef: `cluster:${clusterId}`, placeKind: "AREA", name: "Reviewed area", aliases: [], visibility: "MEMBERS" }] });
function fixture() {
  const calls: Array<{ method: string; pathAndQuery: string; context: TopomareBrowserRequestContext; body?: string }> = [];
  const control = { sessionId: actorId, unavailable: false, malformed: false };
  const platform = { requireSession: async (given: unknown) => { assert.equal(given, context); return { user: { id: control.sessionId } }; },
    requireSubmissionAuthorization: async (given: unknown) => { assert.equal(given, context); return { schemaVersion: 1, authorized: true, applicationKey: "climbing-ingest",
      permissionKey: "climbing_ingest.submit", topomareUserId: actorId, accountStatus: "ACTIVE" }; } } as unknown as TopomareBrowserUpstream;
  const rockdb = { fetch: async (request: typeof calls[number]) => {
    calls.push(request); assert.equal(request.context, context);
    if (request.method === "GET") return control.unavailable ? Response.json({}, { status: 503 }) : Response.json({ schemaVersion: 2,
      contract: "topomare.rockdb.catalog-capabilities.v2", proposalContract: "topomare.rockdb.catalog-proposal.v2",
      families: [{ family: "PLACE", contract: "topomare.rockdb.catalog-place.v2" }] });
    const envelope = JSON.parse(request.body!);
    return Response.json(control.malformed ? { accepted: true } : { id: randomUUID(), state: "SUBMITTED", payloadSha256: evidenceHash(envelope), created: true });
  } } as unknown as TopomareBrowserUpstream;
  return { client: new SubjectCatalogClient(platform, rockdb), calls, control };
}
test("V1 transport sends original canonical bytes with exact human browser context and no V2 negotiation", async () => {
  const { client, calls, control } = fixture(), envelope = legacy();
  assert.equal((await client.authorize(context)).topomareUserId, actorId);
  assert.equal((await client.submit(envelope, context)).payloadSha256, evidenceHash(envelope));
  assert.equal(calls.length, 1); assert.equal(calls[0]!.pathAndQuery, "/v1/catalog/proposals"); assert.equal(calls[0]!.body, canonicalJson(envelope));
  control.sessionId = randomUUID(); await assert.rejects(client.authorize(context), /authorization is unavailable/);
});
test("configured V2 waits for exact capabilities and never falls back to V1", async () => {
  const { client, calls, control } = fixture(), envelope = CatalogProposalEnvelopeV2Schema.parse({ ...legacy(), schemaVersion: 2, contract: "topomare.rockdb.catalog-proposal.v2" });
  control.unavailable = true; await assert.rejects(client.submit(envelope, context), /capabilities are unavailable/);
  assert.deepEqual(calls.map(call => call.pathAndQuery), ["/v2/catalog/capabilities"]);
  control.unavailable = false; await client.submit(envelope, context);
  assert.equal(calls.at(-1)!.pathAndQuery, "/v2/catalog/proposals"); assert.equal(calls.at(-1)!.body, canonicalJson(envelope));
  assert.equal(calls.some(call => call.pathAndQuery.startsWith("/v1")), false);
});
test("receipt and browser mutation boundaries reject malformed responses and lost CSRF", async () => {
  const { client, calls, control } = fixture(); control.malformed = true;
  await assert.rejects(client.submit(legacy(), context), /incompatible submission receipt/);
  const { csrf: _csrf, ...withoutCsrf } = context;
  await assert.rejects(client.submit(legacy(), withoutCsrf), /CSRF/);
  assert.equal(calls.length, 1);
});
test("accepted-target review uses the exact bounded owner GET and gives no hint without review access", async () => {
  const proposalId = randomUUID(), calls: string[] = [];
  let status = 403, body: unknown = { error: "review_denied" };
  const rockdb = { fetch: async (request: { method: string; pathAndQuery: string; context: TopomareBrowserRequestContext }) => {
    assert.equal(request.method, "GET"); assert.equal(request.context, context); calls.push(request.pathAndQuery);
    return Response.json(body, { status });
  } } as unknown as TopomareBrowserUpstream;
  const client = new SubjectCatalogClient({} as TopomareBrowserUpstream, rockdb);
  for (const denied of [401, 403, 404]) { status = denied; assert.equal(await client.reviewProposal(proposalId, context), null); }
  status = 503; await assert.rejects(client.reviewProposal(proposalId, context), /unavailable/);
  status = 200; await assert.rejects(client.reviewProposal(proposalId, context), /incompatible proposal/);
  const envelope = legacy(), now = new Date().toISOString();
  body = { envelope, archivedContract: false, activeIntake: "topomare.rockdb.catalog-proposal-envelope.v1", referencedCatalogEntities: [], decisions: [],
    proposal: { id: proposalId, sourceSystem: "CLIMBING_INGEST", sourceRecordId: envelope.sourceRecordId, sourceVersion: envelope.sourceVersion,
      state: "SUBMITTED", title: "Reviewed area", payloadSha256: evidenceHash(envelope), submittedBy: { userId: actorId, displayName: "Reviewer" },
      submittedAt: now, updatedAt: now, changes: { total: 1, places: 1, problems: 0, routes: 0, pitches: 0, topos: 0 }, evidenceCount: 1 } };
  assert.equal((await client.reviewProposal(proposalId, context))?.proposal.id, proposalId);
  body = "x".repeat(2 * 1024 * 1024); await assert.rejects(client.reviewProposal(proposalId, context), /exceeded its contract bound/);
  await assert.rejects(client.reviewProposal(`${proposalId}/publish`, context));
  assert.deepEqual(calls, Array(7).fill(`/v2/catalog/review/proposals/${proposalId}`));
});
