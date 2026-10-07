import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import test from "node:test";
import { loadSubjectCatalogAcceptedTargets } from "./subjectCatalogAcceptedTargets.js";
import { CatalogClimbingIngestIntakeV1Schema, CatalogProposalReviewDetailSchema } from "./rockdb-contract/catalog.js";
import { CatalogProposalEnvelopeV2Schema } from "./rockdb-contract/catalog-v2.js";
import { canonicalJson } from "./rockdb-contract/canonical-json.js";
import { evidenceHash, type EvidencePool } from "./evidenceReviewStore.js";
import type { SubjectCatalogTransport } from "./subjectCatalogClient.js";
import type { TopomareBrowserRequestContext } from "./topomareBrowser.js";

const context = { cookie: "__Host-topomare-session=exact-human", browserAuthorizationPresent: false } as TopomareBrowserRequestContext;
function fixture(version: 1 | 2) {
  const subjectId = randomUUID(), proposalId = randomUUID(), actorId = randomUUID(), targetId = randomUUID(), localRef = `cluster:${subjectId}`;
  const base = { schemaVersion: 1, sourceSystem: "CLIMBING_INGEST", sourceRecordId: localRef, sourceVersion: "revision:7", idempotencyKey: randomUUID(),
    submittedByUserId: actorId, provenance: [{ kind: "SOURCE_DOCUMENT", reference: `source:${randomUUID()}` }],
    changes: [{ entityKind: "PLACE", localRef, placeKind: "AREA", name: "Previously reviewed area", aliases: [], visibility: "MEMBERS" }] };
  const envelope = version === 1 ? CatalogClimbingIngestIntakeV1Schema.parse(base) : CatalogProposalEnvelopeV2Schema.parse({ ...base, schemaVersion: 2, contract: "topomare.rockdb.catalog-proposal.v2" });
  const row = { id: envelope.idempotencyKey, schema_version: version, subject_revision: 7, envelope, envelope_sha256: evidenceHash(envelope),
    envelope_canonical_json: canonicalJson(envelope), central_proposal_id: proposalId, central_payload_sha256: evidenceHash(envelope) };
  const entities = [{ localRef, entityId: targetId, version: 3 }], now = new Date().toISOString();
  const detail = CatalogProposalReviewDetailSchema.parse({ envelope, archivedContract: false,
    ...(version === 1 ? { activeIntake: "topomare.rockdb.catalog-proposal-envelope.v1" } : {}),
    proposal: { id: proposalId, sourceSystem: envelope.sourceSystem, sourceRecordId: localRef, sourceVersion: envelope.sourceVersion,
      state: "ACCEPTED", title: "Reviewed area", payloadSha256: evidenceHash(envelope), submittedBy: { userId: actorId, displayName: "Reviewer" },
      submittedAt: now, updatedAt: now, changes: { total: 1, places: 1, problems: 0, routes: 0, pitches: 0, topos: 0 }, evidenceCount: 1 },
    referencedCatalogEntities: [], decisions: [], publication: { requestSha256: evidenceHash("curator request"),
      resultSha256: evidenceHash({ proposalId, entities }), publishedBy: { userId: randomUUID(), displayName: "Curator" }, publishedAt: now, entities } });
  const controls = { detail: detail as typeof detail | null, calls: 0, released: false };
  const pool: EvidencePool = { connect: async () => ({ query: async (sql, values) => {
    assert.match(sql, /LIMIT 5/); assert.match(sql, /subject_kind='reconciliation'/); assert.deepEqual(values, [subjectId]);
    return { rows: [row], rowCount: 1 };
  }, release: () => { controls.released = true; } }) };
  const catalog = { reviewProposal: async (id: string, given: TopomareBrowserRequestContext) => {
    assert.equal(controls.released, true); assert.equal(given, context); assert.equal(id, proposalId); controls.calls++; return controls.detail;
  } } as SubjectCatalogTransport;
  return { subjectId, targetId, row, detail, controls, load: () => loadSubjectCatalogAcceptedTargets(pool, catalog, subjectId, context) };
}

test("both explicit V1 and V2 accepted publications return the exact historical mapping without preselection", async () => {
  for (const version of [1, 2] as const) {
    const f = fixture(version), result = await f.load();
    assert.equal(result.hints.length, 1); assert.equal(result.hints[0]!.catalogEntityId, f.targetId);
    assert.equal(result.hints[0]!.catalogVersion, 3); assert.equal(result.hints[0]!.subjectRevision, 7);
    assert.equal(result.hints[0]!.proposalPayloadSha256, f.row.envelope_sha256);
    assert.equal(result.hints[0]!.schemaVersion, version); assert.equal(f.controls.calls, 1);
  }
});
test("denied owner review and pending, rejected or withdrawn proposals supply no accepted target", async () => {
  const denied = fixture(2); denied.controls.detail = null; assert.deepEqual((await denied.load()).hints, []);
  for (const state of ["SUBMITTED", "IN_REVIEW", "REJECTED", "WITHDRAWN"] as const) {
    const f = fixture(2); f.detail.proposal.state = state; assert.deepEqual((await f.load()).hints, []);
  }
});
test("proposal identity, sealed bytes, and publication localRef/result hash mismatches fail closed", async () => {
  for (const mutate of [
    (f: ReturnType<typeof fixture>) => { f.row.central_payload_sha256 = "0".repeat(64); },
    (f: ReturnType<typeof fixture>) => { f.row.envelope_canonical_json += " "; },
    (f: ReturnType<typeof fixture>) => { f.detail.proposal.id = randomUUID(); },
    (f: ReturnType<typeof fixture>) => { f.detail.proposal.payloadSha256 = "0".repeat(64); },
    (f: ReturnType<typeof fixture>) => { f.detail.proposal.sourceRecordId = `cluster:${randomUUID()}`; },
    (f: ReturnType<typeof fixture>) => { f.detail.envelope = { ...f.detail.envelope, sourceVersion: "another-revision" }; },
    (f: ReturnType<typeof fixture>) => { delete f.detail.publication; },
    (f: ReturnType<typeof fixture>) => { f.detail.publication!.entities[0]!.localRef = "another-local-ref"; },
    (f: ReturnType<typeof fixture>) => { f.detail.publication!.entities.push({ ...f.detail.publication!.entities[0]! }); },
    (f: ReturnType<typeof fixture>) => { f.detail.publication!.entities[0]!.version++; },
  ]) {
    const f = fixture(2); mutate(f); await assert.rejects(f.load(), /differs from the exact sealed proposal/);
  }
});
