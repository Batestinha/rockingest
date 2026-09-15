"""Route reviewed OCR roles into bounded topo/map/place hypothesis artifacts."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from .evidence import file_sha256, validate_bbox
from .guidebook_observations import extract_text_attributes
from .map_extraction import decode_qr_codes, detect_map_features, parse_map_payload, parse_printed_coordinates
from .parser_version import DETERMINISTIC_PARSER_VERSION
from .topo_extraction import detect_topo, labels_from_regions


def _crop_relative_box(box: dict[str, Any], asset: dict[str, Any], page_width: int, page_height: int) -> dict[str, float] | None:
    source_box = validate_bbox(box)
    transform = asset["source_to_crop"]
    # Automatic assets currently use lossless translation-only crops. Reviewed
    # rotations are separate assets, and require their exact transform adapter.
    if transform[0] != 1 or transform[1] != 0 or transform[3] != 0 or transform[4] != 1:
        return None
    x = source_box["x"] * page_width + transform[2]
    y = source_box["y"] * page_height + transform[5]
    width = source_box["width"] * page_width
    height = source_box["height"] * page_height
    if x < 0 or y < 0 or x + width > asset["width"] or y + height > asset["height"]:
        return None
    return {"x": x / asset["width"], "y": y / asset["height"], "width": width / asset["width"], "height": height / asset["height"]}


def extract_visual_artifacts(db: Any, *, job: Any, source_page_id: str, storage_dir: Path) -> list[str]:
    from PIL import Image

    with db.connect() as conn:
        page = conn.execute("""SELECT p.*,a.payload AS adjudicated FROM source_pages p
            LEFT JOIN extraction_artifacts a ON a.source_page_id=p.id AND a.ingestion_run_id=p.ingestion_run_id
            AND a.artifact_type='ocr_adjudicated_page_v1' WHERE p.id=%s AND p.ingestion_run_id=%s
            AND (a.id IS NOT NULL OR p.artifact->>'mode'='http_ssr_dom')""", [source_page_id, job.run_id]).fetchone()
        if page is None:
            return []
        assets = conn.execute("""SELECT e.*,a.storage_path,a.asset_type FROM source_asset_evidence e
            JOIN source_assets a ON a.id=e.source_asset_id WHERE e.ingestion_run_id=%s AND e.source_page_id=%s ORDER BY e.id""", [job.run_id, source_page_id]).fetchall()
        flags = conn.execute("SELECT key,value_json FROM runtime_settings WHERE key IN ('extraction.automaticTopoDetectionEnabled','extraction.automaticMapDetectionEnabled')").fetchall()
        readings = conn.execute("""SELECT payload FROM extraction_artifacts WHERE ingestion_run_id=%s AND source_page_id=%s
            AND artifact_type='visual_readings_v1' ORDER BY created_at,id""", [job.run_id, source_page_id]).fetchall()
        completed = conn.execute("""SELECT id FROM extraction_artifacts WHERE ingestion_run_id=%s AND source_page_id=%s
            AND artifact_type='source_visual_workflow_v1' LIMIT 1""", [job.run_id, source_page_id]).fetchone()
        if completed:
            return []
    flags = {row["key"]: row["value_json"] is True for row in flags}
    artifact = page["adjudicated"]["artifact"] if page["adjudicated"] else page["artifact"]
    region_set = artifact.get("ocrRegionSet", {"regions":[]})
    visual_items = [item for row in readings for item in row["payload"].get("items", [])]
    label_regions = []
    for item in visual_items:
        if item["kind"] in {"topo_labels", "map_labels"}:
            for index, label in enumerate(item["labels"]):
                label_regions.append({"regionId": f"{item['id']}-{index}", "role": "topo_label" if item["kind"] == "topo_labels" else "map_label",
                    "admittedText": label["text"], "boundingBox": label["boundingBox"], "hypotheses": [],
                    "alternatives": label["alternatives"], "textProvenance": {**item["provenance"], "boundingBox": label["boundingBox"]}})
    written = []
    common = {"sourceDocumentId": job.source_document_id, "sourcePageId": source_page_id,
              "pageNumber": page["page_number"], "sourceSha256": job.source_sha256}
    for asset_row in assets:
        asset = dict(asset_row)
        if asset.get("asset_type")=="ocr_region" and asset["source_locator"].get("regionRole")!="qr_code":
            # These exact crops provide Asset Stamp dependencies for typed
            # readings. Their containing picture already owns line detection.
            continue
        path = Path(asset["storage_path"])
        if path.is_symlink() or not path.resolve().is_relative_to(storage_dir.resolve()) or file_sha256(path) != asset["sha256"]:
            raise ValueError("Visual extraction source asset is not immutable or has a changed digest")
        local_regions = []
        # Captured originals use their own raster pixels, not screenshot pixel
        # coordinates. Page labels must never be projected onto those assets.
        for region in [] if asset["source_locator"].get("pixelSource") == "captured_asset" else [*region_set["regions"], *label_regions]:
            observed_box = region.get("textProvenance", {}).get("boundingBox", region["boundingBox"])
            box = _crop_relative_box(observed_box, asset, page["width"], page["height"])
            if box:
                local_regions.append({**region, "boundingBox": box})
        local_set = {"regions": local_regions}
        payloads = []
        with Image.open(path) as image:
            if image.width != asset["width"] or image.height != asset["height"]:
                raise ValueError("Immutable source asset dimensions changed")
            qr_codes = decode_qr_codes(image)
            if qr_codes:
                payloads.append(("qr_observations_v1", {"schemaVersion": "qr_observations_v1", "items": qr_codes}))
            map_labels = labels_from_regions(local_set, role="map_label")
            is_map = bool(map_labels) or any(r["role"] == "coordinate_text" for r in local_regions)
            excluded = [r["boundingBox"] for r in local_regions if r["role"] in {"text", "table", "legend", "chart", "qr_code", "pictogram", "topo_label", "map_label"}]
            native_paths=[]
            if artifact.get("nativePdfObjects") and asset["source_locator"].get("pixelSource")!="captured_asset":
                from .pdf_objects import visible_native_paths
                native_paths=visible_native_paths(image,artifact["nativePdfObjects"],source_to_crop=asset["source_to_crop"],excluded_boxes=excluded)
            if asset.get("asset_type")=="ocr_region":
                pass
            elif is_map and flags.get("extraction.automaticMapDetectionEnabled", False):
                payloads.append(("access_map_hypothesis_v1", detect_map_features(image, asset_sha256=asset["sha256"], labels=map_labels,excluded_boxes=excluded,native_paths=native_paths)))
            elif not is_map and flags.get("extraction.automaticTopoDetectionEnabled", False):
                payloads.append(("topo_hypothesis_v1", detect_topo(image, asset_sha256=asset["sha256"], labels=labels_from_regions(local_set), excluded_boxes=excluded,native_paths=native_paths)))
        for kind, payload in payloads:
            artifact_id=db.write_extraction_artifact(job=job, source_page_id=source_page_id, artifact_type=kind,
                extractor_name="source-visual-workflow", extractor_version=DETERMINISTIC_PARSER_VERSION,
                payload={**payload, **common, "assetId": str(asset["source_asset_id"]), "assetSha256": asset["sha256"]})
            written.append(artifact_id)
            if kind=="qr_observations_v1":
                from .qr_requests import enqueue_qr_capture_requests
                enqueue_qr_capture_requests(db,artifact_id=artifact_id,job=job,source_page_id=source_page_id,payload=payload)
    # Typed coordinate and attribute text is kept outside ordinary route parsing.
    coordinates = []
    observations = [item for item in visual_items if item["kind"] in {"attribute", "pictogram", "rating", "chart"}]
    subject = str(artifact.get("subjectName") or "")
    for region in region_set["regions"]:
        text = str(region.get("admittedText") or "")
        if not text:
            continue
        if region["role"] == "coordinate_text":
            for line in text.splitlines():
                if "http" in line or line.startswith("geo:"):
                    coordinates.append({"regionId": region["regionId"], "boundingBox": region["boundingBox"], **parse_map_payload(line.strip())})
                else:
                    coordinates.append({"regionId": region["regionId"], "boundingBox": region["boundingBox"], **parse_printed_coordinates(line.strip())})
        if subject and region["role"] in {"text", "map_label", "legend"}:
            observations.extend(extract_text_attributes(text, subject_name=subject,
                provenance={"sourceDocumentId": job.source_document_id, "sourcePageId": source_page_id,
                            "cropSha256": region["cropSha256"], "boundingBox": region["boundingBox"],
                            "extractionVersion": DETERMINISTIC_PARSER_VERSION, "origin": "deterministic", "citationIds": []}))
    for kind, items in (("coordinate_observations_v1", coordinates), ("guidebook_observations_v1", observations),
                        ("legend_hypotheses_v1", [item for item in visual_items if item["kind"] == "legend"])):
        if items:
            written.append(db.write_extraction_artifact(job=job, source_page_id=source_page_id, artifact_type=kind,
                extractor_name="typed-source-observations", extractor_version=DETERMINISTIC_PARSER_VERSION,
                payload={"schemaVersion": kind, **common, "items": items}))
    written.append(db.write_extraction_artifact(job=job, source_page_id=source_page_id, artifact_type="source_visual_workflow_v1",
        extractor_name="source-visual-workflow", extractor_version=DETERMINISTIC_PARSER_VERSION,
        payload={"schemaVersion": "source_visual_workflow_v1", **common, "artifactIds": list(written), "flags": flags}))
    return written
