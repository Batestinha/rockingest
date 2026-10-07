from __future__ import annotations

import sys
import types
import unittest
from contextlib import nullcontext
from unittest.mock import patch

from climbing_ingest_worker.codex_jobs import (
    CodexJob,
    defer_job_for_auth,
    enqueue_automatic_run_failure_retries,
    enqueue_automatic_timeout_retries,
    requeue_interrupted_jobs,
    retry_delay_seconds,
    sanitized_error_code,
)


class CodexJobPolicyTests(unittest.TestCase):
    def test_a_live_review_lease_prevents_restart_recovery(self) -> None:
        statements: list[str] = []

        class FakeConnection:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return None

            def transaction(self):
                return nullcontext()

            def execute(self, statement, _values):
                statements.append(statement)
                return types.SimpleNamespace(fetchone=lambda: (False,))

        with patch.dict(sys.modules, {"psycopg": types.SimpleNamespace(connect=lambda _url: FakeConnection())}):
            recovered = requeue_interrupted_jobs("postgres://isolated", "runtime_review")

        self.assertEqual(recovered, 0)
        self.assertEqual(len(statements), 1)
        self.assertIn("pg_try_advisory_xact_lock", statements[0])

    def test_errors_are_reduced_to_bounded_non_secret_codes(self) -> None:
        self.assertEqual(sanitized_error_code(RuntimeError("401 unauthorized token abc")), "codex_auth_unavailable")
        self.assertEqual(sanitized_error_code(RuntimeError("429 rate_limit_exceeded")), "subscription_rate_limited")
        self.assertEqual(sanitized_error_code(TimeoutError("command timed out")), "codex_timeout")
        self.assertEqual(sanitized_error_code(RuntimeError("refresh_token=secret")), "codex_auth_unavailable")
        self.assertEqual(sanitized_error_code(RuntimeError("unstructured secret text")), "codex_run_failed")

    def test_rate_limit_backoff_honors_bounded_retry_after(self) -> None:
        self.assertEqual(retry_delay_seconds(RuntimeError("retry-after: 75"), 1), 75)
        self.assertEqual(retry_delay_seconds(RuntimeError("retry after 999999"), 1), 86_400)
        self.assertEqual(retry_delay_seconds(RuntimeError("limited"), 1), 15)
        self.assertEqual(retry_delay_seconds(RuntimeError("limited"), 6), 480)
        self.assertEqual(retry_delay_seconds(RuntimeError("limited"), 100), 3_600)

    def test_auth_failure_keeps_the_same_durable_job_queued_for_retry(self) -> None:
        class FakeConnection:
            def __init__(self) -> None:
                self.calls: list[tuple[str, list[object]]] = []

            def __enter__(self) -> "FakeConnection":
                return self

            def __exit__(self, *_args: object) -> None:
                return None

            def transaction(self) -> object:
                return nullcontext()

            def execute(self, statement: str, values: list[object]) -> object:
                self.calls.append((statement, values))
                return types.SimpleNamespace(rowcount=1)

        connection = FakeConnection()
        fake_psycopg = types.SimpleNamespace(connect=lambda _url: connection)
        fake_psycopg_types = types.ModuleType("psycopg.types")
        fake_psycopg_json = types.ModuleType("psycopg.types.json")
        fake_psycopg_json.Jsonb = lambda value: value  # type: ignore[attr-defined]
        job = CodexJob(
            id="11111111-1111-4111-8111-111111111111",
            workload="runtime_review",
            resource_type="source_page",
            resource_id="22222222-2222-4222-8222-222222222222",
            attempt_count=1,
            input_payload={},
        )
        with patch.dict(sys.modules, {
            "psycopg": fake_psycopg,
            "psycopg.types": fake_psycopg_types,
            "psycopg.types.json": fake_psycopg_json,
        }):
            retry_at = defer_job_for_auth("postgres://test", job, RuntimeError("login required"))

        self.assertIsNotNone(retry_at.tzinfo)
        self.assertIn("state = 'queued'", connection.calls[0][0])
        self.assertIn("last_error_code = 'codex_auth_unavailable'", connection.calls[0][0])
        self.assertFalse(any("SET state = 'failed'" in statement for statement, _ in connection.calls))
        self.assertEqual(sum("INSERT INTO codex_runtime_events" in statement for statement, _ in connection.calls), 2)
        flattened = [value for _, values in connection.calls for value in values]
        self.assertIn("auth_failure", flattened)
        self.assertIn("next_retry", flattened)
        self.assertFalse(any("login required" in str(value) for value in flattened))

    def test_timeout_recovery_appends_a_new_job_and_records_the_retry(self) -> None:
        class FakeConnection:
            def __init__(self) -> None:
                self.calls: list[tuple[str, list[object]]] = []

            def execute(self, statement: str, values: list[object] | None = None) -> object:
                self.calls.append((statement, values or []))
                if "RETURNING id, resource_id, available_at" in statement:
                    return types.SimpleNamespace(fetchall=lambda: [{
                        "id": "retry-job", "resource_id": "source-page",
                        "available_at": "2026-09-30T12:00:00Z", "previous_job_id": "failed-job", "last_error_code": "agent_timeout",
                    }])
                return types.SimpleNamespace(fetchall=lambda: [])

        connection = FakeConnection()
        fake_psycopg_types = types.ModuleType("psycopg.types")
        fake_psycopg_json = types.ModuleType("psycopg.types.json")
        fake_psycopg_json.Jsonb = lambda value: value  # type: ignore[attr-defined]
        with patch.dict(sys.modules, {"psycopg.types": fake_psycopg_types,
                                      "psycopg.types.json": fake_psycopg_json}):
            self.assertEqual(enqueue_automatic_timeout_retries(connection), 1)
        insertion = connection.calls[0][0]
        self.assertIn("rockingest_review_recovery_candidates()", insertion)
        self.assertIn("error_code IN('codex_timeout','agent_timeout')", insertion)
        self.assertIn("ON CONFLICT(workload,resource_type,resource_id)", insertion)
        self.assertEqual(connection.calls[1][1][3:6], ["next_retry", "waiting", "agent_timeout"])

    def test_generic_page_failure_gets_one_bounded_automatic_retry(self) -> None:
        class FakeConnection:
            def __init__(self) -> None:
                self.calls: list[tuple[str, list[object]]] = []

            def execute(self, statement: str, values: list[object] | None = None) -> object:
                self.calls.append((statement, values or []))
                if "RETURNING id, resource_id, available_at" in statement:
                    return types.SimpleNamespace(fetchall=lambda: [{
                        "id": "retry-job", "resource_id": "source-page",
                        "available_at": "2026-09-30T12:00:00Z", "previous_job_id": "failed-job",
                    }])
                return types.SimpleNamespace(fetchall=lambda: [])

        connection = FakeConnection()
        fake_psycopg_types = types.ModuleType("psycopg.types")
        fake_psycopg_json = types.ModuleType("psycopg.types.json")
        fake_psycopg_json.Jsonb = lambda value: value  # type: ignore[attr-defined]
        with patch.dict(sys.modules, {"psycopg.types": fake_psycopg_types,
                                      "psycopg.types.json": fake_psycopg_json}):
            self.assertEqual(enqueue_automatic_run_failure_retries(connection), 1)
        insertion = connection.calls[0][0]
        self.assertIn("rockingest_review_recovery_candidates()", insertion)
        self.assertIn("ON CONFLICT(workload,resource_type,resource_id)", insertion)


if __name__ == "__main__":
    unittest.main()
