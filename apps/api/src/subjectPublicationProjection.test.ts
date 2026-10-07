import assert from "node:assert/strict";
import test from "node:test";
import { randomUUID } from "node:crypto";
import type { ReviewSubject } from "@topomare/rockingest-core";
import { projectSubjectPublication, SubjectPublicationRequestSchema, type SubjectProjectionInput } from "./subjectPublicationProjection.js";
import { sourceCropTransform } from "./sourceAssetCrop.js";
import { decodeImageEvidence, pixelDecoderSha256, verifyPixelDecoderKnownAnswer } from "./sourcePixelDecoder.js";

const hash = "a".repeat(64), actorId = randomUUID(), sourceId = randomUUID();
function subject(kind: ReviewSubject["subjectKind"], payload: Record<string, unknown>): ReviewSubject {
  return { subjectId: randomUUID(), subjectKind: kind, revision: 1, payload, dependencies: [], sourceDocumentIds: [sourceId], citationIds: ["citation:page:1"],
    dependencySha256: hash, stale: false, staleReasons: [], publicationIssues: [], createdAt: "2026-09-15T00:00:00.000Z",
    stamp: { id: randomUUID(), reviewerId: actorId, revision: 1, dependencySha256: hash, decision: "approve", safetyAcknowledged: true,
      reason: "Fixture source checked", citationIds: ["citation:page:1"], createdAt: "2026-09-15T00:00:00.000Z" } };
}
function input(s: ReviewSubject, schemaVersion: 1 | 2 = 2): SubjectProjectionInput {
  return { subject: s, dependencies: [], memberSources: [], actorId, evidenceSha256: hash,
    request: SubjectPublicationRequestSchema.parse({ requestId: randomUUID(), expectedRevision: 1, finalStampId: s.stamp!.id, schemaVersion,
      selection: { visibility: "MEMBERS", place: { kind: "CATALOG", catalogEntityId: randomUUID(), catalogVersion: 2 } } }) };
}
function cluster(type = "area", selectedValues: Record<string, unknown> = { name: "Mecosdino" }) {
  return subject("reconciliation", { schemaVersion: "rockingest-reconciliation.v1", entityType: type, state: "active", memberCandidateIds: [randomUUID(), randomUUID()],
    sourceDocumentIds: [sourceId, randomUUID()], hierarchy: [], identityReviewRequired: false, resolutions: [], selectedValues, sourceCount: 2, safetySensitive: false, lineage: [] });
}
test("reconciled V1 keeps every source and stable cluster identity without inventing a V2 envelope", () => {
  const s = cluster(); s.sourceDocumentIds = s.payload.sourceDocumentIds as string[];
  const setup = input(s, 1), envelope = projectSubjectPublication(setup);
  assert.equal(envelope.schemaVersion, 1); assert.equal("contract" in envelope, false);
  assert.equal(envelope.changes[0]!.localRef, `cluster:${s.subjectId}`);
  assert.equal(envelope.provenance.filter(item => item.kind === "SOURCE_DOCUMENT").length, 2);
  assert.ok(envelope.provenance.some(item => item.kind === "FIELD_OBSERVATION" && item.citation?.includes(hash)));
  assert.equal(envelope.submittedByUserId, actorId);
  const submitter = randomUUID();
  assert.equal(projectSubjectPublication({ ...setup, actorId: submitter }).submittedByUserId,submitter);
  assert.throws(() => projectSubjectPublication({ ...setup, subject: { ...s, stale: true } }), /exact current Final Stamp/);
});
test("V2 route and unnamed pitch projections preserve reviewed values and reject V1 downgrade", () => {
  const route = input(cluster("sport_route", { name: "The line", grade: "6a", lengthMeters: 24 }));
  const change = projectSubjectPublication(route).changes[0]!;
  assert.equal(change.entityKind, "ROUTE"); if (change.entityKind !== "ROUTE") assert.fail();
  assert.equal(change.lengthMetres, 24); assert.equal(change.gradeValue, "6a");
  assert.throws(() => projectSubjectPublication({ ...route, request: { ...route.request, schemaVersion: 1 } }), /requires commissioned Catalog V2/);
  const pitch = input(cluster("pitch", { pitchNumber: 2, grade: "6b" })); pitch.request.selection.route = pitch.request.selection.place;
  const pitchChange = projectSubjectPublication(pitch).changes[0]!;
  assert.equal(pitchChange.entityKind, "PITCH"); assert.equal("name" in pitchChange, false);
});
test("V grades retain their reviewed Hueco system in both proposal versions", () => {
  for (const version of [1, 2] as const) {
    const setup = input(cluster("boulder_problem", { name: "Source V problem", grade: "V7+", gradeSystem: "hueco_boulder" }), version);
    setup.request.selection.boulder = setup.request.selection.place;
    const change = projectSubjectPublication(setup).changes[0]!;
    assert.equal(change.entityKind, "PROBLEM"); if (change.entityKind !== "PROBLEM") assert.fail();
    assert.equal(change.gradeValue, "V7+"); assert.equal(change.gradeSystem, "hueco_boulder");
    const fields = setup.subject.payload.selectedValues as Record<string, unknown>;
    delete fields.gradeSystem;
    assert.throws(() => projectSubjectPublication(setup), /explicitly reviewed hueco_boulder/);
    fields.gradeSystem = "font_boulder";
    assert.throws(() => projectSubjectPublication(setup), /explicitly reviewed hueco_boulder/);
  }
});
test("strict provenance boundary rejects excess sources without dropping one", () => {
  const reviewed = cluster(); reviewed.sourceDocumentIds = Array.from({ length: 99 }, () => randomUUID());
  reviewed.payload.sourceDocumentIds = reviewed.sourceDocumentIds; reviewed.payload.sourceCount = 99;
  for (const version of [1, 2] as const) {
    const setup = input(reviewed, version), envelope = projectSubjectPublication(setup);
    assert.equal(envelope.provenance.length, 100);
    assert.equal(envelope.provenance.filter(item => item.kind === "SOURCE_DOCUMENT").length, 99);
    const tooMany = { ...reviewed, sourceDocumentIds: [...reviewed.sourceDocumentIds, randomUUID()] };
    assert.throws(() => projectSubjectPublication({ ...setup, subject: tooMany }), /provenance|at most 100/i);
  }
});
function asset() {
  return subject("topo_asset", { schemaVersion: "rockingest-source-asset.v1", assetId: randomUUID(), evidenceId: randomUUID(), sha256: hash,
    canonicalPixelSha256: hash, pixelDecoderSha256: hash, mimeType: "image/png", width: 1000, height: 800, byteSize: 200,
    orientationDegrees: 0, sourceToCrop: [1, 0, -5, 0, 1, -6], sourceLocator: { pageNumber: 1 },
    usageDeclaration: { visibility: "MEMBERS", allowed: true, description: "Source use reviewed" } });
}
test("topo projection binds source-local lines to exact asset and cluster stamps and accepted versions", () => {
  const source = asset(), route = cluster("sport_route"), s = subject("topo_mapping", { schemaVersion: "rockingest-topo-mapping.v1", assetSubjectId: source.subjectId,
    assetStampId: source.stamp!.id, features: [{ id: "line:1", polylines: [[[0.1, 0.2], [0.8, 0.9]]], displayLabel: "4", sourceAlternatives: [],
      target: { clusterId: route.subjectId, clusterRevision: 1, clusterStampId: route.stamp!.id }, citationIds: ["citation:line"], componentConfidences: {}, disposition: "mapped" }] });
  s.dependencies = [source, route].map(item => ({ subjectId: item.subjectId, revision: 1, stampId: item.stamp!.id }));
  const setup = input(s); setup.dependencies = [source, route]; setup.request.selection.name = "Reviewed page topo";
  setup.request.selection.references = [{ subjectId: route.subjectId, subjectRevision: 1, stampId: route.stamp!.id,
    catalog: { kind: "CATALOG", catalogEntityId: randomUUID(), catalogVersion: 3 } }];
  const change = projectSubjectPublication(setup).changes[0]!;
  assert.ok(change.entityKind === "TOPO" && "raster" in change); assert.equal(change.raster.assetStampId, source.stamp!.id);
  assert.equal(change.lines[0]!.label, "4"); assert.equal(change.lines[0]!.target.catalogVersion, 3);
  assert.throws(() => projectSubjectPublication({ ...setup, request: { ...setup.request, selection: { ...setup.request.selection, references: [] } } }), /explicit accepted Catalog mapping/);
  assert.throws(() => projectSubjectPublication({ ...setup, request: { ...setup.request, selection: { ...setup.request.selection, visibility: "PUBLIC" } } }), /members visibility/);
});
test("image-only maps retain detected styles and connections without making geographic claims", () => {
  const source = asset(), s = subject("access_map", { schemaVersion: "rockingest-access-map.v1", assetSubjectId: source.subjectId, assetStampId: source.stamp!.id,
    state: "image_only", features: [{ id: "trail", kind: "approach", imageGeometry: { type: "LineString", coordinates: [[0.1, 0.1], [0.9, 0.9]] },
      label: "Track", alternatives: [], style: "dashed", arrows: [[0.5, 0.5]], connections: [], meaningConfirmed: false, disposition: "accepted", citationIds: ["page:1"] }] });
  s.dependencies = [{ subjectId: source.subjectId, revision: 1, stampId: source.stamp!.id }];
  const setup = input(s); setup.dependencies = [source]; setup.request.selection.name = "Schematic map";
  const change = projectSubjectPublication(setup).changes[0]!; assert.equal(change.entityKind, "ACCESS_MAP");
  if (change.entityKind !== "ACCESS_MAP") assert.fail(); assert.deepEqual(change.geography, { state: "image_only" }); assert.equal(change.items[0]!.lineStyle, "DASHED");
  const feature = (s.payload.features as Record<string, unknown>[])[0]!; feature.disposition = "unresolved";
  assert.throws(() => projectSubjectPublication(setup), /Every detected map feature/);
});
test("place observations preserve declared subjective scales and reject grouped publication", () => {
  const item = { id: "rating:1", subjectName: "Pedra", sourceWording: "Technical 3/5", disposition: "accepted", kind: "rating", criterion: "Technical difficulty",
    numerator: 3, denominator: 5, direction: "higher_is_more", declaredScale: "Five source circles, higher means more technical", subjective: true,
    alternatives: [], uncertainty: "", provenance: { sourceDocumentId: sourceId, sourceWorkId: randomUUID(), editionAssertionId: randomUUID(),
      extractionVersion: "fixture1", origin: "source_native", citationIds: ["citation:page:1"] } };
  const s = subject("place_observation", { schemaVersion: "rockingest-place-observations.v1", observations: [item] }), setup = input(s);
  const change = projectSubjectPublication(setup).changes[0]!; assert.ok(change.entityKind === "PLACE_CONTEXT" && change.observation.kind === "RATING");
  assert.equal(change.observation.value, 3); assert.equal(change.observation.declaredScale, item.declaredScale);
  s.payload.observations = [{ ...item, sourceWording: "x".repeat(16_000) }];
  const full = projectSubjectPublication(setup).changes[0]!;
  assert.ok(full.entityKind === "PLACE_CONTEXT"); assert.equal(full.observation.sourceWording.length, 16_000);
  s.payload.observations = [item, { ...item, id: "rating:2" }];
  assert.throws(() => projectSubjectPublication(setup), /exactly one accepted place observation/);
});
test("clockwise crop transforms map exact pixel centres in all supported rotations", () => {
  const rectangle = { x: 10, y: 20, width: 4, height: 3 };
  const transformed = (angle: 0 | 90 | 180 | 270, x: number, y: number) => { const m = sourceCropTransform(rectangle, angle); return [m[0]! * x + m[1]! * y + m[2]!, m[3]! * x + m[4]! * y + m[5]!]; };
  assert.deepEqual(transformed(0, 10, 20), [0, 0]); assert.deepEqual(transformed(90, 10, 20), [2, 0]);
  assert.deepEqual(transformed(180, 10, 20), [3, 2]); assert.deepEqual(transformed(270, 10, 20), [0, 3]);
  assert.deepEqual(transformed(90, 13, 22), [0, 3]);
});
test("accepted geography binds measured uncertainty and the reviewed Catalog parent", () => {
  const parent = cluster("crag", { name: "Surveyed crag" });
  const payload = { schemaVersion: "rockingest-geographic-feature.v1", kind: "parking", label: "Source parking", origin: "explicit_source_coordinates",
    crs: "EPSG:4326", axisOrder: "longitude_latitude", geometry: { type: "Point", coordinates: [-9.2, 38.8] }, uncertaintyMeters: 3,
    coordinateObservationId: randomUUID(), verifiedExplicitCoordinates: true, disposition: "accepted",
    explicitVerification: { coordinates: [-9.2, 38.8], reference: "Independent survey", sourcePrecisionMeters: 1, uncertaintyMeters: 1 },
    target: { clusterId: parent.subjectId, clusterRevision: 1, clusterStampId: parent.stamp!.id },
    provenance: { sourceDocumentId: sourceId, sourceWorkId: randomUUID(), editionAssertionId: randomUUID(), extractionVersion: "fixture1", origin: "source_native", citationIds: ["citation:page:1"] } };
  const reviewed = subject("geographic_feature", payload), setup = input(reviewed); setup.dependencies = [parent];
  reviewed.dependencies = [{ subjectId: parent.subjectId, revision: 1, stampId: parent.stamp!.id }];
  setup.request.selection.references = [{ subjectId: parent.subjectId, subjectRevision: 1, stampId: parent.stamp!.id, catalog: setup.request.selection.place! }];
  assert.equal(projectSubjectPublication(setup).changes[0]!.entityKind, "ACCESS_FEATURE");
  assert.throws(() => projectSubjectPublication({ ...setup, request: { ...setup.request, selection: { ...setup.request.selection,
    place: { ...setup.request.selection.place!, catalogEntityId: randomUUID() } } } }), /Geographic target differs/);
  assert.throws(() => projectSubjectPublication({ ...setup, subject: { ...reviewed, payload: { ...payload, uncertaintyMeters: null } } }), /measured uncertainty/);
});
test("the producer executes the pinned Catalog pixel decoder known answer", async () => {
  await verifyPixelDecoderKnownAnswer();
  const bytes = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAYAAABytg0kAAAACXBIWXMAAAPoAAAD6AG1e1JrAAAAEUlEQVQImWMQ1Y38D8IMMAYAM+YGaW/gw7sAAAAASUVORK5CYII=", "base64");
  const evidence = await decodeImageEvidence(bytes, 100);
  assert.equal(evidence.canonicalPixelSha256, "cbf6bf51fff5d3809d7df963af5c55f605980451d9114cfb83761b88cf6d1ec4");
  assert.equal(evidence.pixelDecoderSha256, pixelDecoderSha256());
  await assert.rejects(decodeImageEvidence(bytes, 1));
});
