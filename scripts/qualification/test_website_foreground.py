"""Regressions exercised by the first sector trial larger than one approval read."""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from zipfile import ZipFile

import foreground_verified_text as foreground
from website_photo_sources import reliable_marks, supplement_images, visual_fields
from numbered_web_photo import verified_number
from verify_website_receiver import inventory
from website_photo_reference import score_readings


class ForegroundWebsiteTests(unittest.TestCase):
    def test_secondary_glyph_read_needs_independent_shape_and_consistent_ocr(self):
        m = {"label":"3","ocr":"3","glyph":"8","ocrConfidence":96,"glyphScore":.7,
             "contourGlyph":"3","contourScore":.78,"singleOcr":"3","singleOcrConfidence":96}
        self.assertTrue(verified_number(m))
        for changed in ({"ocr":"8"},{"singleOcr":"8"},{"contourGlyph":"8"},{"singleOcrConfidence":12},{"contourScore":.5}):
            self.assertFalse(verified_number({**m,**changed}))

    def test_source_photo_accepts_a_numeral_read_only_in_its_own_crop(self):
        mark = {"label": "3", "x": .5, "y": .8, "radiusPixels": 8, "singleOcr": "3",
                "singleOcrConfidence": 96, "contourGlyph": "3", "contourScore": .86}
        plate = {"reading": {"marks": [mark], "lines": [], "pixels": [320,240],
                             "title": "Center", "originalSha256": "photo"}}
        photo = {"id": "page", "version_id": "edition", "number": 7, "image_blob": "image", "sha256": "photo"}
        ref = {"quote": "3 Third", "label": "3", "slot": 2, "citation": {}}
        cite, fields = visual_fields(photo, plate, ref, reliable_marks(plate,"3"), None)
        self.assertEqual(cite["locator"]["numeralEvidence"], [mark])
        self.assertEqual(set(fields), {"rock_photo"})

    def test_receipts_are_unique_per_subsector_and_printed_number(self):
        rows = [{"Sub Sector": place, "#": "4", "Route Name": name, "Grade": "7B"}
                for place, name in [("East", "First"), ("West", "Second")]]
        legends = {"subsector": "West", "extraPrintedClimb": {"inSectorTable": False,
                   "label": "4.1", "name": None, "printedGrade": "6C"}}
        east = {"subsector": "East", "number": "4", "climbId": "owner-east"}
        west = {"subsector": "West", "number": "4", "climbId": "owner-west"}
        actual = inventory(rows, legends, [east, west])
        self.assertEqual([r["matchedOwnerId"] for r in actual], ["owner-east", "owner-west", None])
        for bad in ([east, east], [east, {**west, "climbId": east["climbId"]}],
                    [{**east, "number": "4.1"}]):
            with self.assertRaises(ValueError):
                inventory(rows, legends, bad)

    def test_a_localized_gap_or_a_partial_reference_cannot_pass_a_full_drawing(self):
        plate = {"slot": 1, "frame": [100, 100], "originalSha256": "photo",
                 "routes": {"1": {"extent": "full", "points": [[10,90],[10,10]]},
                            "3": {"extent": "interval", "junction": [50,40]},
                            "4": {"extent": "absent"}}}
        ref = {"plates": [plate], "distanceTolerancePixels": 2}
        gap = {"label": "3", "originalSha256": "photo", "code": "ambiguous_junction", "point": [.5,.4]}
        line = {"label": "1", "points": [[.1,.9],[.1,.1]]}
        reading = {"originalSha256": "photo", "held": [gap], "lines": [line]}
        full, partial, absent = score_readings(ref, {1: reading})
        self.assertTrue(full["passed"] and absent["passed"])
        self.assertIsNone(partial["passed"])
        self.assertTrue(partial["safeAbstention"])
        self.assertEqual(partial["junctionErrorPixels"], 0)
        full, partial, absent = score_readings(ref, {1: {**reading, "marks": [{"label":"4"}],
            "lines": [{**line, "points": list(reversed(line["points"]))}, {**line, "label": "3"}]}})
        self.assertFalse(full["passed"] or absent["passed"] or partial["safeAbstention"])
        self.assertIsNone(partial["passed"])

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
