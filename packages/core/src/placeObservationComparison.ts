import type { z } from "zod";
import type { LegendPayloadSchema, PlaceObservationItemSchema } from "./placeEvidence.js";
import { canonicalEvidenceJson, normalizedValue } from "./reconciliationLogic.js";

export type ComparedPlaceObservation = z.infer<typeof PlaceObservationItemSchema>;
export type ComparedLegendSymbol = z.infer<typeof LegendPayloadSchema>["symbols"][number];
export interface PhysicalUnitValue { version: "physical-units-v1"; value: number; unit: "min" | "m"; sourceValue: number; sourceUnit: string; conversionFactor: number }
export const PHYSICAL_UNIT_COMPARISON_VERSION = "physical-units-v1" as const;
const minutes = new Set(["min", "minuto", "minutos", "minute", "minutes"]);
const hours = new Set(["h", "hora", "horas", "hour", "hours"]);
const metres = new Set(["m", "metro", "metros", "metre", "metres", "meter", "meters"]);
const feet = new Set(["ft", "foot", "feet"]);
const key = (value: string | undefined) => value === undefined ? null : normalizedValue(value);

/** Derived comparison values only; source observations and units are never rewritten. */
export function normalizePhysicalObservation(item: ComparedPlaceObservation): PhysicalUnitValue | null {
  if (item.kind !== "attribute" || typeof item.value !== "number" || !Number.isFinite(item.value) || item.value < 0 || !item.unit) return null;
  const unit = item.unit.trim().toLocaleLowerCase("und"); let factor: number; let target: PhysicalUnitValue["unit"];
  if (item.attribute === "walking_duration") {
    if (!minutes.has(unit) && !hours.has(unit)) return null;
    factor = hours.has(unit) ? 60 : 1; target = "min";
  } else if (item.attribute === "elevation") {
    if (!metres.has(unit) && !feet.has(unit)) return null;
    factor = feet.has(unit) ? 0.3048 : 1; target = "m";
  } else return null;
  const value = item.value * factor;
  return Number.isFinite(value) ? { version: PHYSICAL_UNIT_COMPARISON_VERSION, value, unit: target, sourceValue: item.value, sourceUnit: item.unit, conversionFactor: factor } : null;
}

export interface PlaceObservationComparison {
  status: "equivalent" | "conflict" | "not_comparable";
  reasons: string[];
  normalization: { version: typeof PHYSICAL_UNIT_COMPARISON_VERSION; left: PhysicalUnitValue; right: PhysicalUnitValue } | null;
  comparisonKey: Record<string, unknown> | null;
}
const same = (a: unknown, b: unknown) => normalizedValue(a) === normalizedValue(b);
function legendMeaning(symbol: ComparedLegendSymbol | undefined) {
  return symbol ? { meaning: key(symbol.meaning), category: key(symbol.category), unit: key(symbol.unit), scale: symbol.scale ?? null } : null;
}

/** Equality describes the recorded values, never truth, corroboration or approval.
 * API callers must additionally check current target/legend revisions and source identity. */
export function comparePlaceObservations(left: ComparedPlaceObservation, right: ComparedPlaceObservation,
  context: { leftLegend?: ComparedLegendSymbol; rightLegend?: ComparedLegendSymbol } = {}): PlaceObservationComparison {
  const reasons: string[] = [];
  let leftValue: unknown = null; let rightValue: unknown = null;
  let normalization: PlaceObservationComparison["normalization"] = null;
  const meaning: Record<string, unknown> = { kind: left.kind, target: left.target ?? null };
  if (!left.target || !right.target) reasons.push("reviewed_target_required");
  else if (left.target.clusterId !== right.target.clusterId || left.target.clusterRevision !== right.target.clusterRevision || left.target.clusterStampId !== right.target.clusterStampId) reasons.push("different_reviewed_targets");
  if (left.disposition === "rejected" || right.disposition === "rejected") reasons.push("rejected_observation");
  if (!left.subjectName || !right.subjectName) reasons.push("source_subject_unidentified");
  if (left.kind !== right.kind) reasons.push("different_observation_kinds");
  const leftLegend = legendMeaning(context.leftLegend); const rightLegend = legendMeaning(context.rightLegend);
  if ((left.legend && !context.leftLegend) || (right.legend && !context.rightLegend)) reasons.push("reviewed_legend_required");
  if ([context.leftLegend, context.rightLegend].some((symbol) => symbol && (symbol.disposition !== "accepted" || symbol.state === "unknown"))) reasons.push("legend_meaning_unresolved");
  if (!same(leftLegend, rightLegend)) reasons.push("different_legend_meanings_or_scales");
  meaning.legend = leftLegend;

  if (left.kind === "attribute" && right.kind === "attribute") {
    meaning.attribute = left.attribute;
    if (left.attribute !== right.attribute) reasons.push("different_attribute_meanings");
    if (["other", "facilities", "access", "hazard"].includes(left.attribute)) reasons.push("structured_attribute_meaning_required");
    if (left.attribute === "walking_duration" && right.attribute === "walking_duration") {
      if ((!left.startingPoint && !left.approachId) || (!right.startingPoint && !right.approachId)) reasons.push("duration_starting_point_required");
      if (key(left.startingPoint) !== key(right.startingPoint) || key(left.approachId) !== key(right.approachId)) reasons.push("different_duration_start_or_approach");
      meaning.startingPoint = key(left.startingPoint); meaning.approachId = key(left.approachId);
    }
    if (["walking_duration", "elevation"].includes(left.attribute) && left.attribute === right.attribute) {
      const a = normalizePhysicalObservation(left); const b = normalizePhysicalObservation(right);
      if (!a || !b || a.unit !== b.unit) reasons.push("unsupported_physical_units_or_value");
      else { normalization = { version: PHYSICAL_UNIT_COMPARISON_VERSION, left: a, right: b }; leftValue = a.value; rightValue = b.value; meaning.unit = a.unit; }
    } else {
      if (key(left.unit) !== key(right.unit)) reasons.push("different_units");
      meaning.unit = key(left.unit); leftValue = left.value; rightValue = right.value;
      if (left.value === null || right.value === null) reasons.push("unknown_attribute_value");
    }
  } else if (left.kind === "rating" && right.kind === "rating") {
    if (key(left.criterion) !== key(right.criterion)) reasons.push("different_rating_criteria");
    if (left.denominator !== right.denominator || left.direction !== right.direction || key(left.declaredScale) !== key(right.declaredScale)) reasons.push("different_rating_scales");
    Object.assign(meaning, { criterion: key(left.criterion), denominator: left.denominator, direction: left.direction, declaredScale: key(left.declaredScale), subjective: true });
    leftValue = left.numerator; rightValue = right.numerator;
  } else if (left.kind === "pictogram" && right.kind === "pictogram") {
    if (key(left.criterion) !== key(right.criterion)) reasons.push("different_pictogram_criteria");
    if (!left.legend || !right.legend) reasons.push("reviewed_legend_required");
    if (left.value === "unknown" || right.value === "unknown") reasons.push("unknown_pictogram_value");
    meaning.criterion = key(left.criterion); leftValue = left.value; rightValue = right.value;
  } else if (left.kind === "chart" && right.kind === "chart") {
    if (left.provenance.sourceWorkId !== right.provenance.sourceWorkId) reasons.push("different_chart_source_work");
    if ((["title", "scope", "horizontalAxis", "verticalAxis", "unit", "gradeSystem"] as const).some((field) => key(left[field]) !== key(right[field]))) reasons.push("different_chart_scope_axes_units_or_grade_system");
    const categories = (item: typeof left) => item.values.map((entry) => key(entry.category)).sort();
    if (new Set(categories(left)).size !== left.values.length || new Set(categories(right)).size !== right.values.length) reasons.push("ambiguous_chart_categories");
    if (!same(categories(left), categories(right))) reasons.push("different_chart_categories");
    Object.assign(meaning, { sourceWorkId: left.provenance.sourceWorkId, title: key(left.title), scope: key(left.scope), horizontalAxis: key(left.horizontalAxis),
      verticalAxis: key(left.verticalAxis), unit: key(left.unit), gradeSystem: key(left.gradeSystem), categories: categories(left) });
    const chartValue = (item: typeof left) => item.values.map((entry) => ({ ...entry, category: key(entry.category) })).sort((a, b) => String(a.category).localeCompare(String(b.category)));
    leftValue = { values: chartValue(left), statedTotal: left.statedTotal ?? null };
    rightValue = { values: chartValue(right), statedTotal: right.statedTotal ?? null };
  }
  if (reasons.length) return { status: "not_comparable", reasons: [...new Set(reasons)], normalization, comparisonKey: null };
  const equal = normalization && typeof leftValue === "number" && typeof rightValue === "number"
    ? Math.abs(leftValue - rightValue) <= 1e-12 * Math.max(1, Math.abs(leftValue), Math.abs(rightValue)) : same(leftValue, rightValue);
  return { status: equal ? "equivalent" : "conflict", reasons: [], normalization, comparisonKey: JSON.parse(canonicalEvidenceJson(meaning)) as Record<string, unknown> };
}
