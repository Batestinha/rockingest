"""QR, explicit coordinates and source-image map feature observations.

QR payloads are data. Network resolution belongs to the existing web-capture
service and this module never requests a URL or follows a redirect.
"""
from __future__ import annotations

import base64
import hashlib
import math
import re
from typing import Any, Mapping
from urllib.parse import parse_qs, urlsplit
from uuid import NAMESPACE_URL, uuid5

from .evidence import MAX_FEATURES, MAX_IMAGE_PIXELS, canonical_json, validate_bbox, validate_point
from .topo_extraction import detect_topo

MAX_QR_PAYLOAD_BYTES = 8192
MAX_QR_CODES = 64
COORDINATE_VERSION = "source-coordinate-v1"
QR_DETECTOR_VERSION = "opencv-qr-bounded-v2"
DECIMAL_PAIR = re.compile(r"^\s*([+-]?\d{1,3}(?:\.\d+)?)\s*[,;]\s*([+-]?\d{1,3}(?:\.\d+)?)\s*$")
DMS_PART = re.compile(r"(?P<degree>[+-]?\d{1,3})\s*[°º]\s*(?:(?P<minute>\d{1,2}(?:[.,]\d+)?)\s*['′]\s*(?:(?P<second>\d{1,2}(?:[.,]\d+)?)\s*[\"″]?)?)?\s*(?P<hemisphere>[NSEWO])", re.IGNORECASE)


def _coordinates(latitude: float, longitude: float) -> list[float]:
    if not math.isfinite(latitude) or not math.isfinite(longitude) or not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
        raise ValueError("Coordinate is outside the latitude/longitude range")
    return [longitude, latitude]


def parse_printed_coordinates(text: str, *, datum: str | None = None, axis_order: str | None = None) -> dict[str, Any]:
    if not isinstance(text, str) or len(text) > MAX_QR_PAYLOAD_BYTES:
        raise ValueError("Coordinate text exceeds bounded length")
    result: dict[str, Any] = {"schemaVersion": COORDINATE_VERSION, "sourceText": text, "datum": datum, "axisOrder": "longitude_latitude", "status": "unresolved", "issues": []}
    if datum not in {"WGS84", "EPSG:4326"}:
        result["issues"].append("unknown_or_unsupported_datum")
    try:
        dms = list(DMS_PART.finditer(text))
        if len(dms) == 2:
            remainder = DMS_PART.sub("", text).strip(" ,;\t\n")
            if remainder:
                raise ValueError("Coordinate text contains ambiguous trailing data")
            values = {}
            for part in dms:
                degree = int(part.group("degree"))
                minute_text = part.group("minute") or "0"
                minute = float(minute_text.replace(",", "."))
                second = float((part.group("second") or "0").replace(",", "."))
                if minute >= 60 or second >= 60:
                    raise ValueError("DMS minutes and seconds must be below 60")
                if part.group("second") and ("," in minute_text or "." in minute_text):
                    raise ValueError("Fractional minutes cannot also declare seconds")
                hemisphere = part.group("hemisphere").upper()
                axis = "latitude" if hemisphere in "NS" else "longitude"
                if axis in values or (degree < 0 and hemisphere in "NE"):
                    raise ValueError("Contradictory coordinate axis or hemisphere")
                values[axis] = (abs(degree) + minute / 60 + second / 3600) * (-1 if hemisphere in "SWO" else 1)
            if set(values) != {"latitude", "longitude"}:
                raise ValueError("Coordinate must identify both axes")
            result["coordinates"] = _coordinates(values["latitude"], values["longitude"])
        else:
            # Decimal hemispheres (including Portuguese oeste) preserve axes.
            hemispheres = re.fullmatch(r"\s*([+-]?\d{1,3}(?:[.,]\d+)?)\s*([NS])\s*[,; ]+\s*([+-]?\d{1,3}(?:[.,]\d+)?)\s*([EWO])\s*", text, re.IGNORECASE)
            pair = DECIMAL_PAIR.fullmatch(text)
            if hemispheres:
                latitude, longitude = float(hemispheres[1].replace(",", ".")), float(hemispheres[3].replace(",", "."))
                if (latitude < 0 and hemispheres[2].upper() == "N") or (longitude < 0 and hemispheres[4].upper() == "E"):
                    raise ValueError("Contradictory coordinate hemisphere")
                latitude = abs(latitude) * (-1 if hemispheres[2].upper() == "S" else 1)
                longitude = abs(longitude) * (-1 if hemispheres[4].upper() in "WO" else 1)
                result["coordinates"] = _coordinates(latitude, longitude)
            elif pair and axis_order in {"latitude_longitude", "longitude_latitude"}:
                first, second = float(pair[1]), float(pair[2])
                result["coordinates"] = _coordinates(first, second) if axis_order == "latitude_longitude" else _coordinates(second, first)
            elif pair:
                result["issues"].append("ambiguous_coordinate_axis_order")
            else:
                result["issues"].append("unrecognized_coordinate_format")
    except ValueError as error:
        result["issues"].append(str(error))
    if result.get("coordinates") and not result["issues"]:
        result["status"] = "coordinate_candidate"
    return result


def parse_map_payload(payload: str) -> dict[str, Any]:
    if not isinstance(payload, str) or len(payload.encode("utf-8")) > MAX_QR_PAYLOAD_BYTES:
        raise ValueError("QR payload exceeds bounded size")
    result: dict[str, Any] = {"schemaVersion": COORDINATE_VERSION, "rawPayload": payload, "status": "unresolved", "semantics": "unknown", "issues": []}
    if payload.lower().startswith("geo:"):
        # RFC 5870 has an explicit latitude,longitude axis order and WGS84 datum.
        coordinate, *parameters = payload[4:].split(";")
        if any(p.startswith("crs=") and p != "crs=wgs84" for p in parameters):
            result["issues"].append("unsupported_datum")
            return result
        parsed = parse_printed_coordinates(coordinate, datum="WGS84", axis_order="latitude_longitude")
        return {**result, **parsed, "semantics": "explicit_point"}
    try:
        url = urlsplit(payload)
    except ValueError:
        return {**result, "issues": ["invalid_url"]}
    if url.scheme not in {"https", "http"} or not url.hostname or url.username or url.password:
        return {**result, "issues": ["non_map_or_unsafe_payload"]}
    host = url.hostname.casefold().rstrip(".")
    params = parse_qs(url.query, keep_blank_values=True)
    if any(len(values) != 1 for values in params.values()):
        return {**result, "issues": ["ambiguous_repeated_map_parameters"]}
    if host in {"maps.app.goo.gl", "goo.gl", "g.co"}:
        return {**result, "status": "capture_required", "semantics": "shortened_map_link", "captureUrl": payload, "issues": ["resolve_only_through_bounded_web_capture"]}
    google = host in {"google.com", "www.google.com", "maps.google.com", "google.pt", "www.google.pt", "maps.google.pt"}
    osm = host in {"openstreetmap.org", "www.openstreetmap.org"}
    apple = host == "maps.apple.com"
    coordinate: str | None = None
    if google:
        if params.get("destination"):
            coordinate = params["destination"][0]
            result["semantics"] = "route_destination"
        elif params.get("q") or params.get("query"):
            coordinate = (params.get("q") or params["query"])[0]
            result["semantics"] = "explicit_pin" if DECIMAL_PAIR.fullmatch(coordinate) else "search_text"
        elif params.get("ll") or params.get("center"):
            coordinate = (params.get("ll") or params["center"])[0]
            result["semantics"] = "camera_center"
        elif re.search(r"/@([+-]?\d+(?:\.\d+)?),([+-]?\d+(?:\.\d+)?)", url.path):
            match = re.search(r"/@([+-]?\d+(?:\.\d+)?),([+-]?\d+(?:\.\d+)?)", url.path)
            coordinate = f"{match[1]},{match[2]}" if match else None
            result["semantics"] = "camera_center"
    elif osm and params.get("mlat") and params.get("mlon"):
        coordinate = f"{params['mlat'][0]},{params['mlon'][0]}"
        result["semantics"] = "explicit_pin"
    elif apple:
        if params.get("daddr"):
            coordinate = params["daddr"][0]
            result["semantics"] = "route_destination"
        elif params.get("ll"):
            coordinate = params["ll"][0]
            result["semantics"] = "explicit_pin" if params.get("q") else "camera_center"
    if coordinate:
        # parse_qs already decoded the query exactly once. A second pass would
        # silently reinterpret doubly escaped source text as coordinate evidence.
        parsed = parse_printed_coordinates(coordinate, datum="WGS84", axis_order="latitude_longitude")
        result.update({key: value for key, value in parsed.items() if key not in {"schemaVersion", "status", "issues"}})
        result["issues"].extend(parsed["issues"])
        if parsed["status"] == "coordinate_candidate" and result["semantics"] in {"explicit_pin", "explicit_point", "route_destination"}:
            result["status"] = "coordinate_candidate"
        elif result["semantics"] == "camera_center":
            result["issues"].append("camera_center_is_not_destination")
    elif not result["issues"]:
        result["issues"].append("unsupported_map_link_or_search_text")
    return result


def decode_qr_codes(image: Any) -> list[dict[str, Any]]:
    import cv2
    import numpy as np

    if image.width * image.height > MAX_IMAGE_PIXELS:
        raise ValueError("QR image exceeds pixel bound")
    source_scale = min(1.0, 2048 / max(image.size))
    base = image.resize((max(1, round(image.width * source_scale)), max(1, round(image.height * source_scale)))) if source_scale < 1 else image
    rgb = np.asarray(base.convert("RGB"))
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    variants = [("original", gray, 0, 1), ("contrast", cv2.createCLAHE(2, (8, 8)).apply(gray), 0, 1),
                ("rotate90", cv2.rotate(gray, cv2.ROTATE_90_CLOCKWISE), 90, 1),
                ("rotate270", cv2.rotate(gray, cv2.ROTATE_90_COUNTERCLOCKWISE), 270, 1)]
    if base.width * base.height <= 4_000_000:
        variants.append(("scale2", cv2.resize(gray, None, fx=2, fy=2, interpolation=cv2.INTER_NEAREST), 0, 2))
    found: dict[tuple[int, ...], dict[str, Any]] = {}
    for recipe, pixels, rotation, scale in variants:
        detector = cv2.QRCodeDetector()
        decode_issue = None
        try:
            _, texts, points, _ = detector.detectAndDecodeMulti(pixels)
        except UnicodeDecodeError:
            _, points = detector.detectMulti(pixels)
            texts = []
            decode_issue = "unsupported_non_utf8_payload"
        if points is None:
            continue
        if len(points) > MAX_QR_CODES:
            raise ValueError("Source exceeds QR code count bound")
        for index, polygon in enumerate(points):
            payload = texts[index] if index < len(texts) else ""
            if len(payload.encode("utf-8")) > MAX_QR_PAYLOAD_BYTES:
                raise ValueError("QR payload exceeds bound")
            polygon = polygon.astype(float) / scale
            if rotation == 90:
                polygon = np.column_stack((polygon[:, 1], base.height - 1 - polygon[:, 0]))
            elif rotation == 270:
                polygon = np.column_stack((base.width - 1 - polygon[:, 1], polygon[:, 0]))
            polygon[:, 0] *= image.width / base.width
            polygon[:, 1] *= image.height / base.height
            polygon[:, 0] = np.clip(polygon[:, 0], 0, image.width)
            polygon[:, 1] = np.clip(polygon[:, 1], 0, image.height)
            x1, y1 = polygon.min(axis=0)
            x2, y2 = polygon.max(axis=0)
            key = tuple(round(float(v) / 4) for v in (x1, y1, x2, y2))
            box = {"x": max(0, float(x1) / image.width), "y": max(0, float(y1) / image.height), "width": float(x2 - x1) / image.width, "height": float(y2 - y1) / image.height}
            if box["width"] <= 0 or box["height"] <= 0:
                continue
            for prior_key, prior in found.items():
                old = prior["boundingBox"]
                overlap = max(0, min(box["x"]+box["width"],old["x"]+old["width"])-max(box["x"],old["x"])) * max(0,min(box["y"]+box["height"],old["y"]+old["height"])-max(box["y"],old["y"]))
                union = box["width"]*box["height"]+old["width"]*old["height"]-overlap
                if union > 0 and overlap / union >= .7:
                    key = prior_key
                    break
            candidate = {
                "boundingBox": validate_bbox(box), "polygon": [[float(p[0]) / image.width, float(p[1]) / image.height] for p in polygon],
                "detectorVersion": QR_DETECTOR_VERSION, "opencvVersion": cv2.__version__,
                "recipe": recipe, "sourceDimensions": [image.width, image.height], "decoderDimensions": [pixels.shape[1], pixels.shape[0]],
                "decoded": bool(payload), "rawPayloadBase64": base64.b64encode(payload.encode("utf-8")).decode(),
                "payloadSha256": hashlib.sha256(payload.encode("utf-8")).hexdigest(),
                "location": parse_map_payload(payload) if payload else {"status": "unresolved", "issues": [decode_issue or "undecodable_qr"]},
            }
            if key not in found or (payload and not found[key]["decoded"]):
                found[key] = candidate
            if len(found) > MAX_QR_CODES:
                raise ValueError("Source exceeds QR code count bound")
    return list(found.values())


def associate_location(location: Mapping[str, Any], subjects: list[dict[str, Any]], *, panel_id: str | None = None, leader_target_ids: list[str] | None = None) -> dict[str, Any]:
    # Proximity alone never chooses a parking/sector/alternative approach.
    possible = [s for s in subjects if panel_id is not None and s.get("panelId") == panel_id]
    if leader_target_ids:
        possible = [s for s in possible if s.get("id") in leader_target_ids]
    else:
        possible = []
    candidates = [s["id"] for s in possible]
    return {**location, "subjectCandidates": candidates, "association": "unique_explicit_leader" if len(candidates) == 1 else "needs_human_selection", **({"proposedSubjectId": candidates[0]} if len(candidates) == 1 else {})}


def validate_manual_map_feature(feature: Mapping[str, Any]) -> dict[str, Any]:
    if feature.get("kind") not in {"parking", "trailhead", "approach", "road", "sector", "depicted_boundary", "access", "hazard"}:
        raise ValueError("Unsupported source map feature kind")
    geometry = feature.get("imageGeometry")
    if not isinstance(geometry, dict):
        raise ValueError("Map feature needs source-image geometry")
    kind = geometry.get("type")
    coordinates = geometry.get("coordinates")
    if kind == "Point":
        validate_point(coordinates)
    elif kind == "LineString":
        if not isinstance(coordinates, list) or not 2 <= len(coordinates) <= 512:
            raise ValueError("Map path exceeds bounded point count")
        for point in coordinates:
            validate_point(point)
    elif kind == "Polygon":
        if not isinstance(coordinates, list) or not 1 <= len(coordinates) <= 8:
            raise ValueError("Map boundary exceeds bounded ring count")
        for ring in coordinates:
            if not isinstance(ring, list) or not 4 <= len(ring) <= 512 or ring[0] != ring[-1]:
                raise ValueError("Map boundary rings must be bounded and closed")
            for point in ring:
                validate_point(point)
    else:
        raise ValueError("Map geometry must be Point, LineString or Polygon")
    expected = {"parking": "Point", "trailhead": "Point", "sector": "Point", "road": "LineString", "approach": "LineString", "depicted_boundary": "Polygon"}.get(str(feature["kind"]))
    if expected and kind != expected:
        raise ValueError("Map geometry does not match feature kind")
    if feature.get("disposition") not in {"accepted", "rejected", "unresolved"}:
        raise ValueError("Every map item needs an explicit disposition")
    if feature.get("style", "unknown") not in {"solid", "dashed", "dotted", "unknown"}:
        raise ValueError("Unknown depicted line style")
    if "geographicGeometry" in feature or "coordinates" in feature:
        raise ValueError("Geography must remain separate from source-image geometry")
    return dict(feature)


def detect_map_features(image: Any, *, asset_sha256: str, labels: list[dict[str, Any]], excluded_boxes: list[dict[str, Any]] | None = None, citation_ids: list[str] | None = None) -> dict[str, Any]:
    strokes = detect_topo(image, asset_sha256=asset_sha256, labels=labels, excluded_boxes=excluded_boxes, citation_ids=citation_ids)
    items = []
    for stroke in strokes["features"]:
        for index, path in enumerate(stroke["polylines"]):
            closed = len(path) >= 4 and math.dist(path[0], path[-1]) < 0.003
            if closed:
                path = [*path[:-1], path[0]]
            items.append({
                "id": str(uuid5(NAMESPACE_URL, stroke["id"] + f":map:{index}")),
                "kind": "depicted_boundary" if closed else "approach",
                "imageGeometry": {"type": "Polygon" if closed else "LineString", "coordinates": [path] if closed else path},
                "label": stroke["displayLabel"], "alternatives": ["Source depicts a line; meaning requires legend or human confirmation"],
                "style": "unknown", "arrows": [], "connections": [], "meaningConfirmed": False,
                "disposition": "unresolved", "citationIds": citation_ids or [],
            })
    for label in labels:
        text = str(label.get("text") or "").strip()
        normalized = text.casefold()
        if normalized not in {"p", "parking", "parque", "estacionamento", "trailhead", "início do trilho"}:
            continue
        box = validate_bbox(label["boundingBox"])
        point = [box["x"] + box["width"] / 2, box["y"] + box["height"] / 2]
        items.append({"id": str(uuid5(NAMESPACE_URL, canonical_json({"asset": asset_sha256, "label": text, "box": box}).decode())), "kind": "trailhead" if "trail" in normalized or "trilho" in normalized else "parking", "imageGeometry": {"type": "Point", "coordinates": point}, "label": text, "alternatives": [], "style": "unknown", "arrows": [], "connections": [], "meaningConfirmed": False, "disposition": "unresolved", "citationIds": citation_ids or []})
    if len(items) > MAX_FEATURES:
        raise ValueError("Access map exceeds 250 bounded features")
    return {"schemaVersion": "access_map_hypothesis_v1", "assetSha256": asset_sha256, "state": "image_only", "features": items, "qrCodes": decode_qr_codes(image), "issues": strokes["issues"]}
