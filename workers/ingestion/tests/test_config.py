from __future__ import annotations

import unittest

from climbing_ingest_worker.config import WorkerConfig, resolve_worker_runtime_settings


class WorkerConfigTest(unittest.TestCase):
    def test_worker_env_config_only_contains_bootstrap_values(self) -> None:
        config = WorkerConfig(
            DATABASE_URL="postgres://climbing:climbing@localhost/climbing",
            STORAGE_DIR="/tmp/evidence",
            API_BASE_URL="http://must-be-ignored:4100",
            OPENAI_API_KEY="must-be-ignored",
            _env_file=None,
        )
        self.assertEqual(config.database_url, "postgres://climbing:climbing@localhost/climbing")
        self.assertEqual(str(config.storage_dir), "/tmp/evidence")
        self.assertEqual(config.work_class, "background")
        self.assertEqual(config.work_quantum_seconds, 780)
        self.assertFalse(hasattr(config, "api_base_url"))
        self.assertFalse(hasattr(config, "openai_api_key"))

    def test_runtime_settings_are_release_bounded_and_model_quota_free(self) -> None:
        settings = resolve_worker_runtime_settings(
            {
                "llm.openai.apiKey": "must-be-ignored",
                "llm.monthlyBudgetEur": 1,
                "worker.llmMaxPagesPerRun": 1,
                "worker.llmReviewMode": "disabled",
                "automation.maxHostLoad1m": 100,
                "automation.minAvailableMemoryMb": 1,
            }
        )
        self.assertTrue(settings.codex_review_include_images)
        self.assertEqual(settings.codex_review_min_candidate_confidence, 0.82)
        self.assertEqual(settings.automation_max_host_load_1m, 6)
        self.assertEqual(settings.automation_min_available_memory_mb, 1536)
        self.assertFalse(hasattr(settings, "llm_monthly_budget_eur"))
        self.assertFalse(hasattr(settings, "llm_max_pages_per_run"))

    def test_only_safe_mode_and_deterministic_renderer_controls_are_mutable(self) -> None:
        settings = resolve_worker_runtime_settings(
            {
                "automation.safeModeEnabled": "true",
                "automation.safeModeReason": "maintenance",
                "worker.renderedTableExtractionEnabled": "false",
                "worker.renderedTableMaxRotationsPerPage": 99,
                "worker.renderedTableSparseTextLineThreshold": 12,
            }
        )
        self.assertTrue(settings.automation_safe_mode_enabled)
        self.assertEqual(settings.automation_safe_mode_reason, "maintenance")
        self.assertFalse(settings.rendered_table_extraction_enabled)
        self.assertEqual(settings.rendered_table_max_rotations_per_page, 4)
        self.assertEqual(settings.rendered_table_sparse_text_line_threshold, 12)


if __name__ == "__main__":
    unittest.main()
