import { canonicalEvidenceJson, type ReviewDependency } from "@topomare/rockingest-core";
import { EvidenceReviewError, type EvidenceClient } from "./evidenceReviewStore.js";

type RecordValue = Record<string, unknown>;
const record = (value: unknown): RecordValue => value && typeof value === "object" && !Array.isArray(value) ? value as RecordValue : {};
export function visualProvenances(payload: RecordValue): RecordValue[] {
  return [record(payload.provenance), ...(Array.isArray(payload.observations) ? payload.observations.map((item) => record(record(item).provenance)) : [])]
    .filter((value) => value.assetId || value.cropSha256 || value.runtimeReviewId);
}

/** Exact raster dependencies stay in the existing generic revision/stamp contract. */
export async function matchingVisualAssetDependencies(client: EvidenceClient, provenances: RecordValue[], dependencies: readonly ReviewDependency[]): Promise<{
  dependencies: ReviewDependency[]; complete: boolean
}> {
  if (!provenances.length) return { dependencies: [], complete: true };
  const stamped = dependencies.filter((dependency) => dependency.stampId);
  if (!stamped.length) return { dependencies: [], complete: false };
  const assets = (await client.query(`SELECT s.id,r.revision,e.source_asset_id,e.source_document_id,e.source_page_id,e.ingestion_run_id,e.sha256
    FROM unnest($1::uuid[],$2::int[]) binding(subject_id,revision)
    JOIN review_subjects s ON s.id=binding.subject_id AND s.subject_kind='topo_asset'
    JOIN review_subject_revisions r ON r.subject_id=s.id AND r.revision=binding.revision
    JOIN source_asset_evidence e ON e.id=(r.payload_json->>'evidenceId')::uuid AND e.source_asset_id=(r.payload_json->>'assetId')::uuid`,
  [stamped.map((dependency) => dependency.subjectId), stamped.map((dependency) => dependency.revision)])).rows;
  const artifactIds = [...new Set(provenances.map((value) => value.extractionArtifactId).filter(Boolean))];
  const runs = new Map((artifactIds.length ? (await client.query("SELECT id,ingestion_run_id FROM extraction_artifacts WHERE id=ANY($1::uuid[])", [artifactIds])).rows : [])
    .map((row) => [String(row.id), String(row.ingestion_run_id)]));
  const selected = new Set<string>(); let complete = true;
  for (const provenance of provenances) {
    const matches = assets.filter((asset) => asset.source_document_id === provenance.sourceDocumentId &&
      (!provenance.sourcePageId || asset.source_page_id === provenance.sourcePageId) &&
      (!provenance.extractionArtifactId || asset.ingestion_run_id === runs.get(String(provenance.extractionArtifactId))) &&
      (provenance.assetId || provenance.cropSha256) &&
      (!provenance.assetId || asset.source_asset_id === provenance.assetId) &&
      (!provenance.cropSha256 || asset.sha256 === provenance.cropSha256));
    if (!matches.length) complete = false;
    for (const match of matches) selected.add(String(match.id));
  }
  return { dependencies: stamped.filter((dependency) => selected.has(dependency.subjectId)), complete };
}

/** A correction may add an asset binding, but cannot erase the raster that it interprets. */
export function preserveVisualSourceLocators(previous: RecordValue, revised: RecordValue): void {
  const priorItems = Array.isArray(previous.observations) ? previous.observations.map(record) : [previous];
  const nextItems = Array.isArray(revised.observations) ? revised.observations.map(record) : [revised];
  for (const item of priorItems) {
    const provenance = record(item.provenance);
    if (!provenance.assetId && !provenance.cropSha256 && !provenance.runtimeReviewId) continue;
    const next = record(nextItems.find((candidate) => candidate.id === item.id)?.provenance);
    for (const key of ["sourceDocumentId", "sourcePageId", "assetId", "cropSha256", "boundingBox", "extractionArtifactId", "runtimeReviewId", "regionId", "extractionVersion"]) {
      if (provenance[key] !== undefined && canonicalEvidenceJson(provenance[key]) !== canonicalEvidenceJson(next[key] ?? null)) {
        throw new EvidenceReviewError(400, "visual_source_locator_changed", "Retain the immutable visual source locator when correcting an interpretation; a different source crop needs a new interpretation");
      }
    }
  }
}
