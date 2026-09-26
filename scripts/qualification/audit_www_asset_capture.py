"""Audit an immutable Cabo recrawl against its bytes and the frozen row inventory.

Run in the web-capture image. This reports differences; it never rewrites a
capture or treats a changed live page as the earlier frozen source.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections import Counter
from pathlib import Path
from urllib.parse import unquote, urlsplit
from zipfile import ZipFile

from climbing_web_capture.html_extract import extract_html


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _file_digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _text(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


def _image_key(url: str) -> str:
    parsed = urlsplit(url)
    if parsed.hostname == "static.wixstatic.com" and parsed.path.startswith("/media/"):
        return "wix-media:" + parsed.path.split("/", 3)[2]
    return url


def _compare_url(url: str) -> str:
    # The qualification crawler starts at the apex, which redirects to www;
    # the independent historical inventory spells that identity as bare www.
    if url == "https://cabodaroca.pt/":
        return "https://www.cabodaroca.pt"
    return unquote(url)


def _rows(tables: list[dict]) -> list[tuple[tuple[str, str], ...]]:
    rows = []
    for table in tables:
        headers = table["headers"]
        for row in table["rows"]:
            if any(cell.get("header") for cell in row["cells"]):
                continue
            rows.append(tuple((header, _text(cell["text"]))
                              for header, cell in zip(headers, row["cells"], strict=True)))
    return rows


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--blob-root", type=Path, required=True)
    parser.add_argument("--reference-inventory", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    manifest_bytes = args.manifest.read_bytes()
    manifest = json.loads(manifest_bytes)
    reference = json.loads(args.reference_inventory.read_text(encoding="utf-8"))
    expected_by_url = {_compare_url(page["url"]): page for page in reference["pages"]}
    differences: list[dict[str, object]] = []
    current_urls: set[str] = set()
    asset_urls: set[str] = set()
    asset_hashes: set[str] = set()
    fallback_assets: dict[str, dict[str, object]] = {}
    linked_image_urls: set[str] = set()
    linked_document_urls: set[str] = set()
    relevant_image_pages = 0
    row_count = 0
    missing_assets_by_page = []
    missing_required_by_page = []
    checked_entries: set[str] = set()

    def verify(entry: dict, archive: ZipFile, *, need_content: bool = False) -> bytes:
        sha = entry["sha256"]
        path = entry["storagePath"]
        if path != f"blobs/sha256/{sha[:2]}/{sha}":
            raise ValueError(f"Capture entry has an invalid content address: {path}")
        blob = args.blob_root / sha[:2] / sha
        if path in checked_entries:
            return blob.read_bytes() if need_content else b""
        data = blob.read_bytes()
        if _digest(data) != sha or len(data) != entry["sizeBytes"]:
            raise ValueError(f"Captured blob differs from its manifest entry: {path}")
        if archive.read(path) != data:
            raise ValueError(f"Archive entry differs from captured blob: {path}")
        checked_entries.add(path)
        return data

    with ZipFile(args.archive) as archive:
        archived_manifest = archive.read("manifest.json")
        if archived_manifest != manifest_bytes:
            raise ValueError("Archive manifest differs from immutable manifest")
        for item in manifest.get("discoveryArtifacts", []):
            verify(item, archive)
        for page in manifest["pages"]:
            page_url = page["normalizedUrl"]
            comparison_url = _compare_url(page_url)
            if comparison_url in current_urls:
                differences.append({"url": page_url, "kind": "duplicate_page"})
            current_urls.add(comparison_url)
            raw = verify(page["rawHtml"], archive, need_content=True)
            verify(page["normalizedHtml"], archive)
            extracted = extract_html(raw, page_url)
            expected = expected_by_url.get(comparison_url)
            actual_rows = _rows(extracted.tables)
            row_count += len(actual_rows)
            if expected is None:
                differences.append({"url": page_url, "kind": "new_page"})
            else:
                expected_rows = [tuple((key, _text(value)) for key, value in row["fields"].items())
                                 for table in expected["tables"] for row in table["rows"]]
                if Counter(actual_rows) != Counter(expected_rows):
                    differences.append({"url": page_url, "kind": "route_rows_changed",
                                        "expected": len(expected_rows), "actual": len(actual_rows)})
                expected_headings = [_text(value) for value in expected["headings"]]
                actual_headings = [_text(block["text"]) for block in extracted.text_blocks
                                   if block.get("tag") in {"h1", "h2", "h3", "h4", "h5", "h6"}]
                if not all(heading in actual_headings for heading in expected_headings):
                    differences.append({"url": page_url, "kind": "headings_changed"})
            captured = {asset["url"] for asset in page.get("relevantAssets", [])}
            links = page.get("links", {}).get("assets", [])
            image_links = {item["url"] for item in links if item["kind"] == "image"}
            document_links = {item["url"] for item in links if item["kind"] == "document"}
            linked_image_urls.update(image_links)
            linked_document_urls.update(document_links)
            missing = sorted((image_links | document_links) - captured)
            if missing:
                missing_assets_by_page.append({"url": page_url, "count": len(missing),
                                               "sample": missing[:5]})
            required_docs = {url for url in document_links if (urlsplit(url).hostname or "").endswith(
                ("cabodaroca.pt", "usrfiles.com"))}
            captured_image_keys = {_image_key(asset["url"]) for asset in page.get("relevantAssets", [])
                                   if asset["kind"] == "image"}
            required_missing = sorted(
                [url for url in image_links if _image_key(url) not in captured_image_keys] +
                list(required_docs - captured))
            if required_missing:
                missing_required_by_page.append({"url": page_url, "count": len(required_missing),
                                                 "sample": required_missing[:5]})
            if any(asset["kind"] == "image" for asset in page.get("relevantAssets", [])):
                relevant_image_pages += 1
            for asset in page.get("relevantAssets", []):
                verify(asset, archive)
                if asset.get("retrievalMethod") == "wix_original_media_fallback_v1":
                    if (asset.get("sourceStatusCode") != 400 or
                        _image_key(asset["url"]) != _image_key(asset["finalUrl"]) or
                        not asset["finalUrl"].startswith("https://static.wixstatic.com/media/")):
                        raise ValueError("Wix original fallback lacks exact media-object provenance")
                    fallback_assets[asset["url"]] = {"sourceUrl": asset["url"],
                                                      "retrievalUrl": asset["finalUrl"],
                                                      "sha256": asset["sha256"]}
                asset_urls.add(asset["url"])
                asset_hashes.add(asset["sha256"])

    for url in sorted(set(expected_by_url) - current_urls):
        differences.append({"url": expected_by_url[url]["url"], "kind": "missing_page"})
    report = {
        "schemaVersion": 1,
        "captureStatus": manifest["status"],
        "manifestSha256": _digest(manifest_bytes),
        "archiveSha256": _file_digest(args.archive),
        "pages": len(manifest["pages"]),
        "printedRouteRows": row_count,
        "pagesWithCapturedImages": relevant_image_pages,
        "pagesWithScreenshots": sum(bool(page.get("screenshot")) for page in manifest["pages"]),
        "linkedImageUrls": len(linked_image_urls),
        "linkedDocumentUrls": len(linked_document_urls),
        "capturedAssetUrls": len(asset_urls),
        "capturedAssetBlobs": len(asset_hashes),
        "fallbackAssets": list(fallback_assets.values()),
        "verifiedArchiveBlobs": len(checked_entries),
        "captureWarnings": manifest.get("warnings", []),
        "pagesWithMissingAssets": missing_assets_by_page,
        "pagesWithMissingRequiredAssets": missing_required_by_page,
        "historicalDifferences": differences,
    }
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: len(value) if isinstance(value, list) else value for key, value in report.items()
                      if key not in {"captureWarnings", "pagesWithMissingAssets", "historicalDifferences"}} |
                     {"captureWarningCount": len(report["captureWarnings"]),
                      "pagesWithMissingAssets": len(missing_assets_by_page),
                      "pagesWithMissingRequiredAssets": len(missing_required_by_page),
                      "historicalDifferenceCount": len(differences)}, ensure_ascii=False))
    return 0 if (manifest["status"] == "completed" and not manifest.get("warnings") and
                 not missing_assets_by_page and not missing_required_by_page and not differences) else 1


if __name__ == "__main__":
    raise SystemExit(main())
