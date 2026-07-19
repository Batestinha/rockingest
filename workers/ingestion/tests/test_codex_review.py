from __future__ import annotations

import unittest

from climbing_ingest_worker.codex_review import (
    CODEX_REVIEW_MODEL,
    CODEX_REVIEW_PROMPT_VERSION,
    CODEX_REVIEW_PROVIDER,
    DETERMINISTIC_PARSER_VERSION,
    _load_page_rows,
    normalize_review_records,
    normalize_review_result,
)


class CodexRuntimeReviewTest(unittest.TestCase):
    def test_page_selector_requires_current_parser_version_review(self) -> None:
        class FakeResult:
            def fetchall(self) -> list[dict[str, object]]:
                return []

        class FakeConnection:
            query = ""
            params: list[object] = []

            def execute(self, query: str, params: list[object]) -> FakeResult:
                self.query = query
                self.params = params
                return FakeResult()

        conn = FakeConnection()

        _load_page_rows(
            conn,
            campaign_id="campaign-1",
            ingestion_run_id=None,
            source_document_id=None,
            include_reviewed=False,
            limit=1,
        )

        self.assertIn("rr.deterministic_parser_version = %s", conn.query)
        self.assertEqual(conn.params, [CODEX_REVIEW_PROVIDER, DETERMINISTIC_PARSER_VERSION, "campaign-1", 1])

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

    def test_normalize_review_result_coerces_sparse_codex_output(self) -> None:
        result = normalize_review_result({
            "result": {
                "summary": "Page needs manual review.",
                "warnings": "Codex returned a compact review.",
            },
        })

        self.assertEqual(result["summary"]["overallAssessment"], "Page needs manual review.")
        self.assertEqual(result["warnings"], ["Codex returned a compact review."])
        self.assertEqual(result["findings"], [])
        self.assertEqual(result["deterministicFeedback"], [])

    def test_normalize_review_result_coerces_sparse_feedback_items(self) -> None:
        result = normalize_review_result({
            "result": {
                "summary": {},
                "findings": [
                    {
                        "type": "other",
                        "description": "Parser missed a row.",
                    }
                ],
                "deterministicFeedback": [
                    {
                        "problem": "Table orientation caused bad extraction.",
                    }
                ],
            },
        })

        self.assertEqual(result["findings"][0]["findingType"], "other")
        self.assertEqual(result["findings"][0]["evidenceText"], "Parser missed a row.")
        self.assertEqual(result["deterministicFeedback"][0]["component"], "runtime_review")
        self.assertIn("parser rule", result["deterministicFeedback"][0]["suggestedRule"])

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

    def test_normalize_review_result_coerces_invalid_finding_type(self) -> None:
        result = normalize_review_result({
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

        self.assertEqual(result["findings"][0]["findingType"], "context_gap")


if __name__ == "__main__":
    unittest.main()
