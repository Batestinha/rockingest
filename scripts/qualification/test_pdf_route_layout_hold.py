from contextlib import contextmanager, redirect_stdout
from hashlib import sha256
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch
from uuid import UUID

import foreground_boulder_guide as guide
import foreground_pdf_inventory as inventory
from rockingest_engine import blobs, source_pdf_reader


HOLD_CODE = "unrecognized_pdf_route_panel"
SOURCE = str(UUID(int=100))
VERSION = str(UUID(int=200))
COVER = "AREA Example\nGuide to the local rock"
MAP = "North map"
KNOWN = "Boulder A\n1. Example - 6a\nShort traverse.\nDRAFT / NOT FOR DISTRIBUTION"
FRENCH = "North face\n1. Windfall - 6b\n2. High tide - 7a"
V_SCALE = "South wall\n3. First light - V4\n4. Grey corner - V5"
DIRECTIONS = "Approach\n1. Take the path.\n2. Turn uphill."


def page(number, text):
    return {"id": UUID(int=number), "number": number, "text": text, "blob": sha256(text.encode()).hexdigest()}


def arguments(path, digest="source"):
    return SimpleNamespace(pdf=path, sha256=digest, source_id=SOURCE, version_id=VERSION)


@contextmanager
def captured(pages):
    with (patch.object(guide, "captured_pages", return_value=pages),
          patch.object(guide.pdfium, "PdfDocument"),
          patch.object(guide.semantics, "compile_graph", return_value={}),
          patch.object(guide, "topo_photos", return_value=[]) as photos,
          patch.object(guide, "extend", return_value={})):
        yield photos


class PDFRouteLayoutTest(unittest.TestCase):
    def test_retains_recognized_rows_and_holds_graded_text_without_a_panel(self):
        pages = [page(number, text) for number, text in enumerate(
            (COVER, MAP, KNOWN, FRENCH, V_SCALE, DIRECTIONS, "   "), 1)]
        with captured(pages) as photos:
            reading = guide.read_source(arguments(Path("test-guide.pdf")))
        photos.assert_called_once()
        self.assertEqual(reading["maps"], [{"page": 2, "title": MAP}])
        self.assertEqual([problem["name"] for problem in reading["problems"]], ["Example"])
        self.assertEqual(reading["problems"][0]["description"], "Short traverse.")
        holds = [issue for issue in reading["issues"] if issue.get("code") == HOLD_CODE]
        self.assertEqual([(issue["page"], issue["quote"], issue["grade"]) for issue in holds],
                         [(4, "1. Windfall - 6b", "6b"), (5, "3. First light - V4", "V4")])
        for issue in holds:
            captured_page = pages[issue["page"] - 1]
            self.assertEqual(issue["pageId"], str(captured_page["id"]))
            self.assertEqual(issue["textSha256"], captured_page["blob"])
            self.assertEqual(issue["missingReaderCapability"], "numbered_route_panel_context")
        self.assertIn({"page": 7, "reason": "empty source page"}, reading["issues"])

    def test_route_before_a_known_panel_keeps_both_observations(self):
        pages = [page(1, COVER), page(2, MAP), page(3, FRENCH + "\n" + KNOWN)]
        with captured(pages):
            reading = guide.read_source(arguments(Path("test-guide.pdf")))
        self.assertEqual([problem["name"] for problem in reading["problems"]], ["Example"])
        self.assertEqual(len(reading["issues"]), 1)
        issue, = reading["issues"]
        self.assertEqual((issue["code"], issue["page"], issue["quote"]), (HOLD_CODE, 3, "1. Windfall - 6b"))

    def test_single_graded_line_is_a_bounded_hold_and_not_a_map(self):
        long_route = "7. " + "Long route name " * 18 + "- V4"
        pages = [page(1, COVER), page(2, MAP), page(3, long_route), page(4, KNOWN)]
        with captured(pages):
            reading = guide.read_source(arguments(Path("test-guide.pdf")))
        self.assertEqual(len(reading["issues"]), 1)
        issue, = reading["issues"]
        self.assertEqual((issue["page"], issue["quote"], issue["grade"]), (3, long_route[:200], "V4"))
        self.assertEqual(reading["maps"], [{"page": 2, "title": MAP}])
        self.assertEqual(reading["problems"][0]["sector"], MAP)

    def test_job_persists_holds_and_identified_rows_without_publication(self):
        for source_texts, known_count in (((COVER, MAP, KNOWN, FRENCH), 1), ((V_SCALE,), 0)):
            with self.subTest(known_count=known_count), TemporaryDirectory() as directory:
                root = Path(directory)
                pdf = root / "guide.pdf"
                pdf.write_bytes(b"synthetic captured PDF fixture")
                digest = sha256(pdf.read_bytes()).hexdigest()
                version = {"id": VERSION, "sha256": digest}
                pages = [page(number, text) for number, text in enumerate(source_texts, 1)]
                db = MagicMock()
                db.__enter__.return_value.execute.return_value.fetchone.return_value = {}
                with (captured(pages), patch.dict("os.environ", ENGINE_EVIDENCE_DIR=str(root / "evidence")),
                      patch.object(guide, "register", return_value=version),
                      patch.object(guide, "capture_source", return_value={}),
                      patch.object(guide.climb_assembly, "snapshot", return_value={"imports": []}),
                      patch.object(guide.climb_assembly, "reconcile_inventory"),
                      patch.object(guide, "publication_outcome", return_value=({"imports": []}, {"after": 0})),
                      patch.object(guide, "connect", return_value=db),
                      patch.object(inventory, "connect", return_value=db),
                      patch.object(inventory, "reader_revision", return_value="reader"),
                      patch.object(inventory.source_appearances, "inventory") as registered,
                      patch.object(guide, "verify", side_effect=AssertionError("unexpected approval attempt")) as approve,
                      patch.object(source_pdf_reader, "submit") as submit, redirect_stdout(io.StringIO())):
                    state, outcome = source_pdf_reader.read(version, arguments(pdf, digest), pdf, root / "work")
                    self.assertEqual((state, outcome["reason"], outcome["readerStatus"]),
                                     ("blocked", HOLD_CODE, "incomplete"))
                    self.assertEqual(outcome["retryOn"], "source_reader_or_publication_change")
                    reading = json.loads(blobs.read(outcome["artifacts"]["source-reading.json"]))
                    report = json.loads(blobs.read(outcome["artifacts"]["run.json"]))
                    _, _, section, entries, unresolved = registered.call_args.args
                    self.assertEqual(section, "numbered PDF")
                    self.assertEqual(len(entries), known_count)
                    self.assertEqual(unresolved, reading["issues"])
                    self.assertEqual(report["sourceReading"]["numberedEntries"], known_count)
                    self.assertEqual(report["sourceReading"]["unrecognizedRoutePages"], 1)
                    self.assertNotIn("awaitingPublicationIds", report)
                    approve.assert_not_called()
                    submit.assert_not_called()


if __name__ == "__main__":
    unittest.main()
