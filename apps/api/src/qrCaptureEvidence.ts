import { z } from "zod";
import { canonicalEvidenceJson } from "@topomare/rockingest-core";
import { EvidenceReviewError, evidenceRow, registerEvidenceCitation, type EvidenceClient } from "./evidenceReviewStore.js";

const Id = z.string().uuid();
const Capture = z.object({ requestId: Id, attemptId: Id, manifestSha256: z.string().regex(/^[a-f0-9]{64}$/),
  responseSha256: z.string().regex(/^[a-f0-9]{64}$/), redirectChain: z.array(z.string().max(8192)).max(6), finalUrl: z.string().max(8192) }).strict();
const Artifact = z.object({ schemaVersion: z.literal("qr_capture_observation_v1"), sourceDocumentId: Id, sourcePageId: Id, ingestionRunId: Id,
  originalQrArtifactId: Id, originalQrItemIndex: z.number().int().min(0).max(63), captureRequestId: Id, captureAttemptId: Id,
  items: z.array(z.record(z.unknown())).length(1), captureEvidence: Capture, failure: z.null() }).strict();

export async function prepareQrCaptureImport(client: EvidenceClient, artifact: Record<string, unknown>) {
  const value = Artifact.parse(artifact.payload);
  const record = evidenceRow((await client.query(`SELECT q.*,a.state AS attempt_state,a.artifact_id AS attempt_artifact_id,
    a.capture_manifest_sha256,a.capture_json,original.payload AS original_payload FROM qr_capture_requests q
    JOIN qr_capture_attempts a ON a.request_id=q.id AND a.id=$2 JOIN extraction_artifacts original ON original.id=q.qr_artifact_id WHERE q.id=$1`,
  [value.captureRequestId, value.captureAttemptId])).rows);
  if (record.state !== "succeeded" || record.attempt_state !== "succeeded" || record.result_artifact_id !== artifact.id || record.attempt_artifact_id !== artifact.id ||
      record.qr_artifact_id !== value.originalQrArtifactId || record.qr_item_index !== value.originalQrItemIndex ||
      record.source_document_id !== value.sourceDocumentId || record.source_page_id !== value.sourcePageId || record.ingestion_run_id !== value.ingestionRunId ||
      artifact.source_document_id !== value.sourceDocumentId || artifact.source_page_id !== value.sourcePageId || artifact.ingestion_run_id !== value.ingestionRunId) {
    throw new EvidenceReviewError(400, "qr_capture_source_mismatch", "Captured coordinates must bind the exact successful request, attempt and original QR observation");
  }
  const manifest = record.capture_json as Record<string, unknown>;
  const expected = { requestId: value.captureRequestId, attemptId: value.captureAttemptId, manifestSha256: record.capture_manifest_sha256,
    responseSha256: manifest.responseSha256, redirectChain: manifest.redirectChain, finalUrl: manifest.finalUrl };
  const item = value.items[0]!;
  if (canonicalEvidenceJson(expected) !== canonicalEvidenceJson(value.captureEvidence) || canonicalEvidenceJson(item.captureEvidence) !== canonicalEvidenceJson(expected) ||
      item.kind !== "coordinate" || item.rawPayload !== manifest.finalUrl || manifest.failure !== null || canonicalEvidenceJson(manifest.request) !== canonicalEvidenceJson(record.request_json)) {
    throw new EvidenceReviewError(400, "qr_capture_evidence_mismatch", "The coordinate observation must preserve the exact immutable redirect and response evidence");
  }
  const original = z.object({ items: z.array(z.record(z.unknown())).max(64), assetId: Id.optional(), sourceAssetId: Id.optional() }).passthrough().parse(record.original_payload);
  const originalQr = original.items[value.originalQrItemIndex];
  if (!originalQr) throw new EvidenceReviewError(400, "qr_capture_original_missing", "The original source QR observation is unavailable");
  const originalCitation = await registerEvidenceCitation(client, { sourceDocumentId: value.sourceDocumentId, sourcePageId: value.sourcePageId,
    extractionArtifactId: value.originalQrArtifactId, citation: { sourceLocator: { artifactType: "qr_observations_v1", itemIndex: value.originalQrItemIndex } } });
  const captureCitation = await registerEvidenceCitation(client, { sourceDocumentId: value.sourceDocumentId, sourcePageId: value.sourcePageId,
    extractionArtifactId: String(artifact.id), citation: { sourceLocator: { artifactType: "qr_capture_observation_v1", captureRequestId: value.captureRequestId,
      captureAttemptId: value.captureAttemptId, manifestSha256: record.capture_manifest_sha256 } } });
  return { originalQr, originalQrArtifactId: value.originalQrArtifactId, coordinate: item, sourceDocumentId: value.sourceDocumentId,
    sourcePageId: value.sourcePageId, assetId: original.assetId ?? original.sourceAssetId ?? null, originalCitation, citationIds: [originalCitation, captureCitation] };
}
