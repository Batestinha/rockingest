import { z } from "zod";

const Id = z.string().uuid();
const Digest = z.string().regex(/^[a-f0-9]{64}$/);
const Text = z.string().trim().min(1).max(4000);
const CitationIds = z.array(Text).min(1).max(100);
export const ImagePointSchema = z.tuple([z.number().min(0).max(1), z.number().min(0).max(1)]);
export const ImagePolylineSchema = z.array(ImagePointSchema).min(2).max(512);
export const ImageGeometrySchema = z.discriminatedUnion("type", [
  z.object({ type: z.literal("Point"), coordinates: ImagePointSchema }).strict(),
  z.object({ type: z.literal("LineString"), coordinates: ImagePolylineSchema }).strict(),
  z.object({ type: z.literal("Polygon"), coordinates: z.array(z.array(ImagePointSchema).min(4).max(512)).min(1).max(8) }).strict()
]);
export const ReviewedClusterTargetSchema = z.object({
  clusterId: Id, clusterRevision: z.number().int().positive(), clusterStampId: Id
}).strict();
export const SourceAssetReviewPayloadSchema = z.object({
  schemaVersion: z.literal("rockingest-source-asset.v1"),
  assetId: Id,
  evidenceId: Id,
  sha256: Digest,
  canonicalPixelSha256: Digest,
  pixelDecoderSha256: Digest,
  mimeType: z.enum(["image/png", "image/jpeg", "image/webp"]),
  byteSize: z.number().int().positive().max(64 * 1024 * 1024),
  width: z.number().int().positive().max(25_000_000),
  height: z.number().int().positive().max(25_000_000),
  orientationDegrees: z.union([z.literal(0), z.literal(90), z.literal(180), z.literal(270)]),
  sourceToCrop: z.tuple([z.number().finite(), z.number().finite(), z.number().finite(), z.number().finite(), z.number().finite(), z.number().finite()]),
  sourceLocator: z.record(z.unknown()),
  usageDeclaration: z.object({ visibility: z.literal("MEMBERS"), allowed: z.literal(true), description: Text }).strict()
}).strict().superRefine((asset, ctx) => {
  if (asset.width * asset.height > 25_000_000) ctx.addIssue({ code: z.ZodIssueCode.custom, message: "Reviewed raster exceeds the 25-megapixel provider bound" });
});
export type SourceAssetReviewPayload = z.infer<typeof SourceAssetReviewPayloadSchema>;

export const TopoFeatureSchema = z.object({
  id: Text,
  polylines: z.array(ImagePolylineSchema).min(1).max(8),
  observedLabelBox: z.object({ x: z.number().min(0).max(1), y: z.number().min(0).max(1), width: z.number().min(0).max(1), height: z.number().min(0).max(1) }).strict().optional(),
  labelAnchor: ImagePointSchema.optional(),
  displayLabel: z.string().max(4000),
  sourceAlternatives: z.array(Text).max(30).default([]),
  target: ReviewedClusterTargetSchema.optional(),
  citationIds: CitationIds,
  componentConfidences: z.record(z.number().min(0).max(1)),
  disposition: z.enum(["mapped", "rejected", "unresolved"])
}).strict();
export const TopoMappingPayloadSchema = z.object({
  schemaVersion: z.literal("rockingest-topo-mapping.v1"),
  assetSubjectId: Id,
  assetStampId: Id,
  matchHypothesisArtifactId: Id.optional(),
  features: z.array(TopoFeatureSchema).max(250)
}).strict().superRefine((value, ctx) => {
  const ids = new Set<string>(); const targets = new Set<string>();
  for (const [index, feature] of value.features.entries()) {
    if (ids.has(feature.id)) ctx.addIssue({ code: z.ZodIssueCode.custom, path: ["features", index], message: "Feature IDs must be unique" });
    ids.add(feature.id);
    if (feature.disposition === "mapped" && !feature.target) ctx.addIssue({ code: z.ZodIssueCode.custom, path: ["features", index], message: "Mapped features require a reviewed route target" });
    if (feature.disposition !== "mapped" && feature.target) ctx.addIssue({ code: z.ZodIssueCode.custom, path: ["features", index], message: "Only mapped features can have route targets" });
    if (feature.target && targets.has(feature.target.clusterId)) ctx.addIssue({ code: z.ZodIssueCode.custom, path: ["features", index], message: "A logical route has one feature per topo" });
    if (feature.target) targets.add(feature.target.clusterId);
    const box = feature.observedLabelBox;
    if (box && (box.x + box.width > 1 || box.y + box.height > 1)) ctx.addIssue({ code: z.ZodIssueCode.custom, path: ["features", index, "observedLabelBox"], message: "Label box exceeds source bounds" });
  }
});

const PixelPoint = z.tuple([z.number().finite().nonnegative(), z.number().finite().nonnegative()]);
const Coordinate = z.tuple([z.number().min(-180).max(180), z.number().min(-90).max(90)]);
const GeoAnchorSchema = z.object({
  id: Text,
  pixel: PixelPoint,
  coordinates: Coordinate,
  projectedCoordinates: z.tuple([z.number().finite(), z.number().finite()]),
  crs: z.literal("EPSG:4326"),
  role: z.enum(["fit", "check"]),
  reference: Text,
  reviewerUserId: Id,
  uncertaintyMeters: z.number().finite().nonnegative()
}).strict();
const GeoError = z.object({ anchorId: Text, error: z.number().finite().nonnegative() }).strict();
export const GeoreferencePayloadSchema = z.object({
  schemaVersion: z.literal("rockingest-affine-georeference.v1"),
  computationArtifactId: Id,
  state: z.enum(["georeference_proposed", "georeference_accepted"]),
  sourceCrs: z.literal("IMAGE_PIXELS"),
  targetCrs: z.literal("EPSG:4326"),
  fitCrs: z.string().regex(/^EPSG:32[67]\d{2}$/),
  axisOrder: z.literal("longitude_latitude"),
  anchors: z.array(GeoAnchorSchema).min(4).max(100),
  coefficients: z.tuple([z.number().finite(), z.number().finite(), z.number().finite(), z.number().finite(), z.number().finite(), z.number().finite()]),
  validityExtent: z.array(PixelPoint).min(3).max(100),
  fitResidualsMeters: z.array(GeoError).min(3).max(100),
  independentCheckErrorsMeters: z.array(GeoError).min(1).max(100),
  sourcePrecisionMeters: z.number().finite().nonnegative(),
  uncertaintyMeters: z.number().finite().nonnegative(),
  toleranceMeters: z.literal(10),
  engine: z.record(z.unknown()),
  issues: z.array(Text).max(100)
}).strict();
export type GeoreferencePayload = z.infer<typeof GeoreferencePayloadSchema>;

export const GeoreferenceJobCreateSchema = z.object({
  requestId: Id,
  expectedRevision: z.number().int().positive(),
  assetId: Id,
  anchors: z.array(GeoAnchorSchema.omit({ projectedCoordinates: true, reviewerUserId: true })).min(4).max(100),
  sourcePrecisionMeters: z.number().finite().nonnegative()
}).strict();

export const AccessMapFeatureSchema = z.object({
  id: Text,
  kind: z.enum(["parking", "trailhead", "approach", "road", "sector", "depicted_boundary", "access", "hazard"]),
  imageGeometry: ImageGeometrySchema,
  label: z.string().max(4000),
  alternatives: z.array(Text).max(30).default([]),
  style: z.enum(["solid", "dashed", "dotted", "unknown"]).default("unknown"),
  arrows: z.array(ImagePointSchema).max(100).default([]),
  connections: z.array(Text).max(250).default([]),
  target: ReviewedClusterTargetSchema.optional(),
  meaningConfirmed: z.boolean().default(false),
  disposition: z.enum(["accepted", "rejected", "unresolved"]),
  citationIds: CitationIds
}).strict();
export const AccessMapPayloadSchema = z.object({
  schemaVersion: z.literal("rockingest-access-map.v1"),
  assetSubjectId: Id,
  assetStampId: Id,
  state: z.enum(["image_only", "georeference_proposed", "georeference_accepted"]),
  features: z.array(AccessMapFeatureSchema).max(250),
  georeferencing: GeoreferencePayloadSchema.optional()
}).strict().superRefine((value, ctx) => {
  if ((value.state === "image_only") === Boolean(value.georeferencing)) ctx.addIssue({ code: z.ZodIssueCode.custom, message: "Image-only maps have no geographic transform; other states require one" });
  if (value.georeferencing && value.georeferencing.state !== value.state) ctx.addIssue({ code: z.ZodIssueCode.custom, message: "Map and geographic alignment state differ" });
  const ids = new Set(value.features.map((feature) => feature.id));
  if (ids.size !== value.features.length) ctx.addIssue({ code: z.ZodIssueCode.custom, message: "Feature IDs must be unique" });
  for (const feature of value.features) {
    if (feature.connections.some((id) => !ids.has(id) || id === feature.id)) ctx.addIssue({ code: z.ZodIssueCode.custom, message: "Connections must reference another depicted feature" });
    if (feature.imageGeometry.type === "Polygon" && feature.imageGeometry.coordinates.some((ring) => JSON.stringify(ring[0]) !== JSON.stringify(ring[ring.length - 1]))) ctx.addIssue({ code: z.ZodIssueCode.custom, message: "Polygon rings must be closed" });
  }
});

export const EvidenceProvenanceSchema = z.object({
  sourceDocumentId: Id,
  sourceWorkId: Id,
  editionAssertionId: Id,
  sourcePageId: Id.optional(),
  assetId: Id.optional(),
  cropSha256: Digest.optional(),
  boundingBox: z.tuple([z.number().min(0).max(1), z.number().min(0).max(1), z.number().min(0).max(1), z.number().min(0).max(1)]).optional(),
  extractionArtifactId: Id.optional(),
  runtimeReviewId: Id.optional(),
  regionId: z.string().min(1).max(200).optional(),
  section: Text.optional(),
  extractionVersion: Text,
  origin: z.enum(["source_native", "deterministic", "codex_proposed", "human_corrected"]),
  citationIds: CitationIds
}).strict();
export const LegendBindingSchema = z.object({ subjectId: Id, revision: z.number().int().positive(), stampId: Id, symbolId: Text }).strict();
export const LegendPayloadSchema = z.object({
  schemaVersion: z.literal("rockingest-legend.v1"),
  sourceWorkId: Id,
  editionAssertionId: Id,
  section: Text.optional(),
  symbols: z.array(z.object({
    id: Text,
    shape: Text,
    colours: z.array(Text).max(20),
    label: Text,
    meaning: Text,
    category: Text,
    unit: Text.optional(),
    scale: z.object({ min: z.number().finite(), max: z.number().finite(), direction: z.enum(["higher_is_more", "higher_is_less", "nominal"]) }).strict().optional(),
    state: z.enum(["active", "inactive", "unknown"]),
    truthValue: z.enum(["true", "false", "unknown"]).optional(),
    disposition: z.enum(["accepted", "rejected", "unresolved"]),
    citationIds: CitationIds
  }).strict()).min(1).max(250),
  provenance: EvidenceProvenanceSchema
}).strict();

const ScalarValue = z.union([z.string().max(16000), z.number().finite(), z.boolean(), z.null()]);
const ObservationBase = z.object({
  id: Text,
  subjectName: Text.nullable(),
  target: ReviewedClusterTargetSchema.optional(),
  sourceWording: z.string().trim().min(1).max(16000),
  disposition: z.enum(["accepted", "rejected", "unresolved"]),
  provenance: EvidenceProvenanceSchema,
  legend: LegendBindingSchema.optional(),
  alternatives: z.array(ScalarValue).max(30).default([]),
  uncertainty: z.string().max(4000).default("")
});
export const PlaceObservationItemSchema = z.discriminatedUnion("kind", [
  ObservationBase.extend({ kind: z.literal("attribute"), attribute: z.enum(["walking_duration", "aspect", "elevation", "rock", "landing", "facilities", "access", "hazard", "other"]), value: ScalarValue, unit: Text.optional(), startingPoint: Text.optional(), approachId: Text.optional() }).strict(),
  ObservationBase.extend({ kind: z.literal("pictogram"), criterion: Text, value: z.enum(["true", "false", "unknown"]) }).strict(),
  ObservationBase.extend({ kind: z.literal("rating"), criterion: Text, numerator: z.number().finite(), denominator: z.number().finite().positive(), direction: z.enum(["higher_is_more", "higher_is_less", "nominal"]), declaredScale: Text, subjective: z.literal(true) }).strict(),
  ObservationBase.extend({ kind: z.literal("chart"), title: Text, scope: Text, horizontalAxis: Text, verticalAxis: Text, unit: Text, gradeSystem: Text.optional(), values: z.array(z.object({ category: Text, value: z.number().finite().nonnegative(), basis: z.enum(["explicit", "estimated"]), uncertainty: z.number().finite().nonnegative() }).strict()).min(1).max(250), statedTotal: z.number().finite().nonnegative().optional() }).strict()
]);
export const PlaceObservationPayloadSchema = z.object({
  schemaVersion: z.literal("rockingest-place-observations.v1"),
  observations: z.array(PlaceObservationItemSchema).min(1).max(250)
}).strict().superRefine((payload, ctx) => {
  if (new Set(payload.observations.map((item) => item.id)).size !== payload.observations.length) ctx.addIssue({ code: z.ZodIssueCode.custom, message: "Observation IDs must be unique" });
  for (const [index, item] of payload.observations.entries()) {
    if (item.disposition === "accepted" && !item.subjectName) ctx.addIssue({ code: z.ZodIssueCode.custom, path: ["observations", index, "subjectName"], message: "Accepted observations require an explicitly identified source subject" });
    if (item.kind === "attribute" && item.attribute === "walking_duration" && item.disposition === "accepted" && !item.startingPoint && !item.approachId) ctx.addIssue({ code: z.ZodIssueCode.custom, path: ["observations", index], message: "Walking duration needs a starting point or approach" });
    if (item.kind === "rating" && (item.numerator < 0 || item.numerator > item.denominator)) ctx.addIssue({ code: z.ZodIssueCode.custom, path: ["observations", index], message: "Rating numerator is outside its declared scale" });
    if (item.kind === "pictogram" && item.disposition === "accepted" && !item.legend) ctx.addIssue({ code: z.ZodIssueCode.custom, path: ["observations", index], message: "Accepted pictograms require a reviewed legend" });
    if (item.kind === "chart" && item.values.some((value) => value.basis === "estimated" && value.uncertainty === 0)) ctx.addIssue({ code: z.ZodIssueCode.custom, path: ["observations", index], message: "Estimated chart values require nonzero uncertainty" });
  }
});

export const GeographicFeaturePayloadSchema = z.object({
  schemaVersion: z.literal("rockingest-geographic-feature.v1"),
  kind: z.enum(["parking", "trailhead", "approach", "boundary", "access", "hazard"]),
  label: Text,
  origin: z.enum(["explicit_source_coordinates", "accepted_map_transform"]),
  crs: z.literal("EPSG:4326"),
  axisOrder: z.literal("longitude_latitude"),
  geometry: z.discriminatedUnion("type", [
    z.object({ type: z.literal("Point"), coordinates: Coordinate }).strict(),
    z.object({ type: z.literal("LineString"), coordinates: z.array(Coordinate).min(2).max(512) }).strict(),
    z.object({ type: z.literal("Polygon"), coordinates: z.array(z.array(Coordinate).min(4).max(512)).min(1).max(8) }).strict()
  ]),
  uncertaintyMeters: z.number().finite().nonnegative().nullable(),
  // This is the reviewed parent place; the geographic feature has its own subject identity.
  target: ReviewedClusterTargetSchema.optional(),
  mapSubjectId: Id.optional(),
  mapRevision: z.number().int().positive().optional(),
  mapStampId: Id.optional(),
  mapFeatureId: Text.optional(),
  coordinateObservationId: Id.optional(),
  verifiedExplicitCoordinates: z.boolean().default(false),
  explicitVerification: z.object({
    sourcePrecisionMeters: z.number().finite().nonnegative(),
    coordinates: Coordinate,
    reference: Text,
    uncertaintyMeters: z.number().finite().nonnegative()
  }).strict().optional(),
  disposition: z.enum(["accepted", "rejected", "unresolved"]),
  provenance: EvidenceProvenanceSchema
}).strict().superRefine((value, ctx) => {
  if ((value.disposition === "accepted" || value.verifiedExplicitCoordinates) && (value.uncertaintyMeters === null || value.uncertaintyMeters > 10)) ctx.addIssue({ code: z.ZodIssueCode.custom, message: "Accepted or verified geography requires measured uncertainty within ten metres" });
  if (value.origin === "explicit_source_coordinates" && (value.geometry.type !== "Point" || !value.coordinateObservationId)) ctx.addIssue({ code: z.ZodIssueCode.custom, message: "Explicit coordinates require a point and immutable coordinate observation" });
  if (value.verifiedExplicitCoordinates && !value.explicitVerification) ctx.addIssue({ code: z.ZodIssueCode.custom, message: "Verified coordinates require independent reference evidence and source precision" });
  if (value.origin === "accepted_map_transform" && (!value.mapSubjectId || !value.mapRevision || !value.mapStampId || !value.mapFeatureId)) ctx.addIssue({ code: z.ZodIssueCode.custom, message: "Derived geography requires an exact reviewed map feature" });
  if (value.geometry.type === "Polygon" && value.geometry.coordinates.some((ring) => JSON.stringify(ring[0]) !== JSON.stringify(ring[ring.length - 1]))) ctx.addIssue({ code: z.ZodIssueCode.custom, message: "Geographic polygon rings must be closed" });
});
