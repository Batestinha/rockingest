"""Import the audited Cabo capture through the native web snapshot lifecycle.

This command runs only inside the capture image with a read-only sealed-source
mount, its private database credential, and the immutable evidence volume.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import stat
import tempfile
import uuid
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .db import WebCaptureDatabase, _jsonb
from .models import CaptureResult, CapturedAsset, CapturedPage, CheckJob
from .storage import canonical_json_bytes

ROOT = Path("/run/sealed-sources")
STORAGE = Path("/var/lib/rockingest/evidence")
ORIGINAL_MANIFEST_SHA = "2068ace85502a4ba0bc5b0fcaf6e91a187cae518a01ee61b1662108684e993c4"
ORIGINAL_ARCHIVE_SHA = "2d116cedf3a6d2362d5be26292dffcb654b52f808759837024667ddbcb0592a2"
MANIFEST_SHA = "3e2e143669545fdb7ca42dd538f03a9415dd1764812ac4fae4d3704771f4fe8d"
ARCHIVE_SHA = "c6bfbf52a390c77c7a02fa37b37d62421e5eef33041d920e72c043afad1f53c3"
SHA = re.compile(r"^[0-9a-f]{64}$")


def _source_file(relative: str) -> Path:
    candidate = ROOT / relative
    if not candidate.resolve().is_relative_to(ROOT.resolve()):
        raise ValueError("sealed source escaped its read-only mount")
    metadata = candidate.lstat()
    if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
        raise ValueError("sealed source must be a direct regular file")
    return candidate


def _digest_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _reference_entries(value: Any) -> dict[str, int]:
    entries: dict[str, int] = {}

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            if "storagePath" in node:
                sha = node.get("sha256")
                size = node.get("sizeBytes")
                if not isinstance(sha, str) or not SHA.fullmatch(sha) or type(size) is not int or size < 0:
                    raise ValueError("invalid sealed blob identity")
                expected = f"blobs/sha256/{sha[:2]}/{sha}"
                if node["storagePath"] != expected or (expected in entries and entries[expected] != size):
                    raise ValueError("sealed blob path or size mismatch")
                entries[expected] = size
            for child in node.values():
                walk(child)
        elif isinstance(node, list):
            for child in node:
                walk(child)

    walk(value)
    return entries


def _publish_stream(source: Any, target: Path, sha: str, size: int) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(prefix=f".{sha}.", dir=target.parent)
    temporary = Path(name)
    try:
        digest = hashlib.sha256()
        copied = 0
        with os.fdopen(descriptor, "wb") as output:
            while chunk := source.read(1024 * 1024):
                copied += len(chunk)
                if copied > size:
                    raise ValueError("sealed blob exceeds recorded size")
                digest.update(chunk)
                output.write(chunk)
            output.flush()
            os.fsync(output.fileno())
        if copied != size or digest.hexdigest() != sha:
            raise ValueError("sealed blob differs from manifest")
        temporary.chmod(0o400)
        try:
            os.link(temporary, target)
        except FileExistsError:
            metadata = target.lstat()
            if not stat.S_ISREG(metadata.st_mode) or metadata.st_size != size or _digest_file(target) != sha:
                raise ValueError("immutable evidence path collision")
        else:
            directory = os.open(target.parent, os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
    finally:
        temporary.unlink(missing_ok=True)


def verify_and_stage() -> tuple[dict[str, Any], Path, Path]:
    original_manifest = _source_file(
        f"cabo-assets-complete-20260926/web-capture/manifests/sha256/{ORIGINAL_MANIFEST_SHA[:2]}/{ORIGINAL_MANIFEST_SHA}.json")
    original_archive = _source_file(
        f"cabo-assets-complete-20260926/web-capture/archives/sha256/{ORIGINAL_ARCHIVE_SHA[:2]}/{ORIGINAL_ARCHIVE_SHA}.zip")
    manifest_file = _source_file(
        f"cabo-assets-complete-visual-20260926/manifests/sha256/{MANIFEST_SHA[:2]}/{MANIFEST_SHA}.json")
    archive_file = _source_file(
        f"cabo-assets-complete-visual-20260926/archives/sha256/{ARCHIVE_SHA[:2]}/{ARCHIVE_SHA}.zip")
    for path, sha in ((original_manifest, ORIGINAL_MANIFEST_SHA), (original_archive, ORIGINAL_ARCHIVE_SHA),
                      (manifest_file, MANIFEST_SHA), (archive_file, ARCHIVE_SHA)):
        if _digest_file(path) != sha:
            raise ValueError("sealed source digest mismatch")
    original_bytes = original_manifest.read_bytes()
    manifest_bytes = manifest_file.read_bytes()
    original = json.loads(original_bytes)
    manifest = json.loads(manifest_bytes)
    if original_bytes != canonical_json_bytes(original) or manifest_bytes != canonical_json_bytes(manifest):
        raise ValueError("sealed manifest is not canonical")
    if manifest.get("derivedFrom") != {"archiveSha256": ORIGINAL_ARCHIVE_SHA,
        "manifestSha256": ORIGINAL_MANIFEST_SHA, "method": "offline-source-evidence-sheet-v1"}:
        raise ValueError("visual evidence is not bound to the original capture")
    parent = copy.deepcopy(manifest)
    parent.pop("derivedFrom")
    for page in parent.get("pages", []):
        page.pop("visualEvidence", None)
    if canonical_json_bytes(parent) != original_bytes or manifest.get("schemaVersion") != "web-capture-v1" \
            or manifest.get("status") != "completed" or manifest.get("warnings") \
            or len(manifest.get("pages", [])) != 121:
        raise ValueError("sealed capture or parent relationship is invalid")
    if len({page["pageKey"] for page in manifest["pages"]}) != 121:
        raise ValueError("sealed capture has repeated page keys")
    for page in manifest["pages"]:
        visual = page.get("visualEvidence")
        if not isinstance(visual, dict) or visual.get("kind") != "source_derived_evidence_sheet" \
                or visual.get("derivedFromRawHtmlSha256") != page["rawHtml"]["sha256"] \
                or not set(visual.get("derivedFromAssetSha256s", [])).issubset(
                    set(page.get("relevantAssetSha256s", []))):
            raise ValueError("page evidence is not bound to captured source bytes")
    entries = _reference_entries(manifest)
    with zipfile.ZipFile(original_archive) as archive:
        if archive.read("manifest.json") != original_bytes:
            raise ValueError("original archive manifest mismatch")
    with zipfile.ZipFile(archive_file) as archive:
        infos = archive.infolist()
        names = [info.filename for info in infos]
        if len(names) != len(set(names)) or set(names) != set(entries) | {"manifest.json"}:
            raise ValueError("sealed archive entries do not match the manifest")
        if archive.read("manifest.json") != manifest_bytes:
            raise ValueError("sealed archive manifest mismatch")
        for info in infos:
            if info.filename == "manifest.json":
                continue
            if info.is_dir() or info.file_size != entries[info.filename] or info.file_size > 128 * 1024 * 1024:
                raise ValueError("sealed archive contains an invalid blob")
            sha = Path(info.filename).name
            target = STORAGE / "web-capture" / info.filename
            with archive.open(info) as source:
                _publish_stream(source, target, sha, info.file_size)
    manifest_target = STORAGE / "web-capture/manifests/sha256" / MANIFEST_SHA[:2] / f"{MANIFEST_SHA}.json"
    with manifest_file.open("rb") as source:
        _publish_stream(source, manifest_target, MANIFEST_SHA, len(manifest_bytes))
    archive_target = STORAGE / "web-capture/archives/sha256" / ARCHIVE_SHA[:2] / f"{ARCHIVE_SHA}.zip"
    with archive_file.open("rb") as source:
        _publish_stream(source, archive_target, ARCHIVE_SHA, archive_file.stat().st_size)
    return manifest, manifest_target, archive_target


def _capture_result(manifest: dict[str, Any], manifest_path: Path, archive_path: Path) -> CaptureResult:
    root = STORAGE / "web-capture"
    pages: list[CapturedPage] = []
    for item in manifest["pages"]:
        assets = [CapturedAsset(kind=asset["kind"], url=asset["url"], final_url=asset["finalUrl"],
            media_type=asset["mediaType"], sha256=asset["sha256"],
            storage_path=root / asset["storagePath"], size_bytes=asset["sizeBytes"],
            response_headers={}, retrieval_method=asset.get("retrievalMethod", "direct"),
            source_status_code=asset.get("sourceStatusCode")) for asset in item.get("relevantAssets", [])]
        page = CapturedPage(requested_url=item["url"], normalized_url=item["normalizedUrl"],
            final_url=item["finalUrl"], canonical_url=item.get("canonicalUrl"), title=item.get("sourceTitle"),
            locale=item.get("locale"), hreflang=item.get("hreflang", []), http_status=item["statusCode"],
            media_type=item["contentType"], response_headers=item.get("responseHeaders", {}),
            raw_sha256=item["rawHtml"]["sha256"], raw_storage_path=root / item["rawHtml"]["storagePath"],
            raw_size_bytes=item["rawHtml"]["sizeBytes"], normalized_sha256=item["normalizedHtml"]["sha256"],
            normalized_storage_path=root / item["normalizedHtml"]["storagePath"],
            normalized_size_bytes=item["normalizedHtml"]["sizeBytes"],
            normalized_text=item.get("normalizedText", ""), text_blocks=item.get("textBlocks", []),
            tables=item.get("tables", []), next_links=item.get("links", {}).get("pages", []),
            asset_links=item.get("links", {}).get("assets", []), semantic_sha256=item["semanticSha256"],
            captured_at=datetime.fromisoformat(item["capturedAt"]), relevant_assets=assets,
            warnings=item.get("warnings", []), screenshot_sha256=item["visualEvidence"]["sha256"],
            screenshot_storage_path=root / item["visualEvidence"]["storagePath"])
        if page.page_key != item["pageKey"] or page.change_fingerprint_sha256 != item["changeFingerprintSha256"] \
                or page.relevant_asset_sha256s != item["relevantAssetSha256s"]:
            raise ValueError("sealed page identity differs from native capture identity")
        pages.append(page)
    return CaptureResult(source_url=manifest["sourceUrl"], canonical_url=manifest["canonicalUrl"],
        retrieved_at=datetime.fromisoformat(manifest["retrievedAt"]), pages=pages,
        discovery_artifacts=[], changes=manifest["changes"], snapshot_sha256=manifest["snapshotSha256"],
        semantic_sha256=manifest["semanticSha256"], status="completed", warnings=[], manifest=manifest,
        manifest_sha256=MANIFEST_SHA, manifest_storage_path=manifest_path,
        archive_sha256=ARCHIVE_SHA, archive_storage_path=archive_path)


def register(database: WebCaptureDatabase, result: CaptureResult) -> dict[str, str]:
    with database.connect() as connection:
        with connection.transaction():
            existing = connection.execute("""SELECT d.id::text AS document_id, s.id::text AS snapshot_id,
              s.manifest_sha256 FROM source_documents d JOIN web_snapshots s ON s.source_document_id=d.id
              WHERE d.sha256=%s""", [ARCHIVE_SHA]).fetchone()
            if existing:
                if existing["manifest_sha256"] != MANIFEST_SHA:
                    raise ValueError("existing snapshot has a different manifest")
                return {"snapshotId": existing["snapshot_id"], "sourceDocumentId": existing["document_id"],
                    "status": "already-imported"}
            source = connection.execute("""SELECT id::text,display_name,start_url,source_rights,monitoring_status
              FROM web_sources WHERE normalized_url=%s FOR UPDATE""", [result.source_url]).fetchone()
            if source is None:
                source = connection.execute("""INSERT INTO web_sources(display_name,start_url,normalized_url,
                  monitoring_status,source_rights,next_check_at) VALUES(%s,%s,%s,'paused','personal_use',NULL)
                  RETURNING id::text,display_name,start_url,source_rights,monitoring_status""",
                  ["Cabo da Roca sealed topo source", result.source_url, result.source_url]).fetchone()
            if source["monitoring_status"] == "archived":
                raise ValueError("cannot import into an archived source")
            source_id = source["id"]
            lease_token = str(uuid.uuid4())
            check = connection.execute("""INSERT INTO web_source_checks(web_source_id,trigger_kind,status,
              settings_snapshot_json,attempt_count,lease_token,lease_expires_at,heartbeat_at,started_at)
              VALUES(%s,'manual','processing',%s,1,%s,%s,%s,%s) RETURNING id::text""",
              [source_id, _jsonb({"importKind": "sealed_snapshot", "manifestSha256": MANIFEST_SHA}),
               lease_token, datetime.now(timezone.utc) + timedelta(hours=2),
               datetime.now(timezone.utc), datetime.now(timezone.utc)]).fetchone()
    job = CheckJob(check_id=check["id"], source_id=source_id, display_name=source["display_name"],
        start_url=source["start_url"], normalized_url=result.source_url, trigger_kind="manual",
        crawl_config={}, source_rights=source["source_rights"], check_interval_minutes=1440,
        lease_token=lease_token, attempt_count=1)
    try:
        return database.finalize_changed(job, result, None, queue_pdf_attachments=False)
    except Exception as error:
        database.fail_check(job, error)
        raise


def main() -> None:
    if os.getenv("DATABASE_URL", "") == "" or not ROOT.is_dir() or not STORAGE.is_dir():
        raise RuntimeError("sealed import requires private database, source mount, and evidence volume")
    manifest, manifest_path, archive_path = verify_and_stage()
    result = _capture_result(manifest, manifest_path, archive_path)
    receipt = register(WebCaptureDatabase(os.environ["DATABASE_URL"], storage_dir=STORAGE), result)
    print(json.dumps({"schemaVersion": "rockingest.sealed-snapshot-import.v1", "manifestSha256": MANIFEST_SHA,
        "archiveSha256": ARCHIVE_SHA, **receipt}, sort_keys=True))


if __name__ == "__main__":
    main()
