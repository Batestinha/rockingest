"""Timing diagnostics preserve native results, exceptions and unsampled work."""
import json
from concurrent.futures import ThreadPoolExecutor
import threading
import unittest
from unittest.mock import patch

from rockingest_engine import preparation_timings as timing


class PreparationTimingTests(unittest.TestCase):
    def setUp(self):
        self.clock = 1000
        self.samples = []
        self.addCleanup(patch.stopall)
        patch.object(timing, '_sampled', {}).start()
        patch.object(timing.time, 'monotonic', side_effect=lambda: self.clock).start()
        patch.object(timing._logger, 'info', side_effect=lambda _, value: self.samples.append(json.loads(value))).start()

    def test_nested_preparation_preserves_results_and_samples_actual_work_every_600_seconds(self):
        result = {'immutableProof': 'synthetic-unchanged-hash'}

        def prepare(*, value):
            with timing.observe('source', preparation=True) as call:
                def phase():
                    self.clock += 1
                    return value
                return call(phase)

        with timing.observe('source') as call:
            self.assertIs(call(prepare, value=result), result)
        sample = self.samples[0]
        self.assertEqual(sample['milliseconds'], 1000)
        self.assertEqual(sample['phaseCount'], 2)
        self.assertTrue(sample['timingsAreInclusive'])
        self.assertTrue(sample['transactionCommitNotObserved'])
        self.assertNotIn(result['immutableProof'], json.dumps(sample))
        with timing.observe('source') as call:
            self.assertIs(call, timing.direct)
            self.assertIs(call(prepare, value=result), result)
        self.assertEqual(len(self.samples), 1)
        self.clock += 600
        with timing.observe('source') as call:
            self.assertIs(call(prepare, value=result), result)
        self.assertEqual(len(self.samples), 2)

    def test_cached_pass_does_not_consume_next_actual_preparation_sample(self):
        with timing.observe('source') as call:
            self.assertEqual(call(lambda: 42), 42)
        self.assertEqual(self.samples, [])
        self.assertNotIn('source', timing._sampled)
        with timing.observe('source', preparation=True) as call:
            call(lambda: None)
        self.assertEqual(len(self.samples), 1)

    def test_logging_failures_preserve_exact_native_return_and_exception(self):
        result, error = object(), ValueError('Synthetic private native failure')

        def fail():
            raise error

        with patch.object(timing._logger, 'info', side_effect=RuntimeError('Diagnostic sink failed')):
            with timing.observe('success', preparation=True) as call:
                self.assertIs(call(lambda: result), result)
            with self.assertRaises(ValueError) as raised:
                with timing.observe('failure', preparation=True) as call:
                    call(fail)
            self.assertIs(raised.exception, error)
        with self.assertRaises(ValueError) as raised:
            with timing.observe('visible-failure') as call:
                call(fail)
        self.assertIs(raised.exception, error)
        self.assertIsNone(timing._active.get())
        self.assertEqual(self.samples[0]['outcome'], 'ValueError')
        self.assertEqual(self.samples[0]['phases'][0]['error'], 'ValueError')
        self.assertNotIn(str(error), json.dumps(self.samples))

    def test_bounded_state_and_expiry_preserve_all_work_when_sampler_is_full(self):
        for i in range(timing.MAX_SOURCES + 1):
            with timing.observe(str(i), preparation=True) as call:
                self.assertEqual(call(lambda value: value, i), i)
        self.assertEqual(len(timing._sampled), timing.MAX_SOURCES)
        self.assertEqual(len(self.samples), timing.MAX_SOURCES)
        self.clock += 600
        with timing.observe('new-source', preparation=True) as call:
            call(lambda: None)
        self.assertEqual(list(timing._sampled), ['new-source'])
        self.assertEqual(len(self.samples), timing.MAX_SOURCES + 1)

    def test_graph_totals_include_failed_reads_without_logging_contents(self):
        with timing.observe('source', preparation=True):
            with timing.graph_loading() as record:
                record(123)
                self.clock += 1
            with self.assertRaises(ValueError):
                with timing.graph_loading():
                    self.clock += 2
                    raise ValueError('Synthetic unreadable blob')
        self.assertEqual(self.samples[0]['graphReads'], {'count': 2, 'milliseconds': 3000, 'bytes': 123, 'errors': 1})
        with patch.object(timing.time, 'monotonic', side_effect=AssertionError('Unsampled graph must not read clock')):
            with timing.graph_loading() as record:
                record(456)

    def test_serialization_and_clock_failure_do_not_change_native_result(self):
        result = object()
        with patch.object(timing.json, 'dumps', side_effect=ValueError('Synthetic serialization failure')):
            with timing.observe('serialization', preparation=True) as call:
                self.assertIs(call(lambda: result), result)
        with timing.observe('clock', preparation=True) as call:
            with patch.object(timing.time, 'monotonic', side_effect=RuntimeError('Synthetic clock failure')):
                self.assertIs(call(lambda: result), result)
                with timing.graph_loading() as record:
                    record(123)
        self.assertIsNone(timing._active.get())

    def test_concurrent_preparations_share_sample_limit_without_blocking_native_work(self):
        barrier = threading.Barrier(8)

        def work(value):
            with timing.observe('concurrent', preparation=True) as call:
                barrier.wait(timeout=3)
                return call(lambda: value)

        with ThreadPoolExecutor(max_workers=8) as pool:
            self.assertEqual(list(pool.map(work, range(8))), list(range(8)))
        self.assertEqual(len(self.samples), 1)

    def test_phase_storage_is_bounded_without_skipping_native_operations(self):
        with timing.observe('source', preparation=True) as call:
            for i in range(timing.MAX_PHASES + 1):
                self.assertEqual(call(lambda value: value, i), i)
        self.assertEqual(len(self.samples[0]['phases']), timing.MAX_PHASES)
        self.assertEqual(self.samples[0]['phaseCount'], timing.MAX_PHASES + 1)
