"""Lossless content-addressed source crops and immutable database bindings."""
from __future__ import annotations

import os
import hashlib
import io
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Any, Mapping
from uuid import NAMESPACE_URL, uuid5

from .evidence import canonical_json, file_sha256, pixel_box
from .io_budget import EvidenceIoBudget, PacedEvidenceWriter
from .work_receipts import WorkReceipts
from .source_verification import source_file_identity, assert_source_file_identity

MAX_ASSET_PIXELS = 25_000_000
MAX_ASSET_BYTES = 64 * 1024 * 1024
MAX_CAPTURED_RASTER_PIXELS = 40_000_000
CAPTURED_TILE_EDGE = 3584


class AssetPromotionYield(Exception):
    """A durable image boundary allows this page to resume in another quantum."""

    def __init__(self, completed_assets: int) -> None:
        super().__init__("Source image promotion reached its work quantum")
        self.completed_assets = completed_assets


def captured_pixel_boxes(width: int, height: int) -> list[tuple[int, int, int, int]]:
    """Cover a captured raster with bounded, lossless source-coordinate tiles."""
    if width <= 0 or height <= 0:
        raise ValueError("Captured raster has invalid dimensions")
    if width * height > MAX_CAPTURED_RASTER_PIXELS:
        raise ValueError("Captured raster exceeds 40 million decode pixels; retain original and select a crop")
    if width * height <= MAX_ASSET_PIXELS:
        return [(0, 0, width, height)]
    return [
        (left, top, min(left + CAPTURED_TILE_EDGE, width), min(top + CAPTURED_TILE_EDGE, height))
        for top in range(0, height, CAPTURED_TILE_EDGE)
        for left in range(0, width, CAPTURED_TILE_EDGE)
    ]


def store_lossless_crop(image: Any, *, box: Mapping[str, float], storage_dir: Path,
                        io_budget: EvidenceIoBudget | None = None) -> dict[str, Any]:
    pixels = pixel_box(dict(box), image.width, image.height)
    return _store_lossless_pixel_crop(image, pixels=pixels, storage_dir=storage_dir, io_budget=io_budget)


def _store_lossless_pixel_crop(image: Any, *, pixels: Any, storage_dir: Path,
                             io_budget: EvidenceIoBudget | None = None) -> dict[str, Any]:
    if (not isinstance(pixels,(list,tuple)) or len(pixels)!=4
            or any(isinstance(value,bool) or not isinstance(value,int) for value in pixels)
            or not 0 <= pixels[0] < pixels[2] <= image.width
            or not 0 <= pixels[1] < pixels[3] <= image.height):
        raise ValueError("Source asset requires exact bounded integer source pixels")
    if (pixels[2] - pixels[0]) * (pixels[3] - pixels[1]) > MAX_ASSET_PIXELS:
        raise ValueError("Source asset exceeds 25 million pixels; select a smaller lossless crop")
    root = storage_dir / "source-assets"
    root.mkdir(parents=True, exist_ok=True)
    descriptor, scratch = tempfile.mkstemp(prefix=".crop-", suffix=".png", dir=root)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            image.crop(pixels).save(PacedEvidenceWriter(handle, io_budget) if io_budget else handle, format="PNG")
            handle.flush()
            os.fsync(handle.fileno())
        temporary = Path(scratch)
        if temporary.stat().st_size > MAX_ASSET_BYTES:
            raise ValueError("Lossless crop exceeds 64 MiB asset bound")
        digest = file_sha256(temporary, io_budget=io_budget)
        temporary.chmod(0o400)
        final = root / digest[:2] / f"{digest}.png"
        final.parent.mkdir(exist_ok=True)
        try:
            os.link(temporary, final)
        except FileExistsError:
            if final.is_symlink() or not final.is_file() or file_sha256(final, io_budget=io_budget) != digest:
                raise ValueError("Immutable source asset hash mismatch")
        directory_descriptor = os.open(final.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory_descriptor)
        finally:
            os.close(directory_descriptor)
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


def _reused_captured_crop(db: Any, *, job: Any, page_id: str, original_sha256: str,
                         source_locator: Mapping[str, Any], pixels: Any, storage_dir: Path,
                         io_budget: EvidenceIoBudget | None = None) -> dict[str, Any] | None:
    """Rehash an exact immutable promotion before reusing it after interruption.

    The caller still verifies the captured original bytes and raster dimensions.
    This avoids re-encoding and fsyncing crops already durably bound to this run.
    """
    from psycopg.types.json import Jsonb

    with db.connect() as conn:
        rows = conn.execute(
            """SELECT e.source_asset_id,e.id,e.sha256,e.byte_size,e.width,e.height,
                      e.orientation_degrees,e.source_to_crop,a.storage_path
               FROM source_asset_evidence e JOIN source_assets a ON a.id=e.source_asset_id
               WHERE e.ingestion_run_id=%s AND e.source_document_id=%s AND e.source_page_id=%s
                 AND a.source_document_id=e.source_document_id AND a.source_page_id=e.source_page_id
                 AND a.asset_type='captured_image' AND a.media_type='image/png'
                 AND e.original_sha256=%s AND e.source_locator=%s
                 AND a.metadata->>'sha256'=e.sha256 AND a.metadata->'sourceLocator'=e.source_locator""",
            [job.run_id, job.source_document_id, page_id, original_sha256, Jsonb(dict(source_locator))],
        ).fetchall()
    if not rows:
        return None
    if len(rows) != 1:
        raise ValueError("Immutable captured promotion has ambiguous evidence")
    row = rows[0]
    asset_id, evidence_id, digest, byte_size, width, height, orientation, matrix, storage_path = (
        row[field] for field in ('source_asset_id','id','sha256','byte_size','width','height',
                                 'orientation_degrees','source_to_crop','storage_path'))
    expected_matrix = [1, 0, -pixels[0], 0, 1, -pixels[1]]
    if (not isinstance(digest, str) or len(digest) != 64 or any(c not in '0123456789abcdef' for c in digest)
            or not 0 < byte_size <= MAX_ASSET_BYTES
            or (width, height) != (pixels[2] - pixels[0], pixels[3] - pixels[1])
            or orientation != 0 or matrix != expected_matrix):
        raise ValueError("Immutable captured promotion differs on exact retry")
    identity = {"run": job.run_id, "page": page_id, "sha256": digest, "sourceToCrop": expected_matrix}
    expected_asset_id = str(uuid5(NAMESPACE_URL, canonical_json(identity).decode()))
    if str(asset_id) != expected_asset_id or str(evidence_id) != str(uuid5(NAMESPACE_URL, expected_asset_id + ':source-evidence:v1')):
        raise ValueError("Immutable captured promotion identity changed")
    expected_path = storage_dir / 'source-assets' / digest[:2] / f'{digest}.png'
    path = Path(storage_path)
    if (path != expected_path or path.is_symlink() or not path.is_file()
            or not path.resolve().is_relative_to(storage_dir.resolve())
            or path.stat().st_size != byte_size or path.stat().st_mode & 0o222):
        raise ValueError("Immutable captured promotion bytes are unavailable")
    hasher = hashlib.sha256()
    with path.open('rb') as source:
        while chunk := source.read(1024 * 1024):
            hasher.update(chunk)
            if io_budget:
                io_budget.account(len(chunk))
    if hasher.hexdigest() != digest:
        raise ValueError("Immutable captured promotion hash mismatch")
    return {"assetId": expected_asset_id, "evidenceId": str(evidence_id), "sha256": digest,
            "storagePath": str(path), "mimeType": 'image/png', "byteSize": byte_size,
            "width": width, "height": height, "orientationDegrees": 0,
            "sourceToCrop": expected_matrix, "sourcePixelBox": list(pixels),
            "originalSha256": original_sha256, "sourceLocator": dict(source_locator)}


def promote_page_assets(db: Any, *, job: Any, page: Any, storage_dir: Path,
                        io_budget: EvidenceIoBudget | None = None,
                        deadline: float | None = None,
                        receipts: WorkReceipts | None = None) -> list[dict[str, Any]]:
    from PIL import Image

    if not page.source_page_id:
        return []
    results = promote_captured_assets(db, job=job, page=page, storage_dir=storage_dir,
                                     io_budget=io_budget, deadline=deadline, receipts=receipts)
    if not page.image_storage_path:
        return results
    source_path = Path(page.image_storage_path)
    if source_path.is_symlink() or source_path.resolve()!=source_path.absolute() or not source_path.resolve().is_relative_to(storage_dir.resolve()):
        raise ValueError("Source image is outside immutable storage")
    regions = page.artifact.get("imageRegions", [])
    if not isinstance(regions, list) or len(regions) > 250:
        raise ValueError("Source picture regions exceed bound")
    ocr_regions=page.artifact.get("ocrRegionSet",{}).get("regions",[])
    if not isinstance(ocr_regions,list) or len(ocr_regions)>256:
        raise ValueError("Source OCR regions exceed bound")
    original_sha256 = file_sha256(source_path, io_budget=io_budget)
    seen = set()
    with Image.open(source_path) as image:
        if image.width*image.height>40_000_000:
            raise ValueError("Rendered source image exceeds bounded decode pixels")
        for region in regions:
            if not isinstance(region, dict) or not isinstance(region.get("boundingBox"), dict):
                continue
            box = region["boundingBox"]
            key = canonical_json(box)
            if key in seen:
                continue
            seen.add(key)
            crop = store_lossless_crop(image, box=box, storage_dir=storage_dir, io_budget=io_budget)
            if any(existing["sha256"] == crop["sha256"] and existing["sourceToCrop"] == crop["sourceToCrop"] for existing in results):
                continue
            locator = {"documentId": job.source_document_id, "sourcePageId": page.source_page_id,
                       "pageNumber": page.page_number, "boundingBox": box,
                       "sourceDocumentSha256": job.source_sha256, **page.artifact.get("source", {})}
            results.append(persist_source_asset(db, job=job, source_page_id=page.source_page_id, crop=crop,
                original_sha256=original_sha256, source_locator=locator))
        for region in ocr_regions:
            if not isinstance(region,dict) or not isinstance(region.get("boundingBox"),dict):
                raise ValueError("Source OCR asset lost its immutable region binding")
            pixels=region.get("sourcePixelBox")
            crop=_store_lossless_pixel_crop(image,pixels=pixels,storage_dir=storage_dir,io_budget=io_budget)
            if crop["sha256"]!=region.get("cropSha256") or crop["sourceToCrop"]!=region.get("sourceToCrop"):
                raise ValueError("Source OCR crop digest or pixel transform differs from immutable OCR evidence")
            if any(existing["sha256"]==crop["sha256"] and existing["sourceToCrop"]==crop["sourceToCrop"] for existing in results):
                continue
            box={"x":pixels[0]/image.width,"y":pixels[1]/image.height,
                 "width":(pixels[2]-pixels[0])/image.width,"height":(pixels[3]-pixels[1])/image.height}
            observed=region["boundingBox"]
            coordinates=[observed.get("x",float("inf"))*image.width,observed.get("y",float("inf"))*image.height,
                (observed.get("x",0)+observed.get("width",float("inf")))*image.width,
                (observed.get("y",0)+observed.get("height",float("inf")))*image.height]
            padding=[coordinates[0]-pixels[0],coordinates[1]-pixels[1],pixels[2]-coordinates[2],pixels[3]-coordinates[3]]
            if any(not -1e-6<=value<=1+1e-6 for value in padding):
                raise ValueError("Source OCR region locator differs from its exact pixel crop")
            locator={**page.artifact.get("source",{}),"documentId":job.source_document_id,"sourcePageId":page.source_page_id,
                "pageNumber":page.page_number,"boundingBox":box,"sourceDocumentSha256":job.source_sha256,
                "pixelSource":"ocr_region","ocrRegionId":region["regionId"],"ocrCropSha256":crop["sha256"],
                "ocrBoundingBox":observed,"regionRole":region["role"]}
            results.append(persist_source_asset(db,job=job,source_page_id=page.source_page_id,crop=crop,
                original_sha256=original_sha256,source_locator=locator,asset_type="ocr_region"))
    return results


def promote_captured_assets(db: Any, *, job: Any, page: Any, storage_dir: Path,
                           io_budget: EvidenceIoBudget | None = None,
                           deadline: float | None = None,
                           receipts: WorkReceipts | None = None) -> list[dict[str, Any]]:
    """Promote verified captured image bytes without refetching a live URL."""
    from PIL import Image
    from .parsers import WEB_SNAPSHOT_MEDIA_TYPE, _safe_zip_entry_name

    if job.media_type != WEB_SNAPSHOT_MEDIA_TYPE:
        return []
    regions = page.artifact.get("imageRegions", [])
    if not isinstance(regions, list) or sum(
        isinstance(region, dict) and bool(region.get("archiveStoragePath"))
        for region in regions
    ) > 250:
        raise ValueError("Captured source assets exceed the per-page bound")
    archive_path = Path(job.storage_path)
    if archive_path.is_symlink() or not archive_path.resolve().is_relative_to(storage_dir.resolve()):
        raise ValueError("Captured source archive is outside immutable storage")
    archive_identity = source_file_identity(archive_path)
    results, seen = [], set()
    with zipfile.ZipFile(archive_path) as archive:
        for region in regions:
            if not isinstance(region, dict) or not region.get("archiveStoragePath"):
                continue
            entry = _safe_zip_entry_name(region["archiveStoragePath"])
            digest = region.get("sha256")
            if entry in seen:
                continue
            seen.add(entry)
            if not isinstance(digest, str) or entry != f"blobs/sha256/{digest[:2]}/{digest}":
                raise ValueError("Captured source asset lost its content-addressed identity")
            info = archive.getinfo(entry)
            media_type = str(region.get("mediaType") or "")
            if media_type and media_type not in {"image/jpeg", "image/png", "image/webp", "image/gif"}:
                continue
            if info.file_size > MAX_ASSET_BYTES:
                raise ValueError("Captured raster exceeds bounded decoding bytes; retain original and select a crop")
            receipt_key = {'page': page.source_page_id, 'region': region, 'source': page.artifact.get('source', {})}
            saved = receipts.read('captured_asset_promoted', receipt_key) if receipts is not None else None
            if saved and saved.get('archiveIdentity') == archive_identity:
                assert_source_file_identity(archive_path, archive_identity)
                assets = saved.get('assets', [])
                identities = saved.get('fileIdentities', [])
                if assets and len(assets) == len(identities) and saved.get('complete') is True:
                    unchanged = True
                    for asset, identity in zip(assets, identities):
                        target = Path(asset['storagePath'])
                        expected = storage_dir / 'source-assets' / asset['sha256'][:2] / (asset['sha256'] + '.png')
                        if (target != expected or target.resolve() != target.absolute()
                                or not target.resolve().is_relative_to(storage_dir.resolve())):
                            raise ValueError('Immutable captured promotion path changed')
                        if source_file_identity(target) != identity or identity['mode'] & 0o222:
                            unchanged = False
                            break
                    if unchanged:
                        results.extend(assets)
                        continue
            # Never extract a caller-selected path. Only verified bytes are
            # decoded; the captured original remains intact in the archive.
            if io_budget:
                chunks: list[bytes] = []
                with archive.open(info) as source:
                    while chunk := source.read(1024 * 1024):
                        chunks.append(chunk)
                        io_budget.account(len(chunk))
                data = b''.join(chunks)
            else:
                data = archive.read(info)
            if hashlib.sha256(data).hexdigest() != digest:
                raise ValueError("Captured asset digest changed")
            with Image.open(io.BytesIO(data)) as image:
                if getattr(image, "n_frames", 1) != 1:
                    raise ValueError("Captured animated image requires a reviewed single-frame asset")
                boxes = captured_pixel_boxes(image.width, image.height)
                region_results = []
                for tile_index, pixels in enumerate(boxes):
                    locator = {**page.artifact.get("source", {}), "documentId":job.source_document_id,
                        "sourcePageId":page.source_page_id, "pageNumber":page.page_number, "pixelSource":"captured_asset",
                        "archiveStoragePath":entry, "originalAssetSha256":digest, "sourceDocumentSha256":job.source_sha256}
                    if len(boxes) > 1:
                        locator.update({"sourcePixelBox":list(pixels), "sourceDimensions":[image.width,image.height],
                                        "tileIndex":tile_index,"tileCount":len(boxes)})
                    for field in ("sourceUrl","finalUrl","domPath","cssSelector","alt","title"):
                        if field in region:
                            locator["asset" + field[0].upper() + field[1:]] = region[field]
                    retained = _reused_captured_crop(db, job=job, page_id=page.source_page_id,
                        original_sha256=digest, source_locator=locator, pixels=pixels,
                        storage_dir=storage_dir, io_budget=io_budget)
                    if retained is not None:
                        results.append(retained)
                        region_results.append(retained)
                        continue
                    crop = _store_lossless_pixel_crop(image, pixels=pixels, storage_dir=storage_dir, io_budget=io_budget)
                    promoted = persist_source_asset(db, job=job, source_page_id=page.source_page_id, crop=crop,
                        original_sha256=digest, source_locator=locator, asset_type="captured_image")
                    results.append(promoted)
                    region_results.append(promoted)
                    if receipts is not None:
                        assert_source_file_identity(archive_path, archive_identity)
                        receipts.write('captured_asset_promoted', receipt_key, {
                            'archiveIdentity': archive_identity, 'complete': len(region_results) == len(boxes),
                            'assets': region_results,
                            'fileIdentities': [source_file_identity(Path(asset['storagePath'])) for asset in region_results]})
                    # Yield only after newly persisted evidence. Reused assets
                    # still receive their exact byte/identity checks, but must
                    # not consume every retry without reaching new work.
                    if deadline is not None and time.monotonic() >= deadline:
                        raise AssetPromotionYield(len(results))
                # Upgrade older byte-verified promotions to a durable receipt.
                if receipts is not None:
                    assert_source_file_identity(archive_path, archive_identity)
                    receipts.write('captured_asset_promoted', receipt_key, {
                        'archiveIdentity': archive_identity, 'complete': True, 'assets': region_results,
                        'fileIdentities': [source_file_identity(Path(asset['storagePath'])) for asset in region_results]})
    return results
