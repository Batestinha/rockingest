// Synthetic release-gate fixtures. No record identifies a real climbing fact.
const id = n => `11111111-1111-4111-8111-${String(n).padStart(12, "0")}`;
const hash = "a".repeat(64);
const accepted = { kind: "CATALOG", catalogEntityId: id(30), catalogVersion: 4 };
const review = { subjectId: id(1), subjectRevision: 2, finalStampId: id(2), reviewerId: id(3),
  dependencySha256: hash, dependencies: [{ subjectId: id(4), revision: 1, stampId: id(5) }],
  sourceDocumentIds: [id(6)], citationIds: ["isolated:page:1"] };
const raster = { assetId: id(4), assetStampId: id(5), sha256: hash, canonicalPixelSha256: hash,
  pixelDecoderSha256: hash, width: 1_000, height: 1_000, byteSize: 100, mimeType: "image/png" };
const source = { localRef: `subject:${id(1)}`, visibility: "MEMBERS", review, place: accepted };
const cluster = { localRef: `cluster:${id(1)}`, visibility: "MEMBERS" };
const changes = {
  PLACE: { ...cluster, entityKind: "PLACE", placeKind: "AREA", name: "Contract fixture area", aliases: [] },
  PROBLEM: { ...cluster, entityKind: "PROBLEM", boulder: accepted, name: "Contract fixture problem", gradeSystem: "V", gradeValue: "V2" },
  ROUTE: { ...cluster, entityKind: "ROUTE", routeType: "SPORT", place: accepted, name: "Contract fixture route", lengthMetres: 20 },
  PITCH: { ...cluster, entityKind: "PITCH", route: accepted, pitchNumber: 2 },
  ROCKDEV_TOPO: { ...cluster, entityKind: "TOPO", origin: "ROCKDEV_DRAWPILE", photoBlobSha256: hash,
    backgroundPixelSha256: hash, exportBundleSha256: hash, drawingDocumentId: id(20), drawingExportBundleId: id(21),
    lines: [{ problem: accepted, layerId: "fixture-layer", label: "1" }] },
  ROCKINGEST_TOPO: { ...source, entityKind: "TOPO", origin: "ROCKINGEST", raster, name: "Contract fixture source topo",
    lines: [{ featureId: "line:1", label: "1", target: { ...accepted, catalogEntityId: id(31) },
      geometry: { type: "LineString", coordinates: [[0.1, 0.2], [0.3, 0.4]] } }] },
  ACCESS_MAP: { ...source, entityKind: "ACCESS_MAP", raster, name: "Contract fixture image-only map",
    geography: { state: "image_only" }, connections: [], items: [{ featureId: "trail:1", featureKind: "APPROACH",
      label: "Depicted trail", meaning: "DEPICTED", safetyAcknowledged: false, lineStyle: "DASHED",
      geometry: { type: "LineString", coordinates: [[0.1, 0.1], [0.8, 0.8]] } }] },
  ACCESS_FEATURE: { ...source, entityKind: "ACCESS_FEATURE", featureKind: "PARKING", name: "Contract fixture surveyed point",
    geometry: { type: "Point", coordinates: [-9.2, 38.8] }, crs: "EPSG:4326", axisOrder: "longitude_latitude",
    uncertaintyMeters: 3, safetyAcknowledged: false,
    origin: { kind: "EXPLICIT_COORDINATES", datum: "WGS84", sourceCoordinates: [-9.2, 38.8],
      citationIds: ["isolated:coordinate:1"], sourcePrecisionMeters: 1,
      independentCheck: { coordinates: [-9.2, 38.8], uncertaintyMeters: 1, reference: "Isolated independent survey fixture" } } },
  PLACE_CONTEXT: { ...source, entityKind: "PLACE_CONTEXT", name: "Contract fixture rating",
    observation: { kind: "RATING", sourceWording: "x".repeat(16_000), sourceWorkId: id(6), citationIds: ["isolated:rating:1"],
      safetyTopic: "NONE", safetyAcknowledged: false, criterion: "Equipment", declaredScale: "0 to 5 source stars",
      value: 3, scaleMinimum: 0, scaleMaximum: 5, direction: "HIGHER_MORE", subjective: true } },
};

export function catalogV2ProviderFixtures() {
  return Object.entries(changes).map(([family, change]) => ({ family, envelope: {
    schemaVersion: 2, contract: "topomare.rockdb.catalog-proposal.v2",
    sourceSystem: family === "ROCKDEV_TOPO" ? "ROCKDEV" : "CLIMBING_INGEST",
    sourceRecordId: change.localRef, sourceVersion: `stamp:${id(2)}`, idempotencyKey: `fixture:${family}:${id(2)}`,
    submittedByUserId: id(3), changes: [structuredClone(change)],
    provenance: [{ kind: family === "ROCKDEV_TOPO" ? "DRAWING_EXPORT" : "SOURCE_DOCUMENT", reference: id(6) }],
  } }));
}
