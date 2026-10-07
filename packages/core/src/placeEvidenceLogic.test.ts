import assert from "node:assert/strict";
import test from "node:test";
import { randomUUID } from "node:crypto";
import { GeoreferencePayloadSchema, PlaceObservationPayloadSchema, SourceAssetReviewPayloadSchema, TopoMappingPayloadSchema } from "./placeEvidence.js";
import { explicitCoordinateErrorMeters, georeferenceAcceptanceIssues, placeObservationIssues } from "./placeEvidenceLogic.js";

function alignment(error = 0) {
  const anchors = [
    { id: "a", pixel: [0, 0], projectedCoordinates: [500000, 4300000], role: "fit" },
    { id: "b", pixel: [100, 0], projectedCoordinates: [500100, 4300000], role: "fit" },
    { id: "c", pixel: [0, 100], projectedCoordinates: [500000, 4300100], role: "fit" },
    { id: "check", pixel: [25, 25], projectedCoordinates: [500025 + error, 4300025], role: "check" }
  ].map((anchor) => ({ ...anchor, coordinates: [-9, 38.8], crs: "EPSG:4326", reference: `Independent fixture ${anchor.id}`, reviewerUserId: randomUUID(), uncertaintyMeters: 1 }));
  return GeoreferencePayloadSchema.parse({ schemaVersion: "rockingest-affine-georeference.v1", computationArtifactId: randomUUID(), state: "georeference_accepted",
    sourceCrs: "IMAGE_PIXELS", targetCrs: "EPSG:4326", fitCrs: "EPSG:32629", axisOrder: "longitude_latitude", anchors,
    coefficients: [1, 0, 500000, 0, 1, 4300000], validityExtent: [[0, 0], [100, 0], [0, 100]],
    fitResidualsMeters: ["a", "b", "c"].map((anchorId) => ({ anchorId, error: 0 })), independentCheckErrorsMeters: [{ anchorId: "check", error }],
    sourcePrecisionMeters: 1, uncertaintyMeters: error + 2, toleranceMeters: 10, engine: { fixture: true }, issues: [] });
}
test("geographic accuracy uses independent checks and the whole conservative uncertainty budget", () => {
  assert.deepEqual(georeferenceAcceptanceIssues(alignment(8)), []);
  assert.ok(georeferenceAcceptanceIssues(alignment(8.01)).includes("geographic_uncertainty_exceeds_10m"));
  const understated = alignment(3); understated.uncertaintyMeters = 1;
  assert.ok(georeferenceAcceptanceIssues(understated).includes("understated_geographic_uncertainty"));
});
test("forged residuals, degenerate fits, extrapolation and non-independent checkpoints are rejected", () => {
  const forged = alignment(4); forged.independentCheckErrorsMeters[0]!.error = 0;
  assert.ok(georeferenceAcceptanceIssues(forged).includes("anchor_error_mismatch"));
  const degenerate = alignment(); degenerate.coefficients = [1, 2, 0, 2, 4, 0];
  assert.ok(georeferenceAcceptanceIssues(degenerate).includes("degenerate_affine_transform"));
  const extrapolated = alignment(); extrapolated.validityExtent.push([200, 200]);
  assert.ok(georeferenceAcceptanceIssues(extrapolated).includes("extent_extrapolates_fitting_anchors"));
  const dependent = alignment(); dependent.anchors[3]!.pixel = [0, 0]; dependent.anchors[3]!.projectedCoordinates = [500000, 4300000];
  assert.ok(georeferenceAcceptanceIssues(dependent).includes("check_reuses_fitting_anchor"));
});
test("explicit source checks cannot claim distant points are within ten metres", () => {
  assert.equal(explicitCoordinateErrorMeters([-9, 38], [-9, 38]), 0);
  assert.ok(explicitCoordinateErrorMeters([-9, 38], [-9, 38.001]) > 100);
});
test("raster stamp bounds are separate from ten-gigabyte source uploads", () => {
  const base = { schemaVersion: "rockingest-source-asset.v1", assetId: randomUUID(), evidenceId: randomUUID(), sha256: "a".repeat(64), canonicalPixelSha256: "b".repeat(64), pixelDecoderSha256: "c".repeat(64),
    mimeType: "image/png", byteSize: 64 * 1024 * 1024, width: 5000, height: 5000, orientationDegrees: 0, sourceToCrop: [1, 0, 0, 0, 1, 0], sourceLocator: {}, usageDeclaration: { visibility: "MEMBERS", allowed: true, description: "Approved fixture usage" } };
  assert.equal(SourceAssetReviewPayloadSchema.safeParse(base).success, true);
  assert.equal(SourceAssetReviewPayloadSchema.safeParse({ ...base, byteSize: base.byteSize + 1 }).success, false);
  assert.equal(SourceAssetReviewPayloadSchema.safeParse({ ...base, width: 5001 }).success, false);
});
test("topo features require exact route stamps, unique logical routes and bounded normalized geometry", () => {
  const target = { clusterId: randomUUID(), clusterRevision: 1, clusterStampId: randomUUID() };
  const feature = { id: "line-a", polylines: [[[0, 0], [0.5, 1]]], displayLabel: "9", target, citationIds: ["citation:a"], componentConfidences: {}, disposition: "mapped" };
  const payload = { schemaVersion: "rockingest-topo-mapping.v1", assetSubjectId: randomUUID(), assetStampId: randomUUID(), features: [feature] };
  assert.equal(TopoMappingPayloadSchema.safeParse(payload).success, true);
  assert.equal(TopoMappingPayloadSchema.safeParse({ ...payload, features: [feature, { ...feature, id: "line-b" }] }).success, false);
  assert.equal(TopoMappingPayloadSchema.safeParse({ ...payload, features: [{ ...feature, polylines: [[[0, 0], [1.01, 1]]] }] }).success, false);
  assert.equal(TopoMappingPayloadSchema.safeParse({ ...payload, features: [{ ...feature, disposition: "unresolved" }] }).success, false);
});
test("unresolved walking duration is retained; accepted duration must name its starting point", () => {
  const observation = { id: "walk", kind: "attribute", attribute: "walking_duration", value: 15, unit: "minutes", subjectName: "Fenda", sourceWording: "Aproximação 15min",
    disposition: "unresolved", provenance: { sourceDocumentId: randomUUID(), sourceWorkId: randomUUID(), editionAssertionId: randomUUID(), extractionVersion: "fixture", origin: "human_corrected", citationIds: ["citation:a"] } };
  const payload = { schemaVersion: "rockingest-place-observations.v1", observations: [observation] };
  assert.equal(PlaceObservationPayloadSchema.safeParse(payload).success, true);
  assert.equal(PlaceObservationPayloadSchema.safeParse({ ...payload, observations: [{ ...observation, disposition: "accepted" }] }).success, false);
  assert.equal(PlaceObservationPayloadSchema.safeParse({ ...payload, observations: [{ ...observation, disposition: "accepted", startingPoint: "North parking" }] }).success, true);
});
test("chart totals preserve edition counts and estimates cannot claim zero uncertainty", () => {
  const observation = { id: "chart", kind: "chart", title: "Problems", scope: "2022 edition", horizontalAxis: "Grade", verticalAxis: "Count", unit: "problems", statedTotal: 10,
    values: [{ category: "V7", value: 5, basis: "explicit", uncertainty: 0 }], subjectName: "Pedra do Urso", sourceWording: "Distribution", disposition: "accepted",
    provenance: { sourceDocumentId: randomUUID(), sourceWorkId: randomUUID(), editionAssertionId: randomUUID(), extractionVersion: "fixture", origin: "human_corrected", citationIds: ["citation:a"] } };
  const parsed = PlaceObservationPayloadSchema.parse({ schemaVersion: "rockingest-place-observations.v1", observations: [observation] });
  assert.ok(placeObservationIssues(parsed.observations[0]!).includes("chart_total_mismatch"));
  assert.equal(PlaceObservationPayloadSchema.safeParse({ schemaVersion: "rockingest-place-observations.v1", observations: [{ ...observation, values: [{ category: "V7", value: 5, basis: "estimated", uncertainty: 0 }] }] }).success, false);
});
test("accepted unknown attributes and unqualified walking values remain reviewable but not publishable", () => {
  const observation = { id: "attribute", kind: "attribute", attribute: "rock", value: null, subjectName: "Source crag", sourceWording: "The source does not identify the rock",
    disposition: "accepted", provenance: { sourceDocumentId: randomUUID(), sourceWorkId: randomUUID(), editionAssertionId: randomUUID(), extractionVersion: "fixture", origin: "human_corrected", citationIds: ["citation:a"] } };
  const parse = (changes: Record<string, unknown>) => PlaceObservationPayloadSchema.parse({ schemaVersion: "rockingest-place-observations.v1", observations: [{ ...observation, ...changes }] }).observations[0]!;
  for (const value of [null, "", "   "]) assert.ok(placeObservationIssues(parse({ value })).includes("unknown_attribute"));
  assert.deepEqual(placeObservationIssues(parse({ value: "granite" })), []);
  assert.ok(placeObservationIssues(parse({ value: "x".repeat(4001) })).includes("attribute_value_exceeds_publication_bound"));
  assert.deepEqual(placeObservationIssues(parse({ value: "x".repeat(4000) })), []);
  assert.ok(placeObservationIssues(parse({ value: false })).includes("boolean_attribute_legend_required"));
  assert.deepEqual(placeObservationIssues(parse({ value: false, legend: { subjectId: randomUUID(), revision: 1, stampId: randomUUID(), symbolId: "facility" } })), []);
  assert.deepEqual(placeObservationIssues(parse({ disposition: "rejected" })), []);
  assert.deepEqual(placeObservationIssues(parse({ disposition: "unresolved" })), ["unresolved_observation"]);
  for (const value of [null, "15", -1]) assert.ok(placeObservationIssues(parse({ attribute: "walking_duration", value, unit: "minutes", startingPoint: "Parking" })).includes("invalid_walking_duration"));
  assert.ok(placeObservationIssues(parse({ attribute: "walking_duration", value: 15, startingPoint: "Parking" })).includes("invalid_walking_duration"));
  assert.deepEqual(placeObservationIssues(parse({ attribute: "walking_duration", value: 15, unit: "minutes", startingPoint: "Parking" })), []);
});
test("source charts preserve ambiguous categories and uncertain explicit readings behind publication issues", () => {
  const chart = { id: "chart", kind: "chart", title: "Problems", scope: "Edition", horizontalAxis: "Grade", verticalAxis: "Count", unit: "problems",
    values: [{ category: "V7", value: 5, basis: "explicit", uncertainty: 1 }, { category: "V7", value: 3, basis: "explicit", uncertainty: 0 }],
    subjectName: "Source crag", sourceWording: "Source chart with two V7 readings", disposition: "accepted",
    provenance: { sourceDocumentId: randomUUID(), sourceWorkId: randomUUID(), editionAssertionId: randomUUID(), extractionVersion: "fixture", origin: "human_corrected", citationIds: ["citation:a"] } };
  const parsed = PlaceObservationPayloadSchema.parse({ schemaVersion: "rockingest-place-observations.v1", observations: [chart] });
  assert.deepEqual(parsed.observations[0]!.kind === "chart" && parsed.observations[0]!.values, chart.values);
  assert.deepEqual(placeObservationIssues(parsed.observations[0]!), ["duplicate_chart_category", "explicit_chart_count_has_estimation_uncertainty"]);
  const resolved = PlaceObservationPayloadSchema.parse({ schemaVersion: "rockingest-place-observations.v1", observations: [{ ...chart,
    values: [{ category: "V7", value: 5, basis: "estimated", uncertainty: 1 }, { category: "V8", value: 3, basis: "explicit", uncertainty: 0 }] }] });
  assert.deepEqual(placeObservationIssues(resolved.observations[0]!), []);
});
