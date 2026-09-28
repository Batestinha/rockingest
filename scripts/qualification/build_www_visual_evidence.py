"""Derive readable page evidence sheets from one sealed web capture, offline.

The output is a NEW immutable archive. Its visualEvidence entries are explicitly
source-derived; they are never represented as browser screenshots or added to
the earlier frozen capture. Run this in the ingestion image with no network.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
from pathlib import Path
import sys
import textwrap
from urllib.parse import urlsplit
from zipfile import ZipFile, ZIP_STORED

from bs4 import BeautifulSoup
from PIL import Image, ImageDraw, ImageFont, UnidentifiedImageError

WIDTH = 1600
MAX_HEIGHT = 20_000
FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def file_digest(path: Path) -> str:
    value = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            value.update(chunk)
    return value.hexdigest()


def image_key(url: str) -> str:
    parsed = urlsplit(url)
    if parsed.hostname == "static.wixstatic.com" and parsed.path.startswith("/media/"):
        return "wix-media:" + parsed.path.split("/", 3)[2]
    return url


def selected_image_assets(page: dict) -> list[dict]:
    selected: dict[str, dict] = {}
    for asset in page.get("relevantAssets", []):
        if not str(asset.get("mediaType", "")).startswith("image/"):
            continue
        key = image_key(asset["url"])
        if key not in selected or int(asset["sizeBytes"]) > int(selected[key]["sizeBytes"]):
            selected[key] = asset
    # Ingestion sorts captured renditions by size before assigning region keys.
    # Keep the derived sheet in that same order so its Region N caption points
    # to the original image staged for ingested region N.
    return sorted(selected.values(), key=lambda asset: int(asset["sizeBytes"]), reverse=True)


def verified_entry(archive: ZipFile, item: dict, *, max_bytes: int) -> bytes:
    sha = item["sha256"]
    path = item["storagePath"]
    if path != f"blobs/sha256/{sha[:2]}/{sha}":
        raise ValueError(f"Invalid capture entry binding: {path}")
    info = archive.getinfo(path)
    if info.file_size > max_bytes or info.file_size != item["sizeBytes"]:
        raise ValueError(f"Capture entry exceeds its bounded declared size: {path}")
    content = archive.read(info)
    if digest(content) != sha:
        raise ValueError(f"Capture entry changed: {path}")
    return content


def render_page(page: dict, archive: ZipFile) -> tuple[bytes, int, int]:
    raw = verified_entry(archive, page["rawHtml"], max_bytes=64 * 1024 * 1024)
    soup = BeautifulSoup(raw, "html.parser")
    # The sheet is a visual index over the exact DOM and captured images. The
    # model also receives the original HTML and every original image separately.
    body = page.get("normalizedText") or ""
    if not isinstance(body, str):
        raise ValueError("Capture normalized text is invalid")
    font = ImageFont.truetype(FONT, 20)
    heading_font = ImageFont.truetype(FONT, 26)
    label_font = ImageFont.truetype(FONT, 15)
    lines: list[tuple[str, bool]] = []
    for label, value in (("Source URL", page.get("finalUrl") or page.get("url") or ""),
                         ("Raw HTML SHA-256", page["rawHtml"]["sha256"]),
                         ("Page title", page.get("sourceTitle") or "")):
        lines.extend((part, True) for part in textwrap.wrap(f"{label}: {value}", width=95) or [""])
    lines.append(("Headings in captured HTML", True))
    for heading in soup.select("h1,h2,h3"):
        lines.extend((part, False) for part in textwrap.wrap(
            heading.get_text(" ", strip=True), width=110) or [""])
    lines.append(("Table cells in captured HTML", True))
    for table in soup.select("table"):
        for row in table.select("tr"):
            cells = [cell.get_text(" ", strip=True) for cell in row.select("th,td")]
            if cells:
                lines.extend((part, False) for part in textwrap.wrap(
                    " | ".join(cells), width=110) or [""])
    lines.append(("Captured DOM text", True))
    for paragraph in body.splitlines():
        lines.extend((part, False) for part in textwrap.wrap(paragraph, width=110,
                                                             replace_whitespace=False) or [""])
    text_height = 40 + len(lines) * 27 + 40
    image_items: list[tuple[dict, bytes]] = []
    for asset in selected_image_assets(page):
        data = verified_entry(archive, asset, max_bytes=32 * 1024 * 1024)
        image_items.append((asset, data))
    rows = (len(image_items) + 3) // 4
    height = text_height + (40 + rows * 345 if image_items else 0)
    if height > MAX_HEIGHT:
        raise ValueError(f"Page {page['pageNumber']} exceeds the visual evidence image bound")
    sheet = Image.new("RGB", (WIDTH, max(240, height)), "white")
    draw = ImageDraw.Draw(sheet)
    y = 24
    for value, strong in lines:
        draw.text((28, y), value, font=heading_font if strong else font,
                  fill="#152635" if strong else "#222222")
        y += 27
    if image_items:
        y += 16
        draw.text((28, y), "Captured image regions (full source images are staged separately)",
                  font=heading_font, fill="#152635")
        y += 40
    for index, (asset, data) in enumerate(image_items):
        x = 28 + (index % 4) * 390
        cell_y = y + (index // 4) * 345
        try:
            with Image.open(io.BytesIO(data)) as source:
                source.load()
                preview = source.convert("RGB")
                preview.thumbnail((360, 270), Image.Resampling.LANCZOS)
        except (UnidentifiedImageError, OSError) as error:
            raise ValueError(f"Captured image {asset['sha256']} is unreadable") from error
        sheet.paste(preview, (x, cell_y))
        draw.text((x, cell_y + 275), f"Region {index}: {asset['sha256'][:16]}",
                  font=label_font, fill="#222222")
        draw.text((x, cell_y + 302), str(asset.get("url", ""))[:40],
                  font=label_font, fill="#555555")
    output = io.BytesIO()
    sheet.save(output, format="PNG", optimize=True)
    return output.getvalue(), WIDTH, sheet.height


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--reuse-manifest", type=Path)
    parser.add_argument("--reuse-archive", type=Path)
    args = parser.parse_args()
    if bool(args.reuse_manifest) != bool(args.reuse_archive):
        parser.error("--reuse-manifest and --reuse-archive must be supplied together")
    manifest_bytes = args.manifest.read_bytes()
    original = json.loads(manifest_bytes)
    if original.get("status") != "completed" or original.get("capture", {}).get("renderer") != "http-ssr":
        raise ValueError("Only a completed sealed HTTP capture can be enriched")
    if any(page.get("screenshot") or page.get("visualEvidence") for page in original["pages"]):
        raise ValueError("The source capture already contains page visual evidence")
    original_manifest_sha = digest(manifest_bytes)
    original_archive_sha = file_digest(args.archive)
    args.output_root.mkdir(parents=True, exist_ok=True)
    source = json.loads(manifest_bytes)
    source["derivedFrom"] = {"manifestSha256": original_manifest_sha,
                             "archiveSha256": original_archive_sha,
                             "method": "offline-source-evidence-sheet-v2"}
    sheets: dict[str, bytes] = {}
    reuse_manifest = json.loads(args.reuse_manifest.read_bytes()) if args.reuse_manifest else None
    reuse_pages = {page["normalizedUrl"]: page for page in reuse_manifest["pages"]} if reuse_manifest else {}
    reuse_archive = ZipFile(args.reuse_archive) if args.reuse_archive else None
    try:
      with ZipFile(args.archive) as archive:
        if archive.read("manifest.json") != manifest_bytes:
            raise ValueError("Source archive manifest differs from sealed manifest")
        if reuse_archive and reuse_archive.read("manifest.json") != args.reuse_manifest.read_bytes():
            raise ValueError("Reusable visual archive manifest differs from its sealed manifest")
        for index, page in enumerate(source["pages"], start=1):
            links = page.get("links", {}).get("assets", [])
            required_images = {image_key(item["url"]) for item in links if item.get("kind") == "image"}
            captured_images = {image_key(item["url"]) for item in page.get("relevantAssets", [])
                               if item.get("kind") == "image"}
            required_docs = {item["url"] for item in links if item.get("kind") == "document" and
                             (urlsplit(item["url"]).hostname or "").endswith(
                                 ("cabodaroca.pt", "usrfiles.com"))}
            captured = {item["url"] for item in page.get("relevantAssets", [])}
            if required_images - captured_images or required_docs - captured:
                raise ValueError(f"Page {page['pageNumber']} has uncaptured source media")
            verified_entry(archive, page["normalizedHtml"], max_bytes=64 * 1024 * 1024)
            for asset in page.get("relevantAssets", []):
                verified_entry(archive, asset, max_bytes=128 * 1024 * 1024)
            previous = reuse_pages.get(page["normalizedUrl"])
            previous_image = previous.get("visualEvidence") if previous else None
            selected_hashes = sorted({asset["sha256"] for asset in selected_image_assets(page)})
            if previous_image and reuse_archive:
                if (previous_image.get("renderMethod") != "offline-source-evidence-sheet-v2" or
                    previous_image.get("derivedFromRawHtmlSha256") != page["rawHtml"]["sha256"] or
                    previous_image.get("derivedFromAssetSha256s") != selected_hashes or
                    selected_image_assets(previous) != selected_image_assets(page) or
                    any(previous.get(field) != page.get(field) for field in
                        ("finalUrl", "url", "sourceTitle", "normalizedText"))):
                    raise ValueError(f"Page {page['pageNumber']} differs from reusable visual source")
                image = verified_entry(reuse_archive, previous_image, max_bytes=64 * 1024 * 1024)
                width, height = previous_image["width"], previous_image["height"]
            else:
                image, width, height = render_page(page, archive)
            sha = digest(image)
            path = f"blobs/sha256/{sha[:2]}/{sha}"
            sheets[path] = image
            page["visualEvidence"] = {"kind": "source_derived_evidence_sheet",
                                      "renderMethod": "offline-source-evidence-sheet-v2",
                                      "derivedFromRawHtmlSha256": page["rawHtml"]["sha256"],
                                      "derivedFromAssetSha256s": selected_hashes,
                                      "mediaType": "image/png", "sha256": sha,
                                      "storagePath": path, "sizeBytes": len(image),
                                      "width": width, "height": height}
            if index % 20 == 0 or index == len(source["pages"]):
                print(f"Rendered {index}/{len(source['pages'])} source evidence sheets", file=sys.stderr,
                      flush=True)
    finally:
        if reuse_archive:
            reuse_archive.close()
    enriched_bytes = json.dumps(source, ensure_ascii=False, sort_keys=True,
                                separators=(",", ":")).encode("utf-8")
    manifest_sha = digest(enriched_bytes)
    manifest_path = args.output_root / "manifests" / "sha256" / manifest_sha[:2] / f"{manifest_sha}.json"
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    if manifest_path.exists() and manifest_path.read_bytes() != enriched_bytes:
        raise ValueError("Immutable enriched manifest collision")
    if not manifest_path.exists():
        manifest_path.write_bytes(enriched_bytes)
    temporary_archive = args.output_root / "enriched-capture.tmp.zip"
    if temporary_archive.exists():
        raise ValueError("Prior temporary archive exists; refusing to overwrite")
    with ZipFile(args.archive) as old, ZipFile(temporary_archive, "w", compression=ZIP_STORED,
                                              allowZip64=True) as new:
        new.writestr("manifest.json", enriched_bytes)
        for info in old.infolist():
            if info.filename == "manifest.json":
                continue
            if info.filename in sheets:
                raise ValueError("Derived visual evidence collides with original capture")
            with old.open(info) as source_entry, new.open(info.filename, "w", force_zip64=True) as target:
                for chunk in iter(lambda: source_entry.read(1024 * 1024), b""):
                    target.write(chunk)
        for path, content in sorted(sheets.items()):
            new.writestr(path, content)
    archive_sha = file_digest(temporary_archive)
    archive_path = args.output_root / "archives" / "sha256" / archive_sha[:2] / f"{archive_sha}.zip"
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    if archive_path.exists():
        raise ValueError("Immutable enriched archive already exists")
    temporary_archive.rename(archive_path)
    report = {"schemaVersion": 1, "originalManifestSha256": original_manifest_sha,
              "originalArchiveSha256": original_archive_sha,
              "manifestSha256": manifest_sha, "manifestPath": str(manifest_path),
              "archiveSha256": archive_sha, "archivePath": str(archive_path),
              "pages": len(source["pages"]), "visualEvidenceImages": len(source["pages"]),
              "uniqueVisualEvidenceBlobs": len(sheets),
              "method": "offline-source-evidence-sheet-v2"}
    (args.output_root / "derivation.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
