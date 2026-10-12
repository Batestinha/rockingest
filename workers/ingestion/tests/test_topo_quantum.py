"""Native topo admissions share fast work without extending provider deadlines."""
from contextlib import ExitStack
import os
import unittest
from unittest.mock import patch

from climbing_ingest_worker import topo_record_jobs as jobs


class TopoQuantumTests(unittest.TestCase):
    def quantum(self, action, seconds='780'):
        self.now = 1000.0
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.dict(os.environ, {'TOPOMARE_WORK_QUANTUM_SECONDS': seconds}))
        stack.enter_context(patch.object(jobs.time, 'monotonic', side_effect=lambda: self.now))
        call = stack.enter_context(patch.object(jobs, '_run_once', side_effect=action))
        emit = stack.enter_context(patch('climbing_ingest_worker.worker_result.emit_result'))
        jobs.run_quantum('postgresql://isolated/test')
        return call, emit

    def test_fast_passes_share_one_absolute_deadline(self):
        remaining = [10]
        def action(*args, **kwargs):
            self.now += 2
            remaining[0] -= 1
            return (True, 'progressed', 'topo_pass_recorded', None) if remaining[0] >= 0 \
                else (False, 'idle', 'no_runnable_topo_work', None)
        call, emit = self.quantum(action)
        self.assertEqual(call.call_count, 11)
        self.assertEqual({c.kwargs['deadline'] for c in call.call_args_list}, {1690.0})
        emit.assert_called_once_with('completed', 'topo_queue_drained', None)

    def test_slow_pass_yields_before_another_claim(self):
        def action(*args, **kwargs):
            self.now += 600
            return True, 'progressed', 'topo_pass_recorded', None
        call, emit = self.quantum(action)
        self.assertEqual(call.call_count, 1)
        emit.assert_called_once_with('progressed', 'topo_quantum_checkpoint')

    def test_fast_page_census_finishes_within_one_existing_time_window(self):
        remaining = [121]
        def action(*args, **kwargs):
            self.now += .25
            remaining[0] -= 1
            return (True, 'progressed', 'topo_pass_recorded', None) if remaining[0] >= 0 \
                else (False, 'idle', 'no_runnable_topo_work', None)
        call, emit = self.quantum(action)
        self.assertEqual(call.call_count, 122)
        self.assertEqual({c.kwargs['deadline'] for c in call.call_args_list}, {1690.0})
        emit.assert_called_once_with('completed', 'topo_queue_drained', None)

    def test_two_minute_turn_still_yields_with_fast_passes_remaining(self):
        def action(*args, **kwargs):
            self.now += 2
            return True, 'progressed', 'topo_pass_recorded', None
        call, emit = self.quantum(action)
        self.assertEqual(call.call_count, 60)
        emit.assert_called_once_with('progressed', 'topo_quantum_checkpoint')

    def test_fast_queue_still_has_a_pass_bound(self):
        call, emit = self.quantum(lambda *a, **k: (True, 'progressed', 'topo_pass_recorded', None))
        self.assertEqual(call.call_count, 128)
        emit.assert_called_once_with('progressed', 'topo_quantum_checkpoint')

    def test_later_failure_is_not_hidden_by_saved_work(self):
        actions = iter([(True, 'progressed', 'topo_pass_recorded', None),
                        (True, 'failed', 'malformed_topo_pass', None)])
        call, emit = self.quantum(lambda *a, **k: next(actions))
        self.assertEqual(call.call_count, 2)
        emit.assert_called_once_with('failed', 'malformed_topo_pass', None)

    def test_provider_wait_releases_the_slot_after_saved_work(self):
        actions = iter([(True, 'completed', 'topo_passes_complete', None),
                        (False, 'deferred', 'agent_rate_limited', '2026-10-10T01:00:00Z')])
        call, emit = self.quantum(lambda *a, **k: next(actions))
        self.assertEqual(call.call_count, 2)
        emit.assert_called_once_with('progressed', 'agent_rate_limited', '2026-10-10T01:00:00Z')

    def test_staging_exhaustion_does_not_count_as_a_saved_pass(self):
        call, emit = self.quantum(lambda *a, **k: (True, 'deferred', 'work_quantum_complete', None))
        self.assertEqual(call.call_count, 1)
        emit.assert_called_once_with('deferred', 'work_quantum_complete', None)

    def test_minimum_quantum_retains_a_provider_and_checkpoint_margin(self):
        def action(*args, **kwargs):
            self.now += 10
            return True, 'progressed', 'topo_pass_recorded', None
        call, emit = self.quantum(action, seconds='120')
        self.assertEqual(call.call_count, 2)
        self.assertEqual({c.kwargs['deadline'] for c in call.call_args_list}, {1030.0})
        emit.assert_called_once_with('progressed', 'topo_quantum_checkpoint')


if __name__ == '__main__':
    unittest.main()
