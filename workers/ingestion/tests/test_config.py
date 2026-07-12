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

    def test_runtime_settings_enable_selective_assist_and_review_with_stored_api_key(self) -> None:
        settings = resolve_worker_runtime_settings({
            "worker.llmAssistMode": "disabled",
            "worker.llmReviewMode": "disabled",
            "llm.openai.apiKey": "sk-test",
        })

        self.assertEqual(settings.llm_assist_mode, "selective")
        self.assertEqual(settings.llm_review_mode, "selective")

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


if __name__ == "__main__":
    unittest.main()
