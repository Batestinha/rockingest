"""Reuse an append-only byte verification for unchanged large source files."""
from __future__ import annotations

import stat
import time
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
                            hash_file: Callable[..., str], io_budget: Any,
                            *, receipts: Any = None) -> dict[str, int] | None:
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
    digest = (_resumable_source_hash(path, identity, evidence, io_budget, receipts)
              if identity is not None and receipts is not None else hash_file(path, io_budget))
    assert_source_file_identity(path, identity)
    if digest != expected_sha:
        raise ValueError(
            f"Immutable source evidence hash mismatch for source document {job.source_document_id}."
        )
    if identity is not None:
        db.write_source_verification(job, evidence)
    return identity


def _resumable_source_hash(path: Path, identity: dict, evidence: dict,
                           io_budget: Any, receipts: Any) -> str:
    from .resumable_sha256 import ResumableSha256

    stage = 'source_hash_progress'
    # The key binds every offset to the original file identity, run, document,
    # path and expected full digest. Partial states never authorize parsing.
    saved = receipts.read(stage, evidence)
    digest = ResumableSha256(saved)
    if digest.byte_count > identity['size']:
        raise ValueError('Source hash checkpoint exceeds immutable source size')
    last_saved = digest.byte_count
    receipts.yield_if_due(stage)
    with path.open('rb') as handle:
        handle.seek(digest.byte_count)
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
            if io_budget:
                io_budget.account(len(chunk))
            # An interrupted allocation loses at most 32 MiB of paced reads.
            # The final partial block is finalized immediately, never serialized.
            due = receipts.deadline is not None and time.monotonic() >= receipts.deadline
            if digest.byte_count < identity['size'] and (due or digest.byte_count - last_saved >= 32 * 1024 * 1024):
                assert_source_file_identity(path, identity)
                receipts.write(stage, evidence, digest.state(), progress_key=f'bytes:{digest.byte_count}')
                last_saved = digest.byte_count
                receipts.yield_if_due(stage)
    assert_source_file_identity(path, identity)
    if digest.byte_count != identity['size']:
        raise ValueError('Immutable source evidence size changed during verification')
    return digest.hexdigest()
