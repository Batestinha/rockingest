"""Fast stages and source rotation must share one admitted execution window."""
from contextlib import ExitStack, nullcontext
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from climbing_ingest_worker import main, codex_review
from climbing_ingest_worker.db import IngestionJob
from climbing_ingest_worker.parsers import PageArtifact
from test_main import _CheckpointDatabase


class NativeQuantaTests(unittest.TestCase):
    def worker(self, stage, *, preparation=None, extraction=None, seconds=120, timeout=300, work_class='foreground'):
        self.now = 1000.0
        self.db = MagicMock()
        self.db.requeue_interrupted_jobs.return_value = []
        self.db.automation_allowed.return_value = True
        self.db.next_queued_job_id.return_value = None
        self.db._workflow_claim = SimpleNamespace(progressed=False)
        self.db.read_worker_runtime_settings.return_value = SimpleNamespace(
            automation_safe_mode_enabled=False, automation_safe_mode_reason=None,
            automation_max_host_load_1m=6, automation_min_available_memory_mb=1024)
        config = SimpleNamespace(database_url='postgres://isolated/test', storage_dir=Path('/tmp'),
            run_once=True, work_job=stage, work_class=work_class, work_quantum_seconds=seconds,
            poll_interval_seconds=1)
        stack = ExitStack()
        self.addCleanup(stack.close)
        for target, options in [
            ('main.get_config', {'return_value': config}),
            ('main.Database', {'return_value': self.db}),
            ('main.wait_for_schema', {}), ('main.requeue_interrupted_computations', {}),
            ('main.automation_pause_reason', {'return_value': None}),
            ('main.heavy_job_lease', {'side_effect': lambda *a, **k: nullcontext(True)}),
            ('main.time.monotonic', {'side_effect': lambda: self.now}),
            ('capture_preparation.next_preparation', {'side_effect': preparation or (lambda db: None)}),
            ('capture_preparation.next_input_deletion', {'return_value': None}),
            ('main.next_computation', {'return_value': None}),
        ]:
            stack.enter_context(patch('climbing_ingest_worker.' + target, **options))
        stack.enter_context(patch.dict(os.environ, {'TOPOMARE_WORK_TIMEOUT_SECONDS': str(timeout)}))
        if extraction:
            stack.enter_context(patch.object(main, 'process_job', side_effect=extraction))
        return stack.enter_context(patch.object(main, 'emit_result'))

    def test_seven_fast_preparations_finish_in_one_admission(self):
        pending = [f'capture-{i}' for i in range(7)]
        emit = self.worker('rockingest-preparation', preparation=lambda db: pending[0] if pending else None)
        def prepare(*args, **kwargs):
            pending.pop(0)
            self.now += 4
            return 'completed'
        with patch('climbing_ingest_worker.capture_preparation.process_preparation', side_effect=prepare) as call:
            main.run_loop()
        self.assertEqual(call.call_count, 7)
        self.assertEqual([row.kwargs['quantum_seconds'] for row in call.call_args_list],
                         [120, 116, 112, 108, 104, 100, 96])
        emit.assert_called_once_with('completed', 'preparation_queue_drained')

    def test_slow_preparation_cannot_claim_again_after_the_quantum(self):
        emit = self.worker('rockingest-preparation', preparation=lambda db: 'capture')
        def prepare(*args, **kwargs):
            self.now += 239
            return 'completed'
        with patch('climbing_ingest_worker.capture_preparation.process_preparation', side_effect=prepare) as call:
            main.run_loop()
        self.assertEqual(call.call_count, 1)
        emit.assert_called_once_with('completed', 'preparation_quantum')

    def test_ocr_checkpoints_share_the_original_deadline_after_thirty_seconds(self):
        pending = [f'capture-{i}' for i in range(7)]
        emit = self.worker('rockingest-preparation', preparation=lambda db: pending[0] if pending else None)
        def prepare(*args, **kwargs):
            pending.pop(0)
            self.now += 35
            return 'progressed'
        with patch('climbing_ingest_worker.capture_preparation.process_preparation', side_effect=prepare) as call:
            main.run_loop()
        self.assertEqual(call.call_count, 3, 'A saved OCR page must not discard most of the native allocation')
        self.assertEqual([row.kwargs['quantum_seconds'] for row in call.call_args_list], [120, 85, 50])
        self.assertEqual({row.kwargs['hard_deadline'] for row in call.call_args_list}, {1270.0})
        emit.assert_called_once_with('progressed', 'preparation_quantum')

    def test_later_preparation_failure_stays_visible(self):
        emit = self.worker('rockingest-preparation', preparation=lambda db: 'capture')
        with patch('climbing_ingest_worker.capture_preparation.process_preparation', side_effect=['completed', 'failed']):
            main.run_loop()
        emit.assert_called_once_with('failed', 'preparation_quantum')

    def test_pdf_source_turns_use_one_absolute_allocation_deadline(self):
        seen = []
        def process(db, job, **kwargs):
            seen.append((job.run_id, kwargs))
            self.now += 25
            db._workflow_claim.progressed = True
            return False
        emit = self.worker('rockingest-ingestion', extraction=process)
        self.db.next_queued_job_id.return_value = 'queued'
        self.db.claim_next_job.side_effect = [SimpleNamespace(run_id=str(i), original_filename=f'{i}.pdf') for i in range(7)]
        main.run_loop()
        self.assertEqual([row[0] for row in seen], ['0', '1', '2', '3', '4'],
                         'A checkpointable phase can use the end of the soft quantum; the hard limit reserves shutdown')
        self.assertTrue(all(row[1] == {'quantum_started_at': 1000.0, 'rotate_sources': True} for row in seen))
        emit.assert_called_once_with('progressed', 'extraction_checkpoint')

    def test_pdf_turns_still_reserve_shutdown_time_when_the_hard_limit_equals_the_quantum(self):
        seen = []
        def process(db, job, **kwargs):
            seen.append(job.run_id)
            self.now += 25
            db._workflow_claim.progressed = True
            return False
        emit = self.worker('rockingest-ingestion', extraction=process, timeout=120)
        self.db.next_queued_job_id.return_value = 'queued'
        self.db.claim_next_job.side_effect = [SimpleNamespace(run_id=str(i), original_filename=f'{i}.pdf') for i in range(7)]
        main.run_loop()
        self.assertEqual(seen, ['0', '1', '2'])
        emit.assert_called_once_with('progressed', 'extraction_checkpoint')

    def test_saved_pdf_checkpoints_survive_a_later_pressure_pause(self):
        saved = []
        def process(db, job, **kwargs):
            saved.append(job.run_id)
            db._workflow_claim.progressed = True
            self.now += 10
            return False
        emit = self.worker('rockingest-ingestion', extraction=process)
        self.db.next_queued_job_id.return_value = 'queued'
        self.db.claim_next_job.side_effect = [SimpleNamespace(run_id=str(i), original_filename=f'{i}.pdf') for i in range(5)]
        with patch.object(main, 'automation_pause_reason', side_effect=[None] * 5 + ['Host load exceeded']):
            main.run_loop()
        self.assertEqual(saved, ['0', '1', '2', '3', '4'])
        emit.assert_called_once_with('progressed', 'host_pressure')

    def test_admission_without_a_committed_checkpoint_never_claims_progress(self):
        emit = self.worker('rockingest-ingestion', extraction=lambda *a, **k: False)
        self.db.next_queued_job_id.return_value = 'queued'
        self.db.claim_next_job.return_value = SimpleNamespace(run_id='run', original_filename='guide.pdf')
        main.run_loop()
        self.db.claim_next_job.assert_called_once()
        emit.assert_called_once_with('deferred', 'extraction_yielded')

    def test_pressure_before_work_stays_deferred(self):
        emit = self.worker('rockingest-ingestion')
        with patch.object(main, 'automation_pause_reason', return_value='Host load exceeded'):
            main.run_loop()
        self.db.claim_next_job.assert_not_called()
        emit.assert_called_once_with('deferred', 'host_pressure')

    def test_saved_preparation_survives_a_later_pressure_pause(self):
        emit = self.worker('rockingest-preparation', preparation=lambda db: 'capture')
        with patch('climbing_ingest_worker.capture_preparation.process_preparation', return_value='progressed') as prepare, \
                patch.object(main, 'automation_pause_reason', side_effect=[None, 'Host load exceeded']):
            main.run_loop()
        prepare.assert_called_once()
        emit.assert_called_once_with('progressed', 'host_pressure')

    def test_saved_presentation_survives_a_later_pressure_pause(self):
        emit = self.worker('rockingest-evidence', work_class='background')
        with patch('climbing_ingest_worker.page_presentation.next_presentation', return_value='page'), \
                patch('climbing_ingest_worker.page_presentation.process_presentation', return_value='completed') as present, \
                patch.object(main, 'automation_pause_reason', side_effect=[None, 'Host load exceeded']):
            main.run_loop()
        present.assert_called_once()
        emit.assert_called_once_with('progressed', 'host_pressure')

    def test_later_pdf_source_uses_the_remaining_soft_quantum_and_original_hard_deadline(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'guide.pdf'
            source.write_bytes(b'immutable guide')
            job = IngestionJob('run', 'document', str(source), 'application/pdf', source.name)
            db = _CheckpointDatabase()
            now = [80.0]
            deadlines = []
            def pages(*args, receipts, **kwargs):
                deadlines.append((receipts.deadline, receipts.hard_deadline))
                for number in range(1, 6):
                    now[0] += 10
                    yield PageArtifact(number, None, None, None, '', {})
            with (patch.dict(os.environ, {'TOPOMARE_WORK_TIMEOUT_SECONDS': '300'}),
                  patch.object(main, 'get_config', return_value=SimpleNamespace(
                      storage_dir=Path(tmp), work_quantum_seconds=120, poll_interval_seconds=1)),
                  patch.object(main, 'native_pdf_page_count', return_value=5),
                  patch.object(main, 'iter_document_pages', side_effect=pages),
                  patch.object(main, 'extract_candidates', return_value=[]),
                  patch.object(main, 'triage_page_for_runtime_review', return_value=None),
                  patch.object(main.time, 'monotonic', side_effect=lambda: now[0])):
                self.assertFalse(main.process_job(db, job, quantum_started_at=0))
            self.assertEqual(db.checkpoints, [(2, 5), (3, 5), (4, 5), (5, 5)])
            self.assertEqual(deadlines, [(120, 270)])
            self.assertTrue(db.yielded)
            self.assertFalse(db.completed)

    def reviews(self, action):
        self.now = 1000.0
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.dict(os.environ, {'TOPOMARE_WORK_QUANTUM_SECONDS': '780'}))
        stack.enter_context(patch.object(codex_review.time, 'monotonic', side_effect=lambda: self.now))
        stack.enter_context(patch.object(codex_review, 'requeue_interrupted_jobs'))
        stack.enter_context(patch('climbing_ingest_worker.fact_corrections.run_once', return_value=False))
        call = stack.enter_context(patch.object(codex_review, 'auto_review_once', side_effect=action))
        emit = stack.enter_context(patch('climbing_ingest_worker.worker_result.emit_result'))
        return call, emit

    def run_reviews(self):
        codex_review.auto_review_loop('postgres://isolated/test', poll_interval_seconds=1,
            timeout_seconds=600, run_once=True, mode='all_pages')

    def test_fast_reviews_share_an_allocation_without_resetting_the_native_deadline(self):
        count = [0]
        def action(*args, **kwargs):
            count[0] += 1
            self.now += 2
            return {'action': 'reviewed_pages' if count[0] <= 10 else 'idle'}
        call, emit = self.reviews(action)
        self.run_reviews()
        self.assertEqual(call.call_count, 11)
        self.assertEqual({c.kwargs['deadline'] for c in call.call_args_list}, {1690.0})
        emit.assert_called_once_with('completed', 'review_queue_drained', None)

    def test_slow_review_returns_the_slot_before_starting_another_unit(self):
        def action(*args, **kwargs):
            self.now += 600
            return {'action': 'review_unit_completed'}
        call, emit = self.reviews(action)
        self.run_reviews()
        self.assertEqual(call.call_count, 1)
        emit.assert_called_once_with('progressed', 'review_quantum_checkpoint', None)

    def test_fast_review_backlog_finishes_without_discarding_its_time_window(self):
        count = [0]
        def action(*args, **kwargs):
            count[0] += 1
            self.now += .25
            return {'action': 'review_unit_completed' if count[0] <= 64 else 'idle'}
        call, emit = self.reviews(action)
        self.run_reviews()
        self.assertEqual(call.call_count, 65)
        self.assertEqual({c.kwargs['deadline'] for c in call.call_args_list}, {1690.0})
        emit.assert_called_once_with('completed', 'review_queue_drained', None)

    def test_review_backlog_still_yields_at_the_two_minute_turn(self):
        def action(*args, **kwargs):
            self.now += 2
            return {'action': 'review_unit_completed'}
        call, emit = self.reviews(action)
        self.run_reviews()
        self.assertEqual(call.call_count, 60)
        emit.assert_called_once_with('progressed', 'review_quantum_checkpoint', None)

    def test_fast_review_queue_has_an_item_bound(self):
        call, emit = self.reviews(lambda *a, **k: {'action': 'review_unit_completed'})
        self.run_reviews()
        self.assertEqual(call.call_count, 128)
        emit.assert_called_once_with('progressed', 'review_quantum_checkpoint', None)

    def test_later_review_failure_is_not_hidden_by_earlier_progress(self):
        actions = iter([{'action': 'reviewed_pages'}, {'action': 'failed', 'errorCode': 'agent_invalid_response'}])
        call, emit = self.reviews(lambda *a, **k: next(actions))
        self.run_reviews()
        self.assertEqual(call.call_count, 2)
        emit.assert_called_once_with('failed', 'agent_invalid_response', None)

    def test_review_progress_retains_a_later_provider_wait_and_retry(self):
        retry = '2026-10-12T04:00:00Z'
        actions = iter([{'action': 'review_unit_completed'},
                        {'action': 'deferred', 'errorCode': 'agent_rate_limited', 'nextRetryAt': retry}])
        call, emit = self.reviews(lambda *a, **k: next(actions))
        self.run_reviews()
        self.assertEqual(call.call_count, 2)
        emit.assert_called_once_with('progressed', 'agent_rate_limited', retry)


if __name__ == '__main__':
    unittest.main()
