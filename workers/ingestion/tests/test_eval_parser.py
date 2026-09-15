from __future__ import annotations

import json
import io
import tempfile
import unittest
from pathlib import Path
from contextlib import redirect_stdout

from climbing_ingest_worker.eval_parser import evaluate, main


class ParserEvalTest(unittest.TestCase):
    def write_fixture(self, directory: Path, name: str, fixture: dict) -> Path:
        path = directory / name
        path.write_text(json.dumps(fixture), encoding="utf-8")
        return path

    def test_passes_matching_expected_candidate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fixture = self.write_fixture(
                Path(tmp),
                "route.json",
                {
                    "id": "route",
                    "sourceDocumentId": "22222222-2222-2222-2222-222222222222",
                    "page": {
                        "pageNumber": 1,
                        "text": "1 Midnight Arete 6b+ 25m",
                        "artifact": {},
                    },
                    "expected": {
                        "mustInclude": [
                            {
                                "entityType": "sport_route",
                                "displayName": "Midnight Arete",
                                "grade": "6b+",
                            }
                        ],
                        "mustNotInclude": [],
                    },
                },
            )

            report = evaluate([fixture])

        self.assertTrue(report["ok"])
        self.assertEqual(report["fixtureCount"], 1)
        self.assertEqual(report["totals"]["missedExpected"], 0)

    def test_fails_missing_expected_candidate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fixture = self.write_fixture(
                Path(tmp),
                "missing.json",
                {
                    "id": "missing",
                    "sourceDocumentId": "22222222-2222-2222-2222-222222222222",
                    "page": {
                        "pageNumber": 1,
                        "text": "This page has no route rows.",
                        "artifact": {},
                    },
                    "expected": {
                        "mustInclude": [
                            {
                                "entityType": "sport_route",
                                "displayName": "Midnight Arete",
                            }
                        ]
                    },
                },
            )

            report = evaluate([fixture])

        self.assertFalse(report["ok"])
        self.assertEqual(report["failedFixtures"], 1)
        self.assertEqual(report["totals"]["missedExpected"], 1)

    def test_promotion_cli_requires_independent_work_bindings_before_evaluation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            directory=Path(tmp)
            fixtures=[]
            for name,partition,polarity,work in (("trigger","trigger","positive","work-a"),
                    ("positive","held_out","positive","work-b"),("negative","held_out","negative","work-b")):
                fixtures.append(self.write_fixture(directory,name+".json",{
                    "schemaVersion":"extraction-component-fixture.v1","id":name,"component":"coordinate_extraction",
                    "sourceDocumentId":name,"sourceWorkId":work,"editionAssertionId":"edition-"+work,
                    "partition":partition,"polarity":polarity,"input":{"text":"geo:38.7,-9.4","format":"url"},
                    "expected":{"coordinates":[-9.4,38.7]}}))
            args=["--require-component-work-context","--fixtures",*[str(path) for path in fixtures]]
            with redirect_stdout(io.StringIO()):
                self.assertEqual(main(args),0)
            value=json.loads(fixtures[1].read_text())
            value["sourceWorkId"]="work-a"
            fixtures[1].write_text(json.dumps(value))
            with self.assertRaisesRegex(ValueError,"different source work"):
                main(args)
            del value["sourceWorkId"]
            fixtures[1].write_text(json.dumps(value))
            with self.assertRaisesRegex(ValueError,"source work identity"):
                main(args)


if __name__ == "__main__":
    unittest.main()
