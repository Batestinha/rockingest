import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image
from climbing_ingest_worker.ocr_adjudication import page_after_adjudication
from climbing_ingest_worker.ocr_regions import apply_action
from climbing_ingest_worker.parsers import DoclingParser, PageArtifact
from climbing_ingest_worker.source_asset_storage import store_lossless_crop


class EvidencePipelineTest(unittest.TestCase):
    def test_page_streaming_converts_one_page_only_when_consumed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            image_path = root / "page.png"
            Image.new("RGB", (100, 200), "white").save(image_path)
            calls = []
            def layout(*args, **kwargs):
                page_number = kwargs["page_range"][0]
                calls.append(kwargs["page_range"])
                return [PageArtifact(page_number, 100, 200, str(image_path), None,
                    {"regions": [{"regionId": f"page-{page_number}", "role": "picture", "boundingBox": {"x": 0, "y": 0, "width": 1, "height": 1}}], "tables": []})]
            with patch.object(DoclingParser, "_converter", return_value=object()), \
                 patch.object(DoclingParser, "_layout_pages", side_effect=layout), \
                 patch("climbing_ingest_worker.parsers.native_pdf_page_count", return_value=3), \
                 patch("climbing_ingest_worker.parsers.native_pdf_text", return_value=[]), \
                 patch("climbing_ingest_worker.ocr_regions.engine_manifest", return_value={"qualified": "fixture"}):
                pages = DoclingParser().iter_parse("application/pdf", root / "large.pdf", root, "document", "run")
                self.assertEqual(calls, [])
                self.assertEqual(next(pages).page_number, 1)
                self.assertEqual(calls, [(1, 1)])
                self.assertEqual(next(pages).page_number, 2)
                self.assertEqual(calls, [(1, 1), (2, 2)])
                pages.close()
                self.assertEqual(len(calls), 2)

    def test_suppressed_ocr_never_enters_final_text_or_table(self):
        region = {"regionId": "r", "cropSha256": "a" * 64, "role": "text", "boundingBox": {"x": 0, "y": 0, "width": 1, "height": 1}, "hypotheses": [], "admittedText": "1 Fake route V7", "admissionBasis": "ocr_variant_agreement", "ordinaryProse": True}
        result = apply_action(region, {"action": "suppress", "regionId": "r", "cropSha256": "a" * 64, "reason": "Rock texture"}, runtime_review_id="review")
        page = PageArtifact(1, 100, 100, None, "1 Fake route V7", {"ocrRegionSet": {"regions": [region]}, "tables": []})
        final = page_after_adjudication(page, [result])
        self.assertEqual(final.text_content, "")
        self.assertEqual(final.artifact["textBlocks"], [])
        self.assertEqual(page.text_content, "1 Fake route V7")

    def test_lossless_crop_transform_digest_and_retry(self):
        with tempfile.TemporaryDirectory() as directory:
            image = Image.new("RGB", (100, 200), "blue")
            kwargs = {"box": {"x": .1, "y": .2, "width": .5, "height": .5}, "storage_dir": Path(directory)}
            first = store_lossless_crop(image, **kwargs)
            second = store_lossless_crop(image, **kwargs)
            self.assertEqual(first, second)
            self.assertEqual(first["sourceToCrop"], [1, 0, -10, 0, 1, -40])
            self.assertEqual((first["width"], first["height"]), (50, 100))
            self.assertEqual(hashlib.sha256(Path(first["storagePath"]).read_bytes()).hexdigest(), first["sha256"])
            with Image.open(first["storagePath"]) as crop:
                self.assertEqual(crop.getpixel((20, 40)), image.getpixel((30, 80)))
            self.assertEqual(list((Path(directory) / "source-assets").glob(".crop-*")), [])

    def test_oversized_lossless_asset_fails_before_decoding(self):
        class Oversized:
            width = 10000
            height = 10000
            def crop(self, *args):
                raise AssertionError("pixel allocation must not occur")
        with tempfile.TemporaryDirectory() as directory, self.assertRaisesRegex(ValueError, "25 million"):
            store_lossless_crop(Oversized(), box={"x": 0, "y": 0, "width": 1, "height": 1}, storage_dir=Path(directory))


if __name__ == "__main__":
    unittest.main()
