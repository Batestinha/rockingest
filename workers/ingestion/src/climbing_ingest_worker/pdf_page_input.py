"""Bounded lossless page-object copies for native text extraction."""
from __future__ import annotations

import ctypes
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

MAX_NATIVE_PAGE_INPUT_BYTES = 256 * 1024 * 1024


def copy_pdf_page(source: Path, destination: Path, page_number: int, *, max_bytes: int = MAX_NATIVE_PAGE_INPUT_BYTES) -> int:
    import pypdfium2 as pdfium
    import pypdfium2.raw as raw

    if isinstance(page_number, bool) or not isinstance(page_number, int) or page_number < 1:
        raise ValueError("Native PDF input requires a positive original page number")
    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or not 1 <= max_bytes <= MAX_NATIVE_PAGE_INPUT_BYTES:
        raise ValueError("Native PDF page input byte limit is invalid")
    written = 0
    error = None
    with pdfium.PdfDocument(source) as original, pdfium.PdfDocument.new() as selected:
        if page_number > len(original):
            raise ValueError("Native PDF input page is outside the original")
        selected.import_pages(original, [page_number - 1])
        with destination.open("xb") as handle:
            callback_type = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.POINTER(raw.FPDF_FILEWRITE), ctypes.c_void_p, ctypes.c_ulong)
            @callback_type
            def write_block(_writer, address, size):
                nonlocal written, error
                if error is not None:
                    return 0
                if size > max_bytes - written:
                    error = ValueError("Native PDF page input exceeds bounded bytes")
                    return 0
                try:
                    handle.write((ctypes.c_ubyte * size).from_address(address))
                    written += size
                    return 1
                except OSError as caught:
                    error = caught
                    return 0
            writer = raw.FPDF_FILEWRITE(version=1, WriteBlock=write_block)
            success = raw.FPDF_SaveAsCopy(selected, ctypes.byref(writer), 0)
            if error is not None:
                raise error
            if not success or not written:
                raise ValueError("Native PDF selected-page copy failed")
    destination.chmod(0o400)
    return written


@contextmanager
def isolated_pdf_page(source: Path, page_number: int) -> Iterator[Path]:
    with tempfile.TemporaryDirectory(prefix="native-pdf-page-") as directory:
        selected = Path(directory) / "page.pdf"
        copy_pdf_page(source, selected, page_number)
        yield selected
