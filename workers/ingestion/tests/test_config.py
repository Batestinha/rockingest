from __future__ import annotations

import unittest

from climbing_ingest_worker.config import WorkerConfig, resolve_worker_runtime_settings


class WorkerConfigTest(unittest.TestCase):
    def test_worker_env_config_only_contains_bootstrap_values(self) -> None:
        config = WorkerConfig(
            DATABASE_URL="postgres://climbing:climbing@localhost/climbing",
            API_BASE_URL="http://api:4100",
            _env_file=None,
        )

        self.assertEqual(config.api_base_url, "http://api:4100")

    def test_runtime_settings_default_to_disabled_without_db_values(self) -> None:
        self.assertEqual(resolve_worker_runtime_settings().llm_assist_mode, "disabled")
        self.assertEqual(resolve_worker_runtime_settings().llm_review_mode, "disabled")
        self.assertEqual(resolve_worker_runtime_settings().llm_monthly_budget_eur, 25)
        self.assertEqual(resolve_worker_runtime_settings().llm_daily_budget_eur, 5)
        self.assertFalse(resolve_worker_runtime_settings().automation_safe_mode_enabled)
        self.assertEqual(resolve_worker_runtime_settings().automation_max_host_load_1m, 6)
        self.assertEqual(resolve_worker_runtime_settings().automation_min_available_memory_mb, 1024)
        self.assertTrue(resolve_worker_runtime_settings().rendered_table_extraction_enabled)
        self.assertEqual(resolve_worker_runtime_settings().rendered_table_max_pages_per_run, 8)
        self.assertEqual(resolve_worker_runtime_settings().rendered_table_max_rotations_per_page, 4)
        self.assertEqual(resolve_worker_runtime_settings().rendered_table_sparse_text_line_threshold, 24)

    def test_runtime_settings_enable_selective_assist_and_review_with_stored_api_key_when_unset(self) -> None:
        settings = resolve_worker_runtime_settings({
            "llm.openai.apiKey": "sk-test",
        })

        self.assertEqual(settings.llm_assist_mode, "selective")
        self.assertEqual(settings.llm_review_mode, "selective")

    def test_runtime_settings_keep_explicit_disabled_assist_with_stored_api_key(self) -> None:
        settings = resolve_worker_runtime_settings({
            "worker.llmAssistMode": "disabled",
            "llm.openai.apiKey": "sk-test",
        })

        self.assertEqual(settings.llm_assist_mode, "disabled")

    def test_runtime_settings_keep_explicit_disabled_review_with_stored_api_key(self) -> None:
        settings = resolve_worker_runtime_settings({
            "worker.llmReviewMode": "disabled",
            "llm.openai.apiKey": "sk-test",
        })

        self.assertEqual(settings.llm_review_mode, "disabled")

    def test_runtime_settings_keep_explicit_all_pages(self) -> None:
        settings = resolve_worker_runtime_settings({
            "worker.llmAssistMode": "all_pages",
            "llm.openai.apiKey": "sk-test",
        })

        self.assertEqual(settings.llm_assist_mode, "all_pages")

    def test_runtime_settings_keep_explicit_all_pages_review(self) -> None:
        settings = resolve_worker_runtime_settings({
            "worker.llmReviewMode": "all_pages",
            "llm.openai.apiKey": "sk-test",
        })

        self.assertEqual(settings.llm_review_mode, "all_pages")

    def test_runtime_settings_apply_numeric_limits(self) -> None:
        settings = resolve_worker_runtime_settings({
            "worker.llmMaxPagesPerRun": "8",
            "worker.llmMaxTasksPerRun": "12",
            "worker.llmMinDeterministicConfidence": "2",
            "worker.llmRequestTimeoutSeconds": "0",
            "worker.llmIncludeImages": "false",
            "worker.llmReviewMaxPagesPerRun": "4",
            "worker.llmReviewMinCandidateConfidence": "2",
            "worker.llmReviewIncludeImages": "false",
            "worker.llmReviewMinFindingSeverity": "high",
            "llm.monthlyBudgetEur": "40",
            "llm.dailyBudgetEur": "6",
            "worker.llmMaxSpendPerRunEur": "2.5",
            "worker.llmMaxSpendPerDocumentEur": "1.25",
            "worker.llmMaxSpendPerTextPageEur": "0.04",
            "worker.llmMaxSpendPerImagePageEur": "0.12",
            "worker.llmEstimatedTextTaskCostEur": "0.02",
            "worker.llmEstimatedImageTaskCostEur": "0.08",
            "worker.renderedTableExtractionEnabled": "false",
            "worker.renderedTableMaxPagesPerRun": "3",
            "worker.renderedTableMaxRotationsPerPage": "9",
            "worker.renderedTableSparseTextLineThreshold": "12",
            "automation.safeModeEnabled": "true",
            "automation.safeModeReason": "maintenance",
            "automation.maxHostLoad1m": "4.5",
            "automation.minAvailableMemoryMb": "1536",
        })

        self.assertEqual(settings.llm_max_pages_per_run, 8)
        self.assertEqual(settings.llm_max_tasks_per_run, 12)
        self.assertEqual(settings.llm_min_deterministic_confidence, 1)
        self.assertEqual(settings.llm_request_timeout_seconds, 1)
        self.assertFalse(settings.llm_include_images)
        self.assertEqual(settings.llm_review_max_pages_per_run, 4)
        self.assertEqual(settings.llm_review_min_candidate_confidence, 1)
        self.assertFalse(settings.llm_review_include_images)
        self.assertEqual(settings.llm_review_min_finding_severity, "high")
        self.assertEqual(settings.llm_monthly_budget_eur, 40)
        self.assertEqual(settings.llm_daily_budget_eur, 6)
        self.assertEqual(settings.llm_max_spend_per_run_eur, 2.5)
        self.assertEqual(settings.llm_max_spend_per_document_eur, 1.25)
        self.assertEqual(settings.llm_max_spend_per_text_page_eur, 0.04)
        self.assertEqual(settings.llm_max_spend_per_image_page_eur, 0.12)
        self.assertEqual(settings.llm_estimated_text_task_cost_eur, 0.02)
        self.assertEqual(settings.llm_estimated_image_task_cost_eur, 0.08)
        self.assertFalse(settings.rendered_table_extraction_enabled)
        self.assertEqual(settings.rendered_table_max_pages_per_run, 3)
        self.assertEqual(settings.rendered_table_max_rotations_per_page, 4)
        self.assertEqual(settings.rendered_table_sparse_text_line_threshold, 12)
        self.assertTrue(settings.automation_safe_mode_enabled)
        self.assertEqual(settings.automation_safe_mode_reason, "maintenance")
        self.assertEqual(settings.automation_max_host_load_1m, 4.5)
        self.assertEqual(settings.automation_min_available_memory_mb, 1536)


if __name__ == "__main__":
    unittest.main()
