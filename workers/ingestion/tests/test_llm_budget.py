from __future__ import annotations

import unittest

from climbing_ingest_worker.config import WorkerRuntimeSettings
from climbing_ingest_worker.llm_budget import LlmBudgetTracker, LlmSpendSnapshot


class LlmBudgetTrackerTest(unittest.TestCase):
    def test_allows_and_reserves_within_budget(self) -> None:
        tracker = LlmBudgetTracker(WorkerRuntimeSettings(), LlmSpendSnapshot())
        tracker.set_page_spend("page-1", 0)

        decision = tracker.check(source_page_id="page-1", task="extract_page_candidates", include_image=False)

        self.assertTrue(decision.allowed)
        self.assertEqual(decision.estimated_cost_eur, 0.03)
        tracker.reserve(source_page_id="page-1", decision=decision)
        self.assertEqual(tracker.run_eur, 0.03)
        self.assertEqual(tracker.document_eur, 0.03)

    def test_blocks_when_page_budget_would_be_exceeded(self) -> None:
        tracker = LlmBudgetTracker(WorkerRuntimeSettings(), LlmSpendSnapshot())
        tracker.set_page_spend("page-1", 0.02)

        decision = tracker.check(source_page_id="page-1", task="runtime_review", include_image=False)

        self.assertFalse(decision.allowed)
        self.assertIn("worker.llmMaxSpendPerTextPageEur", decision.reason or "")

    def test_blocks_when_run_budget_would_be_exceeded(self) -> None:
        tracker = LlmBudgetTracker(
            WorkerRuntimeSettings(llm_max_spend_per_run_eur=0.05),
            LlmSpendSnapshot(run_eur=0.03),
        )
        tracker.set_page_spend("page-1", 0)

        decision = tracker.check(source_page_id="page-1", task="extract_page_candidates", include_image=False)

        self.assertFalse(decision.allowed)
        self.assertIn("worker.llmMaxSpendPerRunEur", decision.reason or "")


if __name__ == "__main__":
    unittest.main()
