"""Run PDF models in separate bounded processes; retain completed page stages."""
from __future__ import annotations

import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import time

from .evidence import canonical_json, file_sha256
from .source_verification import source_file_identity
from .work_receipts import WorkReceipts, WorkQuantumYield

PIPELINE_VERSION = 'docling-2.126.0-pdfium-accurate-scale2-stages-v1'
MAX_STAGE_BYTES = 32 * 1024 * 1024
_STAGE_CONTEXT = None


def _stage_context():
    global _STAGE_CONTEXT
    if _STAGE_CONTEXT is None:
        # The fork server imports libraries only, before processing source data
        # or creating model instances. Each phase still gets a fresh process;
        # model allocations disappear before the next model can start.
        multiprocessing.set_forkserver_preload(['climbing_ingest_worker.pdf_stage_preload'])
        _STAGE_CONTEXT = multiprocessing.get_context('forkserver')
    return _STAGE_CONTEXT


def run_stage_process(request_path: Path, timeout: int) -> None:
    from .pdf_stage_process import isolated_entrypoint
    # Each phase may create OCR children. Reap the whole process group before
    # returning the native slot, including when the phase deadline expires.
    # Include cold fork-server startup in the original phase deadline.
    deadline = time.monotonic() + timeout
    process = _stage_context().Process(target=isolated_entrypoint, args=(str(request_path),))
    try:
        process.start()
        process.join(max(0, deadline - time.monotonic()))
        if process.exitcode is None:
            raise subprocess.TimeoutExpired('isolated PDF phase', timeout)
        if process.exitcode:
            raise RuntimeError(f'PDF stage subprocess failed (exit {process.exitcode})')
    finally:
        if process.pid is not None:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            # A timeout can precede the child's setsid call. Kill that exact
            # child too; never signal the worker's own process group.
            if process.is_alive():
                process.kill()
            process.join(10)
        process.close()


def read_stage(receipt: dict, root: Path) -> dict:
    path = Path(receipt['storagePath'])
    digest = receipt['sha256']
    if (path.is_symlink() or path.resolve() != path.absolute()
            or not path.resolve().is_relative_to((root / 'processing-stages').resolve())
            or path.name != digest + '.json' or not 0 < path.stat().st_size <= MAX_STAGE_BYTES):
        raise ValueError('PDF stage artifact has an invalid immutable binding')
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError('PDF stage artifact hash mismatch')
    payload = json.loads(raw)
    image = payload.get('page', {}).get('image_storage_path')
    if image:
        image_path = Path(image)
        if image_path.resolve() != image_path.absolute() or not image_path.resolve().is_relative_to(root.resolve()):
            raise ValueError('PDF stage image is outside immutable storage')
        if source_file_identity(image_path) != receipt.get('imageIdentity'):
            if file_sha256(image_path) != receipt.get('imageSha256'):
                raise ValueError('PDF stage image hash mismatch')
    return payload


def publish_stage(payload: dict, root: Path, document: str, run: str) -> dict:
    raw = canonical_json(payload)
    if len(raw) > MAX_STAGE_BYTES:
        raise ValueError('PDF stage output exceeds the bounded artifact size')
    digest = hashlib.sha256(raw).hexdigest()
    directory = root / 'processing-stages' / document / run
    directory.mkdir(parents=True, exist_ok=True)
    final = directory / (digest + '.json')
    descriptor, temporary = tempfile.mkstemp(prefix='.stage-', dir=directory)
    try:
        with os.fdopen(descriptor, 'wb') as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        Path(temporary).chmod(0o400)
        try:
            os.link(temporary, final)
        except FileExistsError:
            if final.is_symlink() or file_sha256(final) != digest:
                raise ValueError('PDF stage immutable artifact conflict')
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        Path(temporary).unlink(missing_ok=True)
    receipt = {'storagePath': str(final), 'sha256': digest, 'pipelineVersion': PIPELINE_VERSION}
    image = payload.get('page', {}).get('image_storage_path')
    if image:
        receipt.update(imageStoragePath=image, imageIdentity=source_file_identity(Path(image)), imageSha256=file_sha256(Path(image)))
    return receipt


def staged_pdf_page(path: Path, root: Path, document: str, run: str, number: int,
                    receipts: WorkReceipts):
    from .parsers import PageArtifact
    prior = None
    for stage in ('layout', 'tables', 'ocr'):
        key = {'pipelineVersion': PIPELINE_VERSION, 'pageNumber': number}
        receipt = receipts.read('pdf_' + stage, key)
        if receipt is None:
            now = time.monotonic()
            hard_deadline = getattr(receipts, 'hard_deadline', receipts.deadline)
            # Each complete phase is durable, so it may use the tail of a
            # soft quantum and yield immediately afterward. Keep the atomic
            # start reserve against the original hard execution boundary.
            if ((receipts.deadline is not None and now >= receipts.deadline)
                    or (hard_deadline is not None and hard_deadline - now < 20)):
                raise WorkQuantumYield('pdf_' + stage)
            with tempfile.TemporaryDirectory(prefix='pdf-stage-') as scratch:
                request_path = Path(scratch) / 'request.json'
                output_path = Path(scratch) / 'receipt.json'
                request_path.write_bytes(canonical_json({'stage': stage, 'path': str(path),
                    'storageDir': str(root), 'documentId': document, 'runId': run,
                    'pageNumber': number, 'prior': prior, 'outputPath': str(output_path)}))
                # Finish an already-started atomic stage within the native
                # executor bound, then yield at the shorter fairness quantum.
                timeout = min(240, max(1, int(hard_deadline-time.monotonic()))) if hard_deadline is not None else 240
                run_stage_process(request_path, timeout)
                receipt = json.loads(output_path.read_text())
            # Validate the immutable output before exposing a durable checkpoint.
            payload = read_stage(receipt, root)
            if payload.get('pageNumber') != number or payload.get('pipelineVersion') != PIPELINE_VERSION:
                raise ValueError('PDF checkpoint has a different page or pipeline identity')
            receipts.write('pdf_' + stage, key, {**receipt, 'pageNumber': number})
            receipts.yield_if_due('pdf_' + stage)
        else:
            payload = read_stage(receipt, root)
        if payload.get('pageNumber') != number or payload.get('pipelineVersion') != PIPELINE_VERSION:
            raise ValueError('PDF checkpoint has a different page or pipeline identity')
        prior = receipt
    return PageArtifact(**payload['page'])
