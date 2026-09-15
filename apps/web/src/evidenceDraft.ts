import { z } from "zod";
import { AccessMapPayloadSchema, GeographicFeaturePayloadSchema, LegendPayloadSchema, PlaceObservationPayloadSchema, SourceAssetReviewPayloadSchema, TopoMappingPayloadSchema } from "@topomare/rockingest-core";
import type { ReviewSubjectDto } from "./evidenceApi.js";
import { typedEvidenceDependencyIds, visualAssetRequirements } from "./visualAssetBindings.js";

const schemas: Partial<Record<ReviewSubjectDto["subjectKind"], z.ZodTypeAny>> = {
  topo_asset: SourceAssetReviewPayloadSchema, topo_mapping: TopoMappingPayloadSchema,
  access_map: AccessMapPayloadSchema, geographic_feature: GeographicFeaturePayloadSchema,
  legend: LegendPayloadSchema, place_observation: PlaceObservationPayloadSchema
};
export function validateEvidenceDraft(kind: ReviewSubjectDto["subjectKind"], payload: Record<string, unknown>): string[] {
  const schema = schemas[kind];
  if (!schema) return ["Use the specialized review workflow for this subject."];
  const result = schema.safeParse(payload);
  return result.success ? [] : result.error.issues.map((issue) => `${issue.path.join(" › ") || "Evidence"}: ${issue.message}`);
}
/** Rebuild typed bindings from the visible payload; never silently advance a stamp. */
export function evidenceDraftDependencies(payload: Record<string, unknown>, supplied: ReviewSubjectDto["dependencies"], previousPayload = payload): ReviewSubjectDto["dependencies"] {
  const dependencies = new Map<string, ReviewSubjectDto["dependencies"][number]>();
  const bind = (dependency: ReviewSubjectDto["dependencies"][number]) => {
    const current = dependencies.get(dependency.subjectId);
    if (current && (current.revision !== dependency.revision || current.stampId !== dependency.stampId)) throw new Error("One evidence subject cannot bind conflicting revisions or stamps of the same dependency.");
    dependencies.set(dependency.subjectId, dependency);
  };
  const record = (value: unknown): Record<string, unknown> => value && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : {};
  const addTarget = (raw: unknown) => {
    const target = record(raw);
    if (typeof target.clusterId === "string" && typeof target.clusterRevision === "number" && typeof target.clusterStampId === "string") bind({ subjectId: target.clusterId, revision: target.clusterRevision, stampId: target.clusterStampId });
  };
  if (typeof payload.assetSubjectId === "string") {
    const asset = supplied.find((dependency) => dependency.subjectId === payload.assetSubjectId && dependency.stampId === payload.assetStampId);
    if (!asset) throw new Error("Choose the exact reviewed source asset before saving this mapping.");
    bind(asset);
  }
  addTarget(payload.target);
  for (const raw of [...(Array.isArray(payload.features) ? payload.features : []), ...(Array.isArray(payload.observations) ? payload.observations : [])]) {
    const item = record(raw); addTarget(item.target);
    const legend = record(item.legend);
    if (typeof legend.subjectId === "string" && typeof legend.revision === "number" && typeof legend.stampId === "string") bind({ subjectId: legend.subjectId, revision: legend.revision, stampId: legend.stampId });
  }
  if (typeof payload.mapSubjectId === "string" && typeof payload.mapRevision === "number" && typeof payload.mapStampId === "string") bind({ subjectId: payload.mapSubjectId, revision: payload.mapRevision, stampId: payload.mapStampId });
  if (visualAssetRequirements(payload).length) {
    const typed = new Set([...typedEvidenceDependencyIds(payload), ...typedEvidenceDependencyIds(previousPayload)]);
    for (const dependency of supplied) if (!typed.has(dependency.subjectId)) bind(dependency);
  }
  return [...dependencies.values()];
}
