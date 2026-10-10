from __future__ import annotations

import unittest
from unittest.mock import patch

from climbing_ingest_worker.codex_jobs import (
    CodexJob,
    defer_job_for_auth,
    retry_delay_seconds,
    sanitized_error_code,
)


class CodexJobPolicyTests(unittest.TestCase):
    def test_errors_are_reduced_to_bounded_non_secret_codes(self) -> None:
        self.assertEqual(sanitized_error_code(RuntimeError("401 unauthorized token abc")), "codex_auth_unavailable")
        self.assertEqual(sanitized_error_code(RuntimeError("429 rate_limit_exceeded")), "subscription_rate_limited")
        self.assertEqual(sanitized_error_code(TimeoutError("command timed out")), "codex_timeout")
        self.assertEqual(sanitized_error_code(RuntimeError("refresh_token=secret")), "codex_auth_unavailable")
        self.assertEqual(sanitized_error_code(RuntimeError("unstructured secret text")), "codex_run_failed")

    def test_rate_limit_backoff_honors_bounded_retry_after(self) -> None:
        typed=RuntimeError('subscription_rate_limited');typed.retry_after_seconds=75
        self.assertEqual(retry_delay_seconds(typed,1),75)
        self.assertEqual(retry_delay_seconds(RuntimeError("retry-after: 75"), 1), 75)
        self.assertEqual(retry_delay_seconds(RuntimeError("retry after 999999"), 1), 86_400)
        self.assertEqual(retry_delay_seconds(RuntimeError("limited"), 1), 15)
        self.assertEqual(retry_delay_seconds(RuntimeError("limited"), 6), 480)
        self.assertEqual(retry_delay_seconds(RuntimeError("limited"), 100), 3_600)

    def test_unowned_job_cannot_publish_an_auth_recovery(self):
        job=CodexJob(id="job",workload="runtime_review",resource_type="source_page",resource_id="page",
            attempt_count=1,input_payload={})
        with patch("psycopg.connect",side_effect=AssertionError("Unowned database access")):
            with self.assertRaisesRegex(RuntimeError,"durable workflow claim"):
                defer_job_for_auth("postgres://test",job,RuntimeError("login required"))

    # Live owners, process loss, delayed retries and immutable job identity are
    # exercised against PostgreSQL in test_review_workflow_postgres and
    # test_workflow_postgres; SQL-string mocks cannot prove those contracts.


if __name__ == "__main__":
    unittest.main()
