from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ElementTree
import zipfile
from dataclasses import dataclass, replace
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath
from typing import Any, Iterator, Protocol
from urllib.parse import urlsplit
from .io_budget import EvidenceIoBudget
from .work_receipts import WorkReceipts, VerifiedWebEntries

MAX_SOURCE_PDF_BYTES = 10_000_000_000


@dataclass(frozen=True)
class PageArtifact:
    page_number: int
    width: int | None
    height: int | None
    image_storage_path: str | None
    text_content: str | None
    artifact: dict[str, Any]
    source_page_id: str | None = None


class DocumentParser(Protocol):
    name: str

    def can_parse(self, media_type: str, path: Path) -> bool:
        ...

    def parse(
        self,
        media_type: str,
        path: Path,
        storage_dir: Path,
        source_document_id: str,
        ingestion_run_id: str | None = None,
    ) -> list[PageArtifact]:
        ...


def normalize_bbox(left: float, top: float, width: float, height: float, page_width: float, page_height: float) -> dict[str, float]:
    if not all(math.isfinite(value) for value in (left, top, width, height, page_width, page_height)) or page_width <= 0 or page_height <= 0:
        return {"x": 0, "y": 0, "width": 0, "height": 0}
    x, y = max(0.0, min(1.0, left / page_width)), max(0.0, min(1.0, top / page_height))
    right, bottom = max(x, min(1.0, (left + width) / page_width)), max(y, min(1.0, (top + height) / page_height))
    return {
        "x": x, "y": y, "width": right - x, "height": bottom - y,
    }


def page_image_path(
    storage_dir: Path,
    source_document_id: str,
    page_number: int,
    ingestion_run_id: str | None = None,
) -> Path:
    page_dir = storage_dir / "pages" / source_document_id
    if ingestion_run_id:
        page_dir /= ingestion_run_id
    page_dir.mkdir(parents=True, exist_ok=True)
    return page_dir / f"page-{page_number:04d}.png"


def _clean_text(value: Any) -> str:
    return " ".join(str(value or "").replace("\n", " ").split())


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return float(value)
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _obj_value(value: Any, key: str, default: Any = None) -> Any:
    if isinstance(value, dict):
        return value.get(key, default)
    return getattr(value, key, default)


def _page_number_from_item(item: Any) -> int:
    provenance = _obj_value(item, "prov", [])
    if isinstance(provenance, list) and provenance:
        page_no = _number(_obj_value(provenance[0], "page_no"))
        if page_no is not None and page_no >= 1:
            return int(page_no)
    return 1


def _page_size(page: Any) -> tuple[int | None, int | None]:
    size = _obj_value(page, "size")
    width = _number(_obj_value(size, "width"))
    height = _number(_obj_value(size, "height"))
    return (
        int(round(width)) if width is not None and width > 0 else None,
        int(round(height)) if height is not None and height > 0 else None,
    )


def _bbox_from_docling(value: Any, *, page_width: int | None, page_height: int | None) -> dict[str, float] | None:
    if page_width is None or page_height is None:
        return None

    left = _number(_obj_value(value, "l"))
    top = _number(_obj_value(value, "t"))
    right = _number(_obj_value(value, "r"))
    bottom = _number(_obj_value(value, "b"))
    if left is None or top is None or right is None or bottom is None:
        return None

    origin = str(_obj_value(value, "coord_origin", "TOPLEFT")).upper()
    if "BOTTOMLEFT" in origin:
        top, bottom = page_height - bottom, page_height - top

    box = normalize_bbox(left, top, right - left, bottom - top, page_width, page_height)
    return box if box["width"] > 0 and box["height"] > 0 else None


def _item_bbox(item: Any, *, page_width: int | None, page_height: int | None) -> dict[str, float] | None:
    provenance = _obj_value(item, "prov", [])
    if not isinstance(provenance, list) or not provenance:
        return None
    return _bbox_from_docling(_obj_value(provenance[0], "bbox"), page_width=page_width, page_height=page_height)


def _row_bbox(cells: list[dict[str, Any]]) -> dict[str, float] | None:
    boxes = [cell.get("boundingBox") for cell in cells if isinstance(cell.get("boundingBox"), dict)]
    if not boxes:
        return None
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


def _table_cell_text(cell: Any) -> str:
    for key in ("text", "content", "value"):
        text = _clean_text(_obj_value(cell, key))
        if text:
            return text
    return ""


def _table_cell_bbox(cell: Any, *, page_width: int | None, page_height: int | None) -> dict[str, float] | None:
    return _bbox_from_docling(_obj_value(cell, "bbox"), page_width=page_width, page_height=page_height)


def _table_cells(item: Any) -> list[Any]:
    data = _obj_value(item, "data")
    cells = _obj_value(data, "table_cells")
    if isinstance(cells, list):
        return cells
    cells = _obj_value(data, "grid")
    if isinstance(cells, list):
        flattened: list[Any] = []
        for row in cells:
            if isinstance(row, list):
                flattened.extend(row)
        return flattened
    return []


def _cell_index(cell: Any, *keys: str) -> int | None:
    for key in keys:
        value = _number(_obj_value(cell, key))
        if value is not None and value >= 0:
            return int(value)
    return None


def _table_rows_from_cells(item: Any, *, page_width: int | None, page_height: int | None) -> list[dict[str, Any]]:
    rows: dict[int, list[dict[str, Any]]] = {}
    for index, cell in enumerate(_table_cells(item)):
        text = _table_cell_text(cell)
        row_index = _cell_index(cell, "start_row_offset_idx", "row", "row_index")
        column_index = _cell_index(cell, "start_col_offset_idx", "col", "column_index")
        if row_index is None:
            row_index = index
        if column_index is None:
            column_index = 0
        normalized_cell: dict[str, Any] = {
            "rowIndex": row_index,
            "columnIndex": column_index,
            "text": text,
        }
        if _obj_value(cell, "column_header") is True:
            normalized_cell["columnHeader"] = True
        bbox = _table_cell_bbox(cell, page_width=page_width, page_height=page_height)
        if bbox is not None:
            normalized_cell["boundingBox"] = bbox
        rows.setdefault(row_index, []).append(normalized_cell)

    normalized_rows: list[dict[str, Any]] = []
    for row_index in sorted(rows):
        cells = sorted(rows[row_index], key=lambda cell: int(cell.get("columnIndex") or 0))
        row_text = " ".join(cell["text"] for cell in cells if cell.get("text"))
        row: dict[str, Any] = {
            "rowIndex": row_index,
            "text": row_text,
            "cells": cells,
        }
        bbox = _row_bbox(cells)
        if bbox is not None:
            row["boundingBox"] = bbox
        normalized_rows.append(row)
    return normalized_rows


def _dataframe_rows(item: Any, document: Any) -> list[dict[str, Any]]:
    try:
        dataframe = item.export_to_dataframe(doc=document)
    except Exception:
        return []

    try:
        values = dataframe.fillna("").astype(str).values.tolist()
    except Exception:
        return []

    rows: list[dict[str, Any]] = []
    for row_index, values_row in enumerate(values):
        cells = [
            {
                "rowIndex": row_index,
                "columnIndex": column_index,
                "text": _clean_text(value),
            }
            for column_index, value in enumerate(values_row)
        ]
        rows.append(
            {
                "rowIndex": row_index,
                "text": " ".join(cell["text"] for cell in cells if cell["text"]),
                "cells": cells,
            }
        )
    return rows


def _exported_document(document: Any) -> dict[str, Any]:
    try:
        exported = document.export_to_dict()
    except Exception:
        return {}
    return exported if isinstance(exported, dict) else {}


def _exported_markdown(document: Any) -> str | None:
    try:
        markdown = document.export_to_markdown()
    except Exception:
        return None
    return markdown if isinstance(markdown, str) else None


def _docling_error_summary(errors: Any) -> list[str]:
    if not isinstance(errors, list):
        return []
    warnings: list[str] = []
    for error in errors:
        message = _clean_text(_obj_value(error, "message") or error)
        if message:
            warnings.append(message)
    return warnings


WEB_SNAPSHOT_MEDIA_TYPE = "application/vnd.climbing-guide.web-snapshot+zip"
WEB_SNAPSHOT_SCHEMA_VERSION = "web-capture-v1"
WEB_SNAPSHOT_EVIDENCE_VERSION = "web-capture-evidence-v1"
WEB_SNAPSHOT_MANIFEST_ENTRY = "manifest.json"
MAX_WEB_SNAPSHOT_ENTRIES = 50_000
MAX_WEB_SNAPSHOT_ENTRY_BYTES = 256 * 1024 * 1024
MAX_WEB_SNAPSHOT_TOTAL_BYTES = 2 * 1024 * 1024 * 1024
# Capture includes source-bound text, tables and visual regions for every page.
# A retained 121-page capture has a 21 MiB manifest; the old 16 MiB cap rejected
# our own valid capture before resumable page extraction could begin. Keep a
# separate bounded metadata allowance within the 768 MiB extraction worker.
MAX_WEB_SNAPSHOT_MANIFEST_BYTES = 64 * 1024 * 1024
MAX_WEB_TEXT_CHARS = 2_000_000
WEB_TEXT_SEGMENT_CHARS = 50_000


def _web_string(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _web_positive_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value > 0:
        return value
    return None


def _web_nonnegative_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value >= 0:
        return value
    return None


def _safe_zip_entry_name(value: Any) -> str:
    name = _web_string(value)
    if name is None:
        raise ValueError("Web snapshot evidence reference is missing storagePath.")
    if "\\" in name:
        raise ValueError(f"Web snapshot ZIP entry uses an unsafe path: {name}")
    parsed = PurePosixPath(name)
    if parsed.is_absolute() or not parsed.parts or any(part in {"", ".", ".."} for part in parsed.parts):
        raise ValueError(f"Web snapshot ZIP entry uses an unsafe path: {name}")
    return str(parsed)


def _sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _sha256_path(path: Path, *, io_budget: EvidenceIoBudget | None = None) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
            if io_budget:
                io_budget.account(len(chunk))
    return digest.hexdigest()


def _validate_immutable_rendered_target(target: Path, *, sha256: str, size_bytes: int,
                                      io_budget: EvidenceIoBudget | None = None) -> None:
    if (
        target.is_symlink()
        or not target.is_file()
        or target.stat().st_size != size_bytes
        or _sha256_path(target, io_budget=io_budget) != sha256
    ):
        raise RuntimeError(f"Immutable rendered evidence collision at {target}.")


def _publish_immutable_rendered_file(temporary: Path, target: Path, *, expected_sha256: str | None = None,
                                    io_budget: EvidenceIoBudget | None = None) -> None:
    try:
        size_bytes = temporary.stat().st_size
        sha256 = _sha256_path(temporary, io_budget=io_budget)
        if expected_sha256 is not None and sha256 != expected_sha256:
            raise ValueError(f"Rendered evidence hash mismatch for {target}.")
        temporary.chmod(0o400)
        try:
            # Hard-link publication is same-filesystem, atomic, and cannot
            # replace an existing immutable evidence name.
            os.link(temporary, target)
        except FileExistsError:
            _validate_immutable_rendered_target(target, sha256=sha256, size_bytes=size_bytes, io_budget=io_budget)
        else:
            directory_descriptor = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory_descriptor)
            finally:
                os.close(directory_descriptor)
    finally:
        temporary.unlink(missing_ok=True)


def _new_rendered_temporary_path(target: Path) -> Path:
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{target.name}.",
        suffix=".partial",
        dir=target.parent,
    )
    os.close(descriptor)
    return Path(temporary_name)


def _web_evidence_ref(value: Any, *, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"Web snapshot page is missing {label} evidence metadata.")
    storage_path = _safe_zip_entry_name(value.get("storagePath"))
    sha256 = _web_string(value.get("sha256"))
    if sha256 is None or len(sha256) != 64 or any(character not in "0123456789abcdefABCDEF" for character in sha256):
        raise ValueError(f"Web snapshot {label} evidence has an invalid sha256.")
    size_bytes = value.get("sizeBytes")
    if not isinstance(size_bytes, int) or isinstance(size_bytes, bool) or size_bytes < 0:
        raise ValueError(f"Web snapshot {label} evidence has an invalid sizeBytes.")
    expected_storage_path = f"blobs/sha256/{sha256[:2].lower()}/{sha256.lower()}"
    if storage_path != expected_storage_path:
        raise ValueError(
            f"Web snapshot {label} evidence storagePath is not content-addressed by its sha256."
        )
    return {**value, "storagePath": storage_path, "sha256": sha256.lower(), "sizeBytes": size_bytes}


def _verify_web_evidence_entry(
    archive: zipfile.ZipFile,
    archive_entries: dict[str, zipfile.ZipInfo],
    value: Any,
    *,
    label: str,
    verified: dict[str, tuple[str, int]],
    io_budget: EvidenceIoBudget | None = None,
) -> dict[str, Any]:
    reference = _web_evidence_ref(value, label=label)
    entry_name = reference["storagePath"]
    expected_hash = reference["sha256"]
    expected_size = reference["sizeBytes"]
    info = archive_entries.get(entry_name)
    if info is None:
        raise ValueError(f"Web snapshot {label} evidence is missing from the archive: {entry_name}")
    if info.file_size != expected_size:
        raise ValueError(
            f"Web snapshot {label} evidence size mismatch for {entry_name}: expected {expected_size}, got {info.file_size}."
        )

    existing = verified.get(entry_name)
    if existing is not None:
        if existing != (expected_hash, expected_size):
            raise ValueError(f"Web snapshot entry {entry_name} is referenced with conflicting evidence metadata.")
        return reference

    digest = hashlib.sha256()
    actual_size = 0
    with archive.open(info, "r") as source:
        while chunk := source.read(1024 * 1024):
            actual_size += len(chunk)
            if actual_size > MAX_WEB_SNAPSHOT_ENTRY_BYTES:
                raise ValueError(f"Web snapshot evidence entry is too large: {entry_name}")
            digest.update(chunk)
            if io_budget:
                io_budget.account(len(chunk))
    actual_hash = digest.hexdigest()
    if actual_size != expected_size or actual_hash != expected_hash:
        raise ValueError(f"Web snapshot {label} evidence hash mismatch for {entry_name}.")
    if entry_name.startswith("blobs/sha256/") and PurePosixPath(entry_name).name.lower() != expected_hash:
        raise ValueError(f"Web snapshot content-addressed entry name does not match its sha256: {entry_name}")
    verified[entry_name] = (expected_hash, expected_size)
    return reference


def web_snapshot_evidence_sha256(manifest: dict[str, Any]) -> str:
    pages = manifest.get("pages")
    if not isinstance(pages, list):
        raise ValueError("Web snapshot manifest pages must be an array.")

    evidence_pages: list[dict[str, str]] = []
    for index, page in enumerate(pages, start=1):
        if not isinstance(page, dict):
            raise ValueError(f"Web snapshot page {index} must be an object.")
        page_url = (
            _web_string(page.get("normalizedUrl"))
            or _web_string(page.get("canonicalUrl"))
            or _web_string(page.get("finalUrl"))
            or _web_string(page.get("url"))
        )
        raw_html = page.get("rawHtml")
        normalized_html = page.get("normalizedHtml")
        raw_hash = _web_string(raw_html.get("sha256")) if isinstance(raw_html, dict) else None
        normalized_hash = _web_string(normalized_html.get("sha256")) if isinstance(normalized_html, dict) else None
        if page_url is None or raw_hash is None or normalized_hash is None:
            raise ValueError(f"Web snapshot page {index} is missing URL or HTML evidence hashes.")
        evidence_pages.append(
            {
                "url": page_url,
                "rawHtmlSha256": raw_hash.lower(),
                "normalizedHtmlSha256": normalized_hash.lower(),
            }
        )

    evidence_payload = {
        "schemaVersion": WEB_SNAPSHOT_EVIDENCE_VERSION,
        "sourceUrl": _web_string(manifest.get("sourceUrl")) or "",
        "pages": sorted(evidence_pages, key=lambda item: item["url"]),
    }
    encoded = json.dumps(
        evidence_payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return _sha256_bytes(encoded)


def _web_bbox(value: Any) -> dict[str, float] | None:
    if not isinstance(value, dict):
        return None
    normalized: dict[str, float] = {}
    for key in ("x", "y", "width", "height"):
        number = _number(value.get(key))
        if number is None:
            return None
        normalized[key] = max(0.0, min(1.0, number))
    return normalized


def _web_image_resource_key(url: str) -> str:
    parsed = urlsplit(url)
    if parsed.hostname == "static.wixstatic.com" and parsed.path.startswith("/media/"):
        return "wix-media:" + parsed.path.split("/", 3)[2]
    return url


def _normalize_web_text_blocks(value: Any, *, page_key: str) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    blocks: list[dict[str, Any]] = []
    for block_index, raw_block in enumerate(value):
        if not isinstance(raw_block, dict):
            continue
        text = _web_string(raw_block.get("text"))
        if text is None:
            continue
        block: dict[str, Any] = {
            "kind": _web_string(raw_block.get("kind")) or "html_text",
            "blockKey": _web_string(raw_block.get("blockKey")) or f"{page_key}:block:{block_index}",
            "text": text,
            "confidence": _number(raw_block.get("confidence")) or 0.98,
        }
        for key in (
            "tag",
            "domPath",
            "normalizedHtmlDomPath",
            "normalizedHtmlSha256",
            "normalizedHtmlStoragePath",
            "cssSelector",
            "xpath",
            "role",
            "label",
            "headingLevel",
            "elementId",
            "derivedFrom",
            "sectionKey",
            "sectionHeading",
        ):
            if raw_block.get(key) is not None:
                block[key] = raw_block[key]
        bbox = _web_bbox(raw_block.get("boundingBox"))
        if bbox is not None:
            block["boundingBox"] = bbox
        blocks.append(block)
    return blocks


WEB_HTML_BLOCK_TAGS = {
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "p",
    "li",
    "dt",
    "dd",
    "blockquote",
    "figcaption",
    "caption",
    "pre",
}
WEB_HTML_VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}


@dataclass
class _WebHtmlFrame:
    tag: str
    dom_path: str
    order: int
    in_table: bool
    semantic_ancestor: bool
    child_tag_counts: dict[str, int]
    content_parts: list[str]
    direct_text_parts: list[str]
    selected_descendant: bool = False
    has_table_descendant: bool = False


class _NormalizedHtmlBlockParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.frames: list[_WebHtmlFrame] = []
        self.root_tag_counts: dict[str, int] = {}
        self.nodes: list[dict[str, Any]] = []
        self._order = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        del attrs
        normalized_tag = tag.casefold()
        counts = self.frames[-1].child_tag_counts if self.frames else self.root_tag_counts
        index = counts.get(normalized_tag, 0) + 1
        counts[normalized_tag] = index
        path_part = f"{normalized_tag}:nth-of-type({index})"
        dom_path = f"{self.frames[-1].dom_path} > {path_part}" if self.frames else path_part
        if normalized_tag in WEB_HTML_VOID_TAGS:
            if normalized_tag == "br" and self.frames:
                self.frames[-1].content_parts.append(" ")
                self.frames[-1].direct_text_parts.append(" ")
            return
        semantic_ancestor = any(frame.tag in WEB_HTML_BLOCK_TAGS for frame in self.frames)
        self.frames.append(
            _WebHtmlFrame(
                tag=normalized_tag,
                dom_path=dom_path,
                order=self._order,
                in_table=any(frame.in_table for frame in self.frames) or normalized_tag == "table",
                semantic_ancestor=semantic_ancestor,
                child_tag_counts={},
                content_parts=[],
                direct_text_parts=[],
                has_table_descendant=normalized_tag == "table",
            )
        )
        self._order += 1

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag.casefold() not in WEB_HTML_VOID_TAGS:
            self.handle_endtag(tag)

    def handle_data(self, data: str) -> None:
        if not self.frames:
            return
        self.frames[-1].content_parts.append(data)
        self.frames[-1].direct_text_parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        normalized_tag = tag.casefold()
        matching_index = next(
            (index for index in range(len(self.frames) - 1, -1, -1) if self.frames[index].tag == normalized_tag),
            None,
        )
        if matching_index is None:
            return
        while len(self.frames) > matching_index:
            self._close_frame()

    def close(self) -> None:
        super().close()
        while self.frames:
            self._close_frame()

    def _close_frame(self) -> None:
        frame = self.frames.pop()
        text = _clean_text(" ".join(frame.content_parts))
        direct_text = _clean_text(" ".join(frame.direct_text_parts))
        selected = False
        if text and not frame.in_table and not frame.semantic_ancestor and not frame.has_table_descendant:
            if frame.tag in WEB_HTML_BLOCK_TAGS:
                selected = True
            elif frame.tag == "div" and (direct_text or not frame.selected_descendant):
                selected = True
        if selected:
            node: dict[str, Any] = {
                "tag": frame.tag,
                "text": direct_text if direct_text and frame.selected_descendant else text,
                "domPath": frame.dom_path,
                "order": frame.order,
            }
            heading_match = re.fullmatch(r"h(?P<level>[1-6])", frame.tag)
            if heading_match:
                node["headingLevel"] = int(heading_match.group("level"))
            self.nodes.append(node)
        if self.frames:
            parent = self.frames[-1]
            if text:
                parent.content_parts.append(text)
            parent.selected_descendant = parent.selected_descendant or frame.selected_descendant or selected
            parent.has_table_descendant = parent.has_table_descendant or frame.has_table_descendant


def _derived_web_text_blocks(
    normalized_html: bytes,
    *,
    page_key: str,
    normalized_html_sha256: str,
    normalized_html_storage_path: str,
) -> list[dict[str, Any]]:
    parser = _NormalizedHtmlBlockParser()
    parser.feed(normalized_html.decode("utf-8", errors="replace"))
    parser.close()
    blocks: list[dict[str, Any]] = []
    for block_index, node in enumerate(sorted(parser.nodes, key=lambda item: int(item["order"]))):
        if re.fullmatch(r"(?:p[aá]gina|page)\s+\d+\s+(?:de|of)\s+\d+", str(node["text"]), re.IGNORECASE):
            continue
        block: dict[str, Any] = {
            "kind": "normalized_html_text",
            "blockKey": f"{page_key}:normalized-html:block:{block_index}",
            "tag": node["tag"],
            "text": node["text"],
            "normalizedHtmlDomPath": node["domPath"],
            "normalizedHtmlSha256": normalized_html_sha256,
            "normalizedHtmlStoragePath": normalized_html_storage_path,
            "derivedFrom": "normalized_html",
            "confidence": 0.96,
        }
        if node.get("headingLevel") is not None:
            block["headingLevel"] = node["headingLevel"]
        blocks.append(block)
    return blocks


def _merge_web_text_blocks(
    captured_blocks: list[dict[str, Any]],
    derived_blocks: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    unused_captured = list(range(len(captured_blocks)))
    ordered_blocks: list[dict[str, Any]] = []
    for derived in derived_blocks:
        derived_text = _clean_text(derived.get("text"))
        derived_tag = str(derived.get("tag") or "").casefold()
        matched_index = next(
            (
                index
                for index in unused_captured
                if _clean_text(captured_blocks[index].get("text")) == derived_text
                and (
                    not derived_tag
                    or not captured_blocks[index].get("tag")
                    or str(captured_blocks[index].get("tag")).casefold() == derived_tag
                )
            ),
            None,
        )
        if matched_index is None:
            ordered_blocks.append(dict(derived))
            continue
        captured = captured_blocks[matched_index]
        unused_captured.remove(matched_index)
        ordered_blocks.append(
            {
                **derived,
                **captured,
                "normalizedHtmlDomPath": derived["normalizedHtmlDomPath"],
                "normalizedHtmlSha256": derived["normalizedHtmlSha256"],
                "normalizedHtmlStoragePath": derived["normalizedHtmlStoragePath"],
            }
        )
    all_blocks = [*ordered_blocks, *(captured_blocks[index] for index in unused_captured)]
    return all_blocks, ordered_blocks


def _web_sections(blocks: list[dict[str, Any]], *, page_key: str) -> list[dict[str, Any]]:
    sections: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    for block in blocks:
        heading_level = block.get("headingLevel")
        if isinstance(heading_level, int) and 1 <= heading_level <= 6:
            section_key = f"{page_key}:section:{len(sections)}"
            current = {
                "kind": "html_section",
                "sectionKey": section_key,
                "heading": block["text"],
                "headingLevel": heading_level,
                "headingBlockKey": block["blockKey"],
                "domPath": block.get("domPath"),
                "normalizedHtmlDomPath": block.get("normalizedHtmlDomPath"),
                "bodyBlockKeys": [],
                "bodyText": "",
            }
            sections.append(current)
            block["sectionKey"] = section_key
            block["sectionHeading"] = block["text"]
            continue
        if current is None:
            continue
        current["bodyBlockKeys"].append(block["blockKey"])
        body_texts = [value for value in (current["bodyText"], block.get("text")) if value]
        current["bodyText"] = "\n".join(body_texts)
        block["sectionKey"] = current["sectionKey"]
        block["sectionHeading"] = current["heading"]
    return sections


def _web_block_text(blocks: list[dict[str, Any]]) -> str:
    return "\n".join(
        text
        for text in (_clean_text(block.get("text")) for block in blocks)
        if text
    )


def _normalize_web_headers(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    headers: list[str] = []
    for item in value:
        if isinstance(item, dict):
            text = _web_string(item.get("text")) or ""
        else:
            text = _web_string(item) or ""
        headers.append(text)
    return headers


def _normalize_web_table(value: Any, *, page_key: str, table_index: int) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    headers = _normalize_web_headers(value.get("headers"))
    raw_rows = value.get("rows") if isinstance(value.get("rows"), list) else []
    rows: list[dict[str, Any]] = []
    for fallback_row_index, raw_row in enumerate(raw_rows):
        if not isinstance(raw_row, dict):
            continue
        row_index = raw_row.get("rowIndex")
        if not isinstance(row_index, int) or isinstance(row_index, bool) or row_index < 0:
            row_index = fallback_row_index
        raw_cells = raw_row.get("cells") if isinstance(raw_row.get("cells"), list) else []
        cells: list[dict[str, Any]] = []
        for fallback_column_index, raw_cell in enumerate(raw_cells):
            if not isinstance(raw_cell, dict):
                continue
            column_index = raw_cell.get("columnIndex")
            if not isinstance(column_index, int) or isinstance(column_index, bool) or column_index < 0:
                column_index = fallback_column_index
            cell: dict[str, Any] = {
                "rowIndex": row_index,
                "columnIndex": column_index,
                "text": _clean_text(raw_cell.get("text")),
            }
            for key in (
                "header",
                "colSpan",
                "rowSpan",
                "domPath",
                "cssSelector",
                "xpath",
                "role",
                "elementId",
            ):
                if raw_cell.get(key) is not None:
                    cell[key] = raw_cell[key]
            bbox = _web_bbox(raw_cell.get("boundingBox"))
            if bbox is not None:
                cell["boundingBox"] = bbox
            cells.append(cell)
        row_text = _web_string(raw_row.get("text")) or " ".join(cell["text"] for cell in cells if cell["text"])
        row: dict[str, Any] = {
            "rowIndex": row_index,
            "text": row_text,
            "cells": sorted(cells, key=lambda cell: int(cell["columnIndex"])),
        }
        for key in ("domPath", "cssSelector", "xpath", "elementId"):
            if raw_row.get(key) is not None:
                row[key] = raw_row[key]
        bbox = _web_bbox(raw_row.get("boundingBox"))
        if bbox is not None:
            row["boundingBox"] = bbox
        elif cells:
            derived_bbox = _row_bbox(cells)
            if derived_bbox is not None:
                row["boundingBox"] = derived_bbox
        rows.append(row)

    table_key = (
        _web_string(value.get("tableKey"))
        or _web_string(value.get("renderedTableKey"))
        or f"{page_key}:table:{table_index}"
    )
    manifest_table_index = _web_nonnegative_int(value.get("tableIndex"))
    table: dict[str, Any] = {
        "kind": _web_string(value.get("kind")) or "html_table",
        "tableKey": table_key,
        "renderedTableKey": table_key,
        "extractor": "web-snapshot-dom",
        "extractorVersion": WEB_SNAPSHOT_SCHEMA_VERSION,
        "tableIndex": manifest_table_index if manifest_table_index is not None else table_index,
        "headers": headers,
        "rows": rows,
        "text": _web_string(value.get("text")) or "\n".join(row["text"] for row in rows if row["text"]),
        "confidence": _number(value.get("confidence")) or 0.98,
    }
    for key in ("domPath", "cssSelector", "xpath", "elementId", "caption", "title"):
        if value.get(key) is not None:
            table[key] = value[key]
    bbox = _web_bbox(value.get("boundingBox"))
    if bbox is not None:
        table["boundingBox"] = bbox
    return table


def _web_content_segments(text: str, blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not text:
        return []
    segments: list[dict[str, Any]] = []
    start = 0
    while start < len(text):
        end = min(len(text), start + WEB_TEXT_SEGMENT_CHARS)
        if end < len(text):
            newline = text.rfind("\n", start, end)
            if newline > start:
                end = newline + 1
        segments.append(
            {
                "segmentIndex": len(segments),
                "startCharacter": start,
                "endCharacter": end,
            }
        )
        start = end

    if blocks:
        cursor = 0
        for block_index, block in enumerate(blocks):
            block_text = str(block.get("text") or "")
            position = text.find(block_text, cursor)
            if position < 0:
                continue
            block_end = position + len(block_text)
            for segment in segments:
                if position < int(segment["endCharacter"]) and block_end > int(segment["startCharacter"]):
                    segment.setdefault("blockIndexes", []).append(block_index)
            cursor = block_end
    return segments


def _web_image_dimensions(path: Path) -> tuple[int | None, int | None]:
    try:
        from PIL import Image

        with Image.open(path) as image:
            width, height = image.size
            return int(width), int(height)
    except Exception:
        return None, None


def _web_snapshot_reference_inventory(manifest: dict[str, Any], archive_entries: dict[str, zipfile.ZipInfo]) -> None:
    """Check the entire reference graph before yielding any selected page.

    Page bytes are still hashed before that page is yielded. A resumed worker
    also hashes the entire immutable original before opening this iterator.
    """
    references: dict[str, tuple[str, int]] = {}

    def register(value: Any, label: str) -> None:
        ref = _web_evidence_ref(value, label=label)
        entry = archive_entries.get(ref["storagePath"])
        if entry is None:
            raise ValueError(f"Web snapshot {label} evidence is missing from the archive")
        if entry.file_size != ref["sizeBytes"]:
            raise ValueError(f"Web snapshot {label} evidence size mismatch")
        binding = (ref["sha256"], ref["sizeBytes"])
        prior = references.setdefault(ref["storagePath"], binding)
        if prior != binding:
            raise ValueError("Web snapshot entry is referenced with conflicting evidence metadata")

    discovery = manifest.get("discoveryArtifacts", [])
    if not isinstance(discovery, list):
        raise ValueError("Web snapshot discoveryArtifacts must be an array.")
    for index, value in enumerate(discovery):
        register(value, f"discovery artifact {index}")
    numbers: set[int] = set()
    for fallback, page in enumerate(manifest["pages"], start=1):
        if not isinstance(page, dict):
            raise ValueError(f"Web snapshot page {fallback} must be an object")
        number = _web_positive_int(page.get("pageNumber")) or fallback
        if number in numbers:
            raise ValueError(f"Web snapshot contains duplicate pageNumber {number}")
        numbers.add(number)
        for key in ("rawHtml", "normalizedHtml"):
            register(page.get(key), f"page {number} {key}")
        if page.get("screenshot") is not None and page.get("visualEvidence") is not None:
            raise ValueError(f"Web snapshot page {number} has conflicting visual evidence")
        for key in ("screenshot", "visualEvidence"):
            if page.get(key) is not None:
                register(page[key], f"page {number} {key}")
        assets = page.get("relevantAssets", [])
        if not isinstance(assets, list):
            raise ValueError(f"Web snapshot page {number} relevantAssets must be an array")
        for index, value in enumerate(assets):
            register(value, f"page {number} relevant asset {index}")
        regions = page.get("imageRegions")
        if not isinstance(regions, list):
            links = page.get("links")
            regions = links.get("assets", []) if isinstance(links, dict) else []
        for index, value in enumerate(regions if isinstance(regions, list) else []):
            if isinstance(value, dict) and value.get("storagePath") is not None and value.get("sha256") is not None:
                register(value, f"page {number} image asset {index}")
    unreferenced = sorted(set(archive_entries).difference({WEB_SNAPSHOT_MANIFEST_ENTRY, *references}))
    if unreferenced:
        raise ValueError(f"Web snapshot archive contains unreferenced evidence entries: {', '.join(unreferenced[:3])}")


def web_snapshot_page_count(path: Path) -> int:
    with zipfile.ZipFile(path) as archive:
        info = archive.getinfo(WEB_SNAPSHOT_MANIFEST_ENTRY)
        if info.file_size > MAX_WEB_SNAPSHOT_MANIFEST_BYTES:
            raise ValueError("Web snapshot manifest is too large")
        manifest = json.loads(archive.read(info).decode("utf-8"))
    pages = manifest.get("pages") if isinstance(manifest, dict) else None
    if not isinstance(pages, list) or not pages or len(pages) > MAX_WEB_SNAPSHOT_ENTRIES:
        raise ValueError("Web snapshot must contain a bounded nonempty page list")
    numbers = [(_web_positive_int(page.get("pageNumber")) or index) if isinstance(page, dict) else 0
               for index, page in enumerate(pages, start=1)]
    if sorted(numbers) != list(range(1, len(pages) + 1)):
        raise ValueError("Web snapshot checkpoint requires contiguous unique page numbers")
    return len(pages)


class WebSnapshotParser:
    name = "web-snapshot"

    def can_parse(self, media_type: str, path: Path) -> bool:
        return media_type == WEB_SNAPSHOT_MEDIA_TYPE or path.name.lower().endswith(".web-snapshot.zip")

    def parse(
        self,
        media_type: str,
        path: Path,
        storage_dir: Path,
        source_document_id: str,
        ingestion_run_id: str | None = None,
    ) -> list[PageArtifact]:
        return list(self.iter_parse(media_type, path, storage_dir, source_document_id, ingestion_run_id))

    def iter_parse(
        self, media_type: str, path: Path, storage_dir: Path, source_document_id: str,
        ingestion_run_id: str | None = None, *, page_range: tuple[int, int] | None = None,
        io_budget: EvidenceIoBudget | None = None,
        receipts: WorkReceipts | None = None,
    ) -> Iterator[PageArtifact]:
        with zipfile.ZipFile(path, "r") as archive:
            infos = archive.infolist()
            if len(infos) > MAX_WEB_SNAPSHOT_ENTRIES:
                raise ValueError("Web snapshot archive contains too many entries.")
            archive_entries: dict[str, zipfile.ZipInfo] = {}
            total_size = 0
            for info in infos:
                entry_name = _safe_zip_entry_name(info.filename)
                if entry_name in archive_entries:
                    raise ValueError(f"Web snapshot archive contains a duplicate entry: {entry_name}")
                if info.flag_bits & 0x1:
                    raise ValueError(f"Web snapshot archive contains an encrypted entry: {entry_name}")
                if info.file_size > MAX_WEB_SNAPSHOT_ENTRY_BYTES:
                    raise ValueError(f"Web snapshot archive entry is too large: {entry_name}")
                total_size += info.file_size
                if total_size > MAX_WEB_SNAPSHOT_TOTAL_BYTES:
                    raise ValueError("Web snapshot archive is too large when uncompressed.")
                archive_entries[entry_name] = info

            manifest_info = archive_entries.get(WEB_SNAPSHOT_MANIFEST_ENTRY)
            if manifest_info is None:
                raise ValueError("Web snapshot archive is missing manifest.json.")
            if manifest_info.file_size > MAX_WEB_SNAPSHOT_MANIFEST_BYTES:
                raise ValueError("Web snapshot manifest is too large.")
            try:
                manifest = json.loads(archive.read(manifest_info).decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as error:
                raise ValueError("Web snapshot manifest is not valid UTF-8 JSON.") from error
            if not isinstance(manifest, dict):
                raise ValueError("Web snapshot manifest must be a JSON object.")
            if manifest.get("schemaVersion") != WEB_SNAPSHOT_SCHEMA_VERSION:
                raise ValueError(
                    f"Unsupported web snapshot schemaVersion: {manifest.get('schemaVersion')!r}."
                )
            capture_metadata = manifest.get("capture")
            if not isinstance(capture_metadata, dict):
                raise ValueError("Web snapshot manifest is missing capture metadata.")
            capture_renderer = _web_string(capture_metadata.get("renderer"))
            if capture_renderer != "http-ssr":
                raise ValueError(
                    f"Unsupported web snapshot capture renderer: {capture_renderer!r}."
                )

            snapshot_sha256 = _web_string(manifest.get("snapshotSha256"))
            if snapshot_sha256 is None or snapshot_sha256.lower() != web_snapshot_evidence_sha256(manifest):
                raise ValueError("Web snapshot evidence-set digest does not match snapshotSha256.")
            snapshot_sha256 = snapshot_sha256.lower()
            retrieved_at = _web_string(manifest.get("retrievedAt"))
            root_source_url = _web_string(manifest.get("canonicalUrl")) or _web_string(manifest.get("sourceUrl"))
            pages = manifest.get("pages")
            if not isinstance(pages, list) or not pages:
                raise ValueError("Web snapshot manifest must contain at least one page.")
            _web_snapshot_reference_inventory(manifest, archive_entries)

            verified = VerifiedWebEntries(receipts, path) if receipts is not None else {}
            discovery_artifacts = manifest.get("discoveryArtifacts", [])
            if not isinstance(discovery_artifacts, list):
                raise ValueError("Web snapshot discoveryArtifacts must be an array.")
            for discovery_index, discovery_artifact in enumerate(discovery_artifacts):
                if not isinstance(discovery_artifact, dict):
                    raise ValueError(f"Web snapshot discovery artifact {discovery_index} must be an object.")
                _verify_web_evidence_entry(
                    archive,
                    archive_entries,
                    discovery_artifact,
                    label=f"discovery artifact {discovery_index}",
                    verified=verified,
                    io_budget=io_budget,
                )

            used_page_numbers: set[int] = set()
            ordered_pages = sorted(enumerate(pages, start=1),
                key=lambda pair: _web_positive_int(pair[1].get("pageNumber")) or pair[0])
            for fallback_page_number, raw_page in ordered_pages:
                if not isinstance(raw_page, dict):
                    raise ValueError(f"Web snapshot page {fallback_page_number} must be an object.")
                page_number = _web_positive_int(raw_page.get("pageNumber")) or fallback_page_number
                if page_number in used_page_numbers:
                    raise ValueError(f"Web snapshot contains duplicate pageNumber {page_number}.")
                used_page_numbers.add(page_number)
                if page_range is not None and not page_range[0] <= page_number <= page_range[1]:
                    continue

                raw_html = _verify_web_evidence_entry(
                    archive,
                    archive_entries,
                    raw_page.get("rawHtml"),
                    label=f"page {page_number} rawHtml",
                    verified=verified,
                    io_budget=io_budget,
                )
                normalized_html = _verify_web_evidence_entry(
                    archive,
                    archive_entries,
                    raw_page.get("normalizedHtml"),
                    label=f"page {page_number} normalizedHtml",
                    verified=verified,
                    io_budget=io_budget,
                )
                screenshot_value = raw_page.get("screenshot")
                visual_evidence_value = raw_page.get("visualEvidence")
                if screenshot_value is not None and visual_evidence_value is not None:
                    raise ValueError(f"Web snapshot page {page_number} has conflicting visual evidence")
                screenshot = None
                image_storage_path: str | None = None
                image_width: int | None = None
                image_height: int | None = None
                if screenshot_value is not None or visual_evidence_value is not None:
                    screenshot = _verify_web_evidence_entry(
                        archive,
                        archive_entries,
                        screenshot_value if screenshot_value is not None else visual_evidence_value,
                        label=f"page {page_number} visual evidence",
                        verified=verified,
                        io_budget=io_budget,
                    )
                    rendered_path = page_image_path(
                        storage_dir,
                        source_document_id,
                        page_number,
                        ingestion_run_id,
                    )
                    if rendered_path.exists() or rendered_path.is_symlink():
                        _validate_immutable_rendered_target(
                            rendered_path,
                            sha256=screenshot["sha256"],
                            size_bytes=int(screenshot["sizeBytes"]),
                            io_budget=io_budget,
                        )
                    else:
                        temporary_path = _new_rendered_temporary_path(rendered_path)
                        with archive.open(archive_entries[screenshot["storagePath"]], "r") as source, temporary_path.open("wb") as target:
                            while chunk := source.read(1024 * 1024):
                                target.write(chunk)
                                if io_budget:
                                    io_budget.account(len(chunk))
                            target.flush()
                            os.fsync(target.fileno())
                        _publish_immutable_rendered_file(
                            temporary_path,
                            rendered_path,
                            expected_sha256=screenshot["sha256"],
                            io_budget=io_budget,
                        )
                    image_storage_path = str(rendered_path)
                    image_width = _web_positive_int(screenshot.get("width"))
                    image_height = _web_positive_int(screenshot.get("height"))
                    if image_width is None or image_height is None:
                        detected_width, detected_height = _web_image_dimensions(rendered_path)
                        image_width = image_width or detected_width
                        image_height = image_height or detected_height

                page_index = fallback_page_number - 1
                page_key = _web_string(raw_page.get("pageKey")) or f"page-{page_number:04d}"
                captured_text_blocks = _normalize_web_text_blocks(raw_page.get("textBlocks"), page_key=page_key)
                normalized_html_bytes = archive.read(archive_entries[normalized_html["storagePath"]])
                derived_text_blocks = _derived_web_text_blocks(
                    normalized_html_bytes,
                    page_key=page_key,
                    normalized_html_sha256=normalized_html["sha256"],
                    normalized_html_storage_path=normalized_html["storagePath"],
                )
                text_blocks, ordered_text_blocks = _merge_web_text_blocks(captured_text_blocks, derived_text_blocks)
                sections = _web_sections(ordered_text_blocks, page_key=page_key)
                normalized_text = raw_page.get("normalizedText")
                if not isinstance(normalized_text, str):
                    normalized_text = "\n".join(str(block["text"]) for block in text_blocks)
                block_text = _web_block_text(ordered_text_blocks)
                text_content_source = "capture_normalized_text"
                if block_text:
                    normalized_text = block_text
                    text_content_source = "normalized_html_blocks"
                warnings = [warning for warning in raw_page.get("warnings", []) if isinstance(warning, str)] \
                    if isinstance(raw_page.get("warnings"), list) else []
                if len(normalized_text) > MAX_WEB_TEXT_CHARS:
                    warnings.append(
                        f"Normalized page text exceeded {MAX_WEB_TEXT_CHARS} characters and was truncated deterministically."
                    )
                    normalized_text = normalized_text[:MAX_WEB_TEXT_CHARS]
                content_segments = _web_content_segments(normalized_text, text_blocks)

                tables: list[dict[str, Any]] = []
                raw_tables = raw_page.get("tables") if isinstance(raw_page.get("tables"), list) else []
                for table_index, raw_table in enumerate(raw_tables):
                    table = _normalize_web_table(raw_table, page_key=page_key, table_index=table_index)
                    if table is not None:
                        tables.append(table)

                raw_links = raw_page.get("links") if isinstance(raw_page.get("links"), dict) else {}
                raw_relevant_assets = raw_page.get("relevantAssets", [])
                if not isinstance(raw_relevant_assets, list):
                    raise ValueError(f"Web snapshot page {page_number} relevantAssets must be an array.")
                relevant_assets: list[dict[str, Any]] = []
                for asset_index, raw_asset in enumerate(raw_relevant_assets):
                    if not isinstance(raw_asset, dict):
                        raise ValueError(
                            f"Web snapshot page {page_number} relevant asset {asset_index} must be an object."
                        )
                    asset_reference = _verify_web_evidence_entry(
                        archive,
                        archive_entries,
                        raw_asset,
                        label=f"page {page_number} relevant asset {asset_index}",
                        verified=verified,
                        io_budget=io_budget,
                    )
                    relevant_assets.append({**raw_asset, **asset_reference})

                raw_assets = raw_page.get("imageRegions")
                if not isinstance(raw_assets, list):
                    raw_assets = raw_links.get("assets") if isinstance(raw_links.get("assets"), list) else []
                # Wix src/srcset renditions of one media object describe one
                # visual region. Prefer the largest captured rendition and
                # retain the other URLs as provenance in assetLinks.
                raw_assets = [*sorted(relevant_assets, key=lambda item: int(item["sizeBytes"]), reverse=True),
                              *raw_assets]
                image_regions: list[dict[str, Any]] = []
                seen_image_regions: set[str] = set()
                for asset_index, raw_asset in enumerate(raw_assets):
                    if isinstance(raw_asset, str):
                        identity = raw_asset
                        if identity not in seen_image_regions:
                            image_regions.append({"kind": "html_image", "sourceUrl": raw_asset})
                            seen_image_regions.add(identity)
                        continue
                    if not isinstance(raw_asset, dict):
                        continue
                    kind = _web_string(raw_asset.get("kind")) or "html_image"
                    asset_media_type = _web_string(raw_asset.get("mediaType"))
                    if kind != "image" and kind != "html_image" and not (
                        asset_media_type and asset_media_type.casefold().startswith("image/")
                    ):
                        continue
                    asset_url = _web_string(raw_asset.get("url")) or _web_string(raw_asset.get("finalUrl")) or ""
                    asset_hash = _web_string(raw_asset.get("sha256")) or ""
                    identity = _web_image_resource_key(asset_url) if asset_url else asset_hash or f"index:{asset_index}"
                    if identity in seen_image_regions:
                        continue
                    seen_image_regions.add(identity)
                    region: dict[str, Any] = {
                        "kind": "html_image" if kind == "image" else kind,
                        "imageKey": _web_string(raw_asset.get("imageKey")) or f"{page_key}:image:{asset_index}",
                    }
                    for source_key, output_key in (
                        ("url", "sourceUrl"),
                        ("sourceUrl", "sourceUrl"),
                        ("finalUrl", "finalUrl"),
                        ("mediaType", "mediaType"),
                        ("alt", "alt"),
                        ("title", "title"),
                        ("domPath", "domPath"),
                        ("cssSelector", "cssSelector"),
                        ("sha256", "sha256"),
                    ):
                        if raw_asset.get(source_key) is not None and output_key not in region:
                            region[output_key] = raw_asset[source_key]
                    bbox = _web_bbox(raw_asset.get("boundingBox"))
                    if bbox is not None:
                        region["boundingBox"] = bbox
                    if raw_asset.get("storagePath") is not None and raw_asset.get("sha256") is not None:
                        asset_reference = _verify_web_evidence_entry(
                            archive,
                            archive_entries,
                            raw_asset,
                            label=f"page {page_number} image asset {asset_index}",
                            verified=verified,
                            io_budget=io_budget,
                        )
                        region["archiveStoragePath"] = asset_reference["storagePath"]
                        region["sha256"] = asset_reference["sha256"]
                    image_regions.append(region)

                requested_url = _web_string(raw_page.get("url"))
                normalized_url = _web_string(raw_page.get("normalizedUrl"))
                final_url = _web_string(raw_page.get("finalUrl"))
                canonical_url = _web_string(raw_page.get("canonicalUrl"))
                source_url = final_url or normalized_url or requested_url or canonical_url
                final_url = final_url or source_url
                source_title = _web_string(raw_page.get("sourceTitle")) or _web_string(raw_page.get("title"))
                captured_at = _web_string(raw_page.get("capturedAt")) or retrieved_at
                source_metadata = {
                    "kind": "web_snapshot",
                    "pageKey": page_key,
                    "rootSourceUrl": root_source_url,
                    "sourceUrl": source_url,
                    "requestedUrl": requested_url,
                    "normalizedUrl": normalized_url,
                    "finalUrl": final_url,
                    "canonicalUrl": canonical_url or source_url,
                    "sourceTitle": source_title,
                    "capturedAt": captured_at,
                    "snapshotSha256": snapshot_sha256,
                    "contentSha256": raw_html["sha256"],
                    "semanticSha256": _web_string(raw_page.get("semanticSha256")),
                    "rawHtmlSha256": raw_html["sha256"],
                    "normalizedHtmlSha256": normalized_html["sha256"],
                    "locale": _web_string(raw_page.get("locale")),
                    "statusCode": raw_page.get("statusCode"),
                    "contentType": _web_string(raw_page.get("contentType")),
                    "captureRenderer": capture_renderer,
                    "etag": _web_string(raw_page.get("etag")),
                    "lastModified": _web_string(raw_page.get("lastModified")),
                }
                source_metadata = {key: value for key, value in source_metadata.items() if value is not None}
                status_code = raw_page.get("statusCode")
                successful_status = isinstance(status_code, int) and 200 <= status_code < 400
                confidence = 0.98 if successful_status and (normalized_text.strip() or tables) else 0.55
                if isinstance(status_code, int) and not successful_status:
                    warnings.append(f"Captured page returned HTTP status {status_code}.")

                yield PageArtifact(
                        page_number=page_number,
                        width=image_width,
                        height=image_height,
                        image_storage_path=image_storage_path,
                        text_content=normalized_text or None,
                        artifact={
                            "parser": self.name,
                            "mode": "http_ssr_dom",
                            "mediaType": media_type,
                            "source": source_metadata,
                            "regions": [],
                            "textBlocks": text_blocks,
                            "sections": sections,
                            "tables": tables,
                            "imageRegions": image_regions,
                            "warnings": warnings,
                            "confidence": confidence,
                            "webSnapshot": {
                                "schemaVersion": WEB_SNAPSHOT_SCHEMA_VERSION,
                                "capture": capture_metadata,
                                "snapshotSha256": snapshot_sha256,
                                "pageKey": page_key,
                                "pageIndex": page_index,
                                "pageCount": len(pages),
                                "textContentSource": text_content_source,
                                "discoveryArtifactCount": len(discovery_artifacts),
                                "contentSegments": content_segments,
                                "hreflang": raw_page.get("hreflang") if isinstance(raw_page.get("hreflang"), list) else [],
                                "nextLinks": raw_links.get("next") if isinstance(raw_links.get("next"), list) else [],
                                "assetLinks": raw_links.get("assets") if isinstance(raw_links.get("assets"), list) else [],
                                "relevantAssets": relevant_assets,
                                "rawHtml": raw_html,
                                "normalizedHtml": normalized_html,
                                "screenshot": screenshot if screenshot_value is not None else None,
                                "visualEvidence": screenshot if visual_evidence_value is not None else None,
                                "visualEvidenceKind": "source_derived" if visual_evidence_value is not None else
                                    "captured_screenshot" if screenshot_value is not None else None,
                            },
                        },
                )


class DoclingParser:
    name = "docling"
    supported_suffixes = {".pdf", ".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff", ".bmp"}

    def can_parse(self, media_type: str, path: Path) -> bool:
        return (
            media_type == "application/pdf"
            or media_type.startswith("image/")
            or path.suffix.lower() in self.supported_suffixes
        )

    def _converter(self, *, pipeline_cls: Any = None, table_structure: bool = True,
                   page_images: bool = True) -> Any:
        try:
            from docling.datamodel.base_models import InputFormat
            from docling.datamodel.pipeline_options import PdfPipelineOptions, TableFormerMode
            from docling.datamodel.accelerator_options import AcceleratorDevice, AcceleratorOptions
            from docling.document_converter import DocumentConverter, ImageFormatOption, PdfFormatOption
            from .model_provenance import model_directory

            pipeline_options = PdfPipelineOptions()
            pipeline_options.artifacts_path = model_directory()
            pipeline_options.accelerator_options = AcceleratorOptions(num_threads=1, device=AcceleratorDevice.CPU)
            pipeline_options.enable_remote_services = False
            # With Docling OCR disabled, scan text clusters have no native PDF
            # cells. Keep their observed layout boxes for our recorded OCR.
            pipeline_options.layout_options.keep_empty_clusters = True
            # OCR belongs to the recorded, region-specific pipeline. Docling
            # provides layout/native text only; no hidden engine fallback.
            pipeline_options.do_ocr = False
            pipeline_options.do_table_structure = table_structure
            pipeline_options.generate_page_images = page_images
            pipeline_options.generate_picture_images = page_images
            pipeline_options.images_scale = 2.0
            if hasattr(pipeline_options, "table_structure_options"):
                pipeline_options.table_structure_options.mode = TableFormerMode.ACCURATE
            from docling.datamodel.pipeline_options import TesseractCliOcrOptions
            from docling.backend.pypdfium2_backend import PyPdfiumDocumentBackend
            pipeline_options.ocr_options = TesseractCliOcrOptions(lang=["eng", "por"])

            format_options: dict[Any, Any] = {}
            allowed_formats: list[Any] = []
            pdf_format = getattr(InputFormat, "PDF", None)
            image_format = getattr(InputFormat, "IMAGE", None)
            if pdf_format is not None:
                allowed_formats.append(pdf_format)
                # The threaded docling-parse backend loads the complete source
                # into native memory even for a one-page range. PDFium keeps
                # the immutable original file open and reads selected pages.
                format_options[pdf_format] = PdfFormatOption(pipeline_options=pipeline_options,
                    backend=PyPdfiumDocumentBackend, **({'pipeline_cls': pipeline_cls} if pipeline_cls else {}))
            if image_format is not None:
                allowed_formats.append(image_format)
                format_options[image_format] = ImageFormatOption(pipeline_options=pipeline_options)
            return DocumentConverter(allowed_formats=allowed_formats or None, format_options=format_options or None)
        except ModuleNotFoundError as error:
            raise RuntimeError("Docling is required for ingestion. Install workers/ingestion with the docling dependency.") from error
        except Exception as error:
            raise RuntimeError("Invalid qualified Docling configuration; OCR fallback is prohibited") from error

    def _page_items(self, document: Any) -> dict[int, Any]:
        pages = _obj_value(document, "pages", {})
        if isinstance(pages, dict):
            indexed: dict[int, Any] = {}
            for page_no, page in pages.items():
                try:
                    normalized_page_no = int(page_no)
                except (TypeError, ValueError):
                    continue
                if normalized_page_no >= 1:
                    indexed[normalized_page_no] = page
            return indexed
        if isinstance(pages, list):
            indexed: dict[int, Any] = {}
            for index, page in enumerate(pages, start=1):
                page_no = _number(_obj_value(page, "page_no"))
                indexed[int(page_no) if page_no else index] = page
            return indexed
        return {1: None}

    def _save_page_image(
        self,
        page: Any,
        *,
        storage_dir: Path,
        source_document_id: str,
        page_number: int,
        ingestion_run_id: str | None = None,
    ) -> tuple[str | None, int | None, int | None]:
        image = _obj_value(page, "image")
        pil_image = _obj_value(image, "pil_image")
        if pil_image is None:
            return None, None, None

        rendered_path = page_image_path(
            storage_dir,
            source_document_id,
            page_number,
            ingestion_run_id,
        )
        temporary_path = _new_rendered_temporary_path(rendered_path)
        try:
            pil_image.save(temporary_path, format="PNG")
            with temporary_path.open("rb") as rendered:
                os.fsync(rendered.fileno())
            _publish_immutable_rendered_file(temporary_path, rendered_path)
        finally:
            temporary_path.unlink(missing_ok=True)
        width, height = getattr(pil_image, "size", (None, None))
        return str(rendered_path), int(width) if width else None, int(height) if height else None

    def _docling_version(self) -> str | None:
        try:
            import docling
        except Exception:
            return None
        version = getattr(docling, "__version__", None)
        return str(version) if version else None

    def _item_metadata(self, item: Any, level: int) -> dict[str, Any]:
        metadata: dict[str, Any] = {
            "doclingType": type(item).__name__,
            "level": level,
        }
        label = _obj_value(item, "label")
        if label is not None:
            metadata["label"] = str(label)
        self_ref = _obj_value(item, "self_ref")
        if isinstance(self_ref, str):
            metadata["selfRef"] = self_ref
        return metadata

    def _collect_items(self, document: Any) -> tuple[dict[int, list[dict[str, Any]]], dict[int, list[dict[str, Any]]]]:
        text_blocks_by_page: dict[int, list[dict[str, Any]]] = {}
        tables_by_page: dict[int, list[dict[str, Any]]] = {}
        page_sizes = {page_no: _page_size(page) for page_no, page in self._page_items(document).items()}

        try:
            iterator = document.iterate_items()
        except Exception:
            iterator = []

        for item, level in iterator:
            page_number = _page_number_from_item(item)
            page_width, page_height = page_sizes.get(page_number, (None, None))
            type_name = type(item).__name__

            if type_name == "TableItem" or _table_cells(item):
                rows = _table_rows_from_cells(item, page_width=page_width, page_height=page_height)
                if not rows:
                    rows = _dataframe_rows(item, document)
                table_text = "\n".join(row["text"] for row in rows if row.get("text"))
                table_index = len(tables_by_page.setdefault(page_number, []))
                table: dict[str, Any] = {
                    "kind": "docling_table",
                    "renderedTableKey": f"docling-page-{page_number}-table-{table_index}",
                    "extractor": self.name,
                    "extractorVersion": self._docling_version(),
                    "tableIndex": table_index,
                    "rows": rows,
                    "text": table_text,
                    "confidence": None,
                    **self._item_metadata(item, level),
                }
                bbox = _item_bbox(item, page_width=page_width, page_height=page_height)
                if bbox is not None:
                    table["boundingBox"] = bbox
                tables_by_page[page_number].append(table)
                continue

            text = _clean_text(_obj_value(item, "text"))
            if type_name in {"PictureItem", "GroupItem", "ListGroup", "KeyValueItem"}:
                continue
            block: dict[str, Any] = {
                "kind": "docling_text",
                "text": text,
                "confidence": None,
                **self._item_metadata(item, level),
            }
            bbox = _item_bbox(item, page_width=page_width, page_height=page_height)
            if bbox is not None:
                block["boundingBox"] = bbox
            text_blocks_by_page.setdefault(page_number, []).append(block)

        for blocks in text_blocks_by_page.values():
            blocks.sort(key=lambda block: (block.get("boundingBox", {}).get("y", 0), block.get("boundingBox", {}).get("x", 0)))

        return text_blocks_by_page, tables_by_page

    def _layout_pages(
        self,
        media_type: str,
        path: Path,
        storage_dir: Path,
        source_document_id: str,
        ingestion_run_id: str | None = None,
        *,
        converter: Any = None,
        page_range: tuple[int, int] | None = None,
    ) -> list[PageArtifact]:
        converter = converter or self._converter()
        result = converter.convert(path, page_range=page_range) if page_range else converter.convert(path)
        document = getattr(result, "document", None)
        if document is None:
            raise RuntimeError("Docling conversion did not return a document.")

        exported = _exported_document(document)
        warnings = _docling_error_summary(getattr(result, "errors", []))
        status = getattr(result, "status", None)
        page_items = self._page_items(document)
        text_blocks_by_page, tables_by_page = self._collect_items(document)
        page_numbers = sorted(set(page_items) | set(text_blocks_by_page) | set(tables_by_page) or {1})

        artifacts: list[PageArtifact] = []
        for page_number in page_numbers:
            page = page_items.get(page_number)
            width, height = _page_size(page)
            image_storage_path, image_width, image_height = self._save_page_image(
                page,
                storage_dir=storage_dir,
                source_document_id=source_document_id,
                page_number=page_number,
                ingestion_run_id=ingestion_run_id,
            )
            if image_storage_path is None and media_type.startswith("image/") and page_number == 1:
                image_storage_path = str(path)
            # Stored evidence geometry uses rendered source pixels; PDF points
            # remain in normalized Docling boxes and must not replace pixels.
            width = image_width or width
            height = image_height or height

            text_blocks = text_blocks_by_page.get(page_number, [])
            tables = tables_by_page.get(page_number, [])
            text_content = "\n".join(block["text"] for block in text_blocks if block.get("text"))
            image_regions = []
            for picture in _obj_value(document, "pictures", []) or []:
                if _page_number_from_item(picture) == page_number:
                    page_width, page_height = _page_size(page)
                    picture_box = _item_bbox(picture, page_width=page_width, page_height=page_height)
                    if picture_box:
                        image_regions.append({"kind": "docling_picture", "role": "picture", "boundingBox": picture_box})
            if not image_regions and image_storage_path:
                image_regions = [
                {
                    "kind": "docling_page_image",
                    "boundingBox": {"x": 0, "y": 0, "width": 1, "height": 1},
                }
                ]
            layout_regions = []
            for result_page in getattr(result, "pages", []) or []:
                if _obj_value(result_page, "page_no") != page_number:
                    continue
                layout = _obj_value(_obj_value(result_page, "predictions"), "layout")
                page_width, page_height = _page_size(result_page)
                for cluster in _obj_value(layout, "clusters", []) or []:
                    box = _bbox_from_docling(_obj_value(cluster, "bbox"), page_width=page_width, page_height=page_height)
                    if not box:
                        continue
                    label = str(_obj_value(cluster, "label", "unknown")).lower()
                    role = "table" if label == "table" else "picture" if label == "picture" else "text" if label in {
                        "text", "title", "section_header", "caption", "list_item", "paragraph", "code"} else "unknown"
                    region = {"role": role, "boundingBox": box, "layoutLabel": label,
                              "layoutConfidence": _number(_obj_value(cluster, "confidence")), "layoutText": ""}
                    if role == "table":
                        matching = next((table for table in tables if table.get("boundingBox") == box), None)
                        if matching:
                            region.update({"layoutText": matching["text"], "rows": matching["rows"],
                                           "headers": matching.get("headers")})
                    layout_regions.append(region)
            if layout_regions:
                # Preserve source-native orphan text objects, without turning
                # any unclassified picture into an ordinary text region.
                for block in text_blocks:
                    if block.get("boundingBox") and not any(region["boundingBox"] == block["boundingBox"] for region in layout_regions):
                        layout_regions.append({"role": "text", "boundingBox": block["boundingBox"], "layoutText": block["text"]})
                unique_regions = {}
                for region in layout_regions:
                    key = json.dumps([region["role"], region["boundingBox"]], sort_keys=True)
                    unique_regions.setdefault(key, region)
                layout_regions = list(unique_regions.values())

            artifacts.append(
                PageArtifact(
                    page_number=page_number,
                    width=width,
                    height=height,
                    image_storage_path=image_storage_path,
                    text_content=text_content or None,
                    artifact={
                        "parser": self.name,
                        "mode": "docling_document",
                        "mediaType": media_type,
                        "regions": layout_regions,
                        "textBlocks": text_blocks,
                        "tables": tables,
                        "imageRegions": image_regions,
                        "warnings": warnings,
                        "confidence": None,
                        "docling": {
                            "version": self._docling_version(),
                            "pdfBackend": "docling.backend.pypdfium2_backend.PyPdfiumDocumentBackend",
                            "status": str(status) if status is not None else None,
                            "pageCount": len(page_numbers),
                            "exportKeys": sorted(exported.keys()),
                        },
                    },
                )
            )

        return artifacts

    def iter_parse(
        self, media_type: str, path: Path, storage_dir: Path,
        source_document_id: str, ingestion_run_id: str | None = None,
        *, page_range: tuple[int, int] | None = None, receipts: WorkReceipts | None = None,
    ) -> Iterator[PageArtifact]:
        is_pdf = media_type == "application/pdf" or path.suffix.casefold() == ".pdf"
        if is_pdf and path.stat().st_size > MAX_SOURCE_PDF_BYTES:
            raise ValueError("Source PDF exceeds the 10 GB upload bound")
        count = native_pdf_page_count(path) if is_pdf else 1
        first, last = page_range or (1, count)
        if (any(isinstance(value, bool) or not isinstance(value, int) for value in (first, last))
                or not 1 <= first <= last <= count or (page_range is not None and last - first >= 256)):
            raise ValueError("Selected source page range is invalid or exceeds 256 pages")
        if is_pdf and receipts is not None:
            from .pdf_stages import staged_pdf_page
            for page_number in range(first, last + 1):
                yield staged_pdf_page(path, storage_dir, source_document_id, ingestion_run_id,
                                      page_number, receipts)
            return
        from .ocr_regions import engine_manifest
        manifest = engine_manifest()
        converter = self._converter()
        for page_number in range(first, last + 1):
            # One Docling result and one rendered page live at a time. The
            # converter/model is reused; document-level markdown is never OCR.
            pages = self._layout_pages(media_type, path, storage_dir, source_document_id, ingestion_run_id,
                converter=converter, page_range=(page_number, page_number) if is_pdf else None)
            if len(pages) != 1 or pages[0].page_number != page_number:
                raise RuntimeError("Bounded Docling conversion returned unexpected page identity")
            yield self._ocr_page(pages[0], path, source_document_id, is_pdf=is_pdf, manifest=manifest)

    def _ocr_page(self, page: PageArtifact, path: Path, source_document_id: str, *,
                  is_pdf: bool, manifest: dict[str, Any] | None = None) -> PageArtifact:
        from PIL import Image
        from .ocr_regions import engine_manifest, extract_region_set, admitted_region_tables, classify_regions, uncovered_text_regions, native_aligned_text_rows
        manifest = manifest if manifest is not None else engine_manifest()
        page_number = page.page_number
        native = native_pdf_text(path, page_number) if is_pdf else []
        native_layout_text = native_pdf_layout_text(path, page_number) if is_pdf else ""
        if not page.image_storage_path:
            raise RuntimeError("Region OCR requires rendered source evidence")
        with Image.open(page.image_storage_path) as image:
            from .evidence import MAX_IMAGE_PIXELS
            if image.width * image.height > MAX_IMAGE_PIXELS:
                raise ValueError("Rendered page exceeds bounded pixel count")
            image.load()
            layout_regions = classify_regions(page.artifact)
            native_rows = native_aligned_text_rows(native,layout_regions)
            if native_rows:
                def inside_native_row(region: dict[str, Any]) -> bool:
                    if region["role"] not in {"text","unknown"}:
                        return False
                    box=region["boundingBox"]
                    cx,cy=box["x"]+box["width"]/2,box["y"]+box["height"]/2
                    return any(row["boundingBox"]["x"]<=cx<=row["boundingBox"]["x"]+row["boundingBox"]["width"] and
                        row["boundingBox"]["y"]<=cy<=row["boundingBox"]["y"]+row["boundingBox"]["height"] for row in native_rows)
                layout_regions = [region for region in layout_regions if not inside_native_row(region)] + native_rows
            added_regions = uncovered_text_regions(image, layout_regions,
                [picture["boundingBox"] for picture in page.artifact.get("imageRegions",[]) if picture.get("kind")=="docling_picture"]
                + [region["boundingBox"] for region in layout_regions if region["role"]=="picture"])
            layout_artifact = {**page.artifact,"regions":[*layout_regions,*added_regions]}
            regions = extract_region_set(image, layout_artifact, manifest=manifest, native_blocks=native)
            width, height = image.size
        regions.update({"sourceDocumentId": source_document_id, "pageNumber": page_number})
        from .pdf_objects import native_pdf_vectors
        vectors = native_pdf_vectors(path, page_number, width, height) if is_pdf else None
        artifact = {**page.artifact, "mode": "region_grounded_v2", "ocrRegionSet": regions,
                    "nativeTextBlocks": native, "engineManifest": manifest}
        if native_layout_text:
            # Source-native text is review evidence, not an admitted OCR
            # transcript. The reviewer must compare it with page pixels.
            artifact["nativeLayoutText"] = native_layout_text
        if vectors is not None:
            artifact["nativePdfObjects"] = vectors
        artifact["textBlocks"] = [
            {"kind": "admitted_region_text", "text": r["admittedText"], "boundingBox": r["boundingBox"],
             "regionId": r["regionId"], "admissionBasis": r["admissionBasis"]}
            for r in regions["regions"] if r["ordinaryProse"] and r["role"] == "text"
        ]
        # Table rows survive only a qualified table-structure admission.
        artifact["tables"] = admitted_region_tables(regions["regions"])
        return replace(page, width=width, height=height,
            text_content="\n".join(r["admittedText"] for r in regions["regions"] if r["ordinaryProse"]) or None,
            artifact=artifact)

    def parse(self, media_type: str, path: Path, storage_dir: Path, source_document_id: str,
              ingestion_run_id: str | None = None) -> list[PageArtifact]:
        return list(self.iter_parse(media_type, path, storage_dir, source_document_id, ingestion_run_id))


def native_pdf_page_count(path: Path) -> int:
    result = subprocess.run(["pdfinfo", str(path)], capture_output=True, text=True, timeout=60,
                            env={**os.environ, "LC_ALL": "C"})
    if result.returncode:
        raise RuntimeError("Native PDF inspection failed")
    match = re.search(r"^Pages:\s*(\d+)\s*$", result.stdout, re.MULTILINE)
    if not match or not 1 <= int(match[1]) <= 100000:
        raise ValueError("PDF page count is unavailable or exceeds the bounded document limit")
    return int(match[1])


def native_pdf_layout_text(path: Path, page_number: int) -> str:
    from .pdf_page_input import isolated_pdf_page
    with isolated_pdf_page(path, page_number) as selected, tempfile.TemporaryDirectory(prefix="native-pdf-layout-") as directory:
        output = Path(directory) / "page.txt"
        process = subprocess.run(["pdftotext", "-f", "1", "-l", "1", "-layout", "-nopgbrk",
                                  str(selected), str(output)], capture_output=True, timeout=60)
        if process.returncode or not output.is_file():
            raise RuntimeError("Native PDF layout text extraction failed")
        if output.stat().st_size > 2 * 1024 * 1024:
            raise ValueError("Native PDF page layout text exceeds output bound")
        return output.read_text(encoding="utf-8", errors="replace")


def native_pdf_text(path: Path, page_number: int) -> list[dict[str, Any]]:
    from .pdf_page_input import isolated_pdf_page
    # Poppler may scan unrelated bytes in a large source even with -f/-l.
    # Feed it one lossless page-object copy; retain original page coordinates
    # and identity in every returned citation. No original is rewritten.
    with isolated_pdf_page(path,page_number) as selected, tempfile.TemporaryDirectory(prefix="native-pdf-text-") as directory:
        output = Path(directory) / "page.xml"
        process = subprocess.run(["pdftotext", "-f", "1", "-l", "1", "-bbox-layout", str(selected), str(output)],
                                 capture_output=True, timeout=60)
        if process.returncode or not output.is_file():
            raise RuntimeError("Positioned native PDF text extraction failed")
        if output.stat().st_size > 4 * 1024 * 1024:
            raise ValueError("Native PDF page text exceeds output bound")
        root = ElementTree.parse(output).getroot()
    namespace = {"x": "http://www.w3.org/1999/xhtml"}
    page = root.find(".//x:page", namespace)
    if page is None:
        raise ValueError("Native PDF text has no page bounds")
    width, height = float(page.attrib["width"]), float(page.attrib["height"])
    if not all(math.isfinite(value) and value > 0 for value in (width, height)):
        raise ValueError("Native PDF text page dimensions are invalid")
    blocks = []
    for line in page.findall(".//x:line", namespace):
        text = " ".join(word.text or "" for word in line.findall("x:word", namespace)).strip()
        if not text:
            continue
        if len(blocks) >= 4096:
            raise ValueError("Native PDF page exceeds bounded positioned lines")
        left, top, right, bottom = [float(line.attrib[k]) for k in ("xMin", "yMin", "xMax", "yMax")]
        blocks.append({"text": text, "boundingBox": normalize_bbox(left, top, right - left, bottom - top, width, height), "origin": "source_native",
            "pdfObject":{"kind":"positioned_text_line","pageNumber":page_number,"coordinateSystem":"PDF_TOP_LEFT_POINTS",
                         "nativeInputMethod":"lossless_selected_page_objects_v1",
                         "boundingBox":[left,top,right,bottom],"pageDimensions":[width,height],
                         "pdfToNormalized":[1/width,0,0,0,1/height,0]}})
    return blocks


def iter_document_pages(media_type: str, path: Path, storage_dir: Path, source_document_id: str,
                        ingestion_run_id: str | None = None, *,
                        page_range: tuple[int, int] | None = None,
                        io_budget: EvidenceIoBudget | None = None,
                        receipts: WorkReceipts | None = None) -> Iterator[PageArtifact]:
    for parser in default_parsers():
        if parser.can_parse(media_type, path):
            if isinstance(parser, DoclingParser):
                yield from parser.iter_parse(media_type, path, storage_dir, source_document_id,
                                             ingestion_run_id, page_range=page_range, receipts=receipts)
            elif isinstance(parser, WebSnapshotParser):
                yield from parser.iter_parse(media_type, path, storage_dir, source_document_id,
                    ingestion_run_id, page_range=page_range, io_budget=io_budget, receipts=receipts)
            else:
                if page_range is not None:
                    raise ValueError("Selected source page range requires the Docling parser")
                yield from parser.parse(media_type, path, storage_dir, source_document_id, ingestion_run_id)
            return
    raise RuntimeError(f"No parser available for {media_type}")


class FallbackParser:
    name = "fallback"

    def can_parse(self, media_type: str, path: Path) -> bool:
        return True

    def parse(
        self,
        media_type: str,
        path: Path,
        storage_dir: Path,
        source_document_id: str,
        ingestion_run_id: str | None = None,
    ) -> list[PageArtifact]:
        return [
            PageArtifact(
                page_number=1,
                width=None,
                height=None,
                image_storage_path=None,
                text_content=None,
                artifact={
                    "parser": self.name,
                    "mediaType": media_type,
                    "regions": [],
                    "textBlocks": [],
                    "tables": [],
                    "imageRegions": [],
                    "warnings": ["No parser recognized this file. Stored a placeholder artifact."],
                    "confidence": 0.05,
                },
            )
        ]


def default_parsers() -> list[DocumentParser]:
    return [
        WebSnapshotParser(),
        DoclingParser(),
        FallbackParser(),
    ]


def parse_document(
    media_type: str,
    path: Path,
    storage_dir: Path,
    source_document_id: str,
    ingestion_run_id: str | None = None,
) -> list[PageArtifact]:
    for parser in default_parsers():
        if parser.can_parse(media_type, path):
            return parser.parse(
                media_type,
                path,
                storage_dir,
                source_document_id,
                ingestion_run_id,
            )
    raise RuntimeError(f"No parser available for {media_type} at {path}")
