"""Closed Codex visual readings, bound to immutable regions before interpretation.

The controller supplies provenance. Model output cannot create identities,
human decisions, geographic precision, legend stamps or Catalog targets.
"""
from __future__ import annotations

from typing import Any, Mapping
from uuid import NAMESPACE_URL, uuid5

from .evidence import MAX_FEATURES, bounded_text, canonical_json, finite_number, validate_bbox, valid_sha256
from .guidebook_observations import chart_observation, rating_observation

KINDS = frozenset({"topo_labels", "map_labels", "legend", "pictogram", "rating", "chart", "attribute"})
BASE = {"kind", "regionId", "cropSha256", "boundingBox", "sourceWording", "subjectName", "data"}


def _closed(value: Any, allowed: set[str], required: set[str]) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) - allowed or required - set(value):
        raise ValueError("Visual reading has unknown or missing typed fields")
    return dict(value)


def validate_visual_reading(value: Any) -> dict[str, Any]:
    result = _closed(value, BASE, BASE - {"subjectName"})
    kind = result["kind"]
    if kind not in KINDS:
        raise ValueError("Unsupported visual observation kind")
    bounded_text(result["regionId"], "regionId", 200)
    valid_sha256(result["cropSha256"])
    result["boundingBox"] = validate_bbox(result["boundingBox"])
    bounded_text(result["sourceWording"], "sourceWording", 16000)
    if "subjectName" in result:
        bounded_text(result["subjectName"], "subjectName", 4000)
    allowed = {
        "topo_labels": {"labels"}, "map_labels": {"labels"}, "legend": {"symbols", "section"},
        "pictogram": {"criterion", "observedState", "shape", "colours"},
        "rating": {"criterion", "filled", "direction", "declaredScale"},
        "chart": {"title", "scope", "horizontalAxis", "verticalAxis", "unit", "categories", "statedTotal", "gradeSystem"},
        "attribute": {"attribute", "value", "unit", "startingPoint"},
    }[kind]
    optional = {"legend": {"section"}, "chart": {"statedTotal", "gradeSystem"}, "attribute": {"unit", "startingPoint"}}.get(kind, set())
    data = _closed(result["data"], allowed, allowed - optional)
    if kind in {"topo_labels", "map_labels"}:
        if not isinstance(data["labels"], list) or not 1 <= len(data["labels"]) <= MAX_FEATURES:
            raise ValueError("Visual label count exceeds bound")
        for label in data["labels"]:
            _closed(label, {"text", "boundingBox", "alternatives"}, {"text", "boundingBox", "alternatives"})
            bounded_text(label["text"], "label", 4000)
            validate_bbox(label["boundingBox"])
            _texts(label["alternatives"], 20)
    elif kind == "legend":
        if not isinstance(data["symbols"], list) or not 1 <= len(data["symbols"]) <= MAX_FEATURES:
            raise ValueError("Legend symbol count exceeds bound")
        for symbol in data["symbols"]:
            required = {"shape", "colours", "label", "meaning", "category", "state"}
            _closed(symbol, required | {"unit", "scale", "truthValue"}, required)
            for key in ("shape", "label", "meaning", "category", "unit"):
                if key in symbol:
                    bounded_text(symbol[key], key, 4000)
            _texts(symbol["colours"], 20)
            if symbol["state"] not in {"active", "inactive", "unknown"} or symbol.get("truthValue", "unknown") not in {"true", "false", "unknown"}:
                raise ValueError("Legend states must remain explicit")
            if "scale" in symbol:
                scale = _closed(symbol["scale"], {"min", "max", "direction"}, {"min", "max", "direction"})
                if finite_number(scale["min"], "scale min") >= finite_number(scale["max"], "scale max") or scale["direction"] not in {"higher_is_more", "higher_is_less", "nominal"}:
                    raise ValueError("Invalid source-declared legend scale")
    elif kind == "pictogram":
        if data["observedState"] not in {"active", "inactive", "absent", "unknown"}:
            raise ValueError("Pictogram state is unknown")
        bounded_text(data["criterion"], "criterion", 4000)
        bounded_text(data["shape"], "shape", 4000)
        _texts(data["colours"], 20)
    elif kind == "rating":
        rating_observation(criterion=data["criterion"], filled=data["filled"], direction=data["direction"],
            declared_scale=data["declaredScale"], source_wording=result["sourceWording"], provenance={}, subject_name="validation")
    elif kind == "chart":
        _chart(data, result, {})
    elif kind == "attribute":
        if data["attribute"] not in {"walking_duration", "aspect", "elevation", "rock", "landing", "facilities", "access", "hazard", "other"}:
            raise ValueError("Unsupported place attribute")
        if isinstance(data["value"], str):
            bounded_text(data["value"], "attribute value", 16000)
        elif data["value"] is not None and not isinstance(data["value"], bool):
            finite_number(data["value"], "attribute value")
        for key in ("unit", "startingPoint"):
            if key in data:
                bounded_text(data[key], key, 4000)
    result["data"] = data
    return result


def _texts(values: Any, bound: int) -> None:
    if not isinstance(values, list) or len(values) > bound:
        raise ValueError("Visual text alternatives exceed bound")
    for value in values:
        bounded_text(value, "visual text", 4000)


def _chart(data: Mapping[str, Any], reading: Mapping[str, Any], provenance: Mapping[str, Any]) -> dict[str, Any]:
    return chart_observation(title=data["title"], scope=data["scope"], horizontal_axis=data["horizontalAxis"],
        vertical_axis=data["verticalAxis"], unit=data["unit"], categories=data["categories"],
        provenance=provenance, subject_name=reading.get("subjectName", ""), source_wording=reading["sourceWording"],
        stated_total=data.get("statedTotal"), grade_system=data.get("gradeSystem"))


def validate_visual_reading_binding(reading: Mapping[str, Any], region_set: Mapping[str, Any]) -> None:
    """Check the immutable crop before an optional visual proposal is imported."""

    regions = {region["regionId"]: region for region in region_set.get("regions", [])}
    region = regions.get(reading["regionId"])
    if region is None or region["cropSha256"] != reading["cropSha256"]:
        raise ValueError("Visual reading is not bound to this source crop")
    if region.get("adjudication", {}).get("action") == "retry_with_recipe":
        raise ValueError("Visual interpretation must wait for final OCR adjudication")
    parent = validate_bbox(region["boundingBox"])
    boxes = [reading["boundingBox"]]
    if reading["kind"] in {"topo_labels", "map_labels"}:
        boxes += [label["boundingBox"] for label in reading["data"]["labels"]]
    for box in boxes:
        if box["x"] < parent["x"] or box["y"] < parent["y"] or box["x"] + box["width"] > parent["x"] + parent["width"] + 1e-9 or box["y"] + box["height"] > parent["y"] + parent["height"] + 1e-9:
            raise ValueError("Visual reading lies outside its bound immutable region")


def bound_visual_readings(readings: list[dict[str, Any]], region_set: Mapping[str, Any], *,
                          source_document_id: str, source_page_id: str, runtime_review_id: str,
                          extraction_version: str) -> list[dict[str, Any]]:
    if not isinstance(readings, list) or len(readings) > MAX_FEATURES:
        raise ValueError("Visual observation count exceeds bound")
    output = []
    for raw in readings:
        reading = validate_visual_reading(raw)
        validate_visual_reading_binding(reading, region_set)
        provenance = {"sourceDocumentId": source_document_id, "sourcePageId": source_page_id,
            "cropSha256": reading["cropSha256"], "boundingBox": reading["boundingBox"],
            "runtimeReviewId": runtime_review_id, "regionId": reading["regionId"],
            "extractionVersion": extraction_version, "origin": "codex_proposed", "citationIds": []}
        data, kind = reading["data"], reading["kind"]
        base = {"kind": kind, "subjectName": reading.get("subjectName", ""), "sourceWording": reading["sourceWording"],
            "provenance": provenance, "disposition": "unresolved", "alternatives": [], "uncertainty": "Human source/legend interpretation required"}
        if kind == "rating":
            item = rating_observation(criterion=data["criterion"], filled=data["filled"], direction=data["direction"],
                declared_scale=data["declaredScale"], source_wording=reading["sourceWording"], provenance=provenance,
                subject_name=reading.get("subjectName", ""))
        elif kind == "chart":
            item = _chart(data, reading, provenance)
        elif kind == "pictogram":
            item = {**base, "criterion": data["criterion"], "value": "unknown"}
            item["uncertainty"] = f"Observed {data['observedState']} {data['shape']}; a confirmed edition legend is required"
        elif kind == "legend":
            item = {"kind": "legend", "symbols": [{**symbol, "id": str(uuid5(NAMESPACE_URL, canonical_json({"provenance": provenance, "symbol": symbol, "index": index}).decode())), "disposition": "unresolved", "citationIds": []}
                    for index, symbol in enumerate(data["symbols"])], "provenance": provenance}
            if "section" in data:
                item["section"] = data["section"]
        elif kind in {"topo_labels", "map_labels"}:
            item = {"kind": kind, "labels": data["labels"], "provenance": provenance}
        else:
            item = {**base, **data}
            if data["attribute"] == "walking_duration" and not data.get("startingPoint"):
                item["uncertainty"] = "Starting point/approach must be identified before acceptance"
        item.setdefault("id", str(uuid5(NAMESPACE_URL, canonical_json(item).decode())))
        output.append(item)
    return output
