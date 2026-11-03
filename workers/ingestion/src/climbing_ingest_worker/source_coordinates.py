"""Pure, bounded coordinate parsing; never requests URLs or guesses a datum."""
from __future__ import annotations

import math
import re
from typing import Any
from urllib.parse import parse_qs, urlsplit

MAX_QR_PAYLOAD_BYTES = 8192
MAX_QR_CODES = 64
COORDINATE_VERSION = "source-coordinate-v1"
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
    if host == "earth.google.com":
        # A saved Google Earth view looks at the place a guide links to: usable as
        # an approximate area reference, and marked as such where it is used.
        match = re.match(r"/web/@([+-]?\d+(?:\.\d+)?),([+-]?\d+(?:\.\d+)?)", url.path)
        if match:
            coordinate = f"{match[1]},{match[2]}"
            result["semantics"] = "earth_view_center"
    elif google:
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
        if parsed["status"] == "coordinate_candidate" and result["semantics"] in {"earth_view_center", "explicit_pin", "explicit_point", "route_destination"}:
            result["status"] = "coordinate_candidate"
        elif result["semantics"] == "camera_center":
            result["issues"].append("camera_center_is_not_destination")
    elif not result["issues"]:
        result["issues"].append("unsupported_map_link_or_search_text")
    return result

