import tempfile
import unittest
from pathlib import Path

from climbing_ingest_worker.pdf_page_input import copy_pdf_page, isolated_pdf_page
from test_large_pdf import sparse_two_page_pdf


class PdfPageInputTest(unittest.TestCase):
    def test_selected_page_pixels_and_original_identity_are_preserved(self):
        import pypdfium2 as pdfium
        from climbing_ingest_worker.parsers import native_pdf_text
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);source=root/"source.pdf"
            sparse_two_page_pdf(source,4096)
            original=source.read_bytes()
            with isolated_pdf_page(source,2) as selected:
                retained_path=selected
                self.assertEqual(selected.stat().st_mode & 0o222,0)
                with pdfium.PdfDocument(source) as before,pdfium.PdfDocument(selected) as after:
                    self.assertEqual(len(after),1)
                    pages=[before[1],after[0]];rasters=[page.render(scale=2) for page in pages]
                    try:
                        self.assertEqual(rasters[0].to_pil().tobytes(),rasters[1].to_pil().tobytes())
                    finally:
                        for raster in rasters:raster.close()
                        for page in pages:page.close()
            self.assertFalse(retained_path.exists())
            blocks=native_pdf_text(source,2)
            self.assertEqual([block["text"] for block in blocks],["Second Source Page"])
            self.assertEqual(blocks[0]["pdfObject"]["pageNumber"],2)
            self.assertEqual(source.read_bytes(),original)

    def test_invalid_page_and_byte_overflow_fail_before_unbounded_writes(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);source=root/"source.pdf"
            sparse_two_page_pdf(source,4096)
            for page in (True,0,3):
                with self.subTest(page=page), self.assertRaises(ValueError):
                    copy_pdf_page(source,root/f"bad-{page}.pdf",page)
            target=root/"bounded.pdf"
            with self.assertRaisesRegex(ValueError,"bounded bytes"):
                copy_pdf_page(source,target,1,max_bytes=128)
            self.assertLessEqual(target.stat().st_size,128)
