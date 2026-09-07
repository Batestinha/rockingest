from __future__ import annotations

import hashlib
import json
import os
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable


def sha256_bytes(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def canonical_json_bytes(value: Any) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")


def archive_blob_path(sha256: str) -> str:
    return f"blobs/sha256/{sha256[:2]}/{sha256}"


@dataclass(frozen=True)
class StoredContent:
    sha256: str
    storage_path: Path
    size_bytes: int
    archive_path: str


class ContentAddressedStore:
    def __init__(self, storage_dir: Path):
        self.root = storage_dir.resolve() / "web-capture"

    def _immutable_write(self, path: Path, content: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{path.name}.",
            suffix=".partial",
            dir=path.parent,
        )
        temporary_path = Path(temporary_name)
        try:
            with os.fdopen(descriptor, "wb", closefd=True) as handle:
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            temporary_path.chmod(0o400)
            try:
                os.link(temporary_path, path)
            except FileExistsError:
                if (
                    path.is_symlink()
                    or not path.is_file()
                    or path.stat().st_size != len(content)
                    or self._sha256_file(path) != sha256_bytes(content)
                ):
                    raise RuntimeError(f"Content-addressed path collision at {path}.")
            else:
                self._sync_directory(path.parent)
        finally:
            temporary_path.unlink(missing_ok=True)

    def put_blob(self, content: bytes) -> StoredContent:
        digest = sha256_bytes(content)
        path = self.root / "blobs" / "sha256" / digest[:2] / digest
        self._immutable_write(path, content)
        return StoredContent(digest, path, len(content), archive_blob_path(digest))

    def put_manifest(self, manifest: dict[str, Any]) -> StoredContent:
        content = canonical_json_bytes(manifest)
        digest = sha256_bytes(content)
        path = self.root / "manifests" / "sha256" / digest[:2] / f"{digest}.json"
        self._immutable_write(path, content)
        return StoredContent(digest, path, len(content), "manifest.json")

    def put_archive(
        self,
        *,
        manifest_content: StoredContent,
        evidence: Iterable[StoredContent],
    ) -> StoredContent:
        temporary_dir = self.root / "tmp"
        temporary_dir.mkdir(parents=True, exist_ok=True)
        file_descriptor, temporary_name = tempfile.mkstemp(prefix="snapshot-", suffix=".zip", dir=temporary_dir)
        os.close(file_descriptor)
        temporary_path = Path(temporary_name)
        try:
            unique_evidence = {item.archive_path: item for item in evidence}
            with zipfile.ZipFile(
                temporary_path,
                mode="w",
                compression=zipfile.ZIP_DEFLATED,
                compresslevel=6,
            ) as archive:
                self._write_zip_entry(archive, "manifest.json", manifest_content.storage_path.read_bytes())
                for archive_path in sorted(unique_evidence):
                    item = unique_evidence[archive_path]
                    self._write_zip_entry(archive, archive_path, item.storage_path.read_bytes())

            with temporary_path.open("rb") as archive_handle:
                os.fsync(archive_handle.fileno())
            temporary_path.chmod(0o400)

            digest = self._sha256_file(temporary_path)
            target = self.root / "archives" / "sha256" / digest[:2] / f"{digest}.zip"
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                # Publish without ever replacing an existing immutable path.
                # A concurrent writer either creates the path first or verifies
                # the exact same completed archive below.
                os.link(temporary_path, target)
            except FileExistsError:
                if (
                    target.is_symlink()
                    or not target.is_file()
                    or target.stat().st_size != temporary_path.stat().st_size
                    or self._sha256_file(target) != digest
                ):
                    raise RuntimeError(f"Content-addressed archive collision at {target}.")
            else:
                self._sync_directory(target.parent)
            temporary_path.unlink()
            return StoredContent(digest, target, target.stat().st_size, target.name)
        finally:
            if temporary_path.exists():
                temporary_path.unlink()

    @staticmethod
    def _write_zip_entry(archive: zipfile.ZipFile, name: str, content: bytes) -> None:
        info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
        info.compress_type = zipfile.ZIP_DEFLATED
        info.external_attr = 0o100444 << 16
        info.create_system = 3
        archive.writestr(info, content)

    @staticmethod
    def _sha256_file(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    @staticmethod
    def _sync_directory(path: Path) -> None:
        descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
