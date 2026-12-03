from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
from subprocess import TimeoutExpired
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np
from PIL import Image

from read_website_photos import inspect_original
from rockingest_engine import source_appearances
from rockingest_engine.web_sector_reading import caption_rows, cited, normalized
from website_composite_panels import layout, legend_text, read_sheet
from website_entry_inventory import inventory_composite_panels, inventory_rows, record_preparations, record_traces


PRIMARY = "https://crag.test/pt/cliff"
PEER = "https://crag.test/en/cliff"
TITLE = "Northern cliff"
NUMERALS = "1\tEdge\t6a\n5\tCorner\tV+\n13\tVein\t6b"
REPO = Path(__file__).resolve().parents[2]


def textured_frame():
    sample = np.random.default_rng(42).integers(50, 180, size=(40, 60, 3), dtype=np.uint8)
    return cv2.resize(sample, (720, 480))


def publisher_page(url, language, title=TITLE, gallery_data=None):
    if gallery_data is None:
        gallery_data = [
            {"slot": 1, "slug": "one.jpg", "title": title, "caption": NUMERALS},
            {"slot": 2, "slug": "two.jpg", "title": title, "caption": "Historical photo"},
            {"slot": 3, "slug": "three.jpg", "title": title, "caption": "Historical photo"},
        ]
    return {"url": url, "language": language, "blocks": [
        {"sourceUrl": url, "sourceSha256": "a"*64, "key": f"gallery-{item['slot']}",
         "galleryItem": {**item, "index": item["slot"]-1, "assetUrl": f"https://media.test/{item['slug']}",
                         "binding": ["sites", "cliff", "photos"], "componentId": "published-gallery"}}
        for item in gallery_data]}


def entries_for(docs, names, title=TITLE):
    entries = []
    for label, name in names:
        legends = [{"slot": block["galleryItem"]["index"]+1, **line, "citation": cited(block, doc)}
                   for doc in docs for block in doc["blocks"]
                   for line in caption_rows(block["galleryItem"]["caption"]) if line["label"] == label]
        entries.append({"place": title, "label": label, "name": name, "legends": legends,
                        "table": [{"citation": {"sourceUrl": doc["url"]}} for doc in docs]})
    return entries


def plate(doc, slot, sheet):
    block = doc["blocks"][slot-1]
    return {"gallery": block["galleryItem"], "block": block, "reading": {"compositePanels": sheet}}


def mark(number, x):
    return {"number": number, "box": [x, 40, x+8, 56], "nearbyPigmentBox": [x+8, 42, x+10, 78]}


def local_sheet():
    def panel(key, heading, x, printed, marks):
        return {"id": key, "box": [x, 0, x+120, 300],
                "legend": {"heading": {"text": heading, "box": [x, 301, x+60, 321]}, "box": [x, 300, x+120, 340],
                           "rows": [{"number": number, "name": name, "text": f"{number} - {name}",
                                     "box": [x, 321, x+70, 336]} for number, name in printed]},
                "numerals": marks, "holds": []}

    return {"originalSha256": "b"*64, "recipe": "composite", "pixels": [280, 340], "holds": [],
            "panels": [panel("left", "Upper face", 0, [("1", "Edge")], [mark("1", 14), mark("5", 44)]),
                       panel("right", "Lower face", 160, [("13", "Vein")], [])]}


def shared_sheet():
    return {"originalSha256": "c"*64, "recipe": "composite", "pixels": [400, 360], "holds": [],
            "sharedLegend": {"box": [150, 0, 250, 360],
                             "heading": {"text": TITLE, "box": [153, 30, 240, 45]}, "rows": []},
            "panels": [{"id": key, "box": [x, 0, x+150, 360], "numerals": [mark("1", x+14)], "holds": []}
                       for key, x in (("left", 0), ("right", 250))]}


class CompositeLayoutTests(unittest.TestCase):
    def test_opposing_title_bars_and_mirrored_transfer(self):
        frame = textured_frame()
        frame[:, 318:348] = (230, 85, 30)
        frame[390:, :318] = (12, 12, 12)
        frame[:95, 348:] = (12, 12, 12)
        original, reflected = layout(frame), layout(frame[:, ::-1])
        self.assertEqual(original["layout"], "separate_keys")
        self.assertEqual(reflected["layout"], "separate_keys")
        self.assertEqual(reflected["panels"][0]["legend"][1], 0)
        self.assertGreater(reflected["panels"][1]["legend"][1], 380)

    def test_wide_shared_key_ambiguous_second_divider_and_single_photo(self):
        frame = textured_frame()
        self.assertIsNone(layout(frame))
        frame[:, 270:418] = (205, 205, 205)
        measured = layout(frame)
        self.assertEqual(measured["layout"], "shared_key")
        self.assertEqual(len(measured["panels"]), 2)

        frame = textured_frame()
        frame[:, 155:220] = (205, 205, 205)
        frame[:, 460:530] = (205, 205, 205)
        measured = layout(frame)
        self.assertFalse(measured.get("panels"))
        issue, = measured["holds"]
        self.assertEqual(issue["code"], "composite_divider_ambiguous")
        self.assertEqual(len(issue["candidateBoxes"]), 2)

    def test_optical_timeout_retains_an_already_read_pane_and_next_pane_coordinates(self):
        frame = textured_frame()
        frame[:, 270:418] = (205, 205, 205)
        raw = BytesIO()
        Image.fromarray(frame).save(raw, format="PNG")
        legend = {"heading": None, "rows": [], "box": [270, 0, 418, 480]}
        with patch("website_composite_panels.legend_text", return_value=legend), patch(
                "website_composite_panels.panel_numerals", side_effect=[([mark("1", 14)], []), TimeoutExpired("ocr", 1)]):
            sheet = read_sheet(raw.getvalue(), "a"*64, TITLE)
        panel, = sheet["panels"]
        issue, = sheet["holds"]
        self.assertAlmostEqual(panel["box"][2], 270, delta=2)
        self.assertEqual(issue["code"], "composite_optical_reader_unavailable")
        self.assertEqual(len(issue["candidateBoxes"]), 1)
        self.assertAlmostEqual(issue["candidateBoxes"][0][0], 418, delta=2)

    def test_partial_legend_line_retains_delimited_number_and_exact_printed_text(self):
        frame = textured_frame()
        line = {"x": 20, "y": 30, "w": 16, "h": 12, "confidence": 80, "line": (1, 1, 1)}
        words = [{**line, "text": "14"}, {**line, "text": "—", "x": 42}]
        with patch("website_description_sheets.source_languages", return_value="eng"), patch(
                "website_description_sheets.words", return_value=words):
            output = legend_text(frame, [5, 270, 180, 400], None, float("inf"))
        row, = output["rows"]
        self.assertEqual((row["number"], row["name"], row["text"]), ("14", None, "14 —"))
        self.assertGreaterEqual(row["box"][1], 270)


class CompositeInventoryTests(unittest.TestCase):
    def setUp(self):
        self.docs = [publisher_page(PRIMARY, "pt"), publisher_page(PEER, "en")]
        self.entries = entries_for(self.docs, [("1", "Edge"), ("5", "Corner"), ("13", "Vein")])
        self.rows = inventory_rows({"tableClimbs": self.entries, "legendOnlyReadings": []}, PRIMARY)

    def test_local_key_requires_a_separately_located_matching_numeral(self):
        holds = inventory_composite_panels(self.rows, self.entries, {2: plate(self.docs[0], 2, local_sheet())},
                                           self.docs, PRIMARY)
        edge, corner, vein = self.rows
        self.assertEqual([v["slot"] for v in edge["appearances"]], [1, 2])
        self.assertEqual(edge["appearances"][1]["panel"]["heading"]["text"], "Upper face")
        self.assertEqual([v["slot"] for v in corner["appearances"]], [1])
        self.assertEqual([v["slot"] for v in vein["appearances"]], [1])
        self.assertEqual(vein["appearanceHolds"][0]["printedLegendRow"]["number"], "13")
        failed_mark = next(issue for issue in holds if issue["code"] == "composite_panel_number_unbound")
        self.assertEqual(failed_mark["number"], "5")
        self.assertEqual(failed_mark["numerals"][0]["box"], [44, 40, 52, 56])

    def test_shared_number_keeps_two_distinct_blocked_traces_for_one_original(self):
        sheet = shared_sheet()
        holds = inventory_composite_panels(self.rows, self.entries, {3: plate(self.docs[0], 3, sheet)},
                                           self.docs, PRIMARY)
        self.assertIn("composite_shared_legend_transcription_incomplete", {h["code"] for h in holds})
        edge = self.rows[0]
        views = [v for v in edge["appearances"] if v["slot"] == 3]
        self.assertEqual(len(views), 2)
        self.assertEqual({v["panel"]["panelId"] for v in views}, {"left", "right"})
        self.assertEqual({len(v["panel"]["companionCaptions"]) for v in views}, {2})
        with patch.object(source_appearances, "trace", side_effect=["modern", "left", "right"]) as trace:
            record_traces(None, "edition", [edge], {}, {("subject", 3, "1"): [[0, 0], [1, 1]]},
                          {(TITLE, "1", "Edge"): "subject"})
        recorded = [call.args for call in trace.call_args_list[1:]]
        self.assertEqual(len({call[2] for call in recorded}), 2)
        self.assertEqual({call[3]["originalSha256"] for call in recorded}, {sheet["originalSha256"]})
        self.assertTrue(all(call[4] is None for call in recorded))
        self.assertEqual({v["traceRequirementId"] for v in views}, {"left", "right"})
        self.assertEqual({(v["trace"], v["visibility"]) for v in views}, {("blocked", "visible")})
        record_preparations([edge], {"prepared": [{"slot": 3, "verificationId": "whole-sheet", "cleanedAsset": "whole"}]})
        self.assertTrue(all("cleanPhoto" not in v for v in views))

    def test_shared_key_disagreement_or_duplicate_companion_caption_holds_both_panels(self):
        for alternative in ("misread_legend", "duplicate_capture", "different_gallery", "unshared_mark"):
            with self.subTest(alternative=alternative):
                docs, rows, sheet = deepcopy(self.docs), deepcopy(self.rows), shared_sheet()
                if alternative == "misread_legend":
                    sheet["sharedLegend"]["rows"] = [{"number": "1", "name": "Other", "text": "1 - Other"}]
                elif alternative == "duplicate_capture":
                    docs[1]["blocks"].append(deepcopy(docs[1]["blocks"][0]))
                elif alternative == "different_gallery":
                    docs[1]["blocks"][0]["galleryItem"]["componentId"] = "other-gallery"
                else:
                    sheet["panels"][1]["numerals"] = []
                holds = inventory_composite_panels(rows, self.entries, {3: plate(docs[0], 3, sheet)}, docs, PRIMARY)
                self.assertIn("composite_panel_number_unbound", {h["code"] for h in holds})
                self.assertTrue(all(v["slot"] != 3 for row in rows for v in row["appearances"]))

    def test_completed_modern_view_does_not_hide_unlocated_legend_row_in_progress(self):
        issue = {"code": "composite_legend_number_unlocated"}
        modern = {"traceRequirementId": "trace", "cleanPhoto": {"verificationId": "preparation"}}
        row = {**self.rows[2], "climbId": "climb", "appearances": [modern], "appearanceHolds": [issue]}
        edition = {"id": "edition"}
        section = {"input": {"entries": [row], "section": PRIMARY, "unresolved": [issue]}, "updated_at": None}
        delivery = {"climb_id": "climb", "payload_sha256": "payload", "revision": 1}
        published = {"publishedRevisionId": "drawing", "publishedSha256": "png"}
        verified = {"resource_key": "trace", "input": {"preparation": "preparation", "payloadSha256": "payload"},
                    "receipt": published}
        observation = {"publication_observation": {"sourceVersion": "edition",
                       "publishedDrawings": {"climb": [["drawing", "png"]]}}}
        db = Mock()
        db.execute.side_effect = [Mock(fetchone=Mock(return_value=edition)),
                                  Mock(fetchall=Mock(return_value=[section])),
                                  [delivery],
                                  [verified],
                                  Mock(fetchone=Mock(return_value=observation)),
                                  Mock(fetchall=Mock(return_value=[]))]
        report = source_appearances.report(db, "source")
        self.assertEqual(report["received"], 1)
        self.assertEqual(report["unresolvedSourceReadings"], 1)
        self.assertEqual(report["entries"][0]["appearances"][0]["publicationCheck"], published)
        self.assertEqual(report["allViewsChecked"], 0)

    def test_uncertain_local_key_leaves_all_three_cited_rows_held_in_progress(self):
        names = [("13", "Sultão do Swing"), ("14", "Revelação"), ("15", "Gendarme")]
        entries = entries_for(self.docs, names) + entries_for(self.docs, [("14", "Rovalação")], "Unrelated wall")
        rows = inventory_rows({"tableClimbs": entries, "legendOnlyReadings": []}, PRIMARY)
        sheet = local_sheet()
        printed = {"number": "14", "name": "Rovalação", "text": "14 - Rovalação, 25m, 6c+7;",
                   "box": [163, 322, 267, 330], "ocrConfidence": 60}
        sheet["panels"][1]["legend"]["rows"] = [
            {"number": "13", "name": "Sultão do Swing", "text": "13 - Sultão do Swing", "box": [163, 314, 267, 321]},
            printed,
            {"number": "15", "name": "Gendarme", "text": "15 - Gendarme", "box": [163, 331, 267, 337]},
        ]
        holds = inventory_composite_panels(rows, entries, {2: plate(self.docs[0], 2, sheet)}, self.docs, PRIMARY)
        for i, row in enumerate(rows):
            row["climbId"] = f"climb{i}"
            row["appearances"] = [{"traceRequirementId": f"trace{i}", "cleanPhoto": {"verificationId": "prep"}}]
        cut = {"publishedRevisionId": "drawing", "publishedSha256": "png"}
        sections = [{"input": {"entries": rows, "section": PRIMARY, "unresolved": holds}, "updated_at": None}]
        db = Mock()
        db.execute.side_effect = [
            Mock(fetchone=Mock(return_value={"id": "edition"})),
            Mock(fetchall=Mock(return_value=sections)),
            [{"climb_id": row["climbId"], "payload_sha256": "payload", "revision": 1} for row in rows],
            [{"resource_key": f"trace{i}", "input": {"preparation": "prep", "payloadSha256": "payload"},
              "receipt": cut} for i in range(len(rows))],
            Mock(fetchone=Mock(return_value={"publication_observation": {
                "sourceVersion": "edition", "publishedDrawings": {row["climbId"]: [["drawing", "png"]] for row in rows}}})),
            Mock(fetchall=Mock(return_value=[])),
        ]
        report = source_appearances.report(db, "source")
        self.assertEqual([row["allViewsChecked"] for row in report["entries"]], [False, False, False, True])
        unresolved = rows[1]["appearanceHolds"][0]
        self.assertEqual(unresolved["printedLegendRow"], printed)
        self.assertEqual(unresolved["possibleSourceRow"], rows[1]["source"])
        self.assertEqual(unresolved["panelId"], "right")
        self.assertEqual(unresolved["originalSha256"], sheet["originalSha256"])
        self.assertEqual(len(unresolved["galleryCitations"]), 2)

    def test_duplicate_numbers_follow_explicit_place_scope_and_conflicting_headings_remain_unbound(self):
        for title, heading, supposed in (("North wall & South wall", "South wall", [False, True]),
                                         ("North wall & South wall", "Old face", [True, True]),
                                         ("North wall", "South wall", [False, False])):
            with self.subTest(title=title, heading=heading):
                docs = deepcopy(self.docs)
                for doc in docs:
                    doc["blocks"][1]["galleryItem"]["title"] = title
                entries = entries_for(docs, [("13", "One")], "North wall")+entries_for(docs, [("13", "Two")], "South wall")
                rows = inventory_rows({"tableClimbs": entries, "legendOnlyReadings": []}, PRIMARY)
                sheet = local_sheet()
                left, right = sheet["panels"]
                left["legend"]["rows"] = []
                right["legend"]["heading"]["text"] = heading
                right["legend"]["rows"][0]["name"] = "Two" if title == "North wall" else "Misread"
                right["numerals"] = [mark("13", 172)]
                holds = inventory_composite_panels(rows, entries, {2: plate(docs[0], 2, sheet)}, docs, PRIMARY)
                self.assertEqual([bool(row.get("appearanceHolds")) for row in rows], supposed)
                self.assertFalse(any(v["slot"] == 2 for row in rows for v in row["appearances"]))
                self.assertIn("composite_legend_number_unlocated", {h["code"] for h in holds})

    def test_partial_shared_key_holds_the_scoped_row_and_keeps_repeated_appearances(self):
        sheet = shared_sheet()
        printed = {"number": "5", "name": "Corter", "text": "5 - Corter, V+", "box": [160, 62, 200, 74]}
        partial = {"number": "13", "name": None, "text": "13 -", "box": [160, 76, 182, 87]}
        sheet["sharedLegend"]["rows"] = [printed, partial]
        entries = self.entries + entries_for(self.docs, [("5", "Corter")], "Unrelated wall")
        rows = inventory_rows({"tableClimbs": entries, "legendOnlyReadings": []}, PRIMARY)
        inventory_composite_panels(rows, entries, {3: plate(self.docs[0], 3, sheet)}, self.docs, PRIMARY)
        self.assertEqual([v["slot"] for v in rows[0]["appearances"]], [1, 3, 3])
        proposed, = rows[1]["appearanceHolds"]
        self.assertEqual(proposed["printedLegendRow"], printed)
        self.assertEqual(proposed["legendBox"], sheet["sharedLegend"]["box"])
        self.assertEqual([p["panelId"] for p in proposed["panels"]], ["left", "right"])
        self.assertEqual(rows[2]["appearanceHolds"][0]["printedLegendRow"], partial)
        self.assertFalse(rows[-1].get("appearanceHolds"))
        self.assertFalse(any(v["slot"] == 3 for v in rows[1]["appearances"]))


@unittest.skipUnless(os.environ.get("ROCKINGEST_COMPOSITE_PANEL_FIXTURES"), "frozen publisher originals unavailable")
class FrozenOriginalTests(unittest.TestCase):
    def test_ordinary_photo_reader_and_inventory_match_native_photo_positions(self):
        fixtures = Path(os.environ["ROCKINGEST_COMPOSITE_PANEL_FIXTURES"])
        references = json.loads((REPO/"scripts/qualification/gold/cabo-ravina-composite-panels-v1.json").read_bytes())
        publisher = json.loads((fixtures/"../../reference-census/gallery-bindings.json").read_bytes())["ravina-do-abrigo"]
        docs = [publisher_page(record["url"], lang, gallery_data=record["galleries"][0]["slots"])
                for lang, record in publisher.items()]
        primary = publisher["pt"]["url"]
        doc = next(d for d in docs if d["url"] == primary)
        title = publisher["pt"]["title"]
        names = [(row["#"], row["Route Name"]) for row in publisher["pt"]["rows"]]
        entries = entries_for(docs, names, title)
        inventory = inventory_rows({"tableClimbs": entries, "legendOnlyReadings": []}, primary)
        sheets = {}
        for ref in references["plates"]:
            slot = ref["slot"]
            original = (fixtures/f"ravina-gallery-{slot}.jpg").read_bytes()
            gallery = doc["blocks"][slot-1]["galleryItem"]
            entered = inspect_original(original, sha256(original).hexdigest(), gallery)
            self.assertEqual(entered["reading"], "composite_photo_sheet")
            measured = entered["compositePanels"]
            self.assertEqual((measured["originalSha256"], measured["pixels"]), (ref["sha256"], ref["pixels"]))
            self.assertEqual(len(measured["panels"]), 2)
            for indexed, expected in zip(measured["panels"], ref["panels"], strict=True):
                self.assertLessEqual(max(abs(x-y) for x, y in zip(indexed["box"], expected["image"])), 3)
                if "printedHeading" in expected:
                    self.assertEqual(normalized(indexed["legend"]["heading"]["text"]),
                                     normalized(expected["printedHeading"]))
                if expected["observedNumbers"][0][0] == "1":
                    numeral, = [v for v in indexed["numerals"] if v["number"] == "1"]
                    left, top, right, bottom = numeral["box"]
                    _, x, y = expected["observedNumbers"][0]
                    self.assertTrue(left-2 <= x <= right+2 and top-2 <= y <= bottom+2)
            sheets[slot] = plate(doc, slot, measured)
        holds = inventory_composite_panels(inventory, entries, sheets, docs, primary)
        line = next(r for r in inventory if r["number"] == "1")
        self.assertEqual([v["slot"] for v in line["appearances"]], [1, 2, 3, 3])
        self.assertEqual(len({v["panel"]["panelId"] for v in line["appearances"] if v.get("panel")}), 3)
        self.assertIn("composite_legend_number_unlocated", {h["code"] for h in holds})
        self.assertNotIn(2, [v["slot"] for r in inventory if r["number"] == "5" for v in r["appearances"]])
        for number in ("13", "14", "15"):
            row = next(r for r in inventory if r["number"] == number)
            self.assertTrue(any(h["slot"] == 2 and h["printedLegendRow"]["number"] == number
                                and h["coverageScope"]["places"] == [title] for h in row.get("appearanceHolds", [])))
        modern = (fixtures/"ravina-gallery-1.jpg").read_bytes()
        gallery = {**doc["blocks"][0]["galleryItem"], "caption": ""}
        self.assertEqual(inspect_original(modern, sha256(modern).hexdigest(), gallery)["reading"],
                         "no_numbered_text_legend")
