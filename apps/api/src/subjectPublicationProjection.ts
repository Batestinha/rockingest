import { z } from "zod";
import {
  AccessMapPayloadSchema, ClusterPayloadSchema, GeographicFeaturePayloadSchema, PlaceObservationPayloadSchema,
  SourceAssetReviewPayloadSchema, TopoMappingPayloadSchema, type ReviewSubject
} from "@topomare/rockingest-core";
import { CatalogClimbingIngestIntakeV1Schema, type CatalogProposalEnvelopeV1 } from "./rockdb-contract/catalog.js";
import { CatalogAcceptedReferenceV2Schema, CatalogProposalEnvelopeV2Schema, CATALOG_PROPOSAL_V2_CONTRACT,
  type CatalogProposalChangeV2, type CatalogProposalEnvelopeV2 } from "./rockdb-contract/catalog-v2.js";
import { CatalogSourceReviewV2Schema, CatalogSourceRasterV2Schema } from "./rockdb-contract/source-evidence-v2.js";
import { CatalogGeoreferenceV2Schema } from "./rockdb-contract/source-geography-v2.js";
import { EvidenceReviewError } from "./evidenceReviewStore.js";

const Id = z.string().uuid();
const Version = z.number().int().positive();
const Reference = CatalogAcceptedReferenceV2Schema;
export const SubjectPublicationSelectionSchema = z.object({
  visibility: z.enum(["PRIVATE", "MEMBERS", "PUBLIC"]),
  name: z.string().trim().min(1).max(240).optional(),
  target: Reference.optional(), parent: Reference.optional(), boulder: Reference.optional(),
  place: Reference.optional(), route: Reference.optional(), startingPoint: Reference.optional(), approach: Reference.optional(),
  references: z.array(z.object({ subjectId: Id, subjectRevision: Version, stampId: Id, catalog: Reference }).strict()).max(500).default([])
}).strict();
export const SubjectPublicationRequestSchema = z.object({
  requestId: Id, expectedRevision: Version, finalStampId: Id, schemaVersion: z.union([z.literal(1), z.literal(2)]),
  selection: SubjectPublicationSelectionSchema
}).strict();
export type SubjectPublicationRequest = z.infer<typeof SubjectPublicationRequestSchema>;
export type SubjectPublicationEnvelope = CatalogProposalEnvelopeV1 | CatalogProposalEnvelopeV2;
export interface SubjectProjectionInput {
  subject: ReviewSubject; dependencies: ReviewSubject[]; memberSources: Record<string, unknown>[];
  request: SubjectPublicationRequest; actorId: string; evidenceSha256: string;
}
function invalid(message: string): never { throw new EvidenceReviewError(409, "invalid_catalog_projection", message); }
function text(value: unknown, field: string): string {
  return typeof value === "string" && value.trim() ? value.trim() : invalid(`${field} is missing from the reviewed evidence`);
}
function optionalText(value: unknown): string | undefined { return typeof value === "string" && value.trim() ? value.trim() : undefined; }
function need<T>(value: T | undefined, field: string): T { return value ?? invalid(`Select the accepted Catalog ${field} and exact version`); }
function target(input: SubjectProjectionInput) {
  const selected = input.request.selection.target;
  return selected ? { targetCatalogEntityId: selected.catalogEntityId, baseCatalogVersion: selected.catalogVersion } : {};
}
function dependency(input: SubjectProjectionInput, subjectId: string, stampId?: string): ReviewSubject {
  const found = input.dependencies.find(item => item.subjectId === subjectId);
  const bound = input.subject.dependencies.find(item => item.subjectId === subjectId);
  if (!found || !bound || found.revision !== bound.revision || !found.stamp || found.stamp.id !== (stampId ?? bound.stampId)
      || found.stale || found.stamp.decision !== "approve") return invalid("A selected interpretation dependency is not the exact reviewed revision and stamp");
  return found;
}
function mappedReference(input: SubjectProjectionInput, selected: { clusterId: string; clusterRevision: number; clusterStampId: string }) {
  const subject = dependency(input, selected.clusterId, selected.clusterStampId);
  const ref = input.request.selection.references.find(item => item.subjectId === selected.clusterId);
  if (subject.revision !== selected.clusterRevision || !ref || ref.subjectRevision !== selected.clusterRevision || ref.stampId !== selected.clusterStampId) {
    return invalid("Each reviewed cluster target needs an explicit accepted Catalog mapping for that exact cluster revision");
  }
  return ref.catalog;
}
function raster(input: SubjectProjectionInput, assetSubjectId: string, assetStampId: string) {
  const assetSubject = dependency(input, assetSubjectId, assetStampId);
  if (assetSubject.subjectKind !== "topo_asset") return invalid("Expected a reviewed source asset dependency");
  const asset = SourceAssetReviewPayloadSchema.parse(assetSubject.payload);
  return CatalogSourceRasterV2Schema.parse({ assetId: asset.assetId, assetStampId, sha256: asset.sha256,
    canonicalPixelSha256: asset.canonicalPixelSha256, pixelDecoderSha256: asset.pixelDecoderSha256,
    mimeType: asset.mimeType, byteSize: asset.byteSize, width: asset.width, height: asset.height });
}
function review(input: SubjectProjectionInput) {
  const subject = input.subject;
  return CatalogSourceReviewV2Schema.parse({ subjectId: subject.subjectId, subjectRevision: subject.revision,
    finalStampId: subject.stamp!.id, reviewerId: subject.stamp!.reviewerId, dependencySha256: subject.dependencySha256,
    dependencies: subject.dependencies, sourceDocumentIds: subject.sourceDocumentIds, citationIds: subject.citationIds });
}
function alignment(value: z.infer<typeof AccessMapPayloadSchema>["georeferencing"]) {
  if (!value || value.state !== "georeference_accepted") return invalid("Geographic publication requires an independently checked accepted map alignment");
  const { computationArtifactId: _proof, ...wire } = value;
  return CatalogGeoreferenceV2Schema.parse(wire);
}
const mapKinds = { parking: "PARKING", trailhead: "TRAILHEAD", approach: "APPROACH", road: "ROAD", sector: "SECTOR_MARKER",
  depicted_boundary: "BOUNDARY", boundary: "BOUNDARY", access: "ACCESS", hazard: "HAZARD" } as const;
function sourceChange(input: SubjectProjectionInput): CatalogProposalChangeV2 {
  const { subject, request: { selection } } = input;
  if (selection.visibility !== "MEMBERS") return invalid("Source topography, maps, geography and place observations require members visibility");
  const common = { localRef: `subject:${subject.subjectId}`, ...target(input), visibility: "MEMBERS" as const, review: review(input) };
  const place = need(selection.place, "place");
  // The commissioned wire contract retains this field. An ordinary human
  // approval covers all reviewed information; no topic-specific UI step exists.
  const acknowledged = subject.stamp!.decision === 'approve';
  if (subject.subjectKind === "topo_mapping") {
    const payload = TopoMappingPayloadSchema.parse(subject.payload);
    if (payload.features.some(item => item.disposition === "unresolved")) return invalid("Every detected topo feature needs a disposition");
    return { ...common, entityKind: "TOPO", origin: "ROCKINGEST", name: need(selection.name, "topo name"), place,
      raster: raster(input, payload.assetSubjectId, payload.assetStampId),
      lines: payload.features.filter(item => item.disposition === "mapped").map(item => ({ featureId: item.id,
        label: text(item.displayLabel, "Topo display label"), target: mappedReference(input, need(item.target, "route target")),
        geometry: item.polylines.length === 1 ? { type: "LineString" as const, coordinates: item.polylines[0]! }
          : { type: "MultiLineString" as const, coordinates: item.polylines } })) };
  }
  if (subject.subjectKind === "access_map") {
    const payload = AccessMapPayloadSchema.parse(subject.payload);
    if (payload.features.some(item => item.disposition === "unresolved")) return invalid("Every detected map feature needs a disposition");
    if (payload.state === "georeference_proposed") return invalid("Review the geographic alignment or explicitly return this map to image-only mode");
    const accepted = payload.features.filter(item => item.disposition === "accepted");
    const ids = new Set(accepted.map(item => item.id));
    if (accepted.some(item => item.connections.some(id => !ids.has(id)))) return invalid("Accepted map connections cannot silently omit rejected features");
    return { ...common, entityKind: "ACCESS_MAP", name: need(selection.name, "map name"), place,
      raster: raster(input, payload.assetSubjectId, payload.assetStampId),
      geography: payload.state === "image_only" ? { state: "image_only" } : { state: "georeference_accepted", alignment: alignment(payload.georeferencing) },
      items: accepted.map(item => ({ featureId: item.id, featureKind: mapKinds[item.kind], label: text(item.label, "Map feature label"),
        geometry: item.imageGeometry, ...(item.style === "unknown" ? {} : { lineStyle: item.style.toUpperCase() as "SOLID" | "DASHED" | "DOTTED" }),
        arrows: item.arrows, ...(item.target ? { target: mappedReference(input, item.target) } : {}),
        meaning: item.meaningConfirmed ? "CONFIRMED" as const : "DEPICTED" as const, safetyAcknowledged: acknowledged })),
      connections: accepted.flatMap(item => item.connections.map(id => ({ fromFeatureId: item.id, toFeatureId: id, meaning: "DEPICTED_CONNECTION" as const }))) };
  }
  if (subject.subjectKind === "geographic_feature") {
    const payload = GeographicFeaturePayloadSchema.parse(subject.payload);
    if (payload.disposition !== "accepted") return invalid("Geographic feature needs an accepted disposition");
    if (typeof payload.uncertaintyMeters !== "number" || !Number.isFinite(payload.uncertaintyMeters)) return invalid("Accepted geography requires independently verified numeric uncertainty");
    let origin: Extract<CatalogProposalChangeV2, { entityKind: "ACCESS_FEATURE" }>["origin"];
    if (payload.origin === "accepted_map_transform") {
      const mapSubject = dependency(input, need(payload.mapSubjectId, "map subject"), payload.mapStampId);
      if (mapSubject.revision !== payload.mapRevision) return invalid("Map alignment dependency has changed");
      const map = AccessMapPayloadSchema.parse(mapSubject.payload);
      const feature = map.features.find(item => item.id === payload.mapFeatureId && item.disposition === "accepted");
      if (!feature) return invalid("Map geometry requires the exact accepted map feature");
      // The asset is a transitive dependency, already independently loaded and stamped by the service.
      const assetSubject = input.dependencies.find(item => item.subjectId === map.assetSubjectId && item.stamp?.id === map.assetStampId);
      const asset = SourceAssetReviewPayloadSchema.parse(need(assetSubject, "map source asset").payload);
      origin = { kind: "MAP", assetId: asset.assetId, width: asset.width, height: asset.height, imageGeometry: feature.imageGeometry,
        alignment: alignment(map.georeferencing) };
    } else {
      const check = need(payload.explicitVerification, "independent coordinate verification");
      if (!payload.verifiedExplicitCoordinates || payload.geometry.type !== "Point") return invalid("Explicit source coordinates need independent point verification");
      origin = { kind: "EXPLICIT_COORDINATES", datum: "WGS84", sourceCoordinates: payload.geometry.coordinates,
        sourcePrecisionMeters: check.sourcePrecisionMeters, citationIds: payload.provenance.citationIds,
        independentCheck: { coordinates: check.coordinates, uncertaintyMeters: check.uncertaintyMeters, reference: check.reference } };
    }
    if (payload.target && JSON.stringify(mappedReference(input, payload.target)) !== JSON.stringify(place)) return invalid("Geographic target differs from the selected Catalog place");
    return { ...common, entityKind: "ACCESS_FEATURE", name: payload.label, place, featureKind: mapKinds[payload.kind],
      geometry: payload.geometry, crs: "EPSG:4326", axisOrder: "longitude_latitude", uncertaintyMeters: payload.uncertaintyMeters,
      origin, safetyAcknowledged: acknowledged };
  }
  if (subject.subjectKind === "place_observation") {
    const payload = PlaceObservationPayloadSchema.parse(subject.payload);
    const accepted = payload.observations.filter(item => item.disposition === "accepted");
    if (payload.observations.some(item => item.disposition === "unresolved") || accepted.length !== 1) {
      return invalid("One proposal represents exactly one accepted place observation; resolve or split the batch first");
    }
    const item = accepted[0]!;
    if (item.target && JSON.stringify(mappedReference(input, item.target)) !== JSON.stringify(place)) return invalid("Observation target differs from the selected Catalog place");
    if (item.legend) dependency(input, item.legend.subjectId, item.legend.stampId);
    const safety: "ACCESS" | "HAZARD" | "NONE" = item.kind === "attribute" && (item.attribute === "access" || item.attribute === "hazard") ? item.attribute.toUpperCase() as "ACCESS" | "HAZARD" : "NONE";
    const base = { sourceWording: item.sourceWording, sourceWorkId: item.provenance.sourceWorkId,
      editionAssertionId: item.provenance.editionAssertionId, citationIds: item.provenance.citationIds,
      ...(item.legend ? { legend: { subjectId: item.legend.subjectId, revision: item.legend.revision, stampId: item.legend.stampId } } : {}),
      safetyTopic: safety, safetyAcknowledged: acknowledged };
    let observation: Extract<CatalogProposalChangeV2, { entityKind: "PLACE_CONTEXT" }>["observation"];
    if (item.kind === "attribute" || item.kind === "pictogram") {
      const attribute = item.kind === "pictogram" ? "OTHER" : item.attribute === "facilities" ? "FACILITY" : item.attribute.toUpperCase() as "WALKING_DURATION" | "ASPECT" | "ELEVATION" | "ROCK" | "LANDING" | "ACCESS" | "HAZARD" | "OTHER";
      observation = { ...base, kind: "ATTRIBUTE", attribute, label: item.kind === "pictogram" ? item.criterion : text(item.subjectName, "Accepted place observation requires a source subject name"),
        value: item.kind === "pictogram" ? item.value === "unknown" ? null : item.value === "true" : item.value,
        ...(item.kind === "attribute" && item.unit ? { unit: item.unit } : {}),
        ...(item.kind === "attribute" && item.startingPoint ? { startingPoint: need(selection.startingPoint, "walking starting point") } : {}),
        ...(item.kind === "attribute" && item.approachId ? { approach: need(selection.approach, "walking approach") } : {}),
        ...(item.uncertainty ? { uncertainty: item.uncertainty } : {}) };
    } else if (item.kind === "rating") {
      observation = { ...base, kind: "RATING", criterion: item.criterion, declaredScale: item.declaredScale,
        value: item.numerator, scaleMinimum: 0, scaleMaximum: item.denominator,
        direction: item.direction === "higher_is_more" ? "HIGHER_MORE" : item.direction === "higher_is_less" ? "LOWER_MORE" : "UNORDERED", subjective: true };
    } else {
      observation = { ...base, kind: "CHART", title: item.title, scope: item.scope, categoryAxis: item.horizontalAxis,
        valueAxis: item.verticalAxis, unit: item.unit, ...(item.gradeSystem ? { gradeSystem: item.gradeSystem } : {}),
        values: item.values.map(value => ({ ...value, basis: value.basis === "explicit" ? "EXPLICIT" : "ESTIMATED" })),
        ...(item.statedTotal === undefined ? {} : { reportedTotal: item.statedTotal }) };
    }
    return { ...common, entityKind: "PLACE_CONTEXT", name: selection.name ?? text(item.subjectName, "Accepted place observation requires a source subject name"), place, observation };
  }
  return invalid(`Review subject ${subject.subjectKind} is evidence for another subject and cannot be published directly`);
}
function clusterChange(input: SubjectProjectionInput): CatalogProposalChangeV2 {
  const payload = ClusterPayloadSchema.parse(input.subject.payload), fields = payload.selectedValues, selection = input.request.selection;
  if (payload.state !== "active" || payload.identityReviewRequired || payload.resolutions.some(item => item.status === "unresolved")) return invalid("Reconciliation must resolve every observation and identity issue");
  const common = { localRef: `cluster:${input.subject.subjectId}`, ...target(input), visibility: selection.visibility };
  const description = optionalText(fields.description);
  const gradeValue = optionalText(fields.grade);
  const gradeSystem = optionalText(fields.gradeSystem) ?? (payload.entityType === "boulder_problem" ? "font_boulder" : "french_sport");
  if (gradeValue && /^V(?:B|\d{1,2})[+-]?$/iu.test(gradeValue) && gradeSystem !== "hueco_boulder") {
    return invalid("A V grade requires the explicitly reviewed hueco_boulder grade system");
  }
  const graded = { ...(gradeValue ? { gradeSystem, gradeValue } : {}), ...(description ? { description } : {}) };
  const lengthMetres = typeof fields.lengthMeters === "number" ? fields.lengthMeters : undefined;
  if (["area", "crag", "sector", "wall", "boulder"].includes(payload.entityType)) return {
    ...common, entityKind: "PLACE", placeKind: payload.entityType.toUpperCase() as "AREA" | "CRAG" | "SECTOR" | "WALL" | "BOULDER",
    name: text(fields.name, "Place name"), aliases: Array.isArray(fields.aliases) ? z.array(z.string()).parse(fields.aliases) : [],
    ...(payload.entityType !== "area" ? { parent: need(selection.parent, "parent place") } : selection.parent ? { parent: selection.parent } : {})
  };
  if (payload.entityType === "boulder_problem") return { ...common, ...graded, entityKind: "PROBLEM", name: text(fields.name, "Problem name"), boulder: need(selection.boulder, "boulder") };
  if (payload.entityType === "sport_route" || payload.entityType === "multipitch_route") return { ...common, ...graded, entityKind: "ROUTE",
    routeType: payload.entityType === "sport_route" ? "SPORT" : "MULTIPITCH", name: text(fields.name, "Route name"), place: need(selection.place, "route place"),
    ...(lengthMetres === undefined ? {} : { lengthMetres }) };
  if (payload.entityType === "pitch") return { ...common, ...graded, entityKind: "PITCH", route: need(selection.route, "multipitch route"),
    pitchNumber: z.number().int().positive().parse(fields.pitchNumber), ...(optionalText(fields.name) ? { name: optionalText(fields.name)! } : {}),
    ...(lengthMetres === undefined ? {} : { lengthMetres }) };
  return invalid(`Reconciled ${payload.entityType} requires a reviewed evidence-family subject before Catalog publication`);
}

/** Pure strict producer projection. No provider, credential, or mutable reviewer name enters the envelope. */
export function projectSubjectPublication(input: SubjectProjectionInput): SubjectPublicationEnvelope {
  const { subject, request, actorId } = input;
  if (!subject.stamp || subject.stamp.id !== request.finalStampId || subject.revision !== request.expectedRevision
      || subject.stamp.revision !== subject.revision || subject.stamp.decision !== "approve" || subject.stale
      || subject.stamp.dependencySha256 !== subject.dependencySha256 || subject.publicationIssues.length) return invalid("The exact current Final Stamp must belong to this browser user");
  if (new Set(request.selection.references.map(ref => ref.subjectId)).size !== request.selection.references.length) return invalid("Accepted cluster mappings must be unique");
  const change = subject.subjectKind === "reconciliation" ? clusterChange(input) : sourceChange(input);
  const sourceIds = [...new Set([subject, ...input.dependencies].flatMap(item => item.sourceDocumentIds))].sort();
  const provenance: CatalogProposalEnvelopeV2["provenance"] = sourceIds.map(id => ({ kind: "SOURCE_DOCUMENT", reference: `source-document:${id}` }));
  provenance.push({ kind: "FIELD_OBSERVATION", reference: `review-subject:${subject.subjectId}/stamp:${subject.stamp.id}`,
    citation: `Sealed evidence SHA-256 ${input.evidenceSha256}` });
  if (subject.subjectKind === "reconciliation") for (const resolution of ClusterPayloadSchema.parse(subject.payload).resolutions) {
    provenance.push({ kind: "FIELD_OBSERVATION", reference: `cluster:${subject.subjectId}/field:${resolution.field}`,
      citation: JSON.stringify({ basis: resolution.basis, selectedObservationIds: resolution.selectedObservationIds, citationIds: resolution.citationIds }) });
  }
  const envelope = { schemaVersion: request.schemaVersion, sourceSystem: "CLIMBING_INGEST" as const,
    sourceRecordId: change.localRef, sourceVersion: `revision:${subject.revision}/stamp:${subject.stamp.id}`,
    idempotencyKey: request.requestId, submittedByUserId: actorId, provenance, changes: [change] };
  if (request.schemaVersion === 2) return CatalogProposalEnvelopeV2Schema.parse({ ...envelope, contract: CATALOG_PROPOSAL_V2_CONTRACT });
  if (subject.subjectKind !== "reconciliation" || (change.entityKind !== "PLACE" && change.entityKind !== "PROBLEM") ||
      (change.entityKind === "PLACE" && !["AREA", "CRAG", "SECTOR", "BOULDER"].includes(change.placeKind))) return invalid("Selected subject requires commissioned Catalog V2; V1 cannot represent it");
  const legacyReference = (ref: z.infer<typeof Reference>) => ({ kind: "CATALOG" as const, catalogEntityId: ref.catalogEntityId });
  const legacyChange = change.entityKind === "PLACE" ? { ...change, ...(change.parent ? { parent: legacyReference(Reference.parse(change.parent)) } : {}) }
    : { ...change, boulder: legacyReference(Reference.parse(change.boulder)) };
  return CatalogClimbingIngestIntakeV1Schema.parse({ ...envelope, changes: [legacyChange] });
}
