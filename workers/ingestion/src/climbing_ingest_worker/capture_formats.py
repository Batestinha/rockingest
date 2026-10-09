"""Bounded transport validation. No archive path is ever used as an output path."""
from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path, PurePosixPath
import stat
import unicodedata
import zipfile
from xml.etree import ElementTree

MAX_ENTRIES = 500
MAX_BYTES = 10_000_000_000
MAX_RATIO = 100
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
EXTENSIONS = {".pdf": "application/pdf", ".docx": DOCX, ".png": "image/png", ".jpg": "image/jpeg",
              ".jpeg": "image/jpeg", ".webp": "image/webp", ".tif": "image/tiff", ".tiff": "image/tiff", ".bmp": "image/bmp"}


class PreparationError(ValueError):
    def __init__(self, code: str, *, diagnostics: dict | None = None):
        self.code = code
        self.diagnostics = diagnostics
        super().__init__(code)


def normalized_entry(name: str) -> str:
    value = unicodedata.normalize("NFC", name)
    parts = value.rstrip("/").split("/")
    if (not value or "\\" in value or any(ord(c) < 32 or ord(c) == 127 for c in value)
            or value.startswith("/") or any(p in {"", ".", ".."} or ":" in p for p in parts)):
        raise PreparationError("archive_unsafe_path")
    return str(PurePosixPath(*parts))


def signature(path: Path, media_type: str) -> None:
    with path.open("rb") as handle:
        header = handle.read(16)
    valid = {
        "application/pdf": header.startswith(b"%PDF-"),
        DOCX: header.startswith(b"PK\x03\x04"),
        "image/png": header.startswith(b"\x89PNG\r\n\x1a\n"),
        "image/jpeg": header.startswith(b"\xff\xd8\xff"),
        "image/webp": header[:4] == b"RIFF" and header[8:12] == b"WEBP",
        "image/tiff": header[:4] in {b"II*\x00", b"MM\x00*"},
        "image/bmp": header.startswith(b"BM"),
    }
    if not valid.get(media_type):
        raise PreparationError("capture_signature_mismatch")


def extract_archive(source: Path, destination: Path, *, docx: bool = False) -> list[dict]:
    """Validate all entries, then stream all bytes with real output accounting.

    Callers publish memberships only after this returns. Partial scratch output
    belongs to the failed attempt and is never visible as a child capture.
    """
    destination.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(source) as archive:
        entries = archive.infolist()
        if not entries or len(entries) > MAX_ENTRIES:
            raise PreparationError("archive_entry_limit")
        seen, planned, declared = set(), [], 0
        for entry in entries:
            name = normalized_entry(entry.filename)
            mode = entry.external_attr >> 16
            if (name in seen or entry.flag_bits & 1 or stat.S_IFMT(mode) not in {0, stat.S_IFREG, stat.S_IFDIR}
                    or entry.compress_type not in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}):
                raise PreparationError("archive_invalid_entry")
            seen.add(name)
            if entry.file_size > MAX_BYTES or entry.file_size > MAX_RATIO * max(1, entry.compress_size):
                raise PreparationError("archive_compression_limit")
            declared += entry.file_size
            if declared > MAX_BYTES:
                raise PreparationError("archive_output_limit")
            suffix = PurePosixPath(name).suffix.casefold()
            if suffix in {".zip", ".7z", ".rar", ".tar", ".gz", ".bz2", ".xz"}:
                raise PreparationError("archive_nested_transport")
            if not entry.is_dir():
                planned.append((entry, name, EXTENSIONS.get(suffix)))
        output, total = [], 0
        for index, (entry, name, media_type) in enumerate(planned):
            target = destination / str(index)
            digest, size = hashlib.sha256(), 0
            with archive.open(entry) as received, target.open("xb") as handle:
                while block := received.read(1024 * 1024):
                    size += len(block)
                    total += len(block)
                    if total > MAX_BYTES or size > entry.file_size or size > MAX_RATIO * max(1, entry.compress_size):
                        raise PreparationError("archive_output_limit")
                    digest.update(block)
                    handle.write(block)
                if size != entry.file_size:
                    raise PreparationError("archive_size_mismatch")
                handle.flush()
                os.fsync(handle.fileno())
            target.chmod(0o400)
            with target.open("rb") as handle:
                prefix = handle.read(512)
            nested = prefix.startswith((b'PK',b'7z\xbc\xaf\x27\x1c',b'Rar!\x1a\x07',b'\x1f\x8b',b'BZh',b'\xfd7zXZ\x00')) or prefix[257:262]==b'ustar'
            if not docx and nested:
                if media_type != DOCX:
                    raise PreparationError("archive_nested_transport")
                # A renamed nested ZIP is not a DOCX transport member. Validate
                # its OOXML boundary before exposing any archive memberships.
                validate_docx(target,destination/f'docx-{index}')
            if media_type and not docx:
                signature(target, media_type)
            output.append({"path": target, "name": name, "mediaType": media_type, "sha256": digest.hexdigest(), "sizeBytes": size})
        if not docx and not any(item["mediaType"] for item in output):
            raise PreparationError("archive_no_supported_sources")
        return output


def validate_docx(source: Path, scratch: Path) -> None:
    entries = extract_archive(source, scratch, docx=True)
    by_name = {entry["name"]: entry for entry in entries}
    if not {"[Content_Types].xml", "_rels/.rels", "word/document.xml"} <= by_name.keys():
        raise PreparationError("docx_invalid_package")
    for name, entry in by_name.items():
        if any(part in name.casefold() for part in ("vbaproject", "activex/", "embeddings/")):
            raise PreparationError("docx_active_content")
        if name.endswith((".xml", ".rels")):
            if entry["sizeBytes"] > 16 * 1024 * 1024:
                raise PreparationError("docx_xml_limit")
            data = entry["path"].read_bytes()
            if b"<!DOCTYPE" in data.upper() or b"<!ENTITY" in data.upper():
                raise PreparationError("docx_external_content")
            root = ElementTree.fromstring(data)
            instructions = ' '.join((node.text or '') for node in root.iter()
                if node.tag.rsplit('}', 1)[-1] in {'instrText', 'fldSimple'})
            instructions += ' ' + ' '.join(value for node in root.iter() for key, value in node.attrib.items()
                if key.rsplit('}', 1)[-1] == 'instr')
            if re.search(r'\b(?:INCLUDETEXT|INCLUDEPICTURE|DDEAUTO|DDE|LINK|DATABASE)\b', instructions, re.I):
                raise PreparationError('docx_external_content')
            for node in root.iter():
                if node.attrib.get("TargetMode", "").casefold() == "external":
                    # Ordinary document hyperlinks remain allowed. Content
                    # imports, remote templates and external pictures do not.
                    if not node.attrib.get("Type", "").endswith("/hyperlink"):
                        raise PreparationError("docx_external_content")
                if "macroenabled" in node.attrib.get("ContentType", "").casefold():
                    raise PreparationError("docx_active_content")
    types = ElementTree.parse(by_name["[Content_Types].xml"]["path"])
    if not any(n.attrib.get("PartName") == "/word/document.xml" and n.attrib.get("ContentType") ==
               "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml" for n in types.iter()):
        raise PreparationError("docx_invalid_content_type")
