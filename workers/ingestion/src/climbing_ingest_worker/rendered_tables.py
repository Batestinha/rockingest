from __future__ import annotations

import re
import json
import subprocess
import sys
import tempfile
import unicodedata
from dataclasses import replace
from pathlib import Path
from typing import Any

from .parsers import PageArtifact, normalize_bbox


EXTRACTOR_NAME = "img2table-tesseract-rendered-page"
EXTRACTOR_VERSION = "0.1.2"
GRADE_TOKEN_RE = re.compile(
    r"\b(?:proj\.?|[1-9][abcABC](?:\+)?(?:/[1-9]?[abcABC]?(?:\+)?)?\??|[1-9]\+?|VIII|VII|VI|IV|V)\b",
    re.IGNORECASE,
)
RECOVERED_GRADE_CELL_RE = re.compile(
    r"(?:proj\.?|[1-9][abcABC](?:\+)?(?:/[1-9]?[abcABC]?(?:\+)?)?\??|[1-9]\+?|[1-9]%|"
    r"[Tt][aocbe](?:t|\+)?|[Gg][abc]\+?|[Tt]v|Vv|VIII|VII|VI|IV|V\+?|[$/]1%?|A%|Al)(?:Cs)?",
    re.IGNORECASE,
)
NUMBERED_LABEL_RE = re.compile(r"^\s*(?:\d{1,3}|[A-Z])[\).:-]?\s+\S+", re.MULTILINE)
TABLE_HEADER_TERMS = ("nome", "grau", "cotacao", "cotacao", "class", "descri", "sector", "setor", "bloco")
REVERSED_COMMON_TERMS = (
    "blocos",
    "bloco",
    "sector",
    "setor",
    "nome",
    "grau",
    "croqui",
    "vias",
    "cavalo",
)
ROTATIONS = (0, 90, 180, 270)


def _search_text(text: str) -> str:
    normalized = unicodedata.normalize("NFKD", text)
    ascii_text = "".join(character for character in normalized if not unicodedata.combining(character))
    return ascii_text.lower()


def _table_header_hit_count(text: str) -> int:
    searchable = _search_text(text)
    return sum(1 for term in TABLE_HEADER_TERMS if re.search(rf"\b{re.escape(term)}\b", searchable))


def _has_reversed_common_terms(text: str) -> bool:
    searchable = _search_text(text)
    hits = sum(1 for term in REVERSED_COMMON_TERMS if term[::-1] in searchable)
    return hits >= 2


def should_extract_rendered_tables(
    page: PageArtifact,
    deterministic_candidates: list[dict[str, Any]],
    *,
    sparse_text_line_threshold: int,
) -> bool:
    if not page.image_storage_path:
        return False

    web = page.artifact.get("webSnapshot", {})
    if (page.artifact.get("mode") == "http_ssr_dom"
            and web.get("visualEvidenceKind") == "source_derived"
            and (web.get("visualEvidence") or {}).get("renderer") == "captured-html-print-v1"):
        # This image is our print of the captured semantic HTML. Its text and
        # tables have already been parsed from that exact HTML. Re-OCRing the
        # entire print (including all four rotations of long articles) adds
        # no independent evidence and can exceed a worker's time allocation.
        # Captured original images retain their separate asset/visual workflow.
        return False

    text = page.text_content or ""
    route_candidate_count = sum(
        1
        for candidate in deterministic_candidates
        if candidate.get("entity_type") in {"sport_route", "boulder_problem", "multipitch_route"}
    )
    line_count = len([line for line in text.splitlines() if line.strip()])
    numbered_label_count = len(NUMBERED_LABEL_RE.findall(text))
    grade_token_count = len(GRADE_TOKEN_RE.findall(text))
    header_hits = _table_header_hit_count(text)
    reversed_text = _has_reversed_common_terms(text)
    sparse_text = line_count <= sparse_text_line_threshold
    existing_tables = page.artifact.get("tables") if isinstance(page.artifact, dict) else None

    if isinstance(existing_tables, list) and existing_tables:
        return False
    if reversed_text:
        return True
    if route_candidate_count:
        return False
    return sparse_text or header_hits >= 2 or numbered_label_count >= 8 or grade_token_count >= 4


def _clean_text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "").replace("\n", " ")).strip()


def _bbox_dict(bbox: Any, *, width: int, height: int) -> dict[str, float]:
    try:
        x1 = float(bbox.x1)
        y1 = float(bbox.y1)
        x2 = float(bbox.x2)
        y2 = float(bbox.y2)
    except (AttributeError, TypeError, ValueError):
        return {"x": 0, "y": 0, "width": 0, "height": 0}
    return normalize_bbox(x1, y1, x2 - x1, y2 - y1, width, height)


def _row_bbox(cells: list[dict[str, Any]]) -> dict[str, float]:
    boxes = [cell.get("boundingBox") for cell in cells if isinstance(cell.get("boundingBox"), dict)]
    if not boxes:
        return {"x": 0, "y": 0, "width": 0, "height": 0}

    left = min(float(box.get("x") or 0) for box in boxes)
    top = min(float(box.get("y") or 0) for box in boxes)
    right = max(float(box.get("x") or 0) + float(box.get("width") or 0) for box in boxes)
    bottom = max(float(box.get("y") or 0) + float(box.get("height") or 0) for box in boxes)
    return {
        "x": max(0, min(1, left)),
        "y": max(0, min(1, top)),
        "width": max(0, min(1, right - left)),
        "height": max(0, min(1, bottom - top)),
    }


def _cell_confidence(cell: Any) -> float | None:
    confidence = getattr(cell, "confidence", None)
    if isinstance(confidence, int | float) and not isinstance(confidence, bool):
        return max(0, min(1, float(confidence) / 100 if confidence > 1 else float(confidence)))
    return None


def _is_likely_grade_column(column_index: int, column_count: int) -> bool:
    if column_count >= 6:
        return column_index in {2, 5}
    if column_count >= 4:
        return column_index in {1, 3}
    if column_count >= 3:
        return column_index == 2
    return column_index == 1


def _clean_recovered_grade_text(value: str) -> str:
    return _clean_text(value).replace(" ", "").strip(".,;:()[]{}|")


def _component_bbox(points: list[tuple[int, int]]) -> dict[str, Any]:
    xs = [point[0] for point in points]
    ys = [point[1] for point in points]
    return {
        "points": points,
        "count": len(points),
        "x1": min(xs),
        "y1": min(ys),
        "x2": max(xs) + 1,
        "y2": max(ys) + 1,
        "width": max(xs) - min(xs) + 1,
        "height": max(ys) - min(ys) + 1,
    }


def _dark_components(crop: Any, *, threshold: int = 140, min_pixels: int = 10) -> list[dict[str, Any]]:
    width, height = crop.size
    pixels = crop.convert("L").load()
    seen: set[tuple[int, int]] = set()
    components: list[dict[str, Any]] = []
    for y in range(height):
        for x in range(width):
            if (x, y) in seen or pixels[x, y] >= threshold:
                continue
            stack = [(x, y)]
            seen.add((x, y))
            points: list[tuple[int, int]] = []
            while stack:
                current_x, current_y = stack.pop()
                points.append((current_x, current_y))
                for delta_x, delta_y in ((1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (1, -1), (-1, 1), (-1, -1)):
                    next_x = current_x + delta_x
                    next_y = current_y + delta_y
                    if not (0 <= next_x < width and 0 <= next_y < height):
                        continue
                    if (next_x, next_y) in seen or pixels[next_x, next_y] >= threshold:
                        continue
                    seen.add((next_x, next_y))
                    stack.append((next_x, next_y))
            if len(points) >= min_pixels:
                components.append(_component_bbox(points))
    return sorted(components, key=lambda component: int(component["count"]), reverse=True)


def _component_top_bottom_delta(component: dict[str, Any]) -> float:
    points = component["points"]
    min_y = int(component["y1"])
    max_y = int(component["y2"]) - 1
    sample_height = max(2, min(5, int(component["height"]) // 3 or 1))
    top_points = [point for point in points if point[1] < min_y + sample_height]
    bottom_points = [point for point in points if point[1] > max_y - sample_height]
    if not top_points or not bottom_points:
        return 0
    top_average = sum(point[0] for point in top_points) / len(top_points)
    bottom_average = sum(point[0] for point in bottom_points) / len(bottom_points)
    return top_average - bottom_average


def _vertical_overlap_ratio(left: dict[str, Any], right: dict[str, Any]) -> float:
    overlap = max(0, min(int(left["y2"]), int(right["y2"])) - max(int(left["y1"]), int(right["y1"])))
    shorter_height = max(1, min(int(left["height"]), int(right["height"])))
    return overlap / shorter_height


def _recover_source_font_grade_glyph(crop: Any) -> str:
    width, height = crop.size
    if width <= 0 or height <= 0:
        return ""
    components = [
        component
        for component in _dark_components(crop)
        if int(component["height"]) >= max(10, int(height * 0.6))
        and int(component["width"]) <= max(12, int(width * 0.22))
    ]
    if len(components) != 2:
        return ""

    left, right = sorted(components, key=lambda component: int(component["x1"]))
    gap = int(right["x1"]) - int(left["x2"])
    if gap < 2 or gap > max(24, int(width * 0.25)):
        return ""
    if _vertical_overlap_ratio(left, right) < 0.72:
        return ""

    left_delta = _component_top_bottom_delta(left)
    right_delta = _component_top_bottom_delta(right)
    if left_delta >= 3 and abs(right_delta) <= 1.5:
        return "/1"
    return ""


def _crop_box_from_bbox(image: Any, bbox: dict[str, float], *, pad_x: int = 0, pad_y: int = 0) -> tuple[int, int, int, int]:
    width, height = image.size
    left = int(float(bbox.get("x") or 0) * width)
    top = int(float(bbox.get("y") or 0) * height)
    right = int((float(bbox.get("x") or 0) + float(bbox.get("width") or 0)) * width)
    bottom = int((float(bbox.get("y") or 0) + float(bbox.get("height") or 0)) * height)
    return (
        max(0, left - pad_x),
        max(0, top - pad_y),
        min(width, right + pad_x),
        min(height, bottom + pad_y),
    )


def _inner_grade_cell_crop(image: Any, bbox: dict[str, float]) -> Any | None:
    crop_box = _crop_box_from_bbox(image, bbox)
    if crop_box[2] <= crop_box[0] or crop_box[3] <= crop_box[1]:
        return None
    crop = image.crop(crop_box)
    width, height = crop.size
    margin_x = min(max(3, int(width * 0.04)), max(3, width // 6))
    margin_y = min(max(3, int(height * 0.12)), max(3, height // 4))
    inner_box = (margin_x, margin_y, max(margin_x, width - margin_x), max(margin_y, height - margin_y))
    if inner_box[2] <= inner_box[0] or inner_box[3] <= inner_box[1]:
        return None
    return crop.crop(inner_box)


def _recover_empty_grade_cell_text(image: Any, bbox: dict[str, float]) -> tuple[str, str]:
    if not bbox or not bbox.get("width") or not bbox.get("height"):
        return "", ""
    try:
        import pytesseract
    except ImportError:  # pragma: no cover - depends on runtime image OCR installation
        pytesseract = None

    crop_box = _crop_box_from_bbox(image, bbox)
    if crop_box[2] <= crop_box[0] or crop_box[3] <= crop_box[1]:
        return "", ""
    left, top, right, bottom = crop_box
    pad_x = max(2, int((right - left) * 0.25))
    pad_y = max(2, int((bottom - top) * 0.6))
    ocr_crop_box = _crop_box_from_bbox(image, bbox, pad_x=pad_x, pad_y=pad_y)
    if pytesseract is not None:
        crop = image.crop(ocr_crop_box)
        for psm in (7, 10):
            try:
                text = pytesseract.image_to_string(
                    crop,
                    lang="eng+por",
                    timeout=30,
                    config=(
                        f"--psm {psm} "
                        "-c tessedit_char_whitelist=0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ+$/%"
                    ),
                )
            except Exception:  # pragma: no cover - depends on local Tesseract binary availability
                break
            cleaned = _clean_recovered_grade_text(text)
            if RECOVERED_GRADE_CELL_RE.fullmatch(cleaned):
                return cleaned, "tesseract-grade-cell-crop"

    inner_crop = _inner_grade_cell_crop(image, bbox)
    if inner_crop is not None:
        source_font_grade = _recover_source_font_grade_glyph(inner_crop)
        if source_font_grade:
            return source_font_grade, "source-font-grade-cell-template"
    return "", ""


def bounded_table_structure(image: Any) -> list[dict[str, Any]]:
    """Detect cell geometry in a separate bounded process with OCR disabled."""
    if image.width * image.height > 16_000_000:
        raise ValueError("Table structure crop exceeds 16 million pixels")
    with tempfile.TemporaryDirectory(prefix="region-table-structure-") as directory:
        root = Path(directory)
        source, output, errors = root / "source.png", root / "result.json", root / "errors.txt"
        image.save(source, format="PNG")
        with output.open("wb") as stdout, errors.open("wb") as stderr:
            result = subprocess.run([sys.executable, "-m", "climbing_ingest_worker.rendered_tables", "--structure", str(source)],
                stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr, timeout=60, check=False)
        if result.returncode or output.stat().st_size > 8 * 1024 * 1024:
            raise RuntimeError("Qualified bounded img2table structure extraction failed")
        payload = json.loads(output.read_text(encoding="utf-8"))
        if not isinstance(payload, list) or len(payload) > 32:
            raise ValueError("Table structure count exceeds 32 per region")
        return payload


def ruled_region_table_structure(image: Any) -> list[dict[str, Any]]:
    """Recover a complete rectangular grid, including narrow outside columns.

    Full-span source rules on both axes and their intersections are required;
    broken or borderless tables continue through the bounded layout engine.
    """
    import cv2
    import numpy as np

    if image.width * image.height > 16_000_000:
        raise ValueError("Table structure crop exceeds 16 million pixels")
    gray = np.asarray(image.convert("L"))
    _, ink = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    horizontal = cv2.morphologyEx(ink, cv2.MORPH_OPEN, np.ones((1, max(20, image.width//3)), np.uint8))
    vertical = cv2.morphologyEx(ink, cv2.MORPH_OPEN, np.ones((max(20, image.height//3), 1), np.uint8))

    def axes(mask: Any, axis: int, span: int) -> list[int]:
        indices = np.flatnonzero(np.count_nonzero(mask, axis=axis) >= span*.85)
        groups = np.split(indices, np.flatnonzero(np.diff(indices) > 1)+1)
        return [int(round(float(np.mean(group)))) for group in groups if group.size and group.size <= 5]

    xs, ys = axes(vertical, 0, image.height), axes(horizontal, 1, image.width)
    if not 3 <= len(xs) <= 257 or not 3 <= len(ys) <= 257 or (len(xs)-1)*(len(ys)-1) > 4096:
        return []
    if any(right-left < 8 for values in (xs, ys) for left, right in zip(values, values[1:])):
        return []
    if (xs[0] > max(5, image.width*.02) or ys[0] > max(5, image.height*.02)
            or image.width-1-xs[-1] > max(5, image.width*.02)
            or image.height-1-ys[-1] > max(5, image.height*.02)):
        return []
    if any(not np.any(ink[max(0,y-2):y+3, max(0,x-2):x+3]) for x in xs for y in ys):
        return []
    return [{"method": "complete_source_rule_grid_v1", "rows": [
        [[left, top, right, bottom] for left, right in zip(xs, xs[1:])]
        for top, bottom in zip(ys, ys[1:])]}]


def recover_region_table(image: Any, region: dict[str, Any], *, page_width: int, page_height: int, refresh: bool = False) -> dict[str, Any]:
    """Combine actual OCR word evidence with independent cell geometry."""
    from .ocr_regions import normalize_ocr_text

    if region.get("role") != "table" or not refresh and str(region.get("layoutText") or "").strip():
        return region
    structures = region.get("tableStructureHypotheses") if refresh else None
    if not isinstance(structures, list) or len(structures) != 1:
        structures = ruled_region_table_structure(image) or bounded_table_structure(image)
    result = {**region, "tableStructureHypotheses": structures}
    if len(structures) != 1:
        result["tableStructureIssue"] = "missing_or_competing_cell_geometry"
        return result
    source_left, source_top = region["sourcePixelBox"][:2]
    rows = []
    # Deskewed words use transformed coordinates and cannot be assigned as if
    # they were unrotated source pixels. Raw hypotheses retain every word.
    hypotheses = [hypothesis for hypothesis in region.get("hypotheses", [])
        if not hypothesis.get("rejectionReason")
        and not hypothesis.get("preprocessing", {}).get("rotation", 0)
        and abs(hypothesis.get("preprocessing", {}).get("deskewDegrees", 0)) < 1e-9]
    for row_index, raw_row in enumerate(structures[0]["rows"]):
        cells = []
        for column_index, pixels in enumerate(raw_row):
            left, top, right, bottom = pixels
            alternatives = []
            for hypothesis in hypotheses:
                words = []
                scale_x=hypothesis.get("preprocessing",{}).get("scaleX",1)
                scale_y=hypothesis.get("preprocessing",{}).get("scaleY",1)
                if not isinstance(scale_x,(float,int)) or not isinstance(scale_y,(float,int)) or not 1<=scale_x<=2 or not 1<=scale_y<=2:
                    raise ValueError("Table OCR word transform is outside the qualified scale bound")
                for word in hypothesis.get("words", []):
                    x, y, width, height = word["pixelBox"]
                    x,width=x/scale_x,width/scale_x
                    y,height=y/scale_y,height/scale_y
                    if left <= x + width / 2 < right and top <= y + height / 2 < bottom and word["confidence"] >= 35:
                        words.append(word)
                text = " ".join(word["text"] for word in words)
                alternatives.append({"recipe": hypothesis["recipe"], "text": text,
                    "confidence": min((word["confidence"] for word in words), default=None)})
            accepted = next((alternative for alternative in alternatives if alternative["text"] and len({
                item["recipe"] for item in alternatives if normalize_ocr_text(item["text"]) == normalize_ocr_text(alternative["text"])
            }) >= 2), None)
            box = normalize_bbox(source_left + left, source_top + top, right - left, bottom - top, page_width, page_height)
            # Retain visible-but-unread cells as explicit review work. Empty
            # OCR is not evidence that a printed table cell was blank.
            import numpy as np
            margin = min(3, max(1, int(min(right-left, bottom-top) * .12)))
            inner = image.crop((left+margin, top+margin, right-margin, bottom-margin)).convert("L")
            pixels_array = np.asarray(inner)
            background = float(np.percentile(pixels_array, 75)) if pixels_array.size else 0
            visible_ink = bool(pixels_array.size and np.count_nonzero(pixels_array < min(150, background-35)) >= max(6, pixels_array.size*.003))
            cells.append({"columnIndex": column_index, "text": accepted["text"] if accepted else "",
                "boundingBox": box, "ocrAlternatives": alternatives,
                "sourceInkPresent": visible_ink,
                "admissionBasis": "ocr_variant_agreement" if accepted else None,
                "confidence": accepted["confidence"] / 100 if accepted and accepted["confidence"] is not None else None})
        rows.append({"rowIndex": row_index, "cells": cells, "text": " ".join(cell["text"] for cell in cells if cell["text"]), "boundingBox": _row_bbox(cells)})
    result["rows"] = rows
    result["layoutText"] = "\n".join(row["text"] for row in rows)
    return result


def _structure_command(filename: Path) -> list[dict[str, Any]]:
    from PIL import Image
    from img2table.document import Image as TableImage

    with Image.open(filename) as image:
        if image.width * image.height > 16_000_000:
            raise ValueError("Table structure source exceeds pixel bound")
        width, height = image.size
    extracted = TableImage(filename, detect_rotation=False).extract_tables(
        ocr=None, implicit_rows=False, implicit_columns=False, borderless_tables=False, min_confidence=40, max_workers=1)
    if len(extracted) > 32:
        raise ValueError("Table structure count exceeds bound")
    structures = []
    total_cells = 0
    for table in extracted:
        rows = []
        for cells in table.content.values():
            row = []
            for cell in cells:
                pixels = [int(getattr(cell.bbox, key)) for key in ("x1", "y1", "x2", "y2")]
                if not (0 <= pixels[0] < pixels[2] <= width and 0 <= pixels[1] < pixels[3] <= height):
                    raise ValueError("Detected cell lies outside source crop")
                row.append(pixels)
                total_cells += 1
                if total_cells > 1024:
                    raise ValueError("Table cell count exceeds 1024 per source region")
            rows.append(row)
        structures.append({"engine": "img2table", "ocr": False, "rows": rows})
    return structures


def _table_confidence(rows: list[dict[str, Any]]) -> float | None:
    values: list[float] = []
    for row in rows:
        for cell in row.get("cells", []):
            confidence = cell.get("confidence") if isinstance(cell, dict) else None
            if isinstance(confidence, int | float) and not isinstance(confidence, bool):
                values.append(float(confidence))
    return sum(values) / len(values) if values else None


def _table_score(rows: list[dict[str, Any]]) -> int:
    text = "\n".join(_clean_text(row.get("text")) for row in rows)
    grade_count = len(GRADE_TOKEN_RE.findall(text))
    numbered_count = len(NUMBERED_LABEL_RE.findall(text))
    header_hits = _table_header_hit_count(text)
    populated_rows = sum(1 for row in rows if _clean_text(row.get("text")))
    multi_cell_rows = sum(1 for row in rows if len([cell for cell in row.get("cells", []) if _clean_text(cell.get("text"))]) >= 3)
    return grade_count * 2 + numbered_count + header_hits + min(populated_rows, 6) + min(multi_cell_rows, 6)


def rendered_table_is_plausible(rows: list[dict[str, Any]]) -> bool:
    plausible_rows = 0
    for row in rows:
        cells = row.get("cells") if isinstance(row.get("cells"), list) else []
        cell_texts = [_clean_text(cell.get("text")) for cell in cells if isinstance(cell, dict)]
        populated = [text for text in cell_texts if text]
        short_values = [text for text in populated if len(text) <= 80]
        header_hits = _table_header_hit_count(" ".join(short_values))
        has_grade = any(GRADE_TOKEN_RE.search(text) for text in short_values if len(text) <= 24)
        has_label = any(re.fullmatch(r"(?:\d{1,3}|[A-Z])[\).:-]?", text.strip()) for text in short_values)
        has_name_cell = any(len(re.findall(r"[^\W\d_]", text, re.UNICODE)) >= 3 for text in short_values)

        if len(short_values) >= 2 and len(set(short_values)) >= 2 and (header_hits or has_grade or (has_label and has_name_cell)):
            plausible_rows += 1

    return plausible_rows >= 2


def _table_rows(table: Any, *, width: int, height: int, rendered_image: Any | None = None) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    content = getattr(table, "content", None)
    if not hasattr(content, "values"):
        return rows

    for row_index, raw_row in enumerate(content.values()):
        cells: list[dict[str, Any]] = []
        column_count = len(raw_row)
        for column_index, raw_cell in enumerate(raw_row):
            text = _clean_text(getattr(raw_cell, "value", ""))
            bbox = _bbox_dict(getattr(raw_cell, "bbox", None), width=width, height=height)
            recovered = ""
            recovered_by = ""
            if not text and rendered_image is not None and _is_likely_grade_column(column_index, column_count):
                recovered, recovered_by = _recover_empty_grade_cell_text(rendered_image, bbox)
                text = recovered
            cell_payload: dict[str, Any] = {
                "columnIndex": column_index,
                "text": text,
                "boundingBox": bbox,
            }
            if recovered:
                cell_payload["recoveredText"] = recovered
                cell_payload["recoveredBy"] = recovered_by or "rendered-grade-cell-recovery"
            confidence = _cell_confidence(raw_cell)
            if confidence is not None:
                cell_payload["confidence"] = confidence
            cells.append(cell_payload)

        row_text = " ".join(cell["text"] for cell in cells if cell["text"])
        rows.append(
            {
                "rowIndex": row_index,
                "text": row_text,
                "boundingBox": _row_bbox(cells),
                "cells": cells,
            }
        )

    return rows


def _extract_orientation(image_path: Path, *, orientation_degrees: int) -> tuple[list[dict[str, Any]], list[str]]:
    from img2table.document import Image as TableImage
    from img2table.ocr import TesseractOCR
    from PIL import Image as PILImage

    warnings: list[str] = []
    with PILImage.open(image_path) as image:
        rendered = image.convert("RGB")
        if orientation_degrees:
            rendered = rendered.rotate(-orientation_degrees, expand=True)
        width, height = rendered.size

        with tempfile.TemporaryDirectory(prefix="rendered-table-") as temp_dir:
            rotated_path = Path(temp_dir) / "page.png"
            rendered.save(rotated_path)

            # Missing Portuguese data must be an explicit failure, never an
            # English-only retry with different evidence provenance.
            ocr = TesseractOCR(n_threads=1, lang="eng+por", psm=11)
            document = TableImage(rotated_path, detect_rotation=False)
            extracted = document.extract_tables(
                ocr=ocr, implicit_rows=False, implicit_columns=False,
                borderless_tables=False, min_confidence=40, max_workers=1,
            )

    tables: list[dict[str, Any]] = []
    for table_index, table in enumerate(extracted):
        rows = _table_rows(table, width=width, height=height, rendered_image=rendered)
        if not rendered_table_is_plausible(rows):
            continue
        score = _table_score(rows)
        if score < 2:
            continue

        table_key = f"{image_path.stem}-rot-{orientation_degrees}-table-{table_index}"
        confidence = _table_confidence(rows)
        payload: dict[str, Any] = {
            "kind": "rendered_table",
            "renderedTableKey": table_key,
            "extractor": EXTRACTOR_NAME,
            "extractorVersion": EXTRACTOR_VERSION,
            "orientationDegrees": orientation_degrees,
            "tableIndex": table_index,
            "coordinateSpace": "rendered_page_after_orientation",
            "boundingBox": _bbox_dict(getattr(table, "bbox", None), width=width, height=height),
            "rows": rows,
            "score": score,
            "warnings": [],
        }
        title = _clean_text(getattr(table, "title", ""))
        if title:
            payload["title"] = title
        if confidence is not None:
            payload["confidence"] = confidence
        tables.append(payload)

    return tables, warnings


def extract_rendered_tables(
    page: PageArtifact,
    *,
    max_rotations_per_page: int,
) -> dict[str, Any]:
    if not page.image_storage_path:
        return {
            "tables": [],
            "attempted": False,
            "warnings": ["Page has no rendered image path."],
            "extractor": EXTRACTOR_NAME,
            "extractorVersion": EXTRACTOR_VERSION,
        }

    image_path = Path(page.image_storage_path)
    if not image_path.exists():
        return {
            "tables": [],
            "attempted": False,
            "warnings": [f"Rendered page image does not exist: {image_path}"],
            "extractor": EXTRACTOR_NAME,
            "extractorVersion": EXTRACTOR_VERSION,
        }

    orientation_results: list[dict[str, Any]] = []
    rotations = ROTATIONS[: max(1, min(4, max_rotations_per_page))]
    for orientation_degrees in rotations:
        try:
            tables, warnings = _extract_orientation(image_path, orientation_degrees=orientation_degrees)
        except ImportError as error:
            return {
                "tables": [],
                "attempted": False,
                "warnings": [f"img2table is not installed: {error}"],
                "extractor": EXTRACTOR_NAME,
                "extractorVersion": EXTRACTOR_VERSION,
            }
        except Exception as error:  # pragma: no cover - depends on image/OCR runtime details
            tables = []
            warnings = [f"Rendered table extraction failed at {orientation_degrees} degrees: {error}"]

        orientation_results.append(
            {
                "orientationDegrees": orientation_degrees,
                "tables": tables,
                "score": sum(int(table.get("score") or 0) for table in tables),
                "rowCount": sum(len(table.get("rows", [])) for table in tables),
                "warnings": warnings,
            }
        )

    selected = max(
        orientation_results,
        key=lambda item: (int(item["score"]), int(item["rowCount"]), 1 if item["orientationDegrees"] == 0 else 0),
        default={"orientationDegrees": 0, "tables": [], "score": 0, "rowCount": 0, "warnings": []},
    )
    warnings = [warning for result in orientation_results for warning in result.get("warnings", []) if isinstance(warning, str)]
    return {
        "tables": selected.get("tables", []),
        "attempted": True,
        "selectedOrientationDegrees": selected.get("orientationDegrees", 0),
        "orientationScores": [
            {
                "orientationDegrees": result["orientationDegrees"],
                "score": result["score"],
                "rowCount": result["rowCount"],
                "tableCount": len(result["tables"]),
            }
            for result in orientation_results
        ],
        "warnings": warnings,
        "extractor": EXTRACTOR_NAME,
        "extractorVersion": EXTRACTOR_VERSION,
    }


def with_rendered_tables(page: PageArtifact, extraction: dict[str, Any]) -> PageArtifact:
    artifact = dict(page.artifact)
    existing_tables = artifact.get("tables") if isinstance(artifact.get("tables"), list) else []
    tables = extraction.get("tables") if isinstance(extraction.get("tables"), list) else []
    warnings = list(artifact.get("warnings") if isinstance(artifact.get("warnings"), list) else [])
    warnings.extend(warning for warning in extraction.get("warnings", []) if isinstance(warning, str))

    artifact["tables"] = [*existing_tables, *tables]
    artifact["renderedTableExtraction"] = {
        "attempted": bool(extraction.get("attempted")),
        "extractor": extraction.get("extractor") or EXTRACTOR_NAME,
        "extractorVersion": extraction.get("extractorVersion") or EXTRACTOR_VERSION,
        "selectedOrientationDegrees": extraction.get("selectedOrientationDegrees"),
        "orientationScores": extraction.get("orientationScores", []),
        "tableCount": len(tables),
    }
    if warnings:
        artifact["warnings"] = warnings

    confidence_values = [
        float(table["confidence"])
        for table in tables
        if isinstance(table.get("confidence"), int | float) and not isinstance(table.get("confidence"), bool)
    ]
    if confidence_values:
        artifact["renderedTableExtraction"]["confidence"] = sum(confidence_values) / len(confidence_values)

    return replace(page, artifact=artifact)


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] != "--structure":
        raise SystemExit("Use --structure SOURCE_PNG")
    print(json.dumps(_structure_command(Path(sys.argv[2]))))
