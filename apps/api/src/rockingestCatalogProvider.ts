import { z } from "zod";
import { SourceAssetReviewPayloadSchema } from "@topomare/rockingest-core";
import { RockingestCatalogEvidenceRequestV1Schema, RockingestCatalogEvidenceResponseV1Schema,
  RockingestCatalogSourceRequestV1Schema, RockingestCatalogSourceReceiptV1Schema,
  type RockingestCatalogEvidenceRequestV1, type RockingestCatalogEvidenceResponseV1 } from "./rockdb-contract/rockingest-providers.js";
import { CatalogRockingestRasterCopySourceSchema } from "./rockdb-contract/source-evidence-v2.js";
import { canonicalJson } from "./rockdb-contract/canonical-json.js";
import { evidenceHash, evidenceRow, EvidenceReviewError, type EvidenceClient, type EvidencePool } from "./evidenceReviewStore.js";
import { assertCurrentSubjectStamp } from "./reviewSubjectService.js";
import { loadSubjectPublicationDependencies, parseSubjectPublicationSnapshot, type SubjectPublicationSnapshot } from "./subjectPublicationService.js";
import { loadAttestationSourceAsset, readSourceAssetBytes } from "./sourceAssetAttestation.js";

function mismatch(message: string): never { throw new EvidenceReviewError(409, "catalog_evidence_mismatch", message); }
async function loadBoundSnapshot(client: EvidenceClient, proposalId: string): Promise<SubjectPublicationSnapshot> {
  const rows = (await client.query(`SELECT DISTINCT s.* FROM catalog_subject_publication_snapshots s
    JOIN catalog_subject_publication_receipts r ON r.snapshot_id=s.id WHERE r.central_proposal_id=$1`, [proposalId])).rows;
  if (rows.length !== 1) throw new EvidenceReviewError(404, "catalog_evidence_not_found", "Catalog proposal has no exact local submission receipt");
  const snapshot = parseSubjectPublicationSnapshot(evidenceRow(rows));
  if (snapshot.schemaVersion !== 2) return mismatch("Source provider requires a V2 subject snapshot");
  return snapshot;
}
async function checkCurrent(client: EvidenceClient, snapshot: SubjectPublicationSnapshot) {
  const current = await assertCurrentSubjectStamp(client, snapshot.subjectId, snapshot.finalStampId);
  if (current.revision !== snapshot.subjectRevision || current.stamp.reviewerId !== snapshot.submittedByUserId) return mismatch("Current approval differs from the sealed snapshot");
  const dependencies = await loadSubjectPublicationDependencies(client, current);
  const change = snapshot.envelope.changes[0]!;
  if (!("review" in change)) return mismatch("Provider evidence is available only for source-family proposals");
  const expected = { subjectId: current.subjectId, subjectRevision: current.revision, finalStampId: current.stamp.id,
    reviewerId: current.stamp.reviewerId, dependencySha256: current.dependencySha256, dependencies: current.dependencies,
    sourceDocumentIds: current.sourceDocumentIds, citationIds: current.citationIds };
  if (canonicalJson(expected) !== canonicalJson(change.review)) return mismatch("Current source approval differs from the exact Catalog review projection");
  if ("raster" in change) {
    const assetSubject = dependencies.find(item => item.stamp?.id === change.raster.assetStampId);
    if (!assetSubject || assetSubject.subjectKind !== "topo_asset") return mismatch("Catalog raster has no current exact Asset Stamp");
    const asset = SourceAssetReviewPayloadSchema.parse(assetSubject.payload);
    for (const key of ["assetId", "sha256", "canonicalPixelSha256", "pixelDecoderSha256", "mimeType", "byteSize", "width", "height"] as const) {
      if (asset[key] !== change.raster[key]) return mismatch("Stamped source raster differs from the sealed Catalog raster");
    }
  }
  return change;
}
export class RockingestCatalogProvider {
  private copying = false;
  constructor(private readonly pool: EvidencePool, private readonly storageRoot: string, private readonly now: () => number = Date.now) {}
  private response(snapshot: SubjectPublicationSnapshot, request: RockingestCatalogEvidenceRequestV1): RockingestCatalogEvidenceResponseV1 {
    const change = snapshot.envelope.changes[0]!;
    if (!("review" in change) || request.proposalPayloadSha256 !== snapshot.envelopeSha256 || request.localRef !== change.localRef ||
        request.sourceRecordId !== snapshot.envelope.sourceRecordId || request.sourceVersion !== snapshot.envelope.sourceVersion) return mismatch("Provider request does not bind the sealed Catalog envelope");
    const rasterSource = "raster" in change ? CatalogRockingestRasterCopySourceSchema.parse({ ...change.raster, kind: "ROCKINGEST_RASTER",
      snapshotId: snapshot.id, subjectId: snapshot.subjectId, interpretationStampId: snapshot.finalStampId,
      proposalPayloadSha256: snapshot.envelopeSha256, sealedEvidenceSha256: snapshot.evidenceSha256,
      objectKey: `source-assets/${change.raster.assetId}/${change.raster.sha256}` }) : undefined;
    const now = this.now();
    const body = { ...request, snapshotId: snapshot.id, sealedEvidenceSha256: snapshot.evidenceSha256, review: change.review,
      ...(rasterSource ? { rasterSource } : {}), generatedAt: new Date(now).toISOString(), expiresAt: new Date(now + 120_000).toISOString() };
    return RockingestCatalogEvidenceResponseV1Schema.parse({ ...body, evidenceSha256: evidenceHash(body) });
  }
  async evidence(proposalId: string, input: unknown): Promise<RockingestCatalogEvidenceResponseV1> {
    const request = RockingestCatalogEvidenceRequestV1Schema.parse(input);
    if (z.string().uuid().parse(proposalId) !== request.proposalId) return mismatch("Evidence path and proposal ID differ");
    const client = await this.pool.connect();
    try {
      await client.query("BEGIN");
      await client.query("SET LOCAL lock_timeout='10s'");
      await client.query("SELECT pg_advisory_xact_lock(hashtext('rockingest-evidence-review'))");
      const snapshot = await loadBoundSnapshot(client, request.proposalId);
      await checkCurrent(client, snapshot);
      const response = this.response(snapshot, request);
      await client.query("COMMIT");
      return response;
    } catch (error) { await client.query("ROLLBACK").catch(() => undefined); throw error; } finally { client.release(); }
  }
  /** Byte copying is bounded machine work; it never accepts a browser user ID or adds a stamp. */
  async source(input: unknown) {
    const request = RockingestCatalogSourceRequestV1Schema.parse(input), copy = request.copyRequest;
    if (copy.source.kind !== "ROCKINGEST_RASTER") return mismatch("Source provider accepts only Rockingest raster locators");
    if (this.copying) throw new EvidenceReviewError(429, "source_provider_busy", "The bounded source provider is occupied; retry this copy");
    this.copying = true;
    let client: Awaited<ReturnType<EvidencePool["connect"]>> | undefined;
    try {
      client = await this.pool.connect();
      await client.query("BEGIN");
      await client.query("SET LOCAL lock_timeout='10s'");
      await client.query("SELECT pg_advisory_xact_lock(hashtext('rockingest-evidence-review'))");
      const snapshot = await loadBoundSnapshot(client, copy.proposalId);
      await checkCurrent(client, snapshot);
      const evidence = this.response(snapshot, { schemaVersion: 1, contract: "topomare.rockingest.catalog-evidence.v1",
        requestId: copy.requestId, proposalId: copy.proposalId, proposalPayloadSha256: copy.source.proposalPayloadSha256,
        sourceRecordId: snapshot.envelope.sourceRecordId, sourceVersion: snapshot.envelope.sourceVersion, localRef: copy.topoLocalRef });
      if (!evidence.rasterSource || canonicalJson(evidence.rasterSource) !== canonicalJson(copy.source)) return mismatch("Copy request differs from the exact sealed source locator");
      const asset = await loadAttestationSourceAsset(client, copy.source.assetId);
      if (asset.sha256 !== copy.source.sha256 || asset.byte_size !== copy.source.byteSize || asset.media_type !== copy.source.mimeType ||
          asset.width !== copy.source.width || asset.height !== copy.source.height) return mismatch("Immutable source record differs from the sealed raster");
      const bytes = await readSourceAssetBytes(this.storageRoot, asset);
      const body = { schemaVersion: 1 as const, contract: "topomare.rockingest.catalog-source.v1" as const,
        requestId: copy.requestId, copyRequestSha256: evidenceHash(copy), snapshotId: snapshot.id, subjectId: snapshot.subjectId,
        assetId: copy.source.assetId, assetStampId: copy.source.assetStampId, interpretationStampId: snapshot.finalStampId,
        proposalId: copy.proposalId, proposalPayloadSha256: snapshot.envelopeSha256, sealedEvidenceSha256: snapshot.evidenceSha256,
        sourceObjectKey: copy.source.objectKey, sha256: copy.source.sha256, byteSize: bytes.length, mimeType: copy.source.mimeType,
        width: copy.source.width, height: copy.source.height, canonicalPixelSha256: copy.source.canonicalPixelSha256,
        pixelDecoderSha256: copy.source.pixelDecoderSha256, servedAt: new Date(this.now()).toISOString() };
      const receipt = RockingestCatalogSourceReceiptV1Schema.parse({ ...body, receiptSha256: evidenceHash(body) });
      await client.query("COMMIT");
      return { bytes, receipt };
    } catch (error) { await client?.query("ROLLBACK").catch(() => undefined); throw error; }
    finally { client?.release(); this.copying = false; }
  }
}
