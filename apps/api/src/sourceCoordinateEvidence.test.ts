import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import test from "node:test";
import { inspectSourceCoordinate } from "./sourceCoordinateEvidence.js";

const location = { schemaVersion: "source-coordinate-v1", rawPayload: "geo:38.8,-9", status: "coordinate_candidate", semantics: "explicit_point",
  datum: "WGS84", axisOrder: "longitude_latitude", coordinates: [-9, 38.8], issues: [] };
const qr = { decoded: true, recipe: "original", rawPayloadBase64: Buffer.from(location.rawPayload).toString("base64"),
  payloadSha256: createHash("sha256").update(location.rawPayload).digest("hex"), location };

test("decoded QR coordinates bind the exact payload bytes and preserve unknown precision", () => {
  const result = inspectSourceCoordinate("qr", qr);
  assert.equal(result.eligible, true); assert.deepEqual(result.coordinates, [-9, 38.8]); assert.equal(result.uncertaintyMeters, null);
  assert.equal(inspectSourceCoordinate("qr", { ...qr, decoded: false }).issueCode, "qr_not_decoded");
  assert.equal(inspectSourceCoordinate("qr", { ...qr, payloadSha256: "0".repeat(64) }).issueCode, "qr_payload_integrity_required");
  assert.equal(inspectSourceCoordinate("qr", { ...qr, location: { ...location, rawPayload: "geo:0,0" } }).issueCode, "qr_location_payload_mismatch");
});
test("camera centres, search terms and uncaptured short links cannot become point interpretations", () => {
  for (const semantics of ["camera_center", "search_text", "unknown"]) assert.equal(inspectSourceCoordinate("qr", { ...qr, location: { ...location, semantics } }).issueCode, "explicit_destination_required");
  assert.equal(inspectSourceCoordinate("qr", { ...qr, location: { ...location, status: "capture_required", semantics: "shortened_map_link" } }).issueCode, "bounded_capture_required");
  assert.equal(inspectSourceCoordinate("qr", { ...qr, location: { ...location, issues: ["crossed_label"] } }).issueCode, "coordinate_parser_issues");
});
test("coordinate review requires known datum, explicit output axes and valid numeric ranges", () => {
  assert.equal(inspectSourceCoordinate("coordinate", location).eligible, true);
  assert.equal(inspectSourceCoordinate("coordinate", { ...location, datum: "unknown" }).issueCode, "known_coordinate_datum_required");
  assert.equal(inspectSourceCoordinate("coordinate", { ...location, axisOrder: "latitude_longitude" }).issueCode, "coordinate_axis_order_required");
  assert.equal(inspectSourceCoordinate("coordinate", { ...location, axisOrder: undefined }).issueCode, "coordinate_axis_order_required");
  assert.equal(inspectSourceCoordinate("coordinate", { ...location, coordinates: [-9, 120] }).issueCode, "coordinate_range_invalid");
  assert.equal(inspectSourceCoordinate("coordinate", { ...location, coordinates: ["-9", 38.8] }).issueCode, "coordinate_range_invalid");
});
