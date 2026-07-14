from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from climbing_ingest_worker.eval_parser import evaluate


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


if __name__ == "__main__":
    unittest.main()
