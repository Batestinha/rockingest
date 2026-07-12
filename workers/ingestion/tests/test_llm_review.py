from __future__ import annotations

import unittest

from climbing_ingest_worker.llm import filter_runtime_review_result, triage_page_for_runtime_review
from climbing_ingest_worker.parsers import PageArtifact


class RuntimeReviewTriageTest(unittest.TestCase):
    def test_selective_review_picks_pages_with_grades_and_no_routes(self) -> None:
        page = PageArtifact(
            page_number=1,
            width=None,
            height=None,
            image_storage_path=None,
            text_content="1. Midnight Arete 6b+ 25m\n2. Corner Line 7a",
            artifact={"confidence": 0.95},
        )

        decision = triage_page_for_runtime_review(
            page,
            [],
            mode="selective",
            min_candidate_confidence=0.82,
            include_images=True,
        )

        self.assertIsNotNone(decision)
        assert decision is not None
        self.assertIn("grade-like tokens produced no deterministic route candidates", decision.reasons)

    def test_selective_review_skips_high_confidence_clean_pages(self) -> None:
        page = PageArtifact(
            page_number=1,
            width=None,
            height=None,
            image_storage_path=None,
            text_content="Midnight Arete 6b+",
            artifact={"confidence": 0.98},
        )

        decision = triage_page_for_runtime_review(
            page,
            [{"entity_type": "sport_route", "confidence": 0.95}],
            mode="selective",
            min_candidate_confidence=0.82,
            include_images=True,
        )

        self.assertIsNone(decision)

    def test_selective_review_picks_reversed_text_with_image(self) -> None:
        page = PageArtifact(
            page_number=1,
            width=None,
            height=None,
            image_storage_path="/tmp/page.png",
            text_content="SOCOLB AD AIAB\nEMO N UARG\n1 anakaS uarG",
            artifact={"confidence": 0.95},
        )

        decision = triage_page_for_runtime_review(
            page,
            [],
            mode="selective",
            min_candidate_confidence=0.82,
            include_images=True,
        )

        self.assertIsNotNone(decision)
        assert decision is not None
        self.assertIn("page text appears reversed or rotated; rendered image should drive extraction", decision.reasons)
        self.assertTrue(decision.include_image)

    def test_selective_review_picks_visual_table_without_routes(self) -> None:
        page = PageArtifact(
            page_number=1,
            width=None,
            height=None,
            image_storage_path="/tmp/page.png",
            text_content="Nome Grau Class. Descricao\n1 Evasao\n2 Prisao\n3 Liberdade",
            artifact={"confidence": 0.95},
        )

        decision = triage_page_for_runtime_review(
            page,
            [],
            mode="selective",
            min_candidate_confidence=0.82,
            include_images=True,
        )

        self.assertIsNotNone(decision)
        assert decision is not None
        self.assertIn("visual table or topo-like page produced no deterministic route candidates", decision.reasons)

    def test_filter_runtime_review_result_by_minimum_severity(self) -> None:
        result = {
            "findings": [
                {"severity": "low", "findingType": "other", "evidenceText": "minor"},
                {"severity": "high", "findingType": "missing_candidate", "evidenceText": "missed route"},
            ],
            "deterministicFeedback": [
                {"severity": "medium", "component": "grade_parser", "problem": "x", "suggestedRule": "y"},
                {"severity": "high", "component": "route_parser", "problem": "x", "suggestedRule": "y"},
            ],
        }

        filtered = filter_runtime_review_result(result, min_severity="high")

        self.assertEqual(len(filtered["findings"]), 1)
        self.assertEqual(len(filtered["deterministicFeedback"]), 1)


if __name__ == "__main__":
    unittest.main()
