import { z } from "zod";
import { CatalogClimbingIngestIntakeV1Schema } from "./rockdb-contract/catalog.js";
import { CatalogProposalEnvelopeV2Schema } from "./rockdb-contract/catalog-v2.js";
import { canonicalJson } from "./rockdb-contract/canonical-json.js";
import { EvidenceReviewError, evidenceHash, type EvidencePool } from "./evidenceReviewStore.js";
import type { SubjectCatalogTransport } from "./subjectCatalogClient.js";
import type { TopomareBrowserRequestContext } from "./topomareBrowser.js";

const Uuid = z.string().uuid(), Sha = z.string().regex(/^[a-f0-9]{64}$/);
export const SubjectCatalogAcceptedTargetSchema = z.object({
  snapshotId: Uuid, subjectRevision: z.number().int().positive(), schemaVersion: z.union([z.literal(1), z.literal(2)]),
  proposalId: Uuid, proposalPayloadSha256: Sha, publicationRequestSha256: Sha, publicationResultSha256: Sha,
  publishedAt: z.string().datetime(), localRef: z.string().min(1).max(240), catalogEntityId: Uuid,
  catalogVersion: z.number().int().positive(),
}).strict();
export const SubjectCatalogAcceptedTargetsSchema = z.object({ subjectId: Uuid, hints: z.array(SubjectCatalogAcceptedTargetSchema).max(1) }).strict();
export type SubjectCatalogAcceptedTargets = z.infer<typeof SubjectCatalogAcceptedTargetsSchema>;

function mismatch(): never {
  throw new EvidenceReviewError(502, "catalog_accepted_target_mismatch", "Catalog accepted-target evidence differs from the exact sealed proposal");
}

/** A ranking hint only. The current Catalog search still controls visibility, kind and selectable version. */
export async function loadSubjectCatalogAcceptedTargets(pool: EvidencePool, catalog: SubjectCatalogTransport,
  subjectIdInput: string, context: TopomareBrowserRequestContext): Promise<SubjectCatalogAcceptedTargets> {
  const subjectId = Uuid.parse(subjectIdInput), empty = { subjectId, hints: [] }, client = await pool.connect();
  let rows: Record<string, unknown>[];
  try {
    // Select at most five small, exact envelopes. Never fetch the potentially large internal evidence seal.
    rows = (await client.query(`SELECT s.id,s.subject_revision,s.schema_version,s.envelope,s.envelope_canonical_json,s.envelope_sha256,
      r.central_proposal_id,r.central_payload_sha256
      FROM catalog_subject_publication_snapshots s
      JOIN LATERAL (SELECT central_proposal_id,central_payload_sha256 FROM catalog_subject_publication_receipts
        WHERE snapshot_id=s.id ORDER BY created_at DESC,id DESC LIMIT 1) r ON true
      WHERE s.subject_id=$1 AND s.subject_kind='reconciliation' AND octet_length(s.envelope_canonical_json)<=2097152
      ORDER BY s.created_at DESC,s.id DESC LIMIT 5`, [subjectId])).rows;
  } finally { client.release(); }
  for (const row of rows) {
    const envelope = row.schema_version === 1 ? CatalogClimbingIngestIntakeV1Schema.parse(row.envelope) : CatalogProposalEnvelopeV2Schema.parse(row.envelope);
    const proposalId = Uuid.parse(row.central_proposal_id), payloadSha256 = Sha.parse(row.envelope_sha256), localRef = `cluster:${subjectId}`;
    if (envelope.idempotencyKey !== row.id || envelope.schemaVersion !== row.schema_version || envelope.sourceSystem !== "CLIMBING_INGEST" ||
      envelope.sourceRecordId !== localRef || envelope.changes.length !== 1 || envelope.changes[0]!.localRef !== localRef ||
      canonicalJson(envelope) !== row.envelope_canonical_json || evidenceHash(envelope) !== payloadSha256 || row.central_payload_sha256 !== payloadSha256) mismatch();
    const detail = await catalog.reviewProposal(proposalId, context);
    // Absence of the owner's review permission is not evidence of an accepted target, including older records.
    if (!detail) return empty;
    if (detail.proposal.id !== proposalId || detail.proposal.payloadSha256 !== payloadSha256 || evidenceHash(detail.envelope) !== payloadSha256 ||
      canonicalJson(detail.envelope) !== row.envelope_canonical_json || detail.proposal.sourceSystem !== envelope.sourceSystem ||
      detail.proposal.sourceRecordId !== envelope.sourceRecordId || detail.proposal.sourceVersion !== envelope.sourceVersion ||
      detail.proposal.submittedBy.userId !== envelope.submittedByUserId) mismatch();
    if (detail.proposal.state !== "ACCEPTED") continue;
    if (!detail.publication || detail.publication.entities.length !== 1 || detail.publication.entities[0]!.localRef !== localRef ||
      evidenceHash({ proposalId, entities: detail.publication.entities }) !== detail.publication.resultSha256) mismatch();
    const mapping = detail.publication.entities[0]!;
    return SubjectCatalogAcceptedTargetsSchema.parse({ subjectId, hints: [{ snapshotId: row.id, subjectRevision: row.subject_revision,
      schemaVersion: row.schema_version, proposalId, proposalPayloadSha256: payloadSha256,
      publicationRequestSha256: detail.publication.requestSha256, publicationResultSha256: detail.publication.resultSha256,
      publishedAt: detail.publication.publishedAt, localRef, catalogEntityId: mapping.entityId, catalogVersion: mapping.version }] });
  }
  return empty;
}
