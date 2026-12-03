from collections import Counter
import unittest
from unittest.mock import patch
from uuid import UUID

import foreground_website_rows as rows
from rockingest_engine import climbing_core, web_sector_reading


VERSION = str(UUID(int=1))
TABLE_URL = "https://publisher.test/sector/pt"
CAPTION_URL = "https://publisher.test/sector/en"
SUBJECT = {"key": "route-one", "name": "Traverse", "kind": "route"}


def page(page_number, url, text, letter):
    return {"id": str(UUID(int=page_number+1)), "version_id": VERSION, "number": page_number,
            "text": text, "sha256": letter*64, "url": url}


class PrintedGradeReadingsTests(unittest.TestCase):
    def stage(self, table_text, caption_text, *, embedded=False):
        table_quote = "7 | Traverse | "+table_text
        table = page(1, TABLE_URL, table_quote, "a")
        table_locator = {"sourceUrl": TABLE_URL, "sourceSha256": table["sha256"], "block": "table-7", "language": "pt"}
        publisher = {"collection": "routes", "sourceRowId": "route-seven", "datasetSha256": "d"*64}
        reading = {"citation": table_locator, "publisherRecord": publisher, "fields": {"Grade": table_text}}
        caption = page(2, CAPTION_URL, caption_text, "e")
        caption_locator = {"sourceUrl": CAPTION_URL, "sourceSha256": caption["sha256"], "block": "gallery-1", "language": "en"}
        ref, = web_sector_reading.caption_rows(caption_text)
        ref.update(citation=caption_locator, slot=1)
        if embedded:
            ref["embeddedKey"] = {"box": [1, 2, 3, 4]}
        counts = Counter()
        with patch.object(rows, "persist") as persist:
            rows.stage_printed_table_grade(None, {"id": VERSION}, SUBJECT, "route", reading,
                                           table, "table-unit", table_quote, counts)
            rows.stage_printed_caption_grade(None, {"id": VERSION}, SUBJECT, "route", ref,
                                             {CAPTION_URL: (caption, "caption-unit", {})}, counts)
        staged = {}
        for call in persist.call_args_list:
            fact = call.args[3]
            climbing_core.validate_claim(SUBJECT["kind"], fact["field"], fact["value"])
            item, = fact["value"]["gradeReadings"]
            staged[item["kind"]] = (item["text"], fact)
            self.assertEqual(fact["field"], "record_information")
            self.assertEqual(fact["citation"]["locator"]["sourceBlock"],
                             table_locator if item["kind"] == "TABLE" else caption_locator)
        return staged, counts

    def test_long_form_table_and_disagreeing_publisher_caption_are_exact_and_idempotent(self):
        printed = "6a+, 6b/A1(7a), V+, V, varintr L3 e L4: 6a/A1 (6c), III"
        caption = "7\tTraverse\tV+, 6c+?/A0, 6a?"
        staged, counts = self.stage(printed, caption)
        self.assertEqual(staged["TABLE"][0], printed)
        self.assertEqual(staged["PHOTO_CAPTION"][0], "V+, 6c+?/A0, 6a?")
        self.assertEqual(counts, {"record_information": 2})
        table_cite = staged["TABLE"][1]["citation"]
        self.assertEqual(table_cite["locator"]["sourceColumn"], "Grade")
        self.assertEqual(table_cite["locator"]["publisherRecord"]["datasetSha256"], "d"*64)
        caption_cite = staged["PHOTO_CAPTION"][1]["citation"]
        self.assertEqual(caption_cite["locator"]["gallerySlot"], 1)
        self.assertEqual(caption_cite["locator"]["printedLabel"], "7")
        self.assertEqual(caption_cite["sourceText"], caption)
        self.assertEqual(self.stage(printed, caption), (staged, counts))
        disagreed, _ = self.stage("V+V+, 6c+?/A0, 6a?", caption)
        self.assertEqual(disagreed["TABLE"][0], "V+V+, 6c+?/A0, 6a?")
        self.assertEqual(disagreed["PHOTO_CAPTION"][0], "V+, 6c+?/A0, 6a?")

    def test_literal_unknown_and_multiline_or_tabbed_spacing_survive(self):
        unknown, _ = self.stage("?", "7\tTraverse\t6B+ \t ou  6C")
        self.assertEqual(unknown["TABLE"][0], "?")
        self.assertEqual(unknown["PHOTO_CAPTION"][0], "6B+ \t ou  6C")
        multiline, _ = self.stage("", "7 Traverse (25 m)\n2024\n6a, 6b\nV+")
        self.assertEqual(multiline["PHOTO_CAPTION"][0], "6a, 6b\nV+")
        self.assertNotIn("TABLE", multiline)
        absent, counts = self.stage("", "7\tTraverse")
        self.assertEqual((absent, counts), ({}, Counter()))

    def test_inferred_embedded_key_cannot_supply_a_photo_caption_grade(self):
        staged, _ = self.stage("6a", "7\tTraverse\t6a", embedded=True)
        self.assertEqual(set(staged), {"TABLE"})
