import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import test from "node:test";
import { PlaceObservationPayloadSchema } from "./placeEvidence.js";
import { comparePlaceObservations, normalizePhysicalObservation, type ComparedPlaceObservation, type ComparedLegendSymbol } from "./placeObservationComparison.js";

const target = { clusterId: randomUUID(), clusterRevision: 1, clusterStampId: randomUUID() };
const workId = randomUUID();
function observation(fields: Record<string, unknown>): ComparedPlaceObservation {
  return PlaceObservationPayloadSchema.parse({ schemaVersion: "rockingest-place-observations.v1", observations: [{
    id: randomUUID(), subjectName: "Explicitly reviewed crag", target, sourceWording: "Original source wording", disposition: "unresolved",
    provenance: { sourceDocumentId: randomUUID(), sourceWorkId: workId, editionAssertionId: randomUUID(), extractionVersion: "comparison-fixture", origin: "human_corrected", citationIds: ["source-citation"] }, ...fields
  }] }).observations[0]!;
}
const duration = (value: number, unit: string, more: Record<string, unknown> = {}) => observation({ kind: "attribute", attribute: "walking_duration", value, unit, startingPoint: "North parking", ...more });

test("physical comparisons convert min/h and m/ft while preserving every source value and unit", () => {
  const a = duration(1.5, "horas"); const b = duration(90, " MINUTES "); const before = JSON.stringify([a, b]);
  const result = comparePlaceObservations(a, b);
  assert.equal(result.status, "equivalent"); assert.equal(result.normalization?.version, "physical-units-v1");
  assert.deepEqual(result.normalization?.left, { version: "physical-units-v1", value: 90, unit: "min", sourceValue: 1.5, sourceUnit: "horas", conversionFactor: 60 });
  assert.equal(JSON.stringify([a, b]), before);
  const feet = observation({ kind: "attribute", attribute: "elevation", value: 30, unit: "ft" });
  const metres = observation({ kind: "attribute", attribute: "elevation", value: 9.144, unit: "m" });
  assert.equal(comparePlaceObservations(feet, metres).status, "equivalent");
  assert.equal(comparePlaceObservations(a, duration(100, "min")).status, "conflict");
});
test("unknown units, nonfinite/negative values and unmatched walking origins stay not comparable", () => {
  assert.equal(comparePlaceObservations(duration(1, "hour"), duration(60, "seconds")).status, "not_comparable");
  assert.equal(normalizePhysicalObservation(duration(-1, "min")), null);
  assert.equal(normalizePhysicalObservation({ ...duration(1, "min"), value: Number.POSITIVE_INFINITY } as ComparedPlaceObservation), null);
  assert.ok(comparePlaceObservations(duration(15, "min"), duration(15, "min", { startingPoint: "South parking" })).reasons.includes("different_duration_start_or_approach"));
  assert.ok(comparePlaceObservations(duration(15, "min", { startingPoint: undefined }), duration(15, "min", { startingPoint: undefined })).reasons.includes("duration_starting_point_required"));
  assert.ok(comparePlaceObservations(duration(15, "min", { approachId: "north-path" }), duration(15, "min", { approachId: "south-path" })).reasons.includes("different_duration_start_or_approach"));
});
test("place comparisons require the same exact reviewed target and structured meaning", () => {
  const a = duration(15, "min");
  assert.ok(comparePlaceObservations(a, duration(15, "min", { target: { ...target, clusterRevision: 2 } })).reasons.includes("different_reviewed_targets"));
  assert.ok(comparePlaceObservations(a, duration(15, "min", { target: undefined })).reasons.includes("reviewed_target_required"));
  assert.ok(comparePlaceObservations(a, duration(15, "min", { disposition: "rejected" })).reasons.includes("rejected_observation"));
  const safety = observation({ kind: "attribute", attribute: "access", value: "Open in spring" });
  assert.ok(comparePlaceObservations(safety, safety).reasons.includes("structured_attribute_meaning_required"));
});
test("subjective ratings keep exact criteria, declared scale and direction", () => {
  const a = observation({ kind: "rating", criterion: "Equipment", numerator: 4, denominator: 5, declaredScale: "0–5 stars", direction: "higher_is_more", subjective: true });
  assert.equal(comparePlaceObservations(a, a).status, "equivalent");
  for (const fields of [{ criterion: "Route quality" }, { denominator: 10 }, { declaredScale: "1–5 stars" }, { direction: "higher_is_less" }]) {
    assert.equal(comparePlaceObservations(a, { ...a, ...fields } as ComparedPlaceObservation).status, "not_comparable");
  }
});
test("pictograms distinguish false from unknown and cannot reuse a different legend meaning", () => {
  const symbol: ComparedLegendSymbol = { id: "parking", shape: "P", colours: ["blue"], label: "Parking", meaning: "Parking availability", category: "facility",
    state: "active", truthValue: "true", disposition: "accepted", citationIds: ["legend-citation"] };
  const binding = { subjectId: randomUUID(), revision: 1, stampId: randomUUID(), symbolId: "parking" };
  const a = observation({ kind: "pictogram", criterion: "Parking", value: "true", legend: binding });
  const b = observation({ kind: "pictogram", criterion: "Parking", value: "false", legend: { ...binding, subjectId: randomUUID() } });
  assert.equal(comparePlaceObservations(a, b, { leftLegend: symbol, rightLegend: { ...symbol, state: "inactive", truthValue: "false" } }).status, "conflict");
  assert.ok(comparePlaceObservations(a, { ...b, value: "unknown" } as ComparedPlaceObservation, { leftLegend: symbol, rightLegend: symbol }).reasons.includes("unknown_pictogram_value"));
  assert.ok(comparePlaceObservations(a, b, { leftLegend: symbol, rightLegend: { ...symbol, meaning: "Road crossing" } }).reasons.includes("different_legend_meanings_or_scales"));
});
test("charts compare only a common source-work inventory, scope, grade system and categories", () => {
  const a = observation({ kind: "chart", title: "Problem inventory", scope: "Pedra guidebook inventory", horizontalAxis: "Grade", verticalAxis: "Count", unit: "problems", gradeSystem: "V",
    values: [{ category: "V7", value: 5, basis: "explicit", uncertainty: 0 }] });
  assert.equal(comparePlaceObservations(a, a).status, "equivalent");
  assert.equal(comparePlaceObservations(a, { ...a, statedTotal: 7 } as ComparedPlaceObservation).status, "conflict");
  assert.ok(comparePlaceObservations(a, { ...a, provenance: { ...a.provenance, sourceWorkId: randomUUID() } }).reasons.includes("different_chart_source_work"));
  assert.ok(comparePlaceObservations(a, { ...a, scope: "Another sector" } as ComparedPlaceObservation).reasons.includes("different_chart_scope_axes_units_or_grade_system"));
  assert.ok(comparePlaceObservations(a, { ...a, gradeSystem: "Font" } as ComparedPlaceObservation).reasons.includes("different_chart_scope_axes_units_or_grade_system"));
  assert.ok(comparePlaceObservations(a, { ...a, values: [{ category: "V8", value: 5, basis: "explicit", uncertainty: 0 }] } as ComparedPlaceObservation).reasons.includes("different_chart_categories"));
});
