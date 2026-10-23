"""Region OCR, admission and Codex adjudication with immutable raw hypotheses."""
from __future__ import annotations

import hashlib
import importlib.metadata
import io
import re
import subprocess
import unicodedata
from pathlib import Path
from typing import Any, Callable, Mapping

from .evidence import (
    MAX_IMAGE_PIXELS, MAX_REGION_PIXELS, MAX_REGIONS, REGION_ROLES, bounded_text,
    content_id, file_sha256, finite_number, pixel_box, valid_sha256,
    validate_artifact_size, validate_bbox,
)

SCHEMA_VERSION = "ocr_region_set_v2"
CLASSIFIER_VERSION = "region-roles-v3"
MAX_WORDS = 4000
MAX_TEXT_CHARS = 24000
MAX_RETRIES = 2
BBOX_ROUNDING_TOLERANCE = 1e-8
OCR_TIMEOUT_SECONDS = 30
RECIPES: dict[str, dict[str, Any]] = {
    "deskew_gray_psm6": {"preprocessing": "deskew_gray", "psm": 6, "rotation": 0},
    "contrast_psm6": {"preprocessing": "contrast", "psm": 6, "rotation": 0},
    "adaptive_psm6": {"preprocessing": "adaptive", "psm": 6, "rotation": 0},
    "sparse_psm11": {"preprocessing": "contrast", "psm": 11, "rotation": 0},
    "label_psm7": {"preprocessing": "contrast", "psm": 7, "rotation": 0},
    "rotate90_psm6": {"preprocessing": "contrast", "psm": 6, "rotation": 90},
    "rotate270_psm6": {"preprocessing": "contrast", "psm": 6, "rotation": 270},
    "table_rules_gray_psm6": {"preprocessing": "rules_gray", "psm": 6, "rotation": 0, "ruleRemovalVersion": "table-rules-v1", "maxScale": 2},
    "table_rules_contrast_psm6": {"preprocessing": "rules_contrast", "psm": 6, "rotation": 0, "ruleRemovalVersion": "table-rules-v1", "maxScale": 2},
    "table_rules_adaptive_psm6": {"preprocessing": "rules_adaptive", "psm": 6, "rotation": 0, "ruleRemovalVersion": "table-rules-v1", "maxScale": 2},
}
ACTIONS = frozenset({"retain", "suppress", "retry_with_recipe", "select_hypothesis", "ai_transcription", "uncertain"})
TEXT_ROLES = frozenset({"text", "table"})
TYPED_TEXT_ROLES = frozenset({"topo_label", "map_label", "legend", "coordinate_text", "chart"})


def normalize_ocr_text(text: str) -> str:
    # Keep accents and punctuation for admission: agreement must preserve what
    # was printed. Identity normalization is a separate reconciliation concern.
    return " ".join(unicodedata.normalize("NFC", text).casefold().split())


def _has_visible_text(text: str) -> bool:
    visible = [c for c in text if not c.isspace()]
    return bool(visible) and sum(c.isalnum() for c in visible) / len(visible) >= 0.5


def engine_manifest(*, traineddata_dir: Path | None = None) -> dict[str, Any]:
    """Fail explicitly; never substitute OCR languages, engines or defaults."""
    import pytesseract
    from .model_provenance import qualified_model_manifest

    languages = set(pytesseract.get_languages(config=""))
    missing = {"eng", "por"} - languages
    if missing:
        raise RuntimeError("Required Tesseract language data unavailable: " + ", ".join(sorted(missing)))
    roots = [traineddata_dir] if traineddata_dir else [
        Path("/usr/share/tesseract-ocr/5/tessdata"), Path("/usr/share/tessdata"),
    ]
    hashes: dict[str, str] = {}
    for language in ("eng", "por"):
        path = next((root / f"{language}.traineddata" for root in roots if root and (root / f"{language}.traineddata").is_file()), None)
        if path is None:
            raise RuntimeError(f"Cannot attest Tesseract {language} trained-data bytes")
        hashes[language] = file_sha256(path)
    versions = {}
    for package in ("docling", "img2table", "pytesseract", "opencv-python", "opencv-contrib-python", "numpy", "Pillow", "pypdfium2"):
        try:
            versions[package] = importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError as error:
            raise RuntimeError(f"Required extraction engine unavailable: {package}") from error
    native = subprocess.run(["pdftotext", "-v"], capture_output=True, text=True, timeout=10, check=False)
    if native.returncode != 0:
        raise RuntimeError("Native PDF text extraction engine is unavailable")
    return {
        "tesseract": str(pytesseract.get_tesseract_version()), "packages": versions,
        "nativePdfText": (native.stderr or native.stdout).splitlines()[0],
        "languageDataSha256": hashes, "languages": ["eng", "por"],
        "settings": {"timeoutSeconds": OCR_TIMEOUT_SECONDS, "recipes": RECIPES, "threads": 1},
        "regionClassifierVersion": CLASSIFIER_VERSION,
        "doclingModels": qualified_model_manifest(),
        "doclingPdfBackend": "docling.backend.pypdfium2_backend.PyPdfiumDocumentBackend",
        "nativePdfTextInput": "lossless_selected_page_objects_v1",
        "nativePdfTextGranularity": "positioned_text_line",
    }


def classify_regions(artifact: Mapping[str, Any], image: Any = None) -> list[dict[str, Any]]:
    """Honor typed layout roles. Pictures and unknown pixels never imply prose."""
    regions: list[dict[str, Any]] = []
    explicit = artifact.get("regions")
    if isinstance(explicit, list) and explicit:
        for raw in explicit:
            if not isinstance(raw, dict):
                raise ValueError("layout regions must be objects")
            role = raw.get("role", "unknown")
            if role not in REGION_ROLES:
                raise ValueError("unknown region role")
            regions.append({**raw, "role": role, "boundingBox": validate_bbox(raw.get("boundingBox"))})
    else:
        for key, role in (("textBlocks", "text"), ("tables", "table"), ("imageRegions", "picture")):
            for raw in artifact.get(key, []) if isinstance(artifact.get(key), list) else []:
                if not isinstance(raw, dict) or not isinstance(raw.get("boundingBox"), dict):
                    continue
                regions.append({
                    "role": raw.get("role") if raw.get("role") in REGION_ROLES else role,
                    "boundingBox": validate_bbox(raw["boundingBox"]),
                    "layoutText": str(raw.get("text") or ""),
                    "rows": raw.get("rows") if role == "table" else None,
                    "headers": raw.get("headers") if role == "table" else None,
                })
    if not regions:
        regions = [{"role": "unknown", "boundingBox": {"x": 0, "y": 0, "width": 1, "height": 1}}]
    if len(regions) > MAX_REGIONS:
        raise ValueError(f"Page exceeds {MAX_REGIONS} classified regions; subdivide the page")
    seen = set()
    for region in regions:
        region.setdefault("regionId", content_id("region", {"role": region["role"], "boundingBox": region["boundingBox"]}))
        bounded_text(region["regionId"], "regionId", 200)
        if region["regionId"] in seen:
            raise ValueError("Duplicate region identity")
        seen.add(region["regionId"])
        region["classifierVersion"] = CLASSIFIER_VERSION
    return regions


def uncovered_text_regions(image: Any, regions: list[dict[str, Any]], picture_boxes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Conservative glyph-row layout support for sparse scans Docling misses.

    This classifies geometry before OCR. Text-shaped components inside an
    observed picture stay unknown until visual adjudication assigns a role.
    """
    import cv2
    import numpy as np

    ratio = min(1.0, 1600 / max(image.size))
    size = (max(1,round(image.width * ratio)),max(1,round(image.height * ratio)))
    gray = np.asarray(image.resize(size).convert("L"))
    _, binary = cv2.threshold(gray,0,255,cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    count, _, stats, _ = cv2.connectedComponentsWithStats(binary,connectivity=8)
    if count > 30000:
        return []
    glyphs = []
    for x,y,width,height,area in stats[1:]:
        if (5 <= height <= max(80,size[1]*.12) and 1 <= width <= height*1.7
                and .08 <= area / (width * height) <= .88):
            glyphs.append([int(x),int(y),int(width),int(height)])
    if len(glyphs) > 4096:
        return []
    lines: list[list[list[int]]] = []
    for glyph in sorted(glyphs,key=lambda item:(item[1]+item[3],item[0])):
        bottom = glyph[1]+glyph[3]
        line = next((line for line in reversed(lines[-40:]) if abs(float(np.median([item[1]+item[3] for item in line]))-bottom) <= glyph[3]*.22),None)
        if line is None:
            lines.append([glyph])
        else:
            line.append(glyph)
    output = []
    for line in lines:
        if len(line)<6:
            continue
        height = float(np.median([item[3] for item in line]))
        segments: list[list[list[int]]] = [[]]
        for glyph in sorted(line,key=lambda item:item[0]):
            if segments[-1] and glyph[0]-(segments[-1][-1][0]+segments[-1][-1][2]) > height*2.8:
                segments.append([])
            segments[-1].append(glyph)
        for segment in segments:
            if len(segment)<6 or float(np.std([item[3] for item in segment]))/height > .4:
                continue
            padding = max(3,height*.3)
            left = max(0,min(item[0] for item in segment)-padding)
            top = max(0,min(item[1] for item in segment)-padding)
            right = min(size[0],max(item[0]+item[2] for item in segment)+padding)
            bottom = min(size[1],max(item[1]+item[3] for item in segment)+padding)
            if right-left < (bottom-top)*2:
                continue
            box={"x":left/size[0],"y":top/size[1],"width":(right-left)/size[0],"height":(bottom-top)/size[1]}
            def covered(existing: dict[str, Any]) -> bool:
                overlap = max(0,min(box["x"]+box["width"],existing["x"]+existing["width"])-max(box["x"],existing["x"]))
                overlap *= max(0,min(box["y"]+box["height"],existing["y"]+existing["height"])-max(box["y"],existing["y"]))
                return overlap/(box["width"]*box["height"]) >= .55
            if any(covered(region["boundingBox"]) for region in regions if region["role"] in {"text","table"}):
                continue
            role = "unknown" if any(covered(picture) for picture in picture_boxes) else "text"
            output.append({"role":role,"boundingBox":box,"layoutText":"","layoutOrigin":"glyph_row_geometry",
                           "layoutConfidence":max(0.0,1-float(np.std([item[3] for item in segment]))/height)})
            if len(output)+len(regions)>MAX_REGIONS:
                raise ValueError("Sparse scan exceeds bounded region count; split the source page")
    return output


def native_aligned_text_rows(blocks: list[dict[str, Any]], regions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Recover separated table columns from native positions, before any OCR.

    Repeated grade columns and numbered source rows identify a table layout;
    they do not establish route identity or trust native text. Every combined
    row still passes the same independent pixel OCR admission afterwards.
    """
    import re
    from statistics import median

    if len(blocks) > 4096:
        raise ValueError("Native source text exceeds bounded layout input")
    grade = re.compile(r"^(?:[1-9][abcABC][+]?|V(?:[0-9]{1,2}|B)[+-]?|IV|VI{0,3}|proj[.]?)$",re.IGNORECASE)
    anchors = [block for block in blocks if grade.fullmatch(str(block.get("text") or "").strip())]
    columns: list[list[dict[str, Any]]] = []
    for block in sorted(anchors,key=lambda value:value["boundingBox"]["x"]):
        x=block["boundingBox"]["x"]
        column=next((column for column in columns if abs(median(item["boundingBox"]["x"] for item in column)-x)<=.015),None)
        if column is None:
            columns.append([block])
        else:
            column.append(block)
    output=[]
    for column in columns:
        if len(column)<3:
            continue
        column_x=median(item["boundingBox"]["x"] for item in column)
        column_right=max(item["boundingBox"]["x"]+item["boundingBox"]["width"] for item in column)
        row_height=median(item["boundingBox"]["height"] for item in column)
        top_center=min(item["boundingBox"]["y"]+item["boundingBox"]["height"]/2 for item in column)
        bottom_center=max(item["boundingBox"]["y"]+item["boundingBox"]["height"]/2 for item in column)
        # An unreadable grade must still have a complete source crop available
        # for adjudication. Repeated known column positions define that crop;
        # they do not supply a missing value or extend beyond the observed list.
        starts=[block for block in blocks if re.match(r"^\s*\d{1,3}(?:[.:]|\s+\D|$)",str(block.get("text") or ""))
            and .04<column_x-block["boundingBox"]["x"]<.5
            and top_center-row_height*.5 <= block["boundingBox"]["y"]+block["boundingBox"]["height"]/2 <= bottom_center+row_height*.5]
        recovered=[]
        seen_rows=set()
        for start in sorted(starts,key=lambda item:(item["boundingBox"]["y"],-item["boundingBox"]["x"])):
            a=start["boundingBox"]
            cy=a["y"]+a["height"]/2
            if any(abs(cy-seen)<=row_height*.35 for seen in seen_rows):
                continue
            same_row=[block for block in blocks if block["boundingBox"]["x"]<=column_x+.015 and
                abs(block["boundingBox"]["y"]+block["boundingBox"]["height"]/2-cy)<=max(a["height"],block["boundingBox"]["height"])*.35]
            selected=sorted([block for block in same_row if block["boundingBox"]["x"]>=a["x"]-.002],
                            key=lambda block:block["boundingBox"]["x"])
            text=" ".join(str(block["text"]).strip() for block in selected)
            name_parts=[str(block["text"]) for block in selected if block["boundingBox"]["x"]<column_x-.01]
            name_text=re.sub(r"^\s*\d{1,3}[.:]?\s*",""," ".join(name_parts))
            if len(re.findall(r"[^\W\d_]",name_text,re.UNICODE))<3 and not re.search(r"[?*∗]",name_text):
                continue
            seen_rows.add(cy)
            padding=min(.003,a["height"]*.12)
            left=max(0,min(block["boundingBox"]["x"] for block in selected)-padding)
            top=max(0,min(block["boundingBox"]["y"] for block in selected)-padding)
            right=min(1,max(column_right,max(block["boundingBox"]["x"]+block["boundingBox"]["width"] for block in selected))+padding)
            bottom=min(1,max(block["boundingBox"]["y"]+block["boundingBox"]["height"] for block in selected)+padding)
            box={"x":left,"y":top,"width":right-left,"height":bottom-top}
            picture=False
            for region in regions:
                if region["role"]!="picture":
                    continue
                b=region["boundingBox"]
                overlap=max(0,min(right,b["x"]+b["width"])-max(left,b["x"]))*max(0,min(bottom,b["y"]+b["height"])-max(top,b["y"]))
                if overlap/(box["width"]*box["height"])>.55:
                    picture=True
            recovered.append({"role":"text","boundingBox":box,"layoutText":text,"nativeRowText":text,
                "layoutOrigin":"source_native_aligned_columns","layoutRoleConflict":picture,"nativeComponents":selected})
        if len(recovered)>=3:
            output.extend(recovered)
    if len(output)>MAX_REGIONS:
        raise ValueError("Native table rows exceed bounded source region count")
    return output


def _valid_table(region: Mapping[str, Any]) -> bool:
    rows = region.get("rows")
    if not isinstance(rows, list) or len(rows) < 2:
        return False
    widths = [len(row.get("cells", [])) for row in rows if isinstance(row, dict)]
    return len(widths) == len(rows) and min(widths) >= 2 and len(set(widths)) == 1


def table_coverage_issues(region: Mapping[str, Any]) -> list[dict[str, Any]]:
    issues = []
    for row in region.get("rows", []) or []:
        for cell in row.get("cells", []):
            alternatives = {normalize_ocr_text(str(item.get("text") or ""))
                            for item in cell.get("ocrAlternatives", [])}
            visible = cell.get("sourceInkPresent") is True or any(alternatives)
            reason = ("visible_cell_without_admitted_text" if visible and not str(cell.get("text") or "").strip()
                      else "conflicting_cell_hypotheses" if len(alternatives) > 1 else None)
            if reason and isinstance(cell.get("boundingBox"), dict):
                issues.append({"rowIndex": row["rowIndex"], "columnIndex": cell["columnIndex"],
                               "boundingBox": cell["boundingBox"], "reason": reason})
    return issues


def admit_region(region: Mapping[str, Any]) -> dict[str, Any]:
    result = dict(region)
    hypotheses = region.get("hypotheses", [])
    if not isinstance(hypotheses, list):
        raise ValueError("OCR hypotheses must be an array")
    native = str(region.get("nativeText") or "")
    admitted_text = ""
    basis: str | None = None
    if region.get("role") in TEXT_ROLES | TYPED_TEXT_ROLES:
        usable = [h for h in hypotheses if isinstance(h, dict) and not h.get("rejectionReason") and _has_visible_text(str(h.get("text") or ""))]
        if native.strip() and any(normalize_ocr_text(str(h["text"])) == normalize_ocr_text(native) for h in usable):
            admitted_text, basis = native, "native_text_agreement"
        if not basis:
            for hypothesis in usable:
                matching = [h for h in usable if normalize_ocr_text(str(h["text"])) == normalize_ocr_text(str(hypothesis["text"]))]
                # A retry of the same recipe is not independent corroboration.
                if len({h.get("recipe") for h in matching}) >= 2:
                    admitted_text, basis = str(hypothesis["text"]), "ocr_variant_agreement"
                    break
            if not basis and region.get("role") == "table" and _valid_table(region):
                layout = str(region.get("layoutText") or "")
                if _has_visible_text(layout):
                    admitted_text, basis = layout, "valid_table_structure"
    result["admittedText"] = admitted_text
    result["admissionBasis"] = basis
    result["ordinaryProse"] = bool(admitted_text) and region.get("role") in TEXT_ROLES
    result["rejectionReason"] = None if admitted_text else (
        "non_text_role" if region.get("role") in {"picture", "unknown", "qr_code", "pictogram"} else "uncorroborated_text"
    )
    if region.get("role") == "table":
        result["tableCoverageIssues"] = table_coverage_issues(region)
    return result


def _prepare_image(image: Any, recipe: Mapping[str, Any]) -> tuple[Any, float]:
    import cv2
    import numpy as np
    from PIL import Image, ImageOps

    image = ImageOps.grayscale(image)
    if recipe["rotation"]:
        image = image.rotate(int(recipe["rotation"]), expand=True)
    pixels = np.asarray(image)
    angle = 0.0
    preprocessing=recipe["preprocessing"]
    if preprocessing.startswith("rules_"):
        _,ink=cv2.threshold(pixels,0,255,cv2.THRESH_BINARY_INV+cv2.THRESH_OTSU)
        horizontal=cv2.morphologyEx(ink,cv2.MORPH_OPEN,np.ones((1,max(40,image.width//4)),np.uint8))
        vertical=cv2.morphologyEx(ink,cv2.MORPH_OPEN,np.ones((max(40,image.height//4),1),np.uint8))
        horizontal_count=cv2.connectedComponents(horizontal)[0]-1
        vertical_count=cv2.connectedComponents(vertical)[0]-1
        rules=cv2.dilate(horizontal|vertical,np.ones((3,3),np.uint8))
        # A table grid needs both axes. Decorative underlines, letter stems,
        # and large solid chart bars do not qualify as removable cell rules.
        if 2<=horizontal_count<=64 and 2<=vertical_count<=64 and np.count_nonzero(rules)<=pixels.size*.15:
            pixels=pixels.copy()
            pixels[rules>0]=255
        preprocessing=preprocessing.removeprefix("rules_")
    if preprocessing == "deskew_gray":
        _, binary = cv2.threshold(pixels, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
        lines = cv2.HoughLinesP(binary, 1, np.pi / 1800, threshold=40, minLineLength=max(30, image.width // 4), maxLineGap=12)
        angles = []
        if lines is not None:
            for x1, y1, x2, y2 in np.asarray(lines).reshape(-1, 4)[:2000]:
                value = float(np.degrees(np.arctan2(y2 - y1, x2 - x1)))
                if abs(value) <= 12:
                    angles.append(value)
        if angles:
            angle = float(np.median(angles))
            matrix = cv2.getRotationMatrix2D((image.width / 2, image.height / 2), angle, 1)
            pixels = cv2.warpAffine(pixels, matrix, image.size, flags=cv2.INTER_LINEAR, borderValue=255)
    elif preprocessing == "contrast":
        pixels = cv2.createCLAHE(clipLimit=2, tileGridSize=(8, 8)).apply(pixels)
    elif preprocessing == "adaptive":
        pixels = cv2.adaptiveThreshold(pixels, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 11)
    scale=min(recipe.get("maxScale",1),(MAX_REGION_PIXELS/pixels.size)**.5)
    if scale>1:
        pixels=cv2.resize(pixels,(int(pixels.shape[1]*scale),int(pixels.shape[0]*scale)),interpolation=cv2.INTER_CUBIC)
    return Image.fromarray(pixels), angle


def run_recipe(image: Any, recipe_id: str) -> dict[str, Any]:
    import pytesseract

    if recipe_id not in RECIPES:
        raise ValueError("OCR recipe is not allowlisted")
    if image.width * image.height > MAX_REGION_PIXELS:
        raise ValueError("OCR region exceeds pixel bound")
    recipe = RECIPES[recipe_id]
    prepared, angle = _prepare_image(image, recipe)
    rejection_reason = None
    try:
        raw = pytesseract.image_to_data(
            prepared, lang="eng+por", config=f"--oem 1 --psm {recipe['psm']}",
            output_type=pytesseract.Output.DICT, timeout=OCR_TIMEOUT_SECONDS,
        )
    except RuntimeError as error:
        if str(error) != "Tesseract process timeout":
            raise
        # A bounded attempt that emitted no result is itself evidence. Keep it
        # available to adjudication and continue other allowlisted hypotheses.
        raw = {"text": []}
        rejection_reason = "ocr_timeout"
    words: list[dict[str, Any]] = []
    lines: dict[tuple[int, int, int], list[str]] = {}
    for index, value in enumerate(raw.get("text", [])):
        text = str(value).strip()
        if not text:
            continue
        confidence = float(raw["conf"][index])
        if confidence < 0:
            continue
        if not 0 <= confidence <= 100:
            raise ValueError("Tesseract returned invalid confidence")
        if len(words) >= MAX_WORDS:
            raise ValueError("OCR word output exceeds region bound")
        words.append({
            "text": text, "confidence": confidence,
            "pixelBox": [int(raw[key][index]) for key in ("left", "top", "width", "height")],
            "coordinateSpace": "recipe_image_pixels",
        })
        key = tuple(int(raw.get(key, [0] * len(raw["text"]))[index]) for key in ("block_num", "par_num", "line_num"))
        lines.setdefault(key, []).append(text)
    text = "\n".join(" ".join(line) for line in lines.values())
    if len(text) > MAX_TEXT_CHARS:
        raise ValueError("OCR text output exceeds region bound")
    confidence = sum(word["confidence"] * len(word["text"]) for word in words) / max(1, sum(len(word["text"]) for word in words)) if words else None
    result = {
        "recipe": recipe_id, "preprocessing": {**recipe, "deskewDegrees": angle,
            "scaleX":prepared.width/(image.height if recipe["rotation"] in {90,270} else image.width),
            "scaleY":prepared.height/(image.width if recipe["rotation"] in {90,270} else image.height)},
        "imageWidth": prepared.width, "imageHeight": prepared.height,
        "text": text, "words": words, "confidence": confidence,
        "rejectionReason": rejection_reason or ("empty_ocr" if not text else ("low_ocr_confidence" if confidence is not None and confidence < 35 else None)),
    }
    result["hypothesisId"] = content_id("ocr", result)
    return result


def extract_region_set(
    image: Any, artifact: Mapping[str, Any], *, manifest: Mapping[str, Any],
    native_blocks: list[dict[str, Any]] | None = None,
    recipe_runner: Callable[[Any, str], dict[str, Any]] = run_recipe,
) -> dict[str, Any]:
    if image.width * image.height > MAX_IMAGE_PIXELS:
        raise ValueError("Rendered page exceeds pixel bound")
    regions = classify_regions(artifact, image=image)
    outputs = []
    for region in regions:
        box = pixel_box(region["boundingBox"], image.width, image.height)
        if region["role"] in TEXT_ROLES | TYPED_TEXT_ROLES:
            # Layout boxes describe floating-point ink extents. Keep a two
            # source-pixel margin so an antialiased outside rule is not clipped
            # before cell geometry is measured. Text layout boxes may clip
            # ascenders/descenders by several pixels, particularly on OCR-added
            # PDF text layers. Give text a bounded context margin as well; the
            # original locator and expanded crop hash both survive.
            region["layoutBoundingBox"] = region["boundingBox"]
            margin=2 if region["role"]=="table" else max(2,min(12,round(min(image.size)*.007)))
            region["cropRecipe"]="source-text-context-v1" if region["role"]!="table" else "source-table-margin-v1"
            box = (max(0, box[0]-margin), max(0, box[1]-margin), min(image.width, box[2]+margin), min(image.height, box[3]+margin))
            region["boundingBox"] = {"x":box[0]/image.width,"y":box[1]/image.height,
                "width":(box[2]-box[0])/image.width,"height":(box[3]-box[1])/image.height}
        crop = image.crop(box)
        if crop.width * crop.height > MAX_REGION_PIXELS and region["role"] not in {"picture", "unknown"}:
            raise ValueError("Text region exceeds pixel bound; subdivide the region")
        buffer = io.BytesIO()
        crop.save(buffer, format="PNG")
        region["cropSha256"] = hashlib.sha256(buffer.getvalue()).hexdigest()
        region["sourcePixelBox"] = list(box)
        region["sourceToCrop"] = [1, 0, -box[0], 0, 1, -box[1]]
        native = []
        for block in native_blocks or []:
            b = validate_bbox(block["boundingBox"])
            center = (b["x"] + b["width"] / 2, b["y"] + b["height"] / 2)
            r = region["boundingBox"]
            if r["x"] <= center[0] <= r["x"] + r["width"] and r["y"] <= center[1] <= r["y"] + r["height"]:
                native.append(str(block.get("text") or ""))
        region["nativeText"] = region.get("nativeRowText") or "\n".join(native)
        region["hypotheses"] = []
        if region["role"] in TEXT_ROLES | TYPED_TEXT_ROLES:
            recipe_ids = ["deskew_gray_psm6", "contrast_psm6", "adaptive_psm6"]
            if region["role"] == "table":
                recipe_ids = ["table_rules_gray_psm6", "table_rules_contrast_psm6", "table_rules_adaptive_psm6"]
            if region["role"] in {"topo_label", "map_label"}:
                recipe_ids = ["label_psm7", "sparse_psm11", "adaptive_psm6"]
            region["hypotheses"] = [recipe_runner(crop, recipe) for recipe in recipe_ids]
            if region["role"] == "table" and not str(region.get("layoutText") or "").strip():
                from .rendered_tables import recover_region_table
                region = recover_region_table(crop, region, page_width=image.width, page_height=image.height)
        outputs.append(admit_region(region))
    result = {"schemaVersion": SCHEMA_VERSION, "engine": dict(manifest), "width": image.width, "height": image.height, "regions": outputs}
    validate_artifact_size(result)
    return result


def admitted_region_tables(regions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep cell text only when the admitted region corroborates those cells."""
    return [{"kind": "qualified_region_table", "renderedTableKey": region["regionId"], "boundingBox": region["boundingBox"],
             "rows": [row for row in region["rows"] if not any(cell.get("visualDisposition") == "uncertain" for cell in row.get("cells", []))],
             "headers": region.get("headers"),
             "text": region["admittedText"], "admissionBasis": region["admissionBasis"]}
        for region in regions if region.get("role") == "table" and region.get("ordinaryProse") and _valid_table(region)
        and normalize_ocr_text(str(region.get("layoutText") or "")) == normalize_ocr_text(region["admittedText"])]


def validate_action(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError("OCR action must be an object")
    action = value.get("action")
    if action not in ACTIONS:
        raise ValueError("Unsupported OCR action")
    allowed = {"action", "regionId", "reason", "cropSha256", "hypothesisId", "recipe", "text", "boundingBox", "role", "tableCells"}
    if set(value) - allowed:
        raise ValueError("Unknown OCR action fields")
    result = dict(value)
    bounded_text(result.get("regionId"), "regionId", 200)
    bounded_text(result.get("reason"), "reason", 2000)
    valid_sha256(result.get("cropSha256"))
    if action == "retry_with_recipe" and result.get("recipe") not in RECIPES:
        raise ValueError("Retry recipe is not allowlisted")
    if action == "select_hypothesis":
        bounded_text(result.get("hypothesisId"), "hypothesisId", 200)
    if action == "ai_transcription":
        bounded_text(result.get("text"), "transcription text", MAX_TEXT_CHARS)
        validate_bbox(result.get("boundingBox"))
        if result.get("role") not in TEXT_ROLES | TYPED_TEXT_ROLES:
            raise ValueError("Visual transcription needs a typed text role")
    if "tableCells" in result:
        cells = result["tableCells"]
        if action != "ai_transcription" or result.get("role") != "table" or not isinstance(cells, list) or not 1 <= len(cells) <= 4096:
            raise ValueError("Table cell transcription requires 1..4096 bounded visual table cells")
        seen = set()
        for cell in cells:
            if not isinstance(cell, dict) or set(cell) != {"rowIndex", "columnIndex", "boundingBox", "text", "disposition"}:
                raise ValueError("Table cell transcription has unknown or missing fields")
            for key in ("rowIndex", "columnIndex"):
                if isinstance(cell[key], bool) or not isinstance(cell[key], int) or not 0 <= cell[key] <= 4095:
                    raise ValueError("Table cell index exceeds bound")
            key = (cell["rowIndex"], cell["columnIndex"])
            if key in seen:
                raise ValueError("Duplicate table cell transcription")
            seen.add(key)
            validate_bbox(cell["boundingBox"])
            if cell["disposition"] not in {"transcribed", "blank", "uncertain"}:
                raise ValueError("Table cell disposition is invalid")
            bounded_text(cell["text"], "table cell text", 2000, empty=cell["disposition"] != "transcribed")
            if cell["disposition"] != "transcribed" and cell["text"]:
                raise ValueError("Blank or uncertain cell cannot invent text")
    return result


def apply_action(region: Mapping[str, Any], action: Mapping[str, Any], *, runtime_review_id: str, previous_retry_count: int = 0) -> dict[str, Any]:
    action = validate_action(dict(action))
    if action["regionId"] != region.get("regionId") or action["cropSha256"] != region.get("cropSha256"):
        raise ValueError("OCR action is bound to different immutable evidence")
    if not 0 <= previous_retry_count <= MAX_RETRIES:
        raise ValueError("Invalid OCR retry count")
    result = {**region, "adjudication": {**action, "runtimeReviewId": runtime_review_id}, "retryCount": previous_retry_count}
    kind = action["action"]
    coverage = region.get("tableCoverageIssues", [])
    if coverage and (kind in {"retain", "select_hypothesis"} or kind == "ai_transcription" and action.get("role") != "table"):
        raise ValueError("Incomplete table cell coverage requires bounded visual table transcription, retry or explicit uncertainty")
    if kind == "retry_with_recipe":
        if previous_retry_count >= MAX_RETRIES:
            raise ValueError("Targeted re-OCR exhausted its two-attempt limit")
        result.update({"retryCount": previous_retry_count + 1, "admittedText": "", "ordinaryProse": False, "admissionBasis": None, "rejectionReason": "retry_pending"})
    elif kind in {"suppress", "uncertain"}:
        result.update({"admittedText": "", "ordinaryProse": False, "admissionBasis": None, "rejectionReason": kind})
    elif kind == "select_hypothesis":
        selected = next((h for h in region.get("hypotheses", []) if h.get("hypothesisId") == action["hypothesisId"]), None)
        if selected is None:
            raise ValueError("Selected OCR hypothesis does not belong to the source region")
        if region.get("role") not in TEXT_ROLES | TYPED_TEXT_ROLES:
            raise ValueError("Use typed visual transcription to reclassify picture or unknown evidence")
        result.update({"admittedText": selected["text"], "ordinaryProse": region.get("role") in TEXT_ROLES, "admissionBasis": "codex_visual_corroboration", "rejectionReason": None})
    elif kind == "ai_transcription":
        bbox = validate_bbox(action["boundingBox"])
        original = validate_bbox(region["boundingBox"])
        if (bbox["x"] < original["x"] - BBOX_ROUNDING_TOLERANCE
                or bbox["y"] < original["y"] - BBOX_ROUNDING_TOLERANCE
                or bbox["x"] + bbox["width"] > original["x"] + original["width"] + BBOX_ROUNDING_TOLERANCE
                or bbox["y"] + bbox["height"] > original["y"] + original["height"] + BBOX_ROUNDING_TOLERANCE):
            raise ValueError("Visual transcription box is outside its evidence crop")
        # Decimal rendering of the same pixel box can differ by a few billionths.
        # Store the intersection so visual provenance never extends past the crop.
        if all(abs(bbox[key] - original[key]) <= BBOX_ROUNDING_TOLERANCE for key in bbox):
            bbox = original
        else:
            left = max(bbox["x"], original["x"])
            top = max(bbox["y"], original["y"])
            right = min(bbox["x"] + bbox["width"], original["x"] + original["width"])
            bottom = min(bbox["y"] + bbox["height"], original["y"] + original["height"])
            bbox = {"x": left, "y": top, "width": right - left, "height": bottom - top}
        observed = any(normalize_ocr_text(str(h.get("text", ""))) == normalize_ocr_text(action["text"]) for h in region.get("hypotheses", []))
        result.update({"role": action["role"], "admittedText": action["text"], "ordinaryProse": action["role"] in TEXT_ROLES, "admissionBasis": "codex_visual_corroboration", "rejectionReason": None, "textProvenance": {
            "origin": "codex_visual_transcription", "cropSha256": action["cropSha256"],
            "boundingBox": bbox, "runtimeReviewId": runtime_review_id, "observedInOcr": observed,
        }})
        if action["role"] == "table" and region.get("rows"):
            corrections = {(cell["rowIndex"], cell["columnIndex"]): cell for cell in action.get("tableCells", [])}
            required = {(cell["rowIndex"], cell["columnIndex"]) for cell in coverage}
            if not corrections or not required.issubset(corrections):
                raise ValueError("Visual table transcription must address every incomplete cell")
            rows = []
            known = set()
            for row in region["rows"]:
                cells = []
                for original_cell in row["cells"]:
                    cell = dict(original_cell)
                    key = (row["rowIndex"], cell["columnIndex"])
                    known.add(key)
                    if key in corrections:
                        correction = corrections[key]
                        original_box = validate_bbox(cell.get("boundingBox"))
                        if any(abs(original_box[key]-correction["boundingBox"][key]) > 1e-9 for key in original_box):
                            raise ValueError("Visual table cell must bind its exact immutable source box")
                        if original_box["x"] < bbox["x"] or original_box["y"] < bbox["y"] or original_box["x"]+original_box["width"] > bbox["x"]+bbox["width"]+1e-9 or original_box["y"]+original_box["height"] > bbox["y"]+bbox["height"]+1e-9:
                            raise ValueError("Visual table cell is outside the transcribed source box")
                        cell.update({"text": correction["text"], "visualDisposition": correction["disposition"],
                                     "admissionBasis": "codex_visual_corroboration", "textProvenance": {**result["textProvenance"], "boundingBox": original_box}})
                    cells.append(cell)
                rows.append({**row, "cells": cells, "text": " ".join(cell["text"] for cell in cells if cell["text"])})
            if set(corrections)-known:
                raise ValueError("Visual table transcription cannot add source cells")
            layout = "\n".join(row["text"] for row in rows)
            if normalize_ocr_text(layout) != normalize_ocr_text(action["text"]):
                raise ValueError("Visual table transcript must match its bound cell text")
            result.update({"rows": rows, "layoutText": layout, "admittedText": layout, "tableCoverageIssues": [],
                           "tableUnresolvedCells": [cell for cell in action["tableCells"] if cell["disposition"] == "uncertain"]})
    elif kind == "retain" and not region.get("admittedText"):
        # Retain means preserve a hypothesis, not override admission rules.
        result["rejectionReason"] = region.get("rejectionReason") or "uncorroborated_text"
    return result


def parser_gap_for_action(region: Mapping[str, Any], adjudicated: Mapping[str, Any]) -> dict[str, Any] | None:
    action = adjudicated.get("adjudication", {})
    if action.get("action") == "ai_transcription" and not adjudicated.get("textProvenance", {}).get("observedInOcr"):
        return {"component": "ocr_text", "findingType": "ocr_missed_text", "severity": "high", "evidenceText": adjudicated["admittedText"], "problem": "OCR missed visually confirmed source text", "suggestedRule": "Recover the recorded crop text while passing positive and negative held-out evidence", "sourceCropSha256": region["cropSha256"], "polarity": "positive", "targetRole": adjudicated["role"], "targetBoundingBox": adjudicated["textProvenance"]["boundingBox"]}
    if action.get("action") == "suppress" and any(h.get("text") for h in region.get("hypotheses", [])):
        return {"component": "ocr_region_classification", "findingType": "ocr_image_gibberish", "severity": "high", "evidenceText": "\n".join(str(h.get("text") or "") for h in region.get("hypotheses", [])), "problem": "Non-text image evidence produced dirty OCR", "suggestedRule": "Reject the recorded image gibberish while preserving positive text evidence", "sourceCropSha256": region["cropSha256"], "polarity": "negative"}
    return None
