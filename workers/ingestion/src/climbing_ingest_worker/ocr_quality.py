"""Stable identities and gates for bounded OCR quality experiments."""
from __future__ import annotations

import hashlib
import json
from typing import Any, Mapping

from .ocr_regions import RECIPES
from .parser_version import DETERMINISTIC_PARSER_VERSION


def canonical_sha256(value: Mapping[str, Any]) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
        ensure_ascii=False).encode("utf-8")).hexdigest()


def effective_attempt_input(*, crop_sha256: str, recipe: str, source_page_id: str,
                            region_id: str, ocr_stack_sha256: str | None = None) -> dict[str, Any]:
    if recipe not in RECIPES:
        raise ValueError("OCR recipe is not allowlisted")
    return {"schemaVersion": "ocr-quality-attempt.v1", "cropSha256": crop_sha256,
        "sourcePageId": source_page_id, "regionId": region_id, "recipeId": recipe,
        "effectiveRecipe": RECIPES[recipe], "parserVersion": DETERMINISTIC_PARSER_VERSION,
        "ocrStackSha256": ocr_stack_sha256}


def attempt_fingerprint(**values: Any) -> tuple[str, dict[str, Any]]:
    effective = effective_attempt_input(**values)
    return canonical_sha256(effective), effective


def validate_improvement_results(*, baseline: Mapping[str, Any], replacement: Mapping[str, Any],
                                 regression: Mapping[str, Any]) -> None:
    if baseline.get("passed") is not False:
        raise ValueError("Improvement receipt requires a failing baseline")
    if replacement.get("passed") is not True or replacement.get("changedEvidence") is not True:
        raise ValueError("Replacement must pass by changing the affected extraction evidence")
    if regression.get("positivePassed") is not True or regression.get("negativePassed") is not True:
        raise ValueError("Improvement receipt requires independent positive and negative regressions")
    if regression.get("triggerSourceDocumentId") in set(regression.get("heldOutSourceDocumentIds", [])):
        raise ValueError("Held-out regressions must be independent of trigger evidence")
