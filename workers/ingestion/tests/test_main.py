from __future__ import annotations

import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from climbing_ingest_worker.db import IngestionJob
from climbing_ingest_worker.main import process_job, run_loop, source_file_sha256
from climbing_ingest_worker.parsers import PageArtifact
from climbing_ingest_worker.source_asset_storage import AssetPromotionYield


class _CheckpointDatabase:
    def __init__(self) -> None:
        self.checkpoints: list[tuple[int, int]] = []
        self.yielded = False
        self.completed = False
        self.cleared = False

    def read_worker_runtime_settings(self) -> object:
        return SimpleNamespace(
            rendered_table_extraction_enabled=False,
            codex_review_min_candidate_confidence=0.5,
            codex_review_include_images=True,
        )

    def write_campaign_event(self, **_values: object) -> None:
        pass

    def cycle_allowed(self, _run_id: str) -> bool:
        return True

    def write_page_artifact(self, **values: object) -> str:
        return f"page-{values['page_number']}"

    def clear_pending_candidates(self, _job: IngestionJob) -> None:
        self.cleared = True

    def checkpoint_job(self, _job: IngestionJob, *, next_page_number: int, page_count: int, review_input=None) -> None:
        self.checkpoints.append((next_page_number, page_count))

    def yield_job(self, _job: IngestionJob) -> None:
        self.yielded = True

    def enqueue_codex_job(self, **_values: object) -> str:
        return "review-job"

    def complete_job(self, _job: IngestionJob) -> None:
        self.completed = True


class SourceEvidenceTest(unittest.TestCase):
    def test_completed_pdf_page_gives_a_waiting_source_a_turn_within_the_same_allocation(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'guide.pdf'
            source.write_bytes(b'immutable guide')
            job = IngestionJob('run', 'document', str(source), 'application/pdf', source.name)
            db = _CheckpointDatabase()
            db.next_queued_job_id = lambda *_args: 'another-source'
            parsed = []
            def pages(*args, **kwargs):
                for number in (1, 2):
                    parsed.append(number)
                    yield PageArtifact(number, None, None, None, '', {})
            with (patch('climbing_ingest_worker.main.get_config', return_value=SimpleNamespace(
                      storage_dir=Path(tmp), work_quantum_seconds=120, poll_interval_seconds=1)),
                  patch('climbing_ingest_worker.main.native_pdf_page_count', return_value=2),
                  patch('climbing_ingest_worker.main.iter_document_pages', side_effect=pages),
                  patch('climbing_ingest_worker.main.extract_candidates', return_value=[]),
                  patch('climbing_ingest_worker.main.triage_page_for_runtime_review', return_value=None),
                  patch('climbing_ingest_worker.main.time.monotonic', return_value=1)):
                self.assertFalse(process_job(db, job, quantum_started_at=0, rotate_sources=True))
            self.assertEqual(parsed, [1])
            self.assertEqual(db.checkpoints, [(2, 2)])
            self.assertTrue(db.yielded)
            self.assertFalse(db.completed)

    def test_partial_page_images_checkpoint_same_page_without_review_or_completion(self):
        from climbing_ingest_worker.parsers import WEB_SNAPSHOT_MEDIA_TYPE
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'source.web-snapshot.zip'
            source.write_bytes(b'immutable source')
            job = IngestionJob('run', 'document', str(source), WEB_SNAPSHOT_MEDIA_TYPE, source.name)
            page = PageArtifact(75, 1200, 10200, None, '', {})
            job = IngestionJob(**{**job.__dict__, 'next_page_number': 75})
            config = SimpleNamespace(storage_dir=Path(tmp), work_quantum_seconds=120, poll_interval_seconds=1)
            db = _CheckpointDatabase()
            with (patch('climbing_ingest_worker.main.get_config', return_value=config),
                  patch('climbing_ingest_worker.main.web_snapshot_page_count', return_value=121),
                  patch('climbing_ingest_worker.main.iter_document_pages', return_value=iter([page])),
                  patch('climbing_ingest_worker.main.extract_candidates', return_value=[]),
                  patch('climbing_ingest_worker.main.promote_page_assets', side_effect=AssetPromotionYield(12)),
                  patch('climbing_ingest_worker.main.triage_page_for_runtime_review') as review):
                self.assertFalse(process_job(db, job))
            self.assertEqual(db.checkpoints, [(75, 121)])
            self.assertTrue(db.yielded)
            self.assertFalse(db.completed)
            review.assert_not_called()

    def test_run_once_reports_failure_to_scheduler_after_recording_failed_extraction(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "guide.pdf"
            source.write_bytes(b"changed after capture")
            job = IngestionJob(
                run_id="11111111-1111-4111-8111-111111111111",
                source_document_id="22222222-2222-4222-8222-222222222222",
                storage_path=str(source), media_type="application/pdf",
                original_filename=source.name, source_sha256="0" * 64,
            )
            db = MagicMock()
            db.requeue_interrupted_jobs.return_value = []
            db.next_queued_job_id.return_value = job.run_id
            db.claim_next_job.return_value = job
            config = SimpleNamespace(database_url="postgres://isolated/test", run_once=True,
                                     work_class="foreground", work_quantum_seconds=780,
                                     work_job="all",
                                     poll_interval_seconds=1)
            with (
                patch("climbing_ingest_worker.main.get_config", return_value=config),
                patch("climbing_ingest_worker.main.Database", return_value=db),
                patch("climbing_ingest_worker.capture_preparation.next_input_deletion", return_value=None),
                patch("climbing_ingest_worker.capture_preparation.next_preparation", return_value=None),
                patch("climbing_ingest_worker.main.next_computation", return_value=None),
                patch("climbing_ingest_worker.main.automation_pause_reason", return_value=None),
                patch("climbing_ingest_worker.main.heavy_job_lease", return_value=nullcontext(True)),
                self.assertRaisesRegex(ValueError, "Immutable source evidence hash mismatch"),
            ):
                run_loop()
            db.fail_job.assert_called_once_with(
                job, f"Immutable source evidence hash mismatch for source document {job.source_document_id}."
            )
            db.complete_job.assert_not_called()

    def test_process_job_rejects_mutated_source_before_database_writes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "snapshot.web-snapshot.zip"
            source.write_bytes(b"mutated archive")
            job = IngestionJob(
                run_id="11111111-1111-1111-1111-111111111111",
                source_document_id="22222222-2222-2222-2222-222222222222",
                storage_path=str(source),
                media_type="application/vnd.climbing-guide.web-snapshot+zip",
                original_filename=source.name,
                source_sha256="0" * 64,
            )

            with self.assertRaisesRegex(ValueError, "Immutable source evidence hash mismatch"):
                process_job(object(), job)  # type: ignore[arg-type]

            self.assertNotEqual(source_file_sha256(source), job.source_sha256)

    def test_process_job_checkpoints_pages_and_resumes_at_the_next_page(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "guide.pdf"
            source.write_bytes(b"immutable guide")
            artifacts = [
                PageArtifact(page_number=number, width=None, height=None,
                             image_storage_path=None, text_content="", artifact={})
                for number in (1, 2)
            ]
            parsed_pages: list[int] = []
            selected_ranges: list[tuple[int, int]] = []

            def selected_pages(*_args: object, page_range: tuple[int, int], receipts=None):
                selected_ranges.append(page_range)
                for artifact in artifacts:
                    if page_range[0] <= artifact.page_number <= page_range[1]:
                        parsed_pages.append(artifact.page_number)
                        yield artifact
            base_job = IngestionJob(
                run_id="11111111-1111-1111-1111-111111111111",
                source_document_id="22222222-2222-2222-2222-222222222222",
                storage_path=str(source),
                media_type="application/pdf",
                original_filename=source.name,
            )
            config = SimpleNamespace(
                storage_dir=Path(tmp), work_quantum_seconds=780, poll_interval_seconds=5.0,
            )

            first_database = _CheckpointDatabase()
            with (
                patch("climbing_ingest_worker.main.get_config", return_value=config),
                patch("climbing_ingest_worker.main.native_pdf_page_count", return_value=2),
                patch("climbing_ingest_worker.main.iter_document_pages", side_effect=selected_pages),
                patch("climbing_ingest_worker.main.extract_candidates", return_value=[]),
                patch("climbing_ingest_worker.main.triage_page_for_runtime_review", return_value=None),
                patch("climbing_ingest_worker.main.time.monotonic", side_effect=[0.0, 751.0]),
            ):
                self.assertFalse(process_job(first_database, base_job))
            self.assertEqual(first_database.checkpoints, [(2, 2)])
            self.assertTrue(first_database.cleared)
            self.assertTrue(first_database.yielded)
            self.assertFalse(first_database.completed)
            self.assertEqual(parsed_pages, [1])
            self.assertEqual(selected_ranges, [(1, 2)])

            resumed_database = _CheckpointDatabase()
            resumed_job = IngestionJob(**{**base_job.__dict__, "next_page_number": 2})
            parsed_pages.clear()
            selected_ranges.clear()
            with (
                patch("climbing_ingest_worker.main.get_config", return_value=config),
                patch("climbing_ingest_worker.main.native_pdf_page_count", return_value=2),
                patch("climbing_ingest_worker.main.iter_document_pages", side_effect=selected_pages),
                patch("climbing_ingest_worker.main.extract_candidates", return_value=[]),
                patch("climbing_ingest_worker.main.triage_page_for_runtime_review", return_value=None),
                patch("climbing_ingest_worker.main.time.monotonic", return_value=0.0),
            ):
                self.assertTrue(process_job(resumed_database, resumed_job))
            self.assertEqual(resumed_database.checkpoints, [(3, 2)])
            self.assertFalse(resumed_database.cleared)
            self.assertFalse(resumed_database.yielded)
            self.assertTrue(resumed_database.completed)
            self.assertEqual(parsed_pages, [2])
            self.assertEqual(selected_ranges, [(2, 2)])

    def test_process_job_streams_pdf_ranges_across_docling_limit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "guide.pdf"
            source.write_bytes(b"immutable guide")
            job = IngestionJob(
                run_id="11111111-1111-1111-1111-111111111111",
                source_document_id="22222222-2222-2222-2222-222222222222",
                storage_path=str(source), media_type="application/pdf",
                original_filename=source.name,
            )
            config = SimpleNamespace(
                storage_dir=Path(tmp), work_quantum_seconds=780, poll_interval_seconds=5.0,
            )
            selected_ranges: list[tuple[int, int]] = []

            def selected_pages(*_args: object, page_range: tuple[int, int], receipts=None):
                selected_ranges.append(page_range)
                for number in range(page_range[0], page_range[1] + 1):
                    yield PageArtifact(page_number=number, width=None, height=None,
                                       image_storage_path=None, text_content="", artifact={})

            database = _CheckpointDatabase()
            with (
                patch("climbing_ingest_worker.main.get_config", return_value=config),
                patch("climbing_ingest_worker.main.native_pdf_page_count", return_value=257),
                patch("climbing_ingest_worker.main.iter_document_pages", side_effect=selected_pages),
                patch("climbing_ingest_worker.main.extract_candidates", return_value=[]),
                patch("climbing_ingest_worker.main.triage_page_for_runtime_review", return_value=None),
                patch("climbing_ingest_worker.main.time.monotonic", return_value=0.0),
            ):
                self.assertTrue(process_job(database, job))
            self.assertEqual(selected_ranges, [(1, 256), (257, 257)])
            self.assertEqual(len(database.checkpoints), 257)
            self.assertEqual(database.checkpoints[-1], (258, 257))
            self.assertTrue(database.completed)

    def test_web_snapshot_yields_and_resumes_from_the_native_page_checkpoint(self) -> None:
        from climbing_ingest_worker.parsers import WEB_SNAPSHOT_MEDIA_TYPE
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'source.web-snapshot.zip'
            source.write_bytes(b'immutable source')
            job = IngestionJob('run', 'document', str(source), WEB_SNAPSHOT_MEDIA_TYPE, source.name)
            config = SimpleNamespace(storage_dir=Path(tmp), work_quantum_seconds=780, poll_interval_seconds=5)
            visited: list[int] = []

            def pages(*_args, page_range, io_budget, receipts=None):
                for number in range(page_range[0], page_range[1] + 1):
                    visited.append(number)
                    yield PageArtifact(number, None, None, None, '', {})

            with patch('climbing_ingest_worker.main.get_config', return_value=config), \
                 patch('climbing_ingest_worker.main.web_snapshot_page_count', return_value=2), \
                 patch('climbing_ingest_worker.main.promote_page_assets', return_value=[]), \
                 patch('climbing_ingest_worker.main.iter_document_pages', side_effect=pages), \
                 patch('climbing_ingest_worker.main.extract_candidates', return_value=[]), \
                 patch('climbing_ingest_worker.main.triage_page_for_runtime_review', return_value=None), \
                 patch('climbing_ingest_worker.main.time.monotonic', side_effect=[0, 751]):
                db = _CheckpointDatabase()
                self.assertFalse(process_job(db, job))
                self.assertEqual(visited, [1])
                self.assertEqual(db.checkpoints, [(2, 2)])
                self.assertTrue(db.yielded)
                self.assertFalse(db.completed)
            visited.clear()
            with patch('climbing_ingest_worker.main.get_config', return_value=config), \
                 patch('climbing_ingest_worker.main.web_snapshot_page_count', return_value=2), \
                 patch('climbing_ingest_worker.main.promote_page_assets', return_value=[]), \
                 patch('climbing_ingest_worker.main.iter_document_pages', side_effect=pages), \
                 patch('climbing_ingest_worker.main.extract_candidates', return_value=[]), \
                 patch('climbing_ingest_worker.main.triage_page_for_runtime_review', return_value=None), \
                 patch('climbing_ingest_worker.main.time.monotonic', return_value=0):
                db = _CheckpointDatabase()
                resumed = IngestionJob(**{**job.__dict__, 'next_page_number': 2})
                self.assertTrue(process_job(db, resumed))
                self.assertEqual(visited, [2])
                self.assertEqual(db.checkpoints, [(3, 2)])
                self.assertFalse(db.cleared)
                self.assertTrue(db.completed)


if __name__ == "__main__":
    unittest.main()
