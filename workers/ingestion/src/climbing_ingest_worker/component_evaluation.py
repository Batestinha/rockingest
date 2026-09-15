"""Protected, source-bound evaluation for OCR/topo/map/guidebook improvements."""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any, Mapping

from .evidence import MAX_REGION_PIXELS, file_sha256, valid_sha256, validate_bbox

SCHEMA_VERSION = "extraction-component-fixture.v1"
COMPONENTS = frozenset({"ocr_region_classification", "ocr_text", "topo_detection", "topo_label_extraction", "topo_matching", "map_extraction", "coordinate_extraction", "legend_extraction", "guidebook_attributes", "rating_extraction", "chart_extraction"})


def component_fixture(gap: Mapping[str, Any], region: Mapping[str, Any], *, source_document_id: str,
                      source_page_id: str, image_storage_path: str) -> dict[str, Any]:
    positive = gap["polarity"] == "positive"
    return {"schemaVersion": SCHEMA_VERSION, "component": gap["component"], "partition": "trigger", "polarity": gap["polarity"],
        "sourceDocumentId": source_document_id, "sourcePageId": source_page_id,
        "sourceCrop": {"storagePath": image_storage_path, "sha256": region["cropSha256"],
                       "sourcePixelBox": region["sourcePixelBox"]},
        "input": {"role": region["role"], "layoutText": region.get("layoutText", ""), "nativeText": region.get("nativeText", ""), "rows": region.get("rows")},
        "expected": {"admittedText": gap["evidenceText"] if positive else "", "ordinaryProse": bool(positive and gap.get("targetRole", region["role"]) in {"text", "table"})}}


def validate_fixture(fixture: Any) -> dict[str, Any]:
    if not isinstance(fixture, dict) or fixture.get("schemaVersion") != SCHEMA_VERSION or fixture.get("component") not in COMPONENTS:
        raise ValueError("Unknown extraction component fixture")
    if fixture.get("partition") not in {"trigger", "held_out"} or fixture.get("polarity") not in {"positive", "negative"}:
        raise ValueError("Component fixtures need a protected partition and polarity")
    if not isinstance(fixture.get("input"), dict) or not isinstance(fixture.get("expected"), dict) or not fixture["expected"]:
        raise ValueError("Component fixture must make a nonempty extraction assertion")
    if "sourceCrop" in fixture:
        crop = fixture["sourceCrop"]
        if not isinstance(crop, dict) or set(crop) != {"storagePath", "sha256", "sourcePixelBox"}:
            raise ValueError("Malformed source crop binding")
        valid_sha256(crop["sha256"])
        pixels = crop["sourcePixelBox"]
        if not isinstance(pixels, list) or len(pixels) != 4 or any(isinstance(v, bool) or not isinstance(v, int) or v < 0 for v in pixels):
            raise ValueError("Source crop requires integer source pixel bounds")
        if pixels[2] <= pixels[0] or pixels[3] <= pixels[1] or (pixels[2]-pixels[0]) * (pixels[3]-pixels[1]) > MAX_REGION_PIXELS:
            raise ValueError("Source crop exceeds bounded evidence pixels")
    return fixture


def staged_crop_path(workspace: Path, digest: str) -> Path:
    return workspace / "source-evidence" / (valid_sha256(digest) + ".png")


def stage_fixture_crops(fixtures: list[Path], workspace: Path, *, storage_root: Path | None) -> list[Path]:
    """Copy through the existing no-follow storage boundary, then verify crop bytes.

    Only ephemeral read-only PNGs enter the child workspace. Fixture metadata and
    source originals remain unchanged; no cropped image is added to Git.
    """
    from PIL import Image
    from .codex_environment import copy_storage_file_into_workspace

    output = []
    total = 0
    for path in fixtures:
        fixture = json.loads(path.read_text(encoding="utf-8"))
        if fixture.get("schemaVersion") != SCHEMA_VERSION or "sourceCrop" not in fixture:
            continue
        validate_fixture(fixture)
        if storage_root is None:
            raise ValueError("Immutable STORAGE_DIR is required for component fixture evidence")
        crop = fixture["sourceCrop"]
        target = staged_crop_path(workspace, crop["sha256"])
        if target.exists():
            if target.is_symlink() or file_sha256(target) != crop["sha256"]:
                raise ValueError("Staged evidence crop changed")
            continue
        if len(output) >= 128:
            raise ValueError("Component crop staging exceeds 128-image bound")
        target.parent.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="component-source-") as scratch:
            original = Path(scratch) / "source-image"
            copy_storage_file_into_workspace(storage_root, Path(crop["storagePath"]), original, max_bytes=64 * 1024 * 1024)
            if original.stat().st_size > 64 * 1024 * 1024:
                raise ValueError("Fixture source image exceeds staging byte bound")
            with Image.open(original) as image:
                if image.width * image.height > 40_000_000 or crop["sourcePixelBox"][2] > image.width or crop["sourcePixelBox"][3] > image.height:
                    raise ValueError("Fixture source crop is outside bounded image evidence")
                image.crop(tuple(crop["sourcePixelBox"])).save(target, format="PNG")
        total += target.stat().st_size
        if total > 128 * 1024 * 1024 or file_sha256(target) != crop["sha256"]:
            target.unlink()
            raise ValueError("Staged crop digest or aggregate byte bound failed")
        target.chmod(0o444)
        output.append(target)
    return output


def _subset(actual: Any, expected: Any) -> bool:
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(key in actual and _subset(actual[key], value) for key, value in expected.items())
    if isinstance(expected, list):
        return isinstance(actual, list) and len(actual) == len(expected) and all(_subset(a, b) for a, b in zip(actual, expected))
    # Preserve diacritics and exact boolean/numeric meaning; no fuzzy OCR pass.
    return type(actual) is type(expected) and actual == expected if isinstance(expected, bool) else actual == expected


def evaluate_component(fixture: dict[str, Any], *, workspace: Path) -> dict[str, Any]:
    validate_fixture(fixture)
    component, data = fixture["component"], fixture["input"]
    image = None
    if "sourceCrop" in fixture:
        from PIL import Image
        path = staged_crop_path(workspace, fixture["sourceCrop"]["sha256"])
        if path.is_symlink() or file_sha256(path) != fixture["sourceCrop"]["sha256"]:
            raise ValueError("Component evaluator requires exact staged immutable crop")
        image = Image.open(path)
        if image.width * image.height > MAX_REGION_PIXELS:
            image.close()
            raise ValueError("Component fixture crop exceeds decode bound")
    try:
        if component in {"ocr_region_classification", "ocr_text", "topo_label_extraction"}:
            if image is None:
                raise ValueError("OCR component evaluation needs actual evidence pixels")
            from .ocr_regions import extract_region_set
            full = {"x": 0, "y": 0, "width": 1, "height": 1}
            region = {**data, "boundingBox": full}
            result = extract_region_set(image, {"regions": [region]}, manifest={"fixture": fixture.get("id")},
                native_blocks=[{"boundingBox": full, "text": data["nativeText"]}] if data.get("nativeText") else [])
            actual = result["regions"][0]
        elif component == "topo_detection":
            from .topo_extraction import detect_topo
            if image is None:
                raise ValueError("Topo evaluation needs actual source pixels")
            actual = detect_topo(image, asset_sha256=fixture["sourceCrop"]["sha256"], labels=data.get("labels", []), excluded_boxes=data.get("excludedBoxes", []), source_role=data.get("sourceRole", "topo"))
            actual["featureCount"] = len(actual["features"])
        elif component == "topo_matching":
            from .topo_extraction import match_topo_labels
            actual = {"matches": match_topo_labels(data["features"], data["candidates"], source_document_id=fixture["sourceDocumentId"], hierarchy=data["hierarchy"])}
        elif component == "coordinate_extraction":
            from .map_extraction import parse_map_payload, parse_printed_coordinates
            actual = parse_map_payload(data["text"]) if data.get("format") == "url" else parse_printed_coordinates(data["text"], datum=data.get("datum"))
        elif component == "map_extraction":
            from .map_extraction import detect_map_features
            if image is None:
                raise ValueError("Map evaluation needs actual source pixels")
            actual = detect_map_features(image, asset_sha256=fixture["sourceCrop"]["sha256"], labels=data.get("labels", []))
            actual["featureCount"] = len(actual["features"])
        elif component == "guidebook_attributes":
            from .guidebook_observations import extract_text_attributes
            actual = {"observations": extract_text_attributes(data["text"], subject_name=data["subjectName"], provenance={"sourceDocumentId": fixture["sourceDocumentId"]}, starting_point=data.get("startingPoint"))}
        else:
            from .visual_observations import validate_visual_reading
            actual = validate_visual_reading(data)
        expected = fixture["expected"]
        matched = _subset(actual, expected)
        return {"id": fixture.get("id", "component"), "component": component, "partition": fixture["partition"], "polarity": fixture["polarity"],
            "ok": matched, "extractedCount": len(actual.get("features", actual.get("observations", []))) if isinstance(actual, dict) else 0,
            "entityTypes": {}, "missedExpected": [] if matched else [expected], "unexpectedCandidates": [], "duplicateFingerprints": []}
    finally:
        if image is not None:
            image.close()


def require_held_out_polarities(fixtures: list[dict[str, Any]]) -> None:
    components = [fixture for fixture in fixtures if fixture.get("schemaVersion") == SCHEMA_VERSION]
    if not components:
        return
    trigger_sources = {fixture["sourceDocumentId"] for fixture in components if fixture["partition"] == "trigger"}
    held_out = [fixture for fixture in components if fixture["partition"] == "held_out"]
    if {fixture["polarity"] for fixture in held_out} != {"positive", "negative"} or any(fixture["sourceDocumentId"] in trigger_sources for fixture in held_out):
        raise ValueError("Component patch requires independent held-out positive and negative source evidence")
