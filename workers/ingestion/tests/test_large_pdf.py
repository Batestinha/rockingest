"""Explicit bounded file-offset qualification at the source upload ceiling."""
import json
import os
import resource
import tempfile
import time
import unittest
from pathlib import Path

from climbing_ingest_worker.evidence import file_sha256
from climbing_ingest_worker.parsers import DoclingParser, MAX_SOURCE_PDF_BYTES


def sparse_two_page_pdf(path: Path, size: int) -> None:
    """Put an ordinary cross-reference table near 10 GB without allocating it.

    The two page streams and their offsets are real PDF objects. The unused
    source-file gap tests random access and hashing, not complex page content.
    """
    streams=[f"BT /F1 26 Tf 40 180 Td ({name} Source Page) Tj ET".encode()
             for name in ("First","Second")]
    objects=[b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R 5 0 R] /Count 2 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 500 260] /Contents 4 0 R /Resources << /Font << /F1 7 0 R >> >> >>",
        b"<< /Length "+str(len(streams[0])).encode()+b" >>\nstream\n"+streams[0]+b"\nendstream",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 500 260] /Contents 6 0 R /Resources << /Font << /F1 7 0 R >> >> >>",
        b"<< /Length "+str(len(streams[1])).encode()+b" >>\nstream\n"+streams[1]+b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    offsets=[0]
    with path.open("wb") as handle:
        handle.write(b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n")
        for number,content in enumerate(objects,1):
            offsets.append(handle.tell())
            handle.write(f"{number} 0 obj\n".encode()+content+b"\nendobj\n")
        xref=b"xref\n0 8\n0000000000 65535 f \n"+b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets[1:])
        def tail(position):
            return xref+b"trailer\n<< /Size 8 /Root 1 0 R >>\nstartxref\n"+f"{position:010d}".encode()+b"\n%%EOF\n"
        position=size-len(tail(0))
        if position<handle.tell():
            raise ValueError("Sparse fixture size cannot hold its PDF objects")
        handle.seek(position)
        handle.write(tail(position))


@unittest.skipUnless(os.environ.get("ROCKINGEST_LARGE_PDF_TESTS")=="1","explicit 10 GB source qualification")
class LargePdfTest(unittest.TestCase):
    def test_exact_upload_ceiling_streams_and_preserves_selected_original_pages(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);source=root/"large-original.pdf"
            sparse_two_page_pdf(source,MAX_SOURCE_PDF_BYTES)
            self.assertEqual(source.stat().st_size,10_000_000_000)
            self.assertLess(source.stat().st_blocks*512,1024*1024)
            started=time.monotonic();digest=file_sha256(source)
            parser=DoclingParser();pages=[]
            for page in parser.iter_parse("application/pdf",source,root,"source","run",page_range=(1,2)):
                wanted="First" if page.page_number==1 else "Second"
                unwanted="Second" if page.page_number==1 else "First"
                self.assertIn(wanted+" Source Page",page.text_content or "")
                self.assertNotIn(unwanted+" Source Page",page.text_content or "")
                pages.append(page.page_number)
            self.assertEqual(pages,[1,2])
            self.assertEqual(file_sha256(source),digest)
            print(json.dumps({"sourceSizeBytes":source.stat().st_size,"allocatedBytes":source.stat().st_blocks*512,
                "sha256":digest,"originalPages":pages,"seconds":time.monotonic()-started,
                "maxRssKiB":resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                "cgroupMemoryPeakBytes":int(Path('/sys/fs/cgroup/memory.peak').read_text()),
                "fixtureKind":"generated_sparse_file_offset_and_streaming_check","humanFactApproval":False}))
