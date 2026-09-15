import { z } from "zod";
import { SourceAssetReviewPayloadSchema, type ReviewSubject } from "@topomare/rockingest-core";
import { canonicalJson } from "./rockdb-contract/canonical-json.js";
import { CatalogClimbingIngestIntakeV1Schema } from "./rockdb-contract/catalog.js";
import { CatalogProposalEnvelopeV2Schema } from "./rockdb-contract/catalog-v2.js";
import { EvidenceReviewError, evidenceDate, evidenceHash, evidenceRow, requireRevision, type EvidenceClient, type EvidencePool } from "./evidenceReviewStore.js";
import { assertCurrentSubjectStamp } from "./reviewSubjectService.js";
import { loadStampedReconciliation } from "./reconciliationService.js";
import { projectSubjectPublication, SubjectPublicationRequestSchema, type SubjectPublicationEnvelope, type SubjectPublicationRequest } from "./subjectPublicationProjection.js";
import { requireBrowserMutationCsrf, type TopomareBrowserRequestContext } from "./topomareBrowser.js";
import type { SubjectCatalogTransport } from "./subjectCatalogClient.js";

export interface SubjectPublicationSnapshot {
  id: string; subjectId: string; subjectKind: string; subjectRevision: number; finalStampId: string; submittedByUserId: string;
  schemaVersion: 1 | 2; envelope: SubjectPublicationEnvelope; envelopeSha256: string; evidence: Record<string, unknown>;
  evidenceSha256: string; selection: SubjectPublicationRequest["selection"]; createdAt: string;
}
function conflict(message: string): never { throw new EvidenceReviewError(409, "sealed_publication_conflict", message); }
export function parseSubjectPublicationSnapshot(row: Record<string, unknown>): SubjectPublicationSnapshot {
  const envelope = row.schema_version === 1 ? CatalogClimbingIngestIntakeV1Schema.parse(row.envelope) : CatalogProposalEnvelopeV2Schema.parse(row.envelope);
  const evidence = z.record(z.unknown()).parse(row.evidence);
  if (canonicalJson(envelope) !== row.envelope_canonical_json || evidenceHash(envelope) !== row.envelope_sha256 ||
      canonicalJson(evidence) !== row.evidence_canonical_json || evidenceHash(evidence) !== row.evidence_sha256 ||
      envelope.submittedByUserId !== row.submitted_by_user_id || envelope.schemaVersion !== row.schema_version || envelope.idempotencyKey !== row.id) {
    return conflict("Stored publication no longer matches its immutable canonical bytes");
  }
  return { id: String(row.id), subjectId: String(row.subject_id), subjectKind: String(row.subject_kind), subjectRevision: Number(row.subject_revision),
    finalStampId: String(row.final_stamp_id), submittedByUserId: String(row.submitted_by_user_id), schemaVersion: envelope.schemaVersion,
    envelope, envelopeSha256: String(row.envelope_sha256), evidence, evidenceSha256: String(row.evidence_sha256),
    selection: SubjectPublicationRequestSchema.shape.selection.parse(row.selection), createdAt: evidenceDate(row.created_at) };
}
export async function loadSubjectPublicationDependencies(client: EvidenceClient, subject: ReviewSubject): Promise<ReviewSubject[]> {
  const result = new Map<string, ReviewSubject>();
  const visit = async (current: ReviewSubject, depth: number): Promise<void> => {
    if (depth > 20 || result.size > 1_000) throw new EvidenceReviewError(409, "publication_evidence_bound", "Narrow the review dependency graph before publication");
    for (const bound of current.dependencies) {
      if (!bound.stampId) throw new EvidenceReviewError(409, "dependency_stamp_required", "Each publication dependency requires its exact human Final Stamp");
      const prior = result.get(bound.subjectId);
      if (prior) {
        if (prior.revision !== bound.revision || prior.stamp?.id !== bound.stampId) return conflict("Two dependencies select different revisions of one subject");
        continue;
      }
      const dependency = await assertCurrentSubjectStamp(client, bound.subjectId, bound.stampId);
      requireRevision(dependency.revision, bound.revision);
      result.set(bound.subjectId, dependency);
      await visit(dependency, depth + 1);
    }
  };
  await visit(subject, 0);
  return [...result.values()].sort((a, b) => a.subjectId.localeCompare(b.subjectId));
}
async function buildSnapshot(client: EvidenceClient, subjectId: string, request: SubjectPublicationRequest, actorId: string): Promise<SubjectPublicationSnapshot> {
  const subject = await assertCurrentSubjectStamp(client, subjectId, request.finalStampId);
  requireRevision(subject.revision, request.expectedRevision);
  if (subject.stamp.reviewerId !== actorId) throw new EvidenceReviewError(403, "final_reviewer_required", "The browser user must be the exact Final Stamp reviewer");
  const reconciliation = subject.subjectKind === "reconciliation" ? await loadStampedReconciliation(client, subjectId, request.finalStampId) : null;
  const dependencies = await loadSubjectPublicationDependencies(client, subject);
  const sourceIds = [...new Set([subject, ...dependencies].flatMap(item => item.sourceDocumentIds))].sort();
  const citationIds = [...new Set([subject, ...dependencies].flatMap(item => item.citationIds))].sort();
  if (sourceIds.length > 100 || citationIds.length > 10_000) throw new EvidenceReviewError(409, "publication_evidence_bound", "This publication exceeds the source or citation bound");
  const sourceDocuments = (await client.query("SELECT to_jsonb(d) AS value FROM source_documents d WHERE id=ANY($1::uuid[]) ORDER BY id", [sourceIds])).rows.map(row => row.value);
  const citations = (await client.query("SELECT to_jsonb(c) AS value FROM evidence_citations c WHERE id=ANY($1::text[]) ORDER BY id", [citationIds])).rows.map(row => row.value);
  if (sourceDocuments.length !== sourceIds.length || citations.length !== citationIds.length) return conflict("A required source or citation disappeared before sealing");
  const editions = (await client.query("SELECT to_jsonb(e) AS value FROM source_edition_assertions e WHERE source_document_id=ANY($1::uuid[]) ORDER BY source_document_id,revision", [sourceIds])).rows.map(row => row.value);
  const works = (await client.query("SELECT to_jsonb(w) AS value FROM source_works w WHERE id IN(SELECT source_work_id FROM source_edition_assertions WHERE source_document_id=ANY($1::uuid[])) ORDER BY id", [sourceIds])).rows.map(row => row.value);
  const policyIds = [...new Set([subject, ...dependencies].flatMap(item => item.subjectKind === "reconciliation"
    ? (item.payload.resolutions as { policyVersionIds: string[] }[]).flatMap(resolution => resolution.policyVersionIds) : []))];
  const policies = (await client.query("SELECT to_jsonb(p) AS value FROM source_priority_policy_versions p WHERE id=ANY($1::uuid[]) ORDER BY id", [policyIds])).rows.map(row => row.value);
  const assets = [subject, ...dependencies].filter(item => item.subjectKind === "topo_asset").map(item => SourceAssetReviewPayloadSchema.parse(item.payload));
  const assetEvidence = assets.length ? (await client.query(`SELECT to_jsonb(e) AS value FROM source_asset_evidence e WHERE source_asset_id=ANY($1::uuid[]) ORDER BY source_asset_id`, [assets.map(item => item.assetId)])).rows.map(row => row.value) : [];
  const evidence = { schemaVersion: "rockingest-subject-publication-evidence.v1", subject, dependencies, memberSources: reconciliation?.memberSources ?? [],
    sourceDocuments, citations, editions, works, policies, assetEvidence, request, actorId };
  if (Buffer.byteLength(canonicalJson(evidence)) > 16 * 1024 * 1024) throw new EvidenceReviewError(409, "publication_evidence_bound", "Sealed evidence exceeds the bounded snapshot size");
  const evidenceSha256 = evidenceHash(evidence);
  const envelope = projectSubjectPublication({ subject, dependencies, memberSources: reconciliation?.memberSources ?? [], request, actorId, evidenceSha256 });
  return { id: request.requestId, subjectId, subjectKind: subject.subjectKind, subjectRevision: subject.revision, finalStampId: request.finalStampId,
    submittedByUserId: actorId, schemaVersion: request.schemaVersion, envelope, envelopeSha256: evidenceHash(envelope), evidence, evidenceSha256,
    selection: request.selection, createdAt: new Date().toISOString() };
}
function verifyReplay(snapshot: SubjectPublicationSnapshot, subjectId: string, request: SubjectPublicationRequest, actorId: string): void {
  if (snapshot.id !== request.requestId || snapshot.subjectId !== subjectId || snapshot.subjectRevision !== request.expectedRevision ||
      snapshot.finalStampId !== request.finalStampId || snapshot.schemaVersion !== request.schemaVersion || snapshot.submittedByUserId !== actorId ||
      canonicalJson(snapshot.selection) !== canonicalJson(request.selection)) return conflict("This Final Stamp already has a different sealed publication; replay its exact request or review a new revision");
}
export class SubjectPublicationService {
  constructor(private readonly pool: EvidencePool, private readonly catalog: SubjectCatalogTransport) {}
  async capabilities(context: TopomareBrowserRequestContext) { await this.catalog.authorize(context); return this.catalog.capabilities(context); }
  private async authorize(context: TopomareBrowserRequestContext, expectedActorId?: string): Promise<string> {
    requireBrowserMutationCsrf(context);
    const identity = await this.catalog.authorize(context);
    if (expectedActorId && identity.topomareUserId !== expectedActorId) throw new EvidenceReviewError(502, "identity_projection_mismatch", "Platform returned inconsistent publication identities");
    return identity.topomareUserId;
  }
  async preview(subjectId: string, body: unknown, context: TopomareBrowserRequestContext, expectedActorId?: string) {
    const request = SubjectPublicationRequestSchema.parse(body), actorId = await this.authorize(context, expectedActorId), client = await this.pool.connect();
    try {
      await client.query("BEGIN");
      await client.query("SELECT pg_advisory_xact_lock(hashtext('rockingest-evidence-review'))");
      const snapshot = await buildSnapshot(client, z.string().uuid().parse(subjectId), request, actorId);
      await client.query("COMMIT");
      await this.catalog.requireCapabilities(snapshot.envelope, context);
      return { envelope: snapshot.envelope, envelopeSha256: snapshot.envelopeSha256, evidenceSha256: snapshot.evidenceSha256,
        subjectId, subjectRevision: snapshot.subjectRevision, finalStampId: snapshot.finalStampId };
    } catch (error) { await client.query("ROLLBACK").catch(() => undefined); throw error; } finally { client.release(); }
  }
  async submit(subjectIdInput: string, body: unknown, context: TopomareBrowserRequestContext, expectedActorId?: string) {
    const subjectId = z.string().uuid().parse(subjectIdInput), request = SubjectPublicationRequestSchema.parse(body);
    const actorId = await this.authorize(context, expectedActorId), client = await this.pool.connect();
    let transaction = false;
    try {
      await client.query("SELECT pg_advisory_lock(hashtextextended($1,0))", [`subject-publication:${subjectId}`]);
      await client.query("BEGIN"); transaction = true;
      await client.query("SET LOCAL lock_timeout='10s'");
      await client.query("SELECT pg_advisory_xact_lock(hashtext('rockingest-evidence-review'))");
      const row = (await client.query("SELECT * FROM catalog_subject_publication_snapshots WHERE id=$1 OR (subject_id=$2 AND final_stamp_id=$3) ORDER BY created_at LIMIT 1", [request.requestId, subjectId, request.finalStampId])).rows[0];
      const snapshot = row ? parseSubjectPublicationSnapshot(row) : await buildSnapshot(client, subjectId, request, actorId);
      verifyReplay(snapshot, subjectId, request, actorId);
      // Capability failure precedes sealing and never converts this selection into another schema version.
      await this.catalog.requireCapabilities(snapshot.envelope, context);
      if (!row) await client.query(`INSERT INTO catalog_subject_publication_snapshots
        (id,subject_id,subject_kind,subject_revision,final_stamp_id,submitted_by_user_id,schema_version,envelope,envelope_canonical_json,envelope_sha256,evidence,evidence_canonical_json,evidence_sha256,selection)
        VALUES($1,$2,$3,$4,$5,$6,$7,$8::jsonb,$9,$10,$11::jsonb,$12,$13,$14::jsonb)`, [snapshot.id, subjectId, snapshot.subjectKind, snapshot.subjectRevision,
        snapshot.finalStampId, actorId, snapshot.schemaVersion, JSON.stringify(snapshot.envelope), canonicalJson(snapshot.envelope), snapshot.envelopeSha256,
        JSON.stringify(snapshot.evidence), canonicalJson(snapshot.evidence), snapshot.evidenceSha256, JSON.stringify(snapshot.selection)]);
      await client.query("COMMIT"); transaction = false;
      const receipt = await this.catalog.submit(snapshot.envelope, context);
      if (receipt.payloadSha256 !== snapshot.envelopeSha256) throw new EvidenceReviewError(502, "catalog_receipt_mismatch", "Catalog receipt differs from the exact sealed envelope");
      await client.query("BEGIN"); transaction = true;
      await client.query(`INSERT INTO catalog_subject_publication_receipts(snapshot_id,central_proposal_id,central_state,central_payload_sha256,central_created)
        VALUES($1,$2,$3,$4,$5) ON CONFLICT DO NOTHING`, [snapshot.id, receipt.id, receipt.state, receipt.payloadSha256, receipt.created]);
      await client.query("COMMIT"); transaction = false;
      return { snapshotId: snapshot.id, centralProposalId: receipt.id, centralState: receipt.state, envelopeSha256: snapshot.envelopeSha256,
        evidenceSha256: snapshot.evidenceSha256, replayed: !receipt.created };
    } catch (error) { if (transaction) await client.query("ROLLBACK").catch(() => undefined); throw error; }
    finally { await client.query("SELECT pg_advisory_unlock(hashtextextended($1,0))", [`subject-publication:${subjectId}`]).catch(() => undefined); client.release(); }
  }
  async history(subjectId: string, limit = 25, offset = 0) {
    const client = await this.pool.connect();
    try {
      const rows = (await client.query(`SELECT s.id,s.subject_id,s.subject_kind,s.subject_revision,s.final_stamp_id,s.submitted_by_user_id,
        s.schema_version,s.envelope_sha256,s.evidence_sha256,s.selection,s.created_at,
        COALESCE((SELECT jsonb_agg(to_jsonb(r) ORDER BY r.created_at) FROM catalog_subject_publication_receipts r WHERE r.snapshot_id=s.id),'[]') AS receipts
        FROM catalog_subject_publication_snapshots s WHERE subject_id=$1 ORDER BY created_at DESC,id LIMIT $2 OFFSET $3`, [z.string().uuid().parse(subjectId), Math.min(100, Math.max(1, limit)), Math.max(0, offset)])).rows;
      return { publications: rows.map(row => ({ id: String(row.id), requestId: String(row.id), subjectId: String(row.subject_id),
        subjectKind: String(row.subject_kind), subjectRevision: Number(row.subject_revision), finalStampId: String(row.final_stamp_id),
        submittedByUserId: String(row.submitted_by_user_id), schemaVersion: Number(row.schema_version), envelopeSha256: String(row.envelope_sha256),
        evidenceSha256: String(row.evidence_sha256), selection: SubjectPublicationRequestSchema.shape.selection.parse(row.selection),
        createdAt: evidenceDate(row.created_at), receipts: row.receipts })), limit, offset };
    } finally { client.release(); }
  }
  async snapshot(subjectId: string, snapshotId: string) {
    const client = await this.pool.connect();
    try {
      const row = evidenceRow((await client.query(`SELECT s.*,COALESCE((SELECT jsonb_agg(to_jsonb(r) ORDER BY r.created_at)
        FROM catalog_subject_publication_receipts r WHERE r.snapshot_id=s.id),'[]') AS receipts
        FROM catalog_subject_publication_snapshots s WHERE s.subject_id=$1 AND s.id=$2`,
      [z.string().uuid().parse(subjectId), z.string().uuid().parse(snapshotId)])).rows);
      return { ...parseSubjectPublicationSnapshot(row), receipts: row.receipts };
    } finally { client.release(); }
  }
}
