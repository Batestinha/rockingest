"""Regressions exercised by the first sector trial larger than one approval read."""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from zipfile import ZipFile

import foreground_verified_text as foreground
from website_photo_sources import supplement_images
from numbered_web_photo import verified_number


class ForegroundWebsiteTests(unittest.TestCase):
    def test_secondary_glyph_read_needs_independent_shape_and_consistent_ocr(self):
        m = {"label":"3","ocr":"3","glyph":"8","ocrConfidence":96,"glyphScore":.7,
             "contourGlyph":"3","contourScore":.78,"singleOcr":"3","singleOcrConfidence":96}
        self.assertTrue(verified_number(m))
        for changed in ({"ocr":"8"},{"singleOcr":"8"},{"contourGlyph":"8"},{"singleOcrConfidence":12},{"contourScore":.5}):
            self.assertFalse(verified_number({**m,**changed}))
    def test_approvals_read_the_next_page_until_empty(self):
        batches = [[{"fact_sha256": str(i)} for i in range(1000)], [{"fact_sha256": "last"}], []]
        connection = MagicMock()
        db = connection.return_value.__enter__.return_value
        db.execute.return_value.fetchone.side_effect = [{"attributed": False}, {"n": 3}, {"n": 0}]
        with patch.object(foreground, "connect", connection), patch.object(foreground.operation_modes, "current", return_value="automatic"), \
             patch.object(foreground.auto_publish, "clean_facts", side_effect=batches) as read, \
             patch.object(foreground.auto_publish, "reason", return_value="verified"), \
             patch.object(foreground.place_positions, "deliver", return_value="request") as send:
            audit = foreground.approve({"id":"version", "source_id":"source"}, {})
        self.assertEqual(read.call_count, 3)
        self.assertEqual(audit["autoEligible"], 1001)
        self.assertEqual(sum(len(call.args[2]) for call in send.call_args_list), 1001)
        self.assertNotIn("hold", audit)

    def test_an_unchanged_eligible_revision_stops_the_pass(self):
        connection = MagicMock()
        db = connection.return_value.__enter__.return_value
        db.execute.return_value.fetchone.side_effect = [{"attributed": False}, {"n": 1}, {"n": 0}]
        with patch.object(foreground, "connect", connection), patch.object(foreground.operation_modes, "current", return_value="automatic"), \
             patch.object(foreground.auto_publish, "clean_facts", return_value=[{"fact_sha256": "same"}]), \
             patch.object(foreground.auto_publish, "reason", return_value="verified"), \
             patch.object(foreground.place_positions, "deliver", return_value="request") as send:
            audit = foreground.approve({"id":"version", "source_id":"source"}, {})
        self.assertEqual(send.call_count, 1)
        self.assertIn("previously selected", audit["hold"])

    def test_supplement_is_bound_to_its_source_and_exact_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "photos.zip"
            with ZipFile(p, "w") as z:
                z.writestr("manifest.json", json.dumps({"schema":"rockingest.cabo-gallery-supplement.v1",
                    "sourceArchiveSha256":"parent", "images":[{"slot":3}]}))
            sha = hashlib.sha256(p.read_bytes()).hexdigest()
            with ZipFile(p) as z:
                self.assertEqual(supplement_images(z,"parent",sha), {3:{"slot":3}})
                for source, digest in (("another",sha), ("parent","other")):
                    with self.assertRaises(ValueError):
                        supplement_images(z,source,digest)
