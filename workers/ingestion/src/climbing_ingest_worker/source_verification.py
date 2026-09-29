"""Reuse an append-only byte verification for unchanged large source files."""
from __future__ import annotations

import stat
from pathlib import Path
from typing import Any, Callable

from .io_budget import LARGE_SOURCE_BYTES


def source_file_identity(path: Path) -> dict[str, int]:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("Immutable source evidence must be a regular file")
    return {
        "device": info.st_dev, "inode": info.st_ino, "size": info.st_size,
        "mtimeNs": info.st_mtime_ns, "ctimeNs": info.st_ctime_ns,
        "mode": info.st_mode, "uid": info.st_uid, "gid": info.st_gid,
    }


def assert_source_file_identity(path: Path, identity: dict[str, int] | None) -> None:
    if identity is not None and source_file_identity(path) != identity:
        raise ValueError("Immutable source evidence changed during ingestion")


def verify_ingestion_source(db: Any, job: Any, path: Path,
                            hash_file: Callable[..., str], io_budget: Any) -> dict[str, int] | None:
    if not job.source_sha256:
        return None
    expected_sha = job.source_sha256.casefold()
    # Small inputs keep the existing direct hash check. Large files reuse only
    # this run's machine receipt, never another source's or run's checkpoint.
    identity = source_file_identity(path) if path.stat().st_size >= LARGE_SOURCE_BYTES else None
    evidence = {
        "schemaVersion": "rockingest.ingestion-source-verification.v1",
        "ingestionRunId": job.run_id, "sourceDocumentId": job.source_document_id,
        "sourceSha256": expected_sha, "storagePath": str(path), "fileIdentity": identity,
    }
    if identity is not None:
        saved = db.read_source_verification(job)
        saved_identity = saved.get("fileIdentity") if isinstance(saved, dict) else None
        if (isinstance(saved_identity, dict)
                and all(type(value) is int for value in saved_identity.values())
                and saved == evidence):
            assert_source_file_identity(path, identity)
            return identity
    digest = hash_file(path, io_budget)
    assert_source_file_identity(path, identity)
    if digest != expected_sha:
        raise ValueError(
            f"Immutable source evidence hash mismatch for source document {job.source_document_id}."
        )
    if identity is not None:
        db.write_source_verification(job, evidence)
    return identity
