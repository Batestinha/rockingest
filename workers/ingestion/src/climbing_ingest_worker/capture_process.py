"""Credential-free, offline media subprocess; only the parent may promote bytes."""
from __future__ import annotations

import errno
import json
import os
import signal
from pathlib import Path
import sys
import time

from .capture_cleanup import clean_pdf, convert_docx
from .capture_formats import DOCX, PreparationError, extract_archive, signature


class PreparationYield(Exception):
    """A persisted page boundary permits another source to receive a turn."""


def main():
    def terminate_group(_signal, _frame):
        if os.getpgrp() == os.getpid():
            os.killpg(os.getpgrp(), signal.SIGKILL)
        raise SystemExit(143)
    signal.signal(signal.SIGTERM, terminate_group)
    scratch = Path.cwd()
    request = json.loads((scratch / 'request.json').read_text())
    source = Path(request['source'])
    media = request['mediaType']
    deadline = time.monotonic() + max(1, int(request.get('quantumSeconds', 780)) - 20)

    def checkpoint(phase, data):
        with (scratch / 'progress.ndjson').open('a') as handle:
            handle.write(json.dumps({'phase': phase, 'data': data}) + '\n')
            handle.flush()
            os.fsync(handle.fileno())
        if phase == 'cleaning_existing_ocr' and not data.get('reused'):
            # Assembly can retain several large PDF copies. Release the OCR
            # models in this process before starting it in a fresh quantum.
            # All page receipts are already fsynced and replayed by the parent.
            ocr_complete = (data.get('totalOcrPages', 0) > 0 and
                data.get('completedOcrPages') == data['totalOcrPages'])
            if ocr_complete or (data.get('completedPages', 0) < data.get('totalPages', 0)
                                and time.monotonic() >= deadline):
                raise PreparationYield

    try:
        if media == 'application/zip':
            checkpoint('archive_validation', {})
            result = {'entries': extract_archive(source, scratch / 'entries')}
        else:
            signature(source, media)
            prepared, conversion = source, None
            if media == DOCX:
                checkpoint('converting_docx', {})
                prepared, conversion = convert_docx(source, scratch)
                media = 'application/pdf'
            if media == 'application/pdf':
                prepared, evidence = clean_pdf(prepared, scratch, checkpoint)
            else:
                from PIL import Image
                from .evidence import MAX_IMAGE_PIXELS
                with Image.open(source) as image:
                    if image.width * image.height > MAX_IMAGE_PIXELS:
                        raise PreparationError('image_pixel_limit')
                    image.verify()
                evidence = {'validation': {'passed': True}, 'pageMapping': [{'input': 1, 'output': 1}],
                            'toolVersions': {}, 'issues': []}
            result = {'prepared': prepared, 'mediaType': media, 'conversion': conversion, 'evidence': evidence}
        (scratch / 'result.json').write_text(json.dumps(result, default=str))
    except PreparationYield:
        (scratch / 'result.json').write_text(json.dumps({'yielded': True}))
    except Exception as error:
        code = error.code if isinstance(error, PreparationError) else (
            'preparation_storage_full' if isinstance(error, OSError) and error.errno == errno.ENOSPC
            else 'preparation_invalid_document')
        (scratch / 'error.json').write_text(json.dumps({'code': code,
            'diagnostics': error.diagnostics if isinstance(error, PreparationError) else None}))
        raise


if __name__ == '__main__':
    main()
