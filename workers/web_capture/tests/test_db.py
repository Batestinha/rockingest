from __future__ import annotations

import re
import hashlib
import tempfile
from dataclasses import replace
import unittest
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from unittest.mock import patch

from climbing_web_capture.db import WebCaptureDatabase
from climbing_web_capture.models import CaptureResult, CapturedPage, CapturedAsset, CheckJob


class _Cursor:
    def __init__(
        self,
        row: dict[str, Any] | None = None,
        *,
        rows: list[dict[str, Any]] | None = None,
        rowcount: int = 1,
    ) -> None:
        self._row = row
        self._rows = rows or []
        self.rowcount = rowcount

    def fetchone(self) -> dict[str, Any] | None:
        return self._row

    def fetchall(self) -> list[dict[str, Any]]:
        return self._rows


class _Transaction:
    def __init__(self) -> None:
        self.exit_exception: type[BaseException] | None | object = object()

    def __enter__(self) -> _Transaction:
        return self

    def __exit__(
        self,
        exception_type: type[BaseException] | None,
        _exception: BaseException | None,
        _traceback: Any,
    ) -> bool:
        self.exit_exception = exception_type
        return False


class _RecordingConnection:
    def __init__(self, *, monitoring_status: str = "active") -> None:
        self.monitoring_status = monitoring_status
        self.statements: list[tuple[str, list[Any] | None]] = []
        self.transaction_state = _Transaction()

    def __enter__(self) -> _RecordingConnection:
        return self

    def __exit__(
        self,
        _exception_type: type[BaseException] | None,
        _exception: BaseException | None,
        _traceback: Any,
    ) -> bool:
        return False

    def transaction(self) -> _Transaction:
        return self.transaction_state

    def execute(self, sql: str, params: list[Any] | None = None) -> _Cursor:
        normalized = " ".join(sql.split())
        self.statements.append((normalized, params))
        if normalized.startswith("SELECT source.monitoring_status"):
            return _Cursor({"monitoring_status": self.monitoring_status})
        if "FROM web_page_versions existing" in normalized:
            return _Cursor({"id": "page-version-1"})
        if "INSERT INTO web_snapshots" in normalized:
            return _Cursor({"id": "snapshot-1"})
        if "INSERT INTO source_documents" in normalized:
            return _Cursor({"id": "source-document-1"})
        if "INSERT INTO processing_generations" in normalized:
            return _Cursor({"id": "generation-1"})
        if "INSERT INTO ingestion_runs" in normalized:
            return _Cursor({"id": "ingestion-run-1"})
        return _Cursor(rowcount=1)


def _job(trigger_kind: str = "scheduled") -> CheckJob:
    return CheckJob(
        check_id="check-1",
        source_id="source-1",
        display_name="Example guide",
        start_url="https://example.test/guide",
        normalized_url="https://example.test/guide",
        trigger_kind=trigger_kind,
        crawl_config={},
        source_rights="personal_use",
        check_interval_minutes=1440,
        lease_token="lease-1",
        attempt_count=1,
    )


def _page() -> CapturedPage:
    captured_at = datetime(2026, 8, 10, 12, 0, tzinfo=timezone.utc)
    return CapturedPage(
        requested_url="https://example.test/guide",
        normalized_url="https://example.test/guide",
        final_url="https://example.test/guide",
        canonical_url="https://example.test/guide",
        title="Example guide",
        locale="en",
        hreflang=[],
        http_status=200,
        media_type="text/html",
        response_headers={"content-type": "text/html"},
        raw_sha256="raw-sha",
        raw_storage_path=Path("storage/raw.html"),
        raw_size_bytes=123,
        normalized_sha256="normalized-sha",
        normalized_storage_path=Path("storage/normalized.html"),
        normalized_size_bytes=100,
        normalized_text="Ordinary climbing information.",
        text_blocks=[],
        tables=[],
        next_links=[],
        asset_links=[],
        semantic_sha256="semantic-page-sha",
        captured_at=captured_at,
    )


def _result(*, changed: bool, archive: bool) -> CaptureResult:
    changes: list[dict[str, Any]] = []
    if changed:
        changes.append(
            {
                "normalizedUrl": "https://example.test/guide",
                "changeType": "modified",
                "riskClass": "low",
                "safetySensitive": False,
            }
        )
    return CaptureResult(
        source_url="https://example.test/guide",
        canonical_url="https://example.test/guide",
        retrieved_at=datetime(2026, 8, 10, 12, 0, tzinfo=timezone.utc),
        pages=[_page()],
        discovery_artifacts=[],
        changes=changes,
        snapshot_sha256="snapshot-sha",
        semantic_sha256="semantic-snapshot-sha",
        status="completed",
        warnings=[],
        manifest={"schemaVersion": "web-capture-v1"},
        manifest_sha256="manifest-sha",
        manifest_storage_path=Path("storage/manifest.json"),
        archive_sha256="archive-sha" if archive else None,
        # This existing file is only used by finalize_changed's size metadata.
        archive_storage_path=Path(__file__) if archive else None,
    )


class WebCaptureDatabaseLifecycleTests(unittest.TestCase):
    def setUp(self) -> None:
        self.database = WebCaptureDatabase("postgresql://unused", max_check_attempts=3)

    def test_unchanged_observation_persists_manifest_and_page_links_without_archive_or_ingestion(self) -> None:
        connection = _RecordingConnection()
        result = _result(changed=False, archive=False)

        with (
            patch.object(self.database, "connect", return_value=connection),
            patch("climbing_web_capture.db._jsonb", side_effect=lambda value: value),
        ):
            persisted = self.database.complete_unchanged(_job(), result)

        self.assertEqual(persisted, {"snapshotId": "snapshot-1"})
        sql = [statement for statement, _params in connection.statements]
        self.assertTrue(any("INSERT INTO web_page_versions" in statement for statement in sql))
        self.assertTrue(any("INSERT INTO web_snapshot_pages" in statement for statement in sql))
        self.assertFalse(any("INSERT INTO source_documents" in statement for statement in sql))
        self.assertFalse(any("INSERT INTO ingestion_runs" in statement for statement in sql))
        self.assertFalse(any("INSERT INTO web_source_changes" in statement for statement in sql))

        snapshot_params = next(
            params
            for statement, params in connection.statements
            if "INSERT INTO web_snapshots" in statement
        )
        assert snapshot_params is not None
        self.assertEqual(snapshot_params[3:5], ["manifest-sha", "storage/manifest.json"])
        self.assertEqual(snapshot_params[5:7], [None, None])

    def test_changed_capture_propagates_member_priority_to_ingestion(self) -> None:
        for trigger_kind, expected_class in (("manual", "foreground"), ("initial", "foreground"),
                                             ("scheduled", "background")):
            with self.subTest(trigger_kind=trigger_kind):
                connection = _RecordingConnection()
                with (
                    patch.object(self.database, "connect", return_value=connection),
                    patch("climbing_web_capture.db._jsonb", side_effect=lambda value: value),
                ):
                    self.database.finalize_changed(_job(trigger_kind), _result(changed=True, archive=True), None)

                ingestion_params = next(
                    params
                    for statement, params in connection.statements
                    if "INSERT INTO ingestion_runs" in statement
                )
                assert ingestion_params is not None
                self.assertEqual(ingestion_params[-1], expected_class)
                self.assertTrue(any('INSERT INTO workspace_documents' in sql for sql,_ in connection.statements))
                lineage=next(params for sql,params in connection.statements if 'INSERT INTO source_versions' in sql)
                self.assertEqual(lineage[0],_job().source_id)

    def test_pdf_attachments_enter_cleanup_and_retain_snapshot_bytes(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);snapshot=root/'web-capture';snapshot.mkdir()
            source=snapshot/'attachment.pdf';data=b'%PDF-1.7\nimmutable snapshot attachment';source.write_bytes(data)
            result=_result(changed=True,archive=True)
            asset=CapturedAsset('pdf','https://example.test/topo.pdf','https://example.test/topo.pdf',
                'application/pdf',hashlib.sha256(data).hexdigest(),source,len(data),{})
            alias=replace(asset,url='https://cdn.example.test/another/topo.pdf')
            result.pages[0].relevant_assets=[asset,alias]
            database=WebCaptureDatabase('postgresql://unused',storage_dir=root)
            connection=_RecordingConnection()
            with patch('climbing_web_capture.db._jsonb',side_effect=lambda value:value):
                database._queue_pdf_attachments(connection,_job(),result,'snapshot-1')
            captures=[params for sql,params in connection.statements if 'INSERT INTO source_captures' in sql]
            self.assertEqual(len(captures),1)
            self.assertEqual(source.read_bytes(),data)
            self.assertEqual(Path(captures[0][5]).read_bytes(),data)
            self.assertEqual(captures[0][-1]['webSnapshotId'],'snapshot-1')
            self.assertEqual(len(captures[0][-1]['occurrences']),2)
            self.assertTrue(any('INSERT INTO capture_preparation_jobs' in sql for sql,_ in connection.statements))
            self.assertFalse(any('INSERT INTO ingestion_runs' in sql for sql,_ in connection.statements))
            # Corruption can never create a child capture or processing job.
            source.write_bytes(b'corrupt')
            rejected=_RecordingConnection()
            with self.assertRaisesRegex(ValueError,'hash changed'):
                database._queue_pdf_attachments(rejected,_job(),result,'snapshot-2')
            self.assertEqual(rejected.statements,[])

    def test_unrelated_pdf_gets_an_admission_receipt_without_a_capture_or_job(self):
        result=_result(changed=True,archive=True)
        result.pages[0].relevant_assets=[CapturedAsset('document','https://example.test/flora_vascular.pdf',
            'https://example.test/flora_vascular.pdf','application/pdf','a'*64,Path('/absent.pdf'),10,{})]
        connection=_RecordingConnection()
        with patch('climbing_web_capture.db._jsonb',side_effect=lambda value:value):
            WebCaptureDatabase('postgresql://unused',storage_dir=Path('/unused'))._queue_pdf_attachments(connection,_job(),result,'snapshot-1')
        self.assertFalse(any('INSERT INTO source_captures' in sql or 'INSERT INTO capture_preparation_jobs' in sql for sql,_ in connection.statements))
        receipt=next(params[-1] for sql,params in connection.statements if 'INSERT INTO processing_checkpoints' in sql)
        self.assertIsNone(receipt['captureId'])
        self.assertEqual(receipt['occurrences'][0]['decision'],'reference_only')

    def test_later_snapshot_reuses_existing_child_by_hash_and_retains_new_provenance(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);snapshot=root/'web-capture';snapshot.mkdir()
            source=snapshot/'topo.pdf';data=b'%PDF-1.7\nfixture';source.write_bytes(data)
            result=_result(changed=True,archive=True)
            result.pages[0].relevant_assets=[CapturedAsset('document','https://example.test/topo.pdf',
                'https://example.test/topo.pdf','application/pdf',hashlib.sha256(data).hexdigest(),source,len(data),{})]
            connection=_RecordingConnection();execute=connection.execute
            def existing(sql,params=None):
                cursor=execute(sql,params)
                return _Cursor({'id':'existing-child'}) if 'SELECT id FROM source_captures' in sql else cursor
            with patch.object(connection,'execute',side_effect=existing),patch('climbing_web_capture.db._jsonb',side_effect=lambda value:value):
                WebCaptureDatabase('postgresql://unused',storage_dir=root)._queue_pdf_attachments(connection,_job(),result,'snapshot-2')
            self.assertFalse((root/'captures').exists())
            self.assertFalse(any('INSERT INTO source_captures' in sql for sql,_ in connection.statements))
            receipt=next(params[-1] for sql,params in connection.statements if 'INSERT INTO processing_checkpoints' in sql)
            self.assertEqual(receipt['captureId'],'existing-child')
            self.assertEqual(receipt['webSnapshotId'],'snapshot-2')

    def test_archived_source_race_cancels_unchanged_check_before_any_observation_insert(self) -> None:
        connection = _RecordingConnection(monitoring_status="archived")

        with (
            patch.object(self.database, "connect", return_value=connection),
            patch("climbing_web_capture.db._jsonb", side_effect=lambda value: value),
        ):
            with self.assertRaisesRegex(RuntimeError, "(?i)archiv"):
                self.database.complete_unchanged(_job(), _result(changed=False, archive=False))

        self._assert_archived_check_cancelled_without_inserts(connection)

    def test_archived_source_race_cancels_changed_check_before_any_observation_insert(self) -> None:
        connection = _RecordingConnection(monitoring_status="archived")

        with (
            patch.object(self.database, "connect", return_value=connection),
            patch("climbing_web_capture.db._jsonb", side_effect=lambda value: value),
        ):
            with self.assertRaisesRegex(RuntimeError, "(?i)archiv"):
                self.database.finalize_changed(
                    _job(),
                    _result(changed=True, archive=True),
                    "previous-snapshot-1",
                )

        self._assert_archived_check_cancelled_without_inserts(connection)

    def test_retirement_includes_queued_archived_and_queued_paused_nonmanual_checks(self) -> None:
        connection = _RecordingConnection()

        self.database._retire_unrecoverable_checks(connection)

        statement, params = connection.statements[0]
        self.assertEqual(params, [3])
        self.assertIn("check_row.status = 'queued'", statement)
        self.assertIn("source.monitoring_status = 'archived'", statement)
        self.assertIn(
            "source.monitoring_status = 'paused' AND check_row.trigger_kind <> 'manual'",
            statement,
        )
        self.assertIn("lease_token = NULL", statement)
        self.assertIn("lease_expires_at = NULL", statement)
        self.assertIn("heartbeat_at = NULL", statement)
        self.assertIn("ELSE NULL END", statement)

    def test_previous_snapshot_query_prefers_completed_baseline_over_newer_partial(self) -> None:
        connection = _RecordingConnection()

        with patch.object(self.database, "connect", return_value=connection):
            self.assertEqual(self.database.previous_snapshot_pages("source-1"), (None, []))

        statement = connection.statements[0][0]
        completed_order = statement.index("(snapshot.status = 'completed') DESC")
        recency_order = statement.index("snapshot.captured_at DESC")
        self.assertLess(completed_order, recency_order)

    def _assert_archived_check_cancelled_without_inserts(
        self,
        connection: _RecordingConnection,
    ) -> None:
        sql = [statement for statement, _params in connection.statements]
        self.assertFalse(any(re.search(r"\bINSERT\s+INTO\b", statement) for statement in sql))
        self.assertTrue(
            any(
                statement.startswith("UPDATE web_source_checks")
                and "status = 'cancelled'" in statement
                for statement in sql
            )
        )
        self.assertTrue(
            any(
                statement.startswith("UPDATE web_sources")
                and "next_check_at = NULL" in statement
                for statement in sql
            )
        )
        # Cancellation must commit before finalize reports that the capture was discarded.
        self.assertIsNone(connection.transaction_state.exit_exception)


if __name__ == "__main__":
    unittest.main()
