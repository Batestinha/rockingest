import { z } from "zod";
import { NonEmptyIdentifierSchema, Sha256Schema, UuidSchema } from "./common.js";

export const MAX_SOURCE_FEATURES = 250;
export const MAX_SOURCE_PATHS = 8;
export const MAX_SOURCE_PATH_POINTS = 512;
export const SOURCE_GEOGRAPHY_TOLERANCE_METRES = 10;

const Revision = z.number().int().positive().safe();
const Label = z.string().trim().min(1).max(240);
const CitationIds = z.array(z.string().min(1).max(4_000)).min(1).max(5_000);
const AcceptedReference = z.object({ kind: z.literal("CATALOG"),
  catalogEntityId: UuidSchema, catalogVersion: Revision }).strict();
export const CatalogSourceDependencyV2Schema = z.object({
  subjectId: UuidSchema, revision: Revision, stampId: UuidSchema.optional(),
}).strict();

/** Human approval is a separate, immutable dependency from byte-copy receipts. */
export const CatalogSourceReviewV2Schema = z.object({
  subjectId: UuidSchema,
  subjectRevision: Revision,
  finalStampId: UuidSchema,
  reviewerId: UuidSchema,
  dependencySha256: Sha256Schema,
  dependencies: z.array(CatalogSourceDependencyV2Schema).max(1_000),
  sourceDocumentIds: z.array(UuidSchema).min(1).max(100),
  citationIds: CitationIds,
}).strict().superRefine((value, context) => {
  for (const field of ["sourceDocumentIds", "citationIds"] as const) {
    if (new Set(value[field]).size !== value[field].length) {
      context.addIssue({ code: "custom", path: [field], message: "source evidence identifiers must be unique" });
    }
  }
  if (new Set(value.dependencies.map(item => item.subjectId)).size !== value.dependencies.length ||
      value.dependencies.some(item => item.subjectId === value.subjectId)) {
    context.addIssue({ code: "custom", path: ["dependencies"], message: "review dependencies must be unique other subjects" });
  }
});
export type CatalogSourceReviewV2 = z.infer<typeof CatalogSourceReviewV2Schema>;

export const CatalogSourceRasterV2Schema = z.object({
  assetId: UuidSchema,
  assetStampId: UuidSchema,
  sha256: Sha256Schema,
  canonicalPixelSha256: Sha256Schema,
  pixelDecoderSha256: Sha256Schema,
  mimeType: z.enum(["image/jpeg", "image/png", "image/webp"]),
  byteSize: z.number().int().positive().max(67_108_864),
  width: z.number().int().positive().max(100_000),
  height: z.number().int().positive().max(100_000),
}).strict().refine(value => value.width * value.height <= 25_000_000, {
  message: "source raster exceeds the canonical pixel bound",
});
export type CatalogSourceRasterV2 = z.infer<typeof CatalogSourceRasterV2Schema>;

/** A provider-owned logical key; it is never an object-storage or filesystem path. */
export const CatalogRockingestRasterCopySourceSchema = z.object({
  ...CatalogSourceRasterV2Schema.innerType().shape,
  kind: z.literal("ROCKINGEST_RASTER"),
  snapshotId: UuidSchema,
  subjectId: UuidSchema,
  interpretationStampId: UuidSchema,
  proposalPayloadSha256: Sha256Schema,
  sealedEvidenceSha256: Sha256Schema,
  objectKey: z.string().regex(/^source-assets\/[0-9a-f-]{36}\/[a-f0-9]{64}$/u),
}).strict();
export type CatalogRockingestRasterCopySource = z.infer<typeof CatalogRockingestRasterCopySourceSchema>;

export const NormalizedSourcePointSchema = z.tuple([
  z.number().finite().min(0).max(1), z.number().finite().min(0).max(1),
]);
const SourcePath = z.array(NormalizedSourcePointSchema).min(2).max(MAX_SOURCE_PATH_POINTS);
export const NormalizedSourceGeometrySchema = z.discriminatedUnion("type", [
  z.object({ type: z.literal("Point"), coordinates: NormalizedSourcePointSchema }).strict(),
  z.object({ type: z.literal("LineString"), coordinates: SourcePath }).strict(),
  z.object({ type: z.literal("MultiLineString"), coordinates: z.array(SourcePath).min(1).max(MAX_SOURCE_PATHS) }).strict(),
  z.object({ type: z.literal("Polygon"), coordinates: z.array(z.array(NormalizedSourcePointSchema)
    .min(4).max(MAX_SOURCE_PATH_POINTS)).min(1).max(MAX_SOURCE_PATHS) }).strict(),
]).superRefine((value, context) => {
  const paths = value.type === "LineString" ? [value.coordinates]
    : value.type === "Point" ? [] : value.coordinates;
  if (paths.some(points => new Set(points.map(point => point.join(":"))).size <
      (value.type === "Polygon" ? 3 : 2))) {
    context.addIssue({ code: "custom", message: "image geometry must not collapse to a point or line" });
  }
  if (value.type === "Polygon" && value.coordinates.some(ring =>
    ring[0]![0] !== ring.at(-1)![0] || ring[0]![1] !== ring.at(-1)![1])) {
    context.addIssue({ code: "custom", message: "image polygon rings must be closed" });
  }
});
export type NormalizedSourceGeometry = z.infer<typeof NormalizedSourceGeometrySchema>;

const CommonSourceChange = {
  localRef: NonEmptyIdentifierSchema,
  targetCatalogEntityId: UuidSchema.optional(),
  baseCatalogVersion: Revision.optional(),
  visibility: z.literal("MEMBERS"),
  review: CatalogSourceReviewV2Schema,
};

export const CatalogSourceTopoChangeV2Schema = z.object({
  ...CommonSourceChange,
  entityKind: z.literal("TOPO"),
  origin: z.literal("ROCKINGEST"),
  name: Label,
  place: AcceptedReference,
  raster: CatalogSourceRasterV2Schema,
  lines: z.array(z.object({
    featureId: NonEmptyIdentifierSchema,
    label: z.string().trim().min(1).max(120),
    target: AcceptedReference,
    geometry: NormalizedSourceGeometrySchema,
  }).strict()).min(1).max(MAX_SOURCE_FEATURES),
}).strict();
export type CatalogSourceTopoChangeV2 = z.infer<typeof CatalogSourceTopoChangeV2Schema>;

export const CatalogAccessFeatureKindV2Schema = z.enum([
  "PARKING", "TRAILHEAD", "APPROACH", "ROAD", "SECTOR_MARKER", "BOUNDARY", "ACCESS", "HAZARD",
]);
export const CatalogSourceMapItemV2Schema = z.object({
  featureId: NonEmptyIdentifierSchema,
  featureKind: CatalogAccessFeatureKindV2Schema,
  label: Label,
  geometry: NormalizedSourceGeometrySchema,
  lineStyle: z.enum(["SOLID", "DASHED", "DOTTED"]).optional(),
  arrow: z.enum(["NONE", "FORWARD", "BACKWARD", "BOTH"]).optional(),
  arrows: z.array(NormalizedSourcePointSchema).max(100).optional(),
  target: AcceptedReference.optional(),
  meaning: z.enum(["DEPICTED", "CONFIRMED"]),
  safetyAcknowledged: z.boolean(),
}).strict();

const SourceObservationCommon = {
  sourceWording: z.string().trim().min(1).max(16_000),
  sourceWorkId: UuidSchema,
  editionAssertionId: UuidSchema.optional(),
  citationIds: CitationIds,
  legend: CatalogSourceDependencyV2Schema.optional(),
  safetyTopic: z.enum(["NONE", "ACCESS", "HAZARD"]),
  safetyAcknowledged: z.boolean(),
};
export const CatalogPlaceObservationV2Schema = z.discriminatedUnion("kind", [
  z.object({ ...SourceObservationCommon,
    kind: z.literal("ATTRIBUTE"),
    attribute: z.enum(["WALKING_DURATION", "ASPECT", "ELEVATION", "ROCK", "LANDING", "FACILITY", "ACCESS", "HAZARD", "OTHER"]),
    label: Label,
    value: z.union([z.string().trim().min(1).max(4_000), z.number().finite(), z.boolean(), z.null()]),
    unit: z.string().trim().min(1).max(120).optional(),
    startingPoint: AcceptedReference.optional(),
    approach: AcceptedReference.optional(),
    uncertainty: z.string().trim().min(1).max(2_000).optional(),
  }).strict(),
  z.object({ ...SourceObservationCommon,
    kind: z.literal("RATING"), criterion: Label,
    declaredScale: z.string().trim().min(1).max(4_000),
    value: z.number().finite(), scaleMinimum: z.number().finite(), scaleMaximum: z.number().finite(),
    direction: z.enum(["HIGHER_MORE", "LOWER_MORE", "UNORDERED"]),
    unit: z.string().trim().min(1).max(120).optional(),
    subjective: z.literal(true),
  }).strict(),
  z.object({ ...SourceObservationCommon,
    kind: z.literal("CHART"), title: Label,
    scope: z.string().trim().min(1).max(2_000),
    categoryAxis: Label, valueAxis: Label, unit: Label,
    gradeSystem: z.string().trim().min(1).max(50).optional(),
    values: z.array(z.object({ category: Label, value: z.number().finite().nonnegative(),
      basis: z.enum(["EXPLICIT", "ESTIMATED"]), uncertainty: z.number().finite().nonnegative(),
    }).strict()).min(1).max(250),
    reportedTotal: z.number().finite().nonnegative().optional(),
  }).strict(),
]).superRefine((value, context) => {
  const issue = (message: string) => context.addIssue({ code: "custom", message });
  if (value.safetyTopic !== "NONE" && !value.safetyAcknowledged) issue("access and hazard interpretations need explicit acknowledgement");
  if (value.kind === "ATTRIBUTE") {
    if (value.attribute === "WALKING_DURATION" && ((!value.startingPoint && !value.approach) ||
        typeof value.value !== "number" || value.value < 0 || !value.unit)) {
      issue("walking duration requires original units and a reviewed starting point or approach");
    }
    if (["ACCESS", "HAZARD"].includes(value.attribute) &&
        (value.safetyTopic !== value.attribute || !value.safetyAcknowledged)) issue("safety attributes must declare and acknowledge their topic");
    if ((typeof value.value === "boolean" || value.value === null) && !value.legend?.stampId) {
      issue("pictogram truth and unknown values require a stamped legend definition");
    }
  }
  if (value.kind === "RATING" && (value.scaleMaximum <= value.scaleMinimum ||
      value.value < value.scaleMinimum || value.value > value.scaleMaximum)) issue("rating must remain within its declared scale");
  if (value.kind === "CHART") {
    if (new Set(value.values.map(item => item.category)).size !== value.values.length) issue("chart categories must be unique");
    if (value.values.some(item => item.basis === "EXPLICIT" && item.uncertainty !== 0)) issue("explicit chart values cannot carry estimation uncertainty");
    if (value.reportedTotal !== undefined) {
      const total = value.values.reduce((sum, item) => sum + item.value, 0);
      const uncertainty = value.values.reduce((sum, item) => sum + item.uncertainty, 0);
      if (Math.abs(total - value.reportedTotal) > uncertainty + 1e-9) issue("chart categories conflict with the reported total");
    }
  }
});

export const CatalogPlaceContextChangeV2Schema = z.object({
  ...CommonSourceChange, entityKind: z.literal("PLACE_CONTEXT"),
  place: AcceptedReference, name: Label, observation: CatalogPlaceObservationV2Schema,
}).strict();
export type CatalogPlaceContextChangeV2 = z.infer<typeof CatalogPlaceContextChangeV2Schema>;

export { CommonSourceChange, AcceptedReference };
