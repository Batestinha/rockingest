"""Pure admitted-word assembly shared by visual extraction and PDF cleanup."""
from __future__ import annotations
from collections import Counter
import unicodedata
from typing import Any, Mapping
from .ocr_regions import normalize_ocr_text

def _letters(value: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", value) if unicodedata.category(c) != "Mn")


def _selected_hypothesis(region: Mapping[str, Any]) -> Mapping[str, Any] | None:
    admitted = normalize_ocr_text(str(region.get("admittedText") or ""))
    if not admitted:
        return None
    selected_id = region.get("lineAdmission", {}).get("hypothesisId")
    hypotheses = [item for item in region.get("hypotheses", []) if isinstance(item, dict)]
    selected = next((item for item in hypotheses if item.get("hypothesisId") == selected_id), None)
    return selected or next((item for item in hypotheses if normalize_ocr_text(str(item.get("text") or "")) == admitted), None)


def _word_box(region: Mapping[str, Any], hypothesis: Mapping[str, Any], word: Mapping[str, Any],
              page_width: int, page_height: int) -> tuple[int, int, int, int]:
    region_box = region.get("textProvenance", {}).get("boundingBox", region["boundingBox"])
    values = word.get("pixelBox")
    image_width, image_height = hypothesis.get("imageWidth"), hypothesis.get("imageHeight")
    if (not isinstance(values, list) or len(values) != 4 or not isinstance(image_width, int) or
            not isinstance(image_height, int) or image_width <= 0 or image_height <= 0):
        raise ValueError("accepted_ocr_word_position_unavailable")
    x, y, w, h = (float(value) for value in values)
    rotation = int(hypothesis.get("preprocessing", {}).get("rotation", 0))
    left, top, right, bottom = x / image_width, y / image_height, (x + w) / image_width, (y + h) / image_height
    if rotation == 90:
        left, top, right, bottom = 1 - bottom, left, 1 - top, right
    elif rotation == 270:
        left, top, right, bottom = top, 1 - right, bottom, 1 - left
    elif rotation != 0:
        raise ValueError("accepted_ocr_word_rotation_unsupported")
    pad = min(.01, abs(float(hypothesis.get("preprocessing", {}).get("deskewDegrees", 0))) / 180)
    left, top, right, bottom = max(0, left - pad), max(0, top - pad), min(1, right + pad), min(1, bottom + pad)
    x1 = round((region_box["x"] + left * region_box["width"]) * page_width)
    y1 = round((region_box["y"] + top * region_box["height"]) * page_height)
    x2 = round((region_box["x"] + right * region_box["width"]) * page_width)
    y2 = round((region_box["y"] + bottom * region_box["height"]) * page_height)
    return max(0, x1), max(0, y1), min(page_width, max(x1 + 1, x2)), min(page_height, max(y1 + 1, y2))


def positioned_words(regions: list[dict[str, Any]], width: int, height: int) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return only admitted words and explicit exclusions from recorded OCR."""
    output: list[dict[str, Any]] = []
    excluded: list[dict[str, Any]] = []
    for region in regions:
        admitted = str(region.get("admittedText") or "")
        if not admitted:
            continue
        if region.get("admissionBasis") == "native_text_agreement":
            continue
        hypothesis = _selected_hypothesis(region)
        if hypothesis is None:
            raise ValueError("accepted_ocr_position_evidence_missing")
        required = Counter(normalize_ocr_text(admitted).split())
        spelling: dict[str, list[str]] = {}
        for token in admitted.split():
            spelling.setdefault(normalize_ocr_text(token), []).append(token)
        for raw in hypothesis.get("words", []):
            key = normalize_ocr_text(str(raw.get("text") or ""))
            selected = key if required[key] else None
            if selected is None:
                aliases = [item for item, count in required.items() if count and _letters(item) == _letters(key)]
                selected = aliases[0] if len(aliases) == 1 else None
            if selected is None:
                excluded.append({"sourceText": raw.get("text", ""), "code": "unadmitted_positioned_ocr_excluded"})
                continue
            required[selected] -= 1
            output.append({"text": spelling[selected].pop(0), "box": _word_box(region, hypothesis, raw, width, height),
                           "confidence": max(0, min(100, round(float(raw.get("confidence", 0))))), "regionId": region.get("regionId")})
        if any(required.values()):
            raise ValueError("accepted_ocr_word_position_evidence_incomplete")
    return output, excluded


