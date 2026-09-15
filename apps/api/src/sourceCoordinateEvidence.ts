import { createHash } from "node:crypto";

export interface SourceCoordinateInspection {
  eligible: boolean;
  issueCode: string | null;
  coordinate: Record<string, unknown>;
  coordinates: [number, number] | null;
  uncertaintyMeters: number | null;
}
const record = (value: unknown): Record<string, unknown> => value && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : {};

/** Reads immutable parser output only; QR bytes are never executed or requested as a URL. */
export function inspectSourceCoordinate(itemKind: string, payload: Record<string, unknown>): SourceCoordinateInspection {
  let coordinate = payload;
  const unavailable = (issueCode: string): SourceCoordinateInspection => ({ eligible: false, issueCode, coordinate, coordinates: null, uncertaintyMeters: null });
  if (itemKind === "qr") {
    if (payload.decoded !== true) return unavailable("qr_not_decoded");
    const encoded = payload.rawPayloadBase64;
    if (typeof encoded !== "string" || !encoded.length || encoded.length > 10_924 || !/^[A-Za-z0-9+/]*={0,2}$/.test(encoded)) return unavailable("qr_payload_integrity_required");
    const bytes = Buffer.from(encoded, "base64");
    if (!bytes.length || bytes.length > 8192 || bytes.toString("base64") !== encoded || createHash("sha256").update(bytes).digest("hex") !== payload.payloadSha256) return unavailable("qr_payload_integrity_required");
    coordinate = record(payload.location ?? payload.coordinate ?? payload.parsedPayload);
    if (coordinate.rawPayload !== bytes.toString("utf8")) return unavailable("qr_location_payload_mismatch");
  } else if (itemKind !== "coordinate") return unavailable("not_coordinate_evidence");
  if (coordinate.status === "capture_required") return unavailable("bounded_capture_required");
  if (!["destination", "explicit_pin", "explicit_point", "route_destination", "printed_coordinate"].includes(String(coordinate.semantics ?? (itemKind === "coordinate" ? "printed_coordinate" : "unknown")))) return unavailable("explicit_destination_required");
  if (!["EPSG:4326", "WGS84"].includes(String(coordinate.crs ?? coordinate.datum))) return unavailable("known_coordinate_datum_required");
  if (coordinate.axisOrder !== "longitude_latitude") return unavailable("coordinate_axis_order_required");
  if (!["coordinate_candidate", "resolved"].includes(String(coordinate.status)) || !Array.isArray(coordinate.issues) || coordinate.issues.length > 0) return unavailable("coordinate_parser_issues");
  const point = coordinate.coordinates;
  if (!Array.isArray(point) || point.length !== 2 || point.some((value) => typeof value !== "number" || !Number.isFinite(value)) || Math.abs(point[0] as number) > 180 || Math.abs(point[1] as number) > 90) return unavailable("coordinate_range_invalid");
  const uncertaintyMeters = typeof coordinate.uncertaintyMeters === "number" && Number.isFinite(coordinate.uncertaintyMeters) && coordinate.uncertaintyMeters >= 0 ? coordinate.uncertaintyMeters : null;
  return { eligible: true, issueCode: null, coordinate, coordinates: point as [number, number], uncertaintyMeters };
}
