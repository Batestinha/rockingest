from __future__ import annotations

import unittest

from climbing_ingest_worker.codex_review import (
    CODEX_REVIEW_MODEL,
    CODEX_REVIEW_PROMPT_VERSION,
    CODEX_REVIEW_PROVIDER,
    normalize_review_records,
    normalize_review_result,
)


class CodexRuntimeReviewTest(unittest.TestCase):
    def test_normalize_review_result_adds_codex_metadata(self) -> None:
        result = normalize_review_result({
            "summary": {"overallAssessment": "Parser missed a route table."},
            "findings": [],
            "deterministicFeedback": [],
            "warnings": [],
        })

        self.assertEqual(result["provider"], CODEX_REVIEW_PROVIDER)
        self.assertEqual(result["model"], CODEX_REVIEW_MODEL)
        self.assertEqual(result["promptVersion"], CODEX_REVIEW_PROMPT_VERSION)

    def test_normalize_review_records_requires_page_identity(self) -> None:
        with self.assertRaisesRegex(ValueError, "sourcePageId"):
            normalize_review_records({
                "ingestionRunId": "run-1",
                "sourceDocumentId": "doc-1",
                "summary": {},
                "findings": [],
                "deterministicFeedback": [],
                "warnings": [],
            })

    def test_normalize_review_result_validates_finding_shape(self) -> None:
        with self.assertRaisesRegex(ValueError, "invalid findingType"):
            normalize_review_result({
                "summary": {},
                "findings": [
                    {
                        "severity": "medium",
                        "findingType": "unsupported",
                        "entityType": "sport_route",
                        "evidenceText": "Route table row was skipped.",
                    }
                ],
                "deterministicFeedback": [],
                "warnings": [],
            })


if __name__ == "__main__":
    unittest.main()
