import type { ReviewSubjectDto } from "./evidenceApi.js";

type RecordValue = Record<string, unknown>;
const record = (value: unknown): RecordValue => value && typeof value === "object" && !Array.isArray(value) ? value as RecordValue : {};
export interface VisualAssetRequirement { key: string; sourceDocumentId: string; sourcePageId?: string; assetId?: string; cropSha256?: string }
export function visualAssetRequirements(payload: RecordValue): VisualAssetRequirement[] {
  const provenances = [record(payload.provenance), ...(Array.isArray(payload.observations) ? payload.observations.map((item) => record(record(item).provenance)) : [])];
  const values = provenances.filter((value) => value.assetId || value.cropSha256 || value.runtimeReviewId).map((value) => ({
    sourceDocumentId: String(value.sourceDocumentId), ...(value.sourcePageId ? { sourcePageId: String(value.sourcePageId) } : {}),
    ...(value.assetId ? { assetId: String(value.assetId) } : {}), ...(value.cropSha256 ? { cropSha256: String(value.cropSha256) } : {})
  }));
  return [...new Map(values.map((value) => { const key = JSON.stringify(value); return [key, { key, ...value }]; })).values()];
}
/** IDs represented directly in the typed payload; other supplied dependencies include visual assets. */
export function typedEvidenceDependencyIds(payload: RecordValue): Set<string> {
  const ids = new Set<string>();
  const target = (value: unknown) => { const id = record(value).clusterId; if (typeof id === "string") ids.add(id); };
  target(payload.target);
  for (const key of ["assetSubjectId", "mapSubjectId"]) if (typeof payload[key] === "string") ids.add(payload[key]);
  for (const raw of [...(Array.isArray(payload.features) ? payload.features : []), ...(Array.isArray(payload.observations) ? payload.observations : [])]) {
    const item = record(raw); target(item.target);
    const id = record(item.legend).subjectId; if (typeof id === "string") ids.add(id);
  }
  return ids;
}
export function matchesVisualAsset(requirement: VisualAssetRequirement, asset: ReviewSubjectDto): boolean {
  const locator = record(asset.payload.sourceLocator);
  return asset.subjectKind === "topo_asset" && asset.sourceDocumentIds.includes(requirement.sourceDocumentId) &&
    Boolean(requirement.assetId || requirement.cropSha256) &&
    (!requirement.assetId || requirement.assetId === asset.payload.assetId) &&
    (!requirement.cropSha256 || requirement.cropSha256 === asset.payload.sha256) &&
    (!requirement.sourcePageId || !locator.sourcePageId || requirement.sourcePageId === locator.sourcePageId);
}
export function currentAssetApproval(asset: ReviewSubjectDto): boolean {
  return asset.subjectKind === "topo_asset" && !asset.stale && !asset.publicationIssues.length && Boolean(asset.stamp &&
    asset.stamp.decision === "approve" && asset.stamp.revision === asset.revision && asset.stamp.dependencySha256 === asset.dependencySha256);
}
