"""Lossless content-addressed source crops and immutable database bindings."""
from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Any, Mapping
from uuid import NAMESPACE_URL, uuid5

from .evidence import canonical_json, file_sha256, pixel_box

MAX_ASSET_PIXELS = 25_000_000
MAX_ASSET_BYTES = 64 * 1024 * 1024


def store_lossless_crop(image: Any, *, box: Mapping[str, float], storage_dir: Path) -> dict[str, Any]:
    pixels = pixel_box(dict(box), image.width, image.height)
    if (pixels[2] - pixels[0]) * (pixels[3] - pixels[1]) > MAX_ASSET_PIXELS:
        raise ValueError("Source asset exceeds 25 million pixels; select a smaller lossless crop")
    root = storage_dir / "source-assets"
    root.mkdir(parents=True, exist_ok=True)
    descriptor, scratch = tempfile.mkstemp(prefix=".crop-", suffix=".png", dir=root)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            image.crop(pixels).save(handle, format="PNG")
            handle.flush()
            os.fsync(handle.fileno())
        temporary = Path(scratch)
        if temporary.stat().st_size > MAX_ASSET_BYTES:
            raise ValueError("Lossless crop exceeds 64 MiB asset bound")
        digest = file_sha256(temporary)
        final = root / digest[:2] / f"{digest}.png"
        final.parent.mkdir(exist_ok=True)
        try:
            os.link(temporary, final)
        except FileExistsError:
            if file_sha256(final) != digest:
                raise ValueError("Immutable source asset hash mismatch")
        return {"sha256": digest, "storagePath": str(final), "mimeType": "image/png", "byteSize": temporary.stat().st_size,
                "width": pixels[2] - pixels[0], "height": pixels[3] - pixels[1], "orientationDegrees": 0,
                "sourceToCrop": [1, 0, -pixels[0], 0, 1, -pixels[1]], "sourcePixelBox": list(pixels)}
    finally:
        Path(scratch).unlink(missing_ok=True)


def persist_source_asset(db: Any, *, job: Any, source_page_id: str, crop: Mapping[str, Any], original_sha256: str, source_locator: Mapping[str, Any], asset_type: str = "source_picture") -> dict[str, Any]:
    from psycopg.types.json import Jsonb

    identity = {"run": job.run_id, "page": source_page_id, "sha256": crop["sha256"], "sourceToCrop": crop["sourceToCrop"]}
    asset_id = str(uuid5(NAMESPACE_URL, canonical_json(identity).decode()))
    evidence_id = str(uuid5(NAMESPACE_URL, asset_id + ":source-evidence:v1"))
    with db.connect() as conn:
        with conn.transaction():
            conn.execute(
                """INSERT INTO source_assets (id,source_document_id,source_page_id,asset_type,media_type,storage_path,metadata)
                   VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (id) DO NOTHING""",
                [asset_id, job.source_document_id, source_page_id, asset_type, crop["mimeType"], crop["storagePath"], Jsonb({"sha256": crop["sha256"], "sourceLocator": dict(source_locator)})],
            )
            conn.execute(
                """INSERT INTO source_asset_evidence (id,source_asset_id,ingestion_run_id,source_document_id,source_page_id,
                   sha256,original_sha256,byte_size,width,height,orientation_degrees,source_to_crop,source_locator)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (source_asset_id) DO NOTHING""",
                [evidence_id, asset_id, job.run_id, job.source_document_id, source_page_id, crop["sha256"], original_sha256,
                 crop["byteSize"], crop["width"], crop["height"], crop["orientationDegrees"], Jsonb(crop["sourceToCrop"]), Jsonb(dict(source_locator))],
            )
            row = conn.execute(
                """SELECT e.id FROM source_asset_evidence e JOIN source_assets a ON a.id=e.source_asset_id
                   WHERE a.id=%s AND a.source_document_id=%s AND a.source_page_id=%s AND a.storage_path=%s AND a.media_type=%s
                     AND e.sha256=%s AND e.original_sha256=%s AND e.byte_size=%s AND e.width=%s AND e.height=%s
                     AND e.orientation_degrees=%s AND e.source_to_crop=%s AND e.source_locator=%s""",
                [asset_id, job.source_document_id, source_page_id, crop["storagePath"], crop["mimeType"], crop["sha256"], original_sha256,
                 crop["byteSize"], crop["width"], crop["height"], crop["orientationDegrees"], Jsonb(crop["sourceToCrop"]), Jsonb(dict(source_locator))],
            ).fetchone()
            if row is None:
                raise ValueError("Immutable source asset differs on exact retry")
    return {"assetId": asset_id, "evidenceId": evidence_id, **crop, "originalSha256": original_sha256, "sourceLocator": dict(source_locator)}


def promote_page_assets(db: Any, *, job: Any, page: Any, storage_dir: Path) -> list[dict[str, Any]]:
    from PIL import Image

    if not page.image_storage_path or not page.source_page_id:
        return []
    source_path = Path(page.image_storage_path)
    if not source_path.resolve().is_relative_to(storage_dir.resolve()):
        raise ValueError("Source image is outside immutable storage")
    regions = page.artifact.get("imageRegions", [])
    if not isinstance(regions, list) or len(regions) > 250:
        raise ValueError("Source picture regions exceed bound")
    results = []
    original_sha256 = file_sha256(source_path)
    seen = set()
    with Image.open(source_path) as image:
        for region in regions:
            if not isinstance(region, dict) or not isinstance(region.get("boundingBox"), dict):
                continue
            box = region["boundingBox"]
            key = canonical_json(box)
            if key in seen:
                continue
            seen.add(key)
            crop = store_lossless_crop(image, box=box, storage_dir=storage_dir)
            locator = {"documentId": job.source_document_id, "sourcePageId": page.source_page_id,
                       "pageNumber": page.page_number, "boundingBox": box,
                       "sourceDocumentSha256": job.source_sha256, **page.artifact.get("source", {})}
            results.append(persist_source_asset(db, job=job, source_page_id=page.source_page_id, crop=crop,
                original_sha256=original_sha256, source_locator=locator))
    return results
