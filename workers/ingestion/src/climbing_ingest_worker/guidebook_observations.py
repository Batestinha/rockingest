"""Edition-scoped legends and typed attributes/ratings/charts, never route facts."""
from __future__ import annotations

import math
import re
from typing import Any, Mapping
from uuid import NAMESPACE_URL, uuid5

from .evidence import MAX_FEATURES, bounded_text, canonical_json, finite_number, validate_bbox

SCHEMA_VERSION = "guidebook_observations_v1"
PHYSICAL_UNITS_VERSION = "physical-units-v1"


def legend_for_symbol(
    symbol_id: str, legends: list[dict[str, Any]], *, source_work_id: str,
    edition_assertion_id: str, section: str | None,
) -> dict[str, Any]:
    candidates = []
    for legend in legends:
        if legend.get("sourceWorkId") != source_work_id or legend.get("editionAssertionId") != edition_assertion_id:
            continue
        if legend.get("section") is not None and legend.get("section") != section:
            continue
        if not legend.get("stampId") or not legend.get("revision"):
            continue
        for symbol in legend.get("symbols", []):
            if symbol.get("id") == symbol_id and symbol.get("disposition") == "accepted":
                candidates.append({"legend": legend, "symbol": symbol})
    # Conflicting scoped legends are unresolved; a more recent capture does not
    # make a source edition or its subjective interpretation authoritative.
    signatures = {canonical_json({k: item["symbol"].get(k) for k in ("meaning", "unit", "scale", "truthValue", "state")}) for item in candidates}
    if len(candidates) != 1 or len(signatures) != 1:
        return {"status": "unresolved", "reason": "unknown_or_conflicting_legend", "alternatives": [c["symbol"] for c in candidates]}
    selected = candidates[0]
    return {"status": "resolved", "symbol": selected["symbol"], "binding": {"subjectId": selected["legend"]["subjectId"], "revision": selected["legend"]["revision"], "stampId": selected["legend"]["stampId"], "symbolId": symbol_id}}


def interpret_pictogram(observed_state: str, definition: Mapping[str, Any] | None) -> str:
    if observed_state == "absent" or definition is None:
        return "unknown"
    if definition.get("state") != observed_state or definition.get("disposition") != "accepted":
        return "unknown"
    return str(definition.get("truthValue")) if definition.get("truthValue") in {"true", "false", "unknown"} else "unknown"


def rating_observation(
    *, criterion: str, filled: list[float], direction: str, declared_scale: str,
    source_wording: str, provenance: Mapping[str, Any], subject_name: str,
) -> dict[str, Any]:
    if not 1 <= len(filled) <= 20 or any(not 0 <= finite_number(value, "star fill") <= 1 for value in filled):
        raise ValueError("Ratings require bounded observed full/partial/empty symbol fractions")
    if direction not in {"higher_is_more", "higher_is_less", "nominal"}:
        raise ValueError("Rating direction must come from its declared legend")
    bounded_text(criterion, "criterion", 4000)
    bounded_text(declared_scale, "declaredScale", 4000)
    result = {
        "kind": "rating", "subjectName": subject_name, "sourceWording": source_wording,
        "criterion": criterion, "numerator": sum(filled), "denominator": len(filled),
        "direction": direction, "declaredScale": declared_scale, "subjective": True,
        "provenance": dict(provenance), "disposition": "unresolved", "alternatives": [],
        "uncertainty": "Publisher assessment; symbol interpretation requires its edition legend",
    }
    result["id"] = str(uuid5(NAMESPACE_URL, canonical_json(result).decode()))
    return result


def chart_observation(
    *, title: str, scope: str, horizontal_axis: str, vertical_axis: str, unit: str,
    categories: list[dict[str, Any]], provenance: Mapping[str, Any], subject_name: str,
    source_wording: str, stated_total: float | None = None, grade_system: str | None = None,
) -> dict[str, Any]:
    for key, value in (("title", title), ("scope", scope), ("horizontalAxis", horizontal_axis), ("verticalAxis", vertical_axis), ("unit", unit)):
        bounded_text(value, key, 4000)
    if not 1 <= len(categories) <= MAX_FEATURES:
        raise ValueError("Chart category count exceeds bound")
    values = []
    seen = set()
    for category in categories:
        label = bounded_text(category.get("category"), "chart category", 4000)
        if label in seen:
            raise ValueError("Chart categories must be unique")
        seen.add(label)
        basis = category.get("basis")
        value = finite_number(category.get("value"), "chart value")
        uncertainty = finite_number(category.get("uncertainty"), "chart uncertainty")
        if value < 0 or uncertainty < 0 or basis not in {"explicit", "estimated"} or (basis == "estimated" and uncertainty == 0):
            raise ValueError("Estimated charts require nonzero measured uncertainty")
        values.append({"category": label, "value": value, "basis": basis, "uncertainty": uncertainty})
    uncertainty_note = "Edition-reported inventory; does not establish route identities or current Catalog totals"
    if stated_total is not None:
        total = finite_number(stated_total, "statedTotal")
        if total < 0 or abs(sum(v["value"] for v in values) - total) > sum(v["uncertainty"] for v in values) + 1e-9:
            uncertainty_note += "; source total conflicts with extracted values"
    result: dict[str, Any] = {"kind": "chart", "subjectName": subject_name, "sourceWording": source_wording, "title": title, "scope": scope, "horizontalAxis": horizontal_axis, "verticalAxis": vertical_axis, "unit": unit, "values": values, "provenance": dict(provenance), "disposition": "unresolved", "alternatives": [], "uncertainty": uncertainty_note}
    if stated_total is not None:
        result["statedTotal"] = stated_total
    if grade_system is not None:
        result["gradeSystem"] = grade_system
    result["id"] = str(uuid5(NAMESPACE_URL, canonical_json(result).decode()))
    return result


def estimate_bar_value(*, bar_pixels: float, axis_pixels: float, axis_max: float, pixel_uncertainty: float = 2) -> tuple[float, float]:
    values = [finite_number(v, "bar measurement") for v in (bar_pixels, axis_pixels, axis_max, pixel_uncertainty)]
    if values[0] < 0 or values[1] <= 0 or values[2] <= 0 or values[3] <= 0 or values[0] > values[1]:
        raise ValueError("Chart estimate requires a bounded bar and calibrated axis")
    return values[0] / values[1] * values[2], values[3] / values[1] * values[2]


def propose_legend_associations(symbols: list[dict[str, Any]], labels: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if len(symbols) > MAX_FEATURES or len(labels) > MAX_FEATURES:
        raise ValueError("Legend exceeds bounded source item count")
    proposals = []
    for symbol in symbols:
        box = validate_bbox(symbol["boundingBox"])
        center = (box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        distances = []
        for label in labels:
            label_box = validate_bbox(label["boundingBox"])
            label_center = (label_box["x"] + label_box["width"] / 2, label_box["y"] + label_box["height"] / 2)
            if abs(label_center[1] - center[1]) <= max(box["height"], label_box["height"]):
                distances.append((math.dist(center, label_center), label))
        distances.sort(key=lambda pair: pair[0])
        unique = bool(distances) and distances[0][0] < 0.3 and (len(distances) == 1 or distances[1][0] - distances[0][0] >= 0.02)
        proposals.append({"symbolId": symbol["id"], "boundingBox": box, "shape": symbol.get("shape", "unknown"), "colours": symbol.get("colours", []), "label": distances[0][1].get("text") if unique else None, "alternatives": [item[1].get("text") for item in distances[:5]], "disposition": "unresolved", "basis": "same_row_spatial_candidate" if unique else "ambiguous_symbol_label"})
    return proposals


def extract_text_attributes(
    text: str, *, provenance: Mapping[str, Any], subject_name: str,
    starting_point: str | None = None,
) -> list[dict[str, Any]]:
    if len(text) > 24000:
        raise ValueError("Typed attribute region exceeds text bound")
    if not subject_name.strip() or not provenance.get("sourceDocumentId"):
        raise ValueError("Attributes require explicit source and subject context")
    observations = []
    patterns = [
        ("walking_duration", re.compile(r"(?:(?:caminhada|aproxima[çc][ãa]o|acesso|walk|approach)\s*[:=]?\s*)(\d+(?:[.,]\d+)?)\s*(min(?:utos|utes)?|h(?:oras|ours)?)\b", re.IGNORECASE)),
        ("elevation", re.compile(r"(?:altitude|eleva[çc][ãa]o|elevation)\s*[:=]?\s*(\d+(?:[.,]\d+)?)\s*(m|metres?|metros?|ft|feet)\b", re.IGNORECASE)),
        ("aspect", re.compile(r"(?:orienta[çc][ãa]o|aspect|facing)\s*[:=]?\s*(norte|sul|este|oeste|north|south|east|west|nordeste|noroeste|sudeste|sudoeste|NE|NW|SE|SW|N|S|E|W)\b", re.IGNORECASE)),
        ("rock", re.compile(r"(?:rocha|rock)\s*[:=]\s*([^\n.;]{2,160})", re.IGNORECASE)),
        ("landing", re.compile(r"(?:queda|rece[çc][ãa]o|landing)\s*[:=]\s*([^\n.;]{2,160})", re.IGNORECASE)),
        ("facilities", re.compile(r"(?:facilidades|facilities)\s*[:=]\s*([^\n.;]{2,160})", re.IGNORECASE)),
    ]
    for attribute, pattern in patterns:
        for match in pattern.finditer(text):
            value: Any = match[1].strip()
            result: dict[str, Any] = {"kind": "attribute", "attribute": attribute, "subjectName": subject_name, "sourceWording": match[0], "provenance": dict(provenance), "disposition": "unresolved", "alternatives": [], "uncertainty": ""}
            if attribute in {"walking_duration", "elevation"}:
                value = float(value.replace(",", "."))
                result["unit"] = match[2]
            if attribute == "walking_duration":
                if starting_point:
                    result["startingPoint"] = starting_point
                else:
                    result["uncertainty"] = "Starting point/approach must be identified before acceptance"
            if attribute == "landing":
                result["uncertainty"] = "Source description; safety-sensitive interpretation needs explicit acknowledgement"
            result["value"] = value
            result["id"] = str(uuid5(NAMESPACE_URL, canonical_json(result).decode()))
            observations.append(result)
    if len(observations) > MAX_FEATURES:
        raise ValueError("Attribute output exceeds bounded count")
    return observations


def physical_unit_value(observation: Mapping[str, Any]) -> dict[str, Any] | None:
    """Derive a comparison value while preserving the original observation."""
    attribute=observation.get("attribute")
    units={"walking_duration":{"min":1.,"minuto":1.,"minutos":1.,"minute":1.,"minutes":1.,"h":60.,"hora":60.,"horas":60.,"hour":60.,"hours":60.},
        "elevation":{"m":1.,"metro":1.,"metros":1.,"metre":1.,"metres":1.,"meter":1.,"meters":1.,"ft":.3048,"foot":.3048,"feet":.3048}}
    unit=str(observation.get("unit") or "").strip().casefold()
    value=observation.get("value")
    if attribute not in units or unit not in units[attribute] or isinstance(value,bool) or not isinstance(value,(float,int)) or not math.isfinite(value) or value<0:
        return None
    factor=units[attribute][unit]
    converted=float(value)*factor
    if not math.isfinite(converted):
        return None
    return {"version":PHYSICAL_UNITS_VERSION,"value":converted,"unit":"min" if attribute=="walking_duration" else "m",
        "sourceValue":value,"sourceUnit":observation["unit"],"conversionFactor":factor}


def comparable_observations(left: Mapping[str, Any], right: Mapping[str, Any]) -> bool:
    if left.get("kind") != right.get("kind") or left.get("subjectName") != right.get("subjectName"):
        return False
    if left.get("kind") == "rating":
        return all(left.get(k) is not None and left.get(k) == right.get(k) for k in ("criterion", "denominator", "direction", "declaredScale"))
    if left.get("kind") == "chart":
        return all(left.get(k) == right.get(k) for k in ("scope", "unit", "gradeSystem", "horizontalAxis", "verticalAxis"))
    if not all(left.get(k)==right.get(k) for k in ("attribute","criterion","startingPoint","approachId")):
        return False
    if left.get("attribute") in {"walking_duration","elevation"}:
        if left.get("attribute")=="walking_duration" and not (left.get("startingPoint") or left.get("approachId")):
            return False
        converted_left,converted_right=physical_unit_value(left),physical_unit_value(right)
        return converted_left is not None and converted_right is not None and converted_left["unit"]==converted_right["unit"]
    return left.get("unit")==right.get("unit")
