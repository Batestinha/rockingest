from __future__ import annotations

import unittest
import time
from types import SimpleNamespace
from unittest.mock import Mock

from climbing_web_capture.main import CheckLeaseHeartbeat, process_one


class MainLoopTests(unittest.TestCase):
    def test_unchanged_check_retains_snapshot_without_changed_ingestion(self) -> None:
        job = SimpleNamespace(check_id="check", source_id="source", trigger_kind="manual", start_url="https://example.com", fresh_processing_run=False)
        result = SimpleNamespace(
            changed=False,
            pages=[],
            changes=[],
            semantic_sha256="semantic",
            status="completed",
            warnings=[],
        )
        database = Mock()
        database.claim_next_check.return_value = job
        database.previous_snapshot_pages.return_value = ("previous", [])
        database.heartbeat_check.return_value = True
        database.complete_unchanged.return_value = {"snapshotId": "unchanged-snapshot"}
        engine = Mock()
        engine.capture.return_value = result

        self.assertTrue(process_one(database=database, engine=engine))
        database.claim_next_check.assert_called_once_with("background")
        database.complete_unchanged.assert_called_once_with(job, result)
        database.finalize_changed.assert_not_called()
        database.fail_check.assert_not_called()
        database.heartbeat_check.assert_called()

    def test_changed_check_finalizes_once(self) -> None:
        job = SimpleNamespace(check_id="check", source_id="source", trigger_kind="scheduled", start_url="https://example.com", fresh_processing_run=False)
        result = SimpleNamespace(
            changed=True,
            pages=[object()],
            changes=[{"changeType": "modified"}],
            semantic_sha256="semantic",
            status="completed",
            warnings=[],
        )
        database = Mock()
        database.claim_next_check.return_value = job
        database.previous_snapshot_pages.return_value = ("previous", [])
        database.heartbeat_check.return_value = True
        database.finalize_changed.return_value = {"snapshotId": "snapshot", "ingestionRunId": "run"}
        engine = Mock()
        engine.capture.return_value = result

        self.assertTrue(process_one(database=database, engine=engine, work_class="foreground"))
        database.claim_next_check.assert_called_once_with("foreground")
        database.finalize_changed.assert_called_once_with(job, result, "previous")
        database.complete_unchanged.assert_not_called()

    def test_lost_lease_prevents_capture_and_uses_token_guarded_failure_path(self) -> None:
        job = SimpleNamespace(check_id="check", source_id="source", trigger_kind="manual", start_url="https://example.com", fresh_processing_run=False)
        database = Mock()
        database.claim_next_check.return_value = job
        database.heartbeat_check.return_value = False
        engine = Mock()

        self.assertTrue(process_one(database=database, engine=engine))

        engine.capture.assert_not_called()
        database.fail_check.assert_called_once()
        self.assertIn("lease was lost", str(database.fail_check.call_args.args[1]))

    def test_heartbeat_renews_lease_while_work_is_running(self) -> None:
        job = SimpleNamespace(check_id="check")
        database = Mock()
        database.heartbeat_check.return_value = True

        with CheckLeaseHeartbeat(database, job, 0.01):
            time.sleep(0.14)

        self.assertGreaterEqual(database.heartbeat_check.call_count, 2)


if __name__ == "__main__":
    unittest.main()
