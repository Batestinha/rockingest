import type { z } from "zod";
import type { GeoreferencePayload } from "./placeEvidence.js";
import type { PlaceObservationItemSchema } from "./placeEvidence.js";

type Point = readonly [number, number];
/** A conservative upper bound for short WGS84 distances, using a radius above both ellipsoid principal radii. */
export function explicitCoordinateErrorMeters(source: Point, independent: Point): number {
  const radians = Math.PI / 180;
  const a = source[1] * radians; const b = independent[1] * radians;
  const h = Math.sin((b - a) / 2) ** 2 + Math.cos(a) * Math.cos(b) * Math.sin((independent[0] - source[0]) * radians / 2) ** 2;
  return 2 * 6_400_000 * Math.asin(Math.sqrt(Math.min(1, Math.max(0, h))));
}
function cross(a: Point, b: Point, c: Point): number { return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]); }
export function convexHull(points: readonly Point[]): Point[] {
  const ordered = [...new Map(points.map((point) => [JSON.stringify(point), point])).values()].sort((a, b) => a[0] - b[0] || a[1] - b[1]);
  if (ordered.length < 3) return ordered;
  const lower: Point[] = []; const upper: Point[] = [];
  for (const point of ordered) { while (lower.length >= 2 && cross(lower[lower.length - 2]!, lower[lower.length - 1]!, point) <= 0) lower.pop(); lower.push(point); }
  for (const point of [...ordered].reverse()) { while (upper.length >= 2 && cross(upper[upper.length - 2]!, upper[upper.length - 1]!, point) <= 0) upper.pop(); upper.push(point); }
  lower.pop(); upper.pop(); return [...lower, ...upper];
}
export function insideConvexHull(point: Point, hull: readonly Point[]): boolean {
  if (hull.length < 3) return false;
  const signs = hull.map((vertex, index) => cross(vertex, hull[(index + 1) % hull.length]!, point));
  return signs.every((sign) => sign >= -1e-7) || signs.every((sign) => sign <= 1e-7);
}
export function georeferenceAcceptanceIssues(value: GeoreferencePayload): string[] {
  const issues = [...value.issues];
  const fit = value.anchors.filter((anchor) => anchor.role === "fit");
  const checks = value.anchors.filter((anchor) => anchor.role === "check");
  const hull = convexHull(fit.map((anchor) => anchor.pixel));
  if (fit.length < 3 || hull.length < 3) issues.push("degenerate_fitting_anchors");
  if (checks.length < 1) issues.push("independent_check_required");
  if (new Set(value.anchors.map((anchor) => anchor.id)).size !== value.anchors.length) issues.push("duplicate_anchor_id");
  const [a, b, c, d, e, f] = value.coefficients;
  if (Math.abs(a * e - b * d) < 1e-12) issues.push("degenerate_affine_transform");
  for (const check of checks) {
    if (!insideConvexHull(check.pixel, hull)) issues.push("check_outside_fitting_extent");
    if (fit.some((anchor) => Math.hypot(anchor.pixel[0] - check.pixel[0], anchor.pixel[1] - check.pixel[1]) < 1e-6 ||
        Math.hypot(anchor.projectedCoordinates[0] - check.projectedCoordinates[0], anchor.projectedCoordinates[1] - check.projectedCoordinates[1]) < 1e-6)) issues.push("check_reuses_fitting_anchor");
  }
  if (value.validityExtent.some((point) => !insideConvexHull(point, hull))) issues.push("extent_extrapolates_fitting_anchors");
  const expectedFit = new Map(value.fitResidualsMeters.map((error) => [error.anchorId, error.error]));
  const expectedChecks = new Map(value.independentCheckErrorsMeters.map((error) => [error.anchorId, error.error]));
  if (expectedFit.size !== fit.length || expectedChecks.size !== checks.length) issues.push("incomplete_anchor_errors");
  const actualFit: number[] = []; const actualChecks: number[] = [];
  for (const anchor of value.anchors) {
    const [x, y] = anchor.pixel;
    const residual = Math.hypot(a * x + b * y + c - anchor.projectedCoordinates[0], d * x + e * y + f - anchor.projectedCoordinates[1]);
    const recorded = (anchor.role === "fit" ? expectedFit : expectedChecks).get(anchor.id);
    if (recorded === undefined || Math.abs(recorded - residual) > 1e-5) issues.push("anchor_error_mismatch");
    (anchor.role === "fit" ? actualFit : actualChecks).push(residual);
    if (anchor.role === "check" && residual > 10) issues.push("independent_check_exceeds_10m");
  }
  const conservative = value.sourcePrecisionMeters + Math.max(0, ...value.anchors.map((anchor) => anchor.uncertaintyMeters)) +
    Math.max(0, ...actualFit) + Math.max(0, ...actualChecks);
  if (value.uncertaintyMeters + 1e-5 < conservative) issues.push("understated_geographic_uncertainty");
  if (conservative > 10 || value.uncertaintyMeters > 10) issues.push("geographic_uncertainty_exceeds_10m");
  return [...new Set(issues)];
}

export function placeObservationIssues(item: z.infer<typeof PlaceObservationItemSchema>): string[] {
  const issues: string[] = [];
  if (item.disposition === "unresolved") issues.push("unresolved_observation");
  if (item.disposition !== "accepted") return issues;
  if (item.kind === "pictogram" && item.value === "unknown") issues.push("unknown_pictogram");
  if (item.kind === "attribute") {
    if (item.value === null || (typeof item.value === "string" && !item.value.trim())) issues.push("unknown_attribute");
    if (typeof item.value === "string" && item.value.trim().length > 4000) issues.push("attribute_value_exceeds_publication_bound");
    if (typeof item.value === "boolean" && !item.legend) issues.push("boolean_attribute_legend_required");
    if (item.attribute === "walking_duration" && (typeof item.value !== "number" || item.value < 0 || !item.unit)) issues.push("invalid_walking_duration");
  }
  if (item.kind === "chart") {
    if (new Set(item.values.map((value) => value.category)).size !== item.values.length) issues.push("duplicate_chart_category");
    if (item.values.some((value) => value.basis === "explicit" && value.uncertainty !== 0)) issues.push("explicit_chart_count_has_estimation_uncertainty");
  }
  if (item.kind === "chart" && item.statedTotal !== undefined) {
    const sum = item.values.reduce((total, value) => total + value.value, 0);
    const error = item.values.reduce((total, value) => total + value.uncertainty, 0);
    if (Math.abs(sum - item.statedTotal) > error + 1e-9) issues.push("chart_total_mismatch");
  }
  return issues;
}
