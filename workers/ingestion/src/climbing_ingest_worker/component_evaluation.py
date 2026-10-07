"""Protected, source-bound evaluation for OCR/topo/map/guidebook improvements."""
from __future__ import annotations

import hashlib
import io
import json
import os
import tempfile
from pathlib import Path
from typing import Any, Mapping

from .evidence import MAX_REGION_PIXELS, file_sha256, pixel_box, valid_sha256, validate_bbox

SCHEMA_VERSION = "extraction-component-fixture.v1"
COMPONENTS = frozenset({"ocr_region_classification", "ocr_segmentation", "native_text_admission", "ocr_recipe",
    "ocr_text", "table_reconstruction", "pdf_text_layer_assembly", "topo_detection", "topo_label_extraction",
    "topo_matching", "map_extraction", "coordinate_extraction", "legend_extraction", "guidebook_attributes",
    "rating_extraction", "chart_extraction"})


def component_fixture(gap: Mapping[str, Any], region: Mapping[str, Any], *, source_document_id: str,
                      source_page_id: str, image_storage_path: str) -> dict[str, Any]:
    positive = gap["polarity"] == "positive"
    source_crop = {"storagePath": image_storage_path, "sha256": region["cropSha256"],
                   "sourcePixelBox": region["sourcePixelBox"]}
    target_box = gap.get("targetBoundingBox")
    if positive and target_box and target_box != region.get("boundingBox"):
        from PIL import Image
        # The transcription can name a small text box inside a photograph.
        # Bind the learning target to those pixels, after verifying the parent
        # crop the runtime review actually saw. Never reuse its broader digest.
        source_path = Path(image_storage_path)
        if source_path.resolve() != source_path.absolute():
            raise ValueError("Learning evidence source cannot traverse symlinks")
        descriptor = os.open(source_path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(descriptor, "rb") as source:
            if os.fstat(source.fileno()).st_size > 64 * 1024 * 1024:
                raise ValueError("Learning evidence source exceeds bounded bytes")
            with Image.open(source) as image:
                if image.width * image.height > 40_000_000:
                    raise ValueError("Learning evidence source exceeds bounded pixels")
                original = io.BytesIO()
                image.crop(tuple(region["sourcePixelBox"])).save(original, format="PNG")
                if hashlib.sha256(original.getvalue()).hexdigest() != region["cropSha256"]:
                    raise ValueError("Learning evidence no longer matches reviewed crop")
                pixels = pixel_box(target_box, image.width, image.height)
                target = io.BytesIO()
                image.crop(pixels).save(target, format="PNG")
                source_crop = {"storagePath": image_storage_path, "sha256": hashlib.sha256(target.getvalue()).hexdigest(),
                               "sourcePixelBox": list(pixels)}
    target_role = gap.get("targetRole", region["role"]) if positive else region["role"]
    verification_state = gap.get("expectationVerificationState", "human_review_required")
    if verification_state == "machine_verified" and not isinstance(gap.get("machineVerification"), dict):
        raise ValueError("Machine-verified expectation requires separate verification evidence")
    return {"schemaVersion": SCHEMA_VERSION, "component": gap["component"], "partition": "trigger", "polarity": gap["polarity"],
        "sourceDocumentId": source_document_id, "sourcePageId": source_page_id,
        "sourceCrop": source_crop,
        "input": {"role": target_role, "layoutText": "" if positive else region.get("layoutText", ""),
                  "nativeText": "" if positive else region.get("nativeText", ""), "rows": None if positive else region.get("rows")},
        "expected": {"admittedText": gap["evidenceText"] if positive else "", "ordinaryProse": bool(positive and gap.get("targetRole", region["role"]) in {"text", "table"})},
        "expectationVerification": {"state": verification_state, "machine": gap.get("machineVerification"),
            "independentOfFailedExtraction": positive and not any(gap["evidenceText"] in str(region.get(key) or "")
                for key in ("layoutText", "nativeText", "admittedText"))}}


def validate_fixture(fixture: Any) -> dict[str, Any]:
    if not isinstance(fixture, dict) or fixture.get("schemaVersion") != SCHEMA_VERSION or fixture.get("component") not in COMPONENTS:
        raise ValueError("Unknown extraction component fixture")
    if fixture.get("partition") not in {"trigger", "held_out"} or fixture.get("polarity") not in {"positive", "negative"}:
        raise ValueError("Component fixtures need a protected partition and polarity")
    if not isinstance(fixture.get("input"), dict) or not isinstance(fixture.get("expected"), dict) or not fixture["expected"]:
        raise ValueError("Component fixture must make a nonempty extraction assertion")
    verification = fixture.get("expectationVerification")
    if verification is not None:
        if not isinstance(verification, dict) or verification.get("state") not in {"machine_verified","human_review_required","human_confirmed"}:
            raise ValueError("Component fixture expectation verification is invalid")
        if verification["state"] == "machine_verified" and not isinstance(verification.get("machine"), dict):
            raise ValueError("Machine verification must be recorded separately from human confirmation")
        if fixture["polarity"] == "positive" and verification.get("independentOfFailedExtraction") is not True:
            raise ValueError("Correct text cannot already occur in the failed extraction")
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
        if component in {"ocr_region_classification", "ocr_segmentation", "native_text_admission", "ocr_recipe", "ocr_text", "topo_label_extraction", "table_reconstruction"}:
            if image is None:
                raise ValueError("OCR component evaluation needs actual evidence pixels")
            from .ocr_regions import extract_region_set
            full = {"x": 0, "y": 0, "width": 1, "height": 1}
            region = {**data, "boundingBox": full}
            result = extract_region_set(image, {"regions": [region]}, manifest={"fixture": fixture.get("id")},
                native_blocks=[{"boundingBox": full, "text": data["nativeText"]}] if data.get("nativeText") else [])
            actual = result["regions"][0]
        elif component == "pdf_text_layer_assembly":
            from .cleanup_ocr_plugin import positioned_words
            words, excluded = positioned_words(data["regions"], int(data["width"]), int(data["height"]))
            actual = {"words": words, "excluded": excluded, "freshOcr": False}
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
        elif component == "legend_extraction":
            from .guidebook_observations import legend_for_symbol, propose_legend_associations
            if data.get("mode") == "resolve":
                actual = legend_for_symbol(data["symbolId"], data["legends"], source_work_id=data["sourceWorkId"],
                    edition_assertion_id=data["editionAssertionId"], section=data.get("section"))
            else:
                actual = {"associations": propose_legend_associations(data["symbols"], data["labels"])}
        elif component == "rating_extraction":
            from .guidebook_observations import rating_observation
            actual = rating_observation(criterion=data["criterion"], filled=data["filled"], direction=data["direction"],
                declared_scale=data["declaredScale"], source_wording=data["sourceWording"], subject_name=data["subjectName"],
                provenance={"sourceDocumentId": fixture["sourceDocumentId"]})
        elif component == "chart_extraction":
            from .guidebook_observations import chart_observation, estimate_bar_value
            categories = []
            for category in data["categories"]:
                if "barPixels" in category:
                    value, uncertainty = estimate_bar_value(bar_pixels=category["barPixels"], axis_pixels=data["axisPixels"],
                        axis_max=data["axisMax"], pixel_uncertainty=category.get("pixelUncertainty", 2))
                    categories.append({"category": category["category"], "value": value, "uncertainty": uncertainty, "basis": "estimated"})
                else:
                    categories.append(dict(category))
            actual = chart_observation(title=data["title"], scope=data["scope"], horizontal_axis=data["horizontalAxis"],
                vertical_axis=data["verticalAxis"], unit=data["unit"], categories=categories, subject_name=data["subjectName"],
                source_wording=data["sourceWording"], provenance={"sourceDocumentId": fixture["sourceDocumentId"]},
                stated_total=data.get("statedTotal"), grade_system=data.get("gradeSystem"))
        else:
            raise ValueError("Component has no qualified evaluator")
        expected = fixture["expected"]
        matched = _subset(actual, expected)
        return {"id": fixture.get("id", "component"), "component": component, "partition": fixture["partition"], "polarity": fixture["polarity"],
            "ok": matched, "extractedCount": len(actual.get("features", actual.get("observations", []))) if isinstance(actual, dict) else 0,
            "entityTypes": {}, "missedExpected": [] if matched else [expected], "unexpectedCandidates": [], "duplicateFingerprints": []}
    finally:
        if image is not None:
            image.close()


def require_held_out_polarities(fixtures: list[dict[str, Any]], *, require_work_context: bool = False) -> None:
    components = [fixture for fixture in fixtures if fixture.get("schemaVersion") == SCHEMA_VERSION]
    if not components:
        return
    if any(fixture.get("expectationVerification", {}).get("state") == "human_review_required"
           for fixture in components if fixture.get("partition") == "trigger"):
        raise ValueError("Ambiguous image-backed expectation requires human confirmation before patch synthesis")
    trigger_sources = {fixture["sourceDocumentId"] for fixture in components if fixture["partition"] == "trigger"}
    held_out = [fixture for fixture in components if fixture["partition"] == "held_out"]
    if {fixture["polarity"] for fixture in held_out} != {"positive", "negative"} or any(fixture["sourceDocumentId"] in trigger_sources for fixture in held_out):
        raise ValueError("Component patch requires independent held-out positive and negative source evidence")
    if require_work_context or any("sourceWorkId" in fixture for fixture in components):
        if any(not isinstance(fixture.get("sourceWorkId"),str) or not fixture["sourceWorkId"].strip()
               or len(fixture["sourceWorkId"]) > 4000 for fixture in components):
            raise ValueError("New component qualification requires every source work identity")
        if require_work_context and any(not isinstance(fixture.get("editionAssertionId"),str)
                or not fixture["editionAssertionId"].strip() for fixture in components):
            raise ValueError("New component qualification requires confirmed source edition bindings")
        trigger_works={fixture["sourceWorkId"] for fixture in components if fixture["partition"]=="trigger"}
        if any(fixture["sourceWorkId"] in trigger_works for fixture in held_out):
            raise ValueError("Held-out evidence must come from a different source work, not another document or edition of the trigger work")
