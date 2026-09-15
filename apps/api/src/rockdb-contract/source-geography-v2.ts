import proj4 from "proj4";
import { z } from "zod";
import { NonEmptyIdentifierSchema, Sha256Schema, UuidSchema } from "./common.js";
import { AcceptedReference, CatalogAccessFeatureKindV2Schema, CatalogSourceMapItemV2Schema,
  CatalogSourceRasterV2Schema, CommonSourceChange, MAX_SOURCE_FEATURES, MAX_SOURCE_PATH_POINTS,
  MAX_SOURCE_PATHS, NormalizedSourceGeometrySchema, SOURCE_GEOGRAPHY_TOLERANCE_METRES,
  type NormalizedSourceGeometry } from "./source-evidence-v2.js";

type Point = [number, number];
const LonLat = z.tuple([z.number().finite().min(-180).max(180), z.number().finite().min(-90).max(90)]);
const Pixel = z.tuple([z.number().finite().min(0).max(100_000), z.number().finite().min(0).max(100_000)]);
const Meters = z.number().finite().nonnegative();
const ErrorRecord = z.object({ anchorId: NonEmptyIdentifierSchema, error: Meters }).strict();

export const CatalogGeographicGeometryV2Schema = z.discriminatedUnion("type", [
  z.object({ type: z.literal("Point"), coordinates: LonLat }).strict(),
  z.object({ type: z.literal("LineString"), coordinates: z.array(LonLat).min(2).max(MAX_SOURCE_PATH_POINTS) }).strict(),
  z.object({ type: z.literal("Polygon"), coordinates: z.array(z.array(LonLat)
    .min(4).max(MAX_SOURCE_PATH_POINTS)).min(1).max(MAX_SOURCE_PATHS) }).strict(),
]).superRefine((geometry, context) => {
  const paths = geometry.type === "Point" ? [] : geometry.type === "LineString" ? [geometry.coordinates] : geometry.coordinates;
  if (paths.some(points => new Set(points.map(point => point.join(":"))).size < (geometry.type === "Polygon" ? 3 : 2)) ||
      (geometry.type === "Polygon" && geometry.coordinates.some(ring => !samePoint(ring[0]!, ring.at(-1)!)))) {
    context.addIssue({ code: "custom", message: "geographic geometry must be nondegenerate and polygon rings closed" });
  }
});
export type CatalogGeographicGeometryV2 = z.infer<typeof CatalogGeographicGeometryV2Schema>;

const AlignmentObject = z.object({
  schemaVersion: z.literal("rockingest-affine-georeference.v1"),
  state: z.literal("georeference_accepted"),
  sourceCrs: z.literal("IMAGE_PIXELS"), targetCrs: z.literal("EPSG:4326"),
  fitCrs: z.string().regex(/^EPSG:32[67](?:0[1-9]|[1-5][0-9]|60)$/u),
  axisOrder: z.literal("longitude_latitude"),
  anchors: z.array(z.object({
    id: NonEmptyIdentifierSchema, pixel: Pixel, coordinates: LonLat,
    projectedCoordinates: z.tuple([z.number().finite(), z.number().finite()]),
    crs: z.literal("EPSG:4326"), role: z.enum(["fit", "check"]),
    reference: z.string().trim().min(1).max(2_000), reviewerUserId: UuidSchema,
    uncertaintyMeters: Meters,
  }).strict()).min(4).max(100),
  coefficients: z.tuple([z.number().finite(), z.number().finite(), z.number().finite(),
    z.number().finite(), z.number().finite(), z.number().finite()]),
  validityExtent: z.array(Pixel).min(4).max(101),
  fitResidualsMeters: z.array(ErrorRecord).min(3).max(99),
  independentCheckErrorsMeters: z.array(ErrorRecord).min(1).max(97),
  sourcePrecisionMeters: Meters,
  uncertaintyMeters: Meters.max(SOURCE_GEOGRAPHY_TOLERANCE_METRES),
  toleranceMeters: z.literal(SOURCE_GEOGRAPHY_TOLERANCE_METRES),
  engine: z.object({ gdalVersion: z.string().min(1).max(100), projVersion: z.string().min(1).max(100),
    manifestSha256: Sha256Schema }).strict(),
  issues: z.array(z.never()).length(0),
}).strict();
export type CatalogGeoreferenceV2 = z.infer<typeof AlignmentObject>;

function samePoint(a: Point, b: Point): boolean { return a[0] === b[0] && a[1] === b[1]; }
function cross(a: Point, b: Point, c: Point): number {
  return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]);
}
export function sourceConvexHull(points: Point[]): Point[] {
  const sorted = [...new Map(points.map(point => [point.join(":"), point])).values()]
    .sort((a, b) => a[0] - b[0] || a[1] - b[1]);
  const lower: Point[] = [], upper: Point[] = [];
  for (const point of sorted) {
    while (lower.length > 1 && cross(lower.at(-2)!, lower.at(-1)!, point) <= 0) lower.pop();
    lower.push(point);
  }
  for (const point of [...sorted].reverse()) {
    while (upper.length > 1 && cross(upper.at(-2)!, upper.at(-1)!, point) <= 0) upper.pop();
    upper.push(point);
  }
  return [...lower.slice(0, -1), ...upper.slice(0, -1)];
}
function insideConvex(point: Point, polygon: Point[], strict: boolean): boolean {
  return polygon.length >= 3 && polygon.every((a, index) => {
    const area = cross(a, polygon[(index + 1) % polygon.length]!, point);
    return strict ? area > 1e-8 : area >= -1e-8;
  });
}
export function projectSourcePixel(alignment: CatalogGeoreferenceV2, point: Point): Point {
  const [a, b, c, d, e, f] = alignment.coefficients;
  return [a * point[0] + b * point[1] + c, d * point[0] + e * point[1] + f];
}
function distance(a: Point, b: Point): number { return Math.hypot(a[0] - b[0], a[1] - b[1]); }
export function geographicDistanceMeters(a: Point, b: Point): number {
  const radians = Math.PI / 180;
  const lat = (b[1] - a[1]) * radians, lon = (b[0] - a[0]) * radians;
  const h = Math.sin(lat / 2) ** 2 + Math.cos(a[1] * radians) * Math.cos(b[1] * radians) * Math.sin(lon / 2) ** 2;
  // This radius bounds the WGS84 principal radii; acceptance cannot understate point error.
  return 6_400_000 * 2 * Math.atan2(Math.sqrt(h), Math.sqrt(Math.max(0, 1 - h)));
}

/** Recompute against WGS84 anchors: reported residuals alone never establish accuracy. */
export const CatalogGeoreferenceV2Schema = AlignmentObject.superRefine((value, context) => {
  const issue = (message: string) => context.addIssue({ code: "custom", message });
  const fit = value.anchors.filter(anchor => anchor.role === "fit");
  const checks = value.anchors.filter(anchor => anchor.role === "check");
  const hull = sourceConvexHull(fit.map(anchor => anchor.pixel));
  if (fit.length < 3 || checks.length < 1 || hull.length < 3 ||
      new Set(value.anchors.map(anchor => anchor.id)).size !== value.anchors.length ||
      new Set(value.anchors.map(anchor => anchor.pixel.join(":"))).size !== value.anchors.length) {
    issue("affine alignment requires independent, distinct fitting and check anchors"); return;
  }
  const [a, b, , d, e] = value.coefficients;
  const extentVertices = value.validityExtent.slice(0, -1);
  const extentHull = sourceConvexHull(extentVertices);
  const turns = extentVertices.map((point, index) => cross(point,
    extentVertices[(index + 1) % extentVertices.length]!, extentVertices[(index + 2) % extentVertices.length]!));
  if (Math.abs(a * e - b * d) <= 1e-10 ||
      !samePoint(value.validityExtent[0]!, value.validityExtent.at(-1)!) ||
      extentHull.length < 3 || extentHull.length !== extentVertices.length ||
      !(turns.every(turn => turn > 0) || turns.every(turn => turn < 0)) ||
      value.validityExtent.some(point => !insideConvex(point, hull, false)) ||
      checks.some(anchor => !insideConvex(anchor.pixel, hull, true))) {
    issue("alignment is degenerate or extends beyond the fitting anchors");
  }
  const meanLon = fit.reduce((sum, anchor) => sum + anchor.coordinates[0], 0) / fit.length;
  const meanLat = fit.reduce((sum, anchor) => sum + anchor.coordinates[1], 0) / fit.length;
  const zone = Math.min(60, Math.floor((meanLon + 180) / 6) + 1);
  const expectedCrs = `EPSG:${meanLat >= 0 ? 326 : 327}${String(zone).padStart(2, "0")}`;
  if (value.fitCrs !== expectedCrs || value.anchors.some(anchor => anchor.coordinates[1] < -80 || anchor.coordinates[1] > 84)) {
    issue("alignment requires the local WGS84 UTM zone and its valid latitude range"); return;
  }
  const errors = new Map<string, number>();
  for (const anchor of value.anchors) {
    const projected = proj4("EPSG:4326", value.fitCrs, anchor.coordinates) as Point;
    if (!projected.every(Number.isFinite) || distance(projected, anchor.projectedCoordinates) > 0.02) {
      issue("anchor projected coordinates conflict with independent WGS84 conversion");
    }
    errors.set(anchor.id, distance(projected, projectSourcePixel(value, anchor.pixel)));
  }
  for (const [anchors, reported] of [[fit, value.fitResidualsMeters], [checks, value.independentCheckErrorsMeters]] as const) {
    if (reported.length !== anchors.length || new Set(reported.map(item => item.anchorId)).size !== reported.length ||
        reported.some(item => !anchors.some(anchor => anchor.id === item.anchorId) ||
          Math.abs(item.error - (errors.get(item.anchorId) ?? Infinity)) > 0.02)) {
      issue("alignment residuals do not match independently recomputed anchor errors");
    }
  }
  const maxFit = Math.max(...fit.map(anchor => errors.get(anchor.id)!));
  const maxCheck = Math.max(...checks.map(anchor => errors.get(anchor.id)!));
  const budget = value.sourcePrecisionMeters + Math.max(...value.anchors.map(anchor => anchor.uncertaintyMeters)) + maxFit + maxCheck;
  if (maxCheck > 10 || budget > 10 || value.uncertaintyMeters + 0.02 < budget) {
    issue("independent errors and conservative geographic uncertainty must both remain within ten metres");
  }
});

const ImageOnly = z.object({ state: z.literal("image_only") }).strict();
const AcceptedAlignment = z.object({ state: z.literal("georeference_accepted"),
  alignment: CatalogGeoreferenceV2Schema }).strict();
export const CatalogAccessMapChangeV2Schema = z.object({
  ...CommonSourceChange, entityKind: z.literal("ACCESS_MAP"),
  name: z.string().trim().min(1).max(240), place: AcceptedReference,
  raster: CatalogSourceRasterV2Schema,
  geography: z.discriminatedUnion("state", [ImageOnly, AcceptedAlignment]),
  items: z.array(CatalogSourceMapItemV2Schema).min(1).max(MAX_SOURCE_FEATURES),
  connections: z.array(z.object({ fromFeatureId: NonEmptyIdentifierSchema, toFeatureId: NonEmptyIdentifierSchema,
    meaning: z.literal("DEPICTED_CONNECTION") }).strict()).max(1_000),
}).strict().superRefine((value, context) => {
  const issue = (message: string) => context.addIssue({ code: "custom", message });
  const ids = new Set(value.items.map(item => item.featureId));
  if (ids.size !== value.items.length) issue("map feature IDs must be unique");
  if (value.connections.some(link => link.fromFeatureId === link.toFeatureId || !ids.has(link.fromFeatureId) || !ids.has(link.toFeatureId))) {
    issue("map connections require two distinct depicted features");
  }
  if (value.items.some(item => ["ACCESS", "HAZARD"].includes(item.featureKind) && !item.safetyAcknowledged)) issue("access and hazard map features require acknowledgement");
  if (value.geography.state === "georeference_accepted") {
    for (const item of value.items) {
      if (!sourceGeometryWithinAlignment(item.geometry, value.raster, value.geography.alignment)) {
        issue("geographic map features must remain within the independently verified extent"); break;
      }
    }
  }
});
export type CatalogAccessMapChangeV2 = z.infer<typeof CatalogAccessMapChangeV2Schema>;

const MapOrigin = z.object({ kind: z.literal("MAP"),
  assetId: UuidSchema, width: z.number().int().positive().max(100_000), height: z.number().int().positive().max(100_000),
  imageGeometry: NormalizedSourceGeometrySchema,
  alignment: CatalogGeoreferenceV2Schema,
}).strict();
const ExplicitOrigin = z.object({ kind: z.literal("EXPLICIT_COORDINATES"),
  datum: z.literal("WGS84"), sourceCoordinates: LonLat,
  citationIds: z.array(z.string().min(1).max(4_000)).min(1).max(100), sourcePrecisionMeters: Meters,
  independentCheck: z.object({ coordinates: LonLat, uncertaintyMeters: Meters,
    reference: z.string().trim().min(1).max(2_000) }).strict(),
}).strict();
export const CatalogAccessFeatureChangeV2Schema = z.object({
  ...CommonSourceChange, entityKind: z.literal("ACCESS_FEATURE"),
  name: z.string().trim().min(1).max(240), featureKind: CatalogAccessFeatureKindV2Schema,
  place: AcceptedReference, geometry: CatalogGeographicGeometryV2Schema,
  crs: z.literal("EPSG:4326"), axisOrder: z.literal("longitude_latitude"),
  uncertaintyMeters: Meters.max(10),
  origin: z.discriminatedUnion("kind", [MapOrigin, ExplicitOrigin]),
  safetyAcknowledged: z.boolean(),
}).strict().superRefine((value, context) => {
  const issue = (message: string) => context.addIssue({ code: "custom", message });
  if (["ACCESS", "HAZARD"].includes(value.featureKind) && !value.safetyAcknowledged) issue("access and hazard features require acknowledgement");
  const expectedType = ["PARKING", "TRAILHEAD", "SECTOR_MARKER"].includes(value.featureKind) ? "Point"
    : ["APPROACH", "ROAD"].includes(value.featureKind) ? "LineString" : value.featureKind === "BOUNDARY" ? "Polygon" : undefined;
  if (expectedType && expectedType !== value.geometry.type) issue("feature geometry conflicts with its geographic kind");
  if (value.origin.kind === "EXPLICIT_COORDINATES") {
    const error = geographicDistanceMeters(value.origin.sourceCoordinates, value.origin.independentCheck.coordinates);
    const budget = error + value.origin.sourcePrecisionMeters + value.origin.independentCheck.uncertaintyMeters;
    if (value.geometry.type !== "Point" || !samePoint(value.geometry.coordinates, value.origin.sourceCoordinates) ||
        error > 10 || budget > value.uncertaintyMeters || budget > 10) issue("explicit source points require independent verification within ten metres");
  } else {
    if (value.uncertaintyMeters < value.origin.alignment.uncertaintyMeters ||
        !sourceGeometryWithinAlignment(value.origin.imageGeometry, value.origin, value.origin.alignment)) {
      issue("map-derived feature uncertainty or validity extent conflicts with its accepted alignment");
    }
    if (value.origin.imageGeometry.type === "MultiLineString") {
      issue("geographic features require one Point, LineString or Polygon"); return;
    }
    const expected = sourceGeometryToWgs84(value.origin.imageGeometry, value.origin, value.origin.alignment);
    const observedPoints = geographyPoints(value.geometry);
    const expectedPoints = geographyPoints(expected);
    if (expected.type !== value.geometry.type || expectedPoints.length !== observedPoints.length ||
        expectedPoints.some((point, index) => geographicDistanceMeters(point, observedPoints[index]!) > 0.02)) {
      issue("published geographic shape does not match the accepted source-image transformation");
    }
  }
});
export type CatalogAccessFeatureChangeV2 = z.infer<typeof CatalogAccessFeatureChangeV2Schema>;

function geographyPoints(geometry: NormalizedSourceGeometry | CatalogGeographicGeometryV2): Point[] {
  return geometry.type === "Point" ? [geometry.coordinates] : geometry.type === "LineString"
    ? geometry.coordinates : geometry.coordinates.flat();
}
export function sourceGeometryWithinAlignment(geometry: NormalizedSourceGeometry,
  size: { width: number; height: number }, alignment: CatalogGeoreferenceV2): boolean {
  const hull = sourceConvexHull(alignment.anchors.filter(anchor => anchor.role === "fit").map(anchor => anchor.pixel));
  const extent = sourceConvexHull(alignment.validityExtent);
  return geographyPoints(geometry).every(([x, y]) => {
    const pixel: Point = [x * size.width, y * size.height];
    return insideConvex(pixel, hull, false) && insideConvex(pixel, extent, false);
  }) && alignment.anchors.every(anchor => anchor.pixel[0] <= size.width && anchor.pixel[1] <= size.height);
}
export function sourceGeometryToWgs84(geometry: NormalizedSourceGeometry,
  size: { width: number; height: number }, alignment: CatalogGeoreferenceV2): CatalogGeographicGeometryV2 {
  const convert = ([x, y]: Point): Point => proj4(alignment.fitCrs, "EPSG:4326",
    projectSourcePixel(alignment, [x * size.width, y * size.height])) as Point;
  if (geometry.type === "Point") return { type: "Point", coordinates: convert(geometry.coordinates) };
  if (geometry.type === "LineString") return { type: "LineString", coordinates: geometry.coordinates.map(convert) };
  if (geometry.type === "Polygon") return { type: "Polygon", coordinates: geometry.coordinates.map(path => path.map(convert)) };
  throw new Error("geographic features require one Point, LineString or Polygon");
}
