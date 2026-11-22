"""One-shot parser containers are paced (2026-11-22 09:42: one evaluation started ~50 in 45 s, two per visual fixture).

Each teardown makes dockerd sync the whole hot filesystem (the 11-10 outage). A run starts at most ONE_SHOT_PER_MINUTE
in any rolling minute, none while the host is under I/O pressure (the job's lease is renewed while it waits), and an
evaluation needing more than EVALUATION_START_BUDGET is deferred whole before it starts any.
"""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('consumer_pacing', Path(__file__).with_name('parser-consumer.py'))
consumer = importlib.util.module_from_spec(spec); spec.loader.exec_module(consumer)


class Clock:
    def __init__(self):
        self.now = 1000.0; self.slept = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds); self.now += seconds


def visual(n):
    return [{'schemaVersion': 'extraction-component-fixture.v2', 'request': {'evidence': {'i': i}}} for i in range(n)]


class Pacing(unittest.TestCase):
    def consumer(self, directory, pressure=None):
        secret = Path(directory) / 'url'; secret.write_text('postgresql://x\n')
        c = consumer.Consumer({'stateDir': directory, 'repository': directory, 'controllerImage': 'sha256:' + 'a' * 64,
                               'databaseNetwork': 'db-net', 'evidenceDir': directory, 'databaseUrlFile': str(secret)})
        self.clock = Clock(); c.sleep = self.clock.sleep
        self.pressure = Path(directory) / 'pressure.json'
        self.pressure.write_text(json.dumps(pressure or {'ioFullAvg10': 0.5, 'consecutiveIoSamples': 0, 'emergencyMode': False}))
        self.starts = []
        self.renewals = []
        c.slice_dir = self.slice_dir(directory, 1, 2 ** 40, 0)  # a quiet, roomy slice unless a test says otherwise
        return c

    def run_with(self, c, fn):
        def fake_run(args, data=None, timeout=180, **kwargs):
            if args[1] == 'create':
                self.starts.append(self.clock.now); return b'cid\n'
            if args[1] == 'start':
                return json.dumps([{'ok': True}] * (len(json.loads(data)) if data and data.startswith(b'[') else 1)).encode() \
                    if isinstance(data, bytes) else b'{}'
            if args[1] == 'inspect':
                return b'0\n' if '{{.State.ExitCode}}' in args else b'{"ExitCode": 0}'
            if args[1] == 'rm':
                return b''
            raise AssertionError(args)
        with patch.object(consumer, 'run', side_effect=fake_run), patch.object(consumer.time, 'monotonic', self.clock.monotonic), \
                patch.object(consumer, 'PRESSURE_FILE', str(self.pressure)):
            return fn()

    def test_no_more_than_four_starts_in_any_rolling_minute(self):
        with tempfile.TemporaryDirectory() as d:
            c = self.consumer(d)
            self.run_with(c, lambda: [c.container('img', ['-c', 'x']) for _ in range(10)])
        self.assertEqual(len(self.starts), 10)
        for i, start in enumerate(self.starts):
            self.assertLessEqual(sum(1 for t in self.starts if start <= t < start + 60), 4, f'window at start {i}')
        self.assertGreater(sum(self.clock.slept), 60, 'it waited instead of starting')

    def test_no_start_while_the_host_is_under_io_pressure_and_the_lease_is_renewed_while_waiting(self):
        with tempfile.TemporaryDirectory() as d:
            c = self.consumer(d, pressure={'ioFullAvg10': 31.5, 'consecutiveIoSamples': 3, 'emergencyMode': False})
            c.lease = {'binding': {'jobId': 'j'}, 'renewed': self.clock.now}
            c.rpc = lambda operation, **args: self.renewals.append((operation, self.clock.now))
            calm = {'n': 0}
            real_sleep = c.sleep

            def sleep(seconds):
                real_sleep(seconds); calm['n'] += 1
                if self.clock.now - 1000 >= 400:
                    self.pressure.write_text(json.dumps({'ioFullAvg10': 0.4, 'consecutiveIoSamples': 0, 'emergencyMode': False}))
            c.sleep = sleep
            self.run_with(c, lambda: c.container('img', ['-c', 'x']))
        self.assertEqual(len(self.starts), 1)
        self.assertGreaterEqual(self.starts[0] - 1000, 400, 'started only once the pressure cleared')
        self.assertTrue(self.renewals and all(op == 'renew' for op, _ in self.renewals))

    def test_pressure_that_never_clears_ends_the_start_as_host_pressure(self):
        with tempfile.TemporaryDirectory() as d:
            c = self.consumer(d, pressure={'ioFullAvg10': 9, 'consecutiveIoSamples': 0, 'emergencyMode': True})
            with self.assertRaisesRegex(RuntimeError, 'parser_host_pressure'):
                self.run_with(c, lambda: c.container('img', ['-c', 'x']))
        self.assertEqual(self.starts, [])

    def test_host_wide_io_pressure_gates_too_even_when_the_slices_are_calm(self):
        with tempfile.TemporaryDirectory() as d:
            c = self.consumer(d, pressure={'ioFullAvg10': 2.58, 'hostIoFullAvg10': 38, 'consecutiveIoSamples': 0, 'emergencyMode': False})
            with patch.object(consumer, 'PRESSURE_WAIT_SECONDS', 60), self.assertRaisesRegex(RuntimeError, 'parser_host_pressure'):
                self.run_with(c, lambda: c.container('img', ['-c', 'x']))
            self.assertEqual(self.starts, [])
            self.pressure.write_text(json.dumps({'ioFullAvg10': 2.58, 'hostIoFullAvg10': 4, 'consecutiveIoSamples': 0}))
            self.run_with(c, lambda: c.container('img', ['-c', 'x']))
        self.assertEqual(len(self.starts), 1)

    def test_low_available_memory_gates_too(self):
        with tempfile.TemporaryDirectory() as d:
            c = self.consumer(d, pressure={'ioFullAvg10': 0.5, 'hostIoFullAvg10': 1, 'availableMiB': 2900, 'consecutiveIoSamples': 0})
            with patch.object(consumer, 'PRESSURE_WAIT_SECONDS', 60), self.assertRaisesRegex(RuntimeError, 'parser_host_pressure'):
                self.run_with(c, lambda: c.container('img', ['-c', 'x']))
            self.assertEqual(self.starts, [])
            self.pressure.write_text(json.dumps({'ioFullAvg10': 0.5, 'hostIoFullAvg10': 1, 'availableMiB': 4559, 'consecutiveIoSamples': 0}))
            self.run_with(c, lambda: c.container('img', ['-c', 'x']))
        self.assertEqual(len(self.starts), 1)

    def slice_dir(self, directory, current, high, events):
        root = Path(directory) / 'slice'; root.mkdir(exist_ok=True)
        (root / 'memory.current').write_text(str(current) + '\n')
        (root / 'memory.high').write_text(str(high) + '\n')
        (root / 'memory.events').write_text('low 0\nhigh %d\nmax 0\noom 0\noom_kill 0\n' % events)
        return root

    def test_no_start_while_the_slice_sits_near_its_memory_high(self):
        gib = 2 ** 30
        with tempfile.TemporaryDirectory() as d:
            c = self.consumer(d)
            c.slice_dir = self.slice_dir(d, int(4.4 * gib), int(4.5 * gib), 100)  # 100 MiB below high: under the headroom
            with patch.object(consumer, 'PRESSURE_WAIT_SECONDS', 60), self.assertRaisesRegex(RuntimeError, 'parser_host_pressure'):
                self.run_with(c, lambda: c.container('img', ['-c', 'x']))
            self.assertEqual(self.starts, [])
            self.slice_dir(d, int(3.5 * gib), int(4.5 * gib), 100)  # 1 GiB of headroom, high events flat
            self.run_with(c, lambda: c.container('img', ['-c', 'x']))
        self.assertEqual(len(self.starts), 1)

    def test_no_start_within_a_minute_of_the_slice_hitting_its_high(self):
        gib = 2 ** 30
        with tempfile.TemporaryDirectory() as d:
            c = self.consumer(d)
            root = self.slice_dir(d, int(3 * gib), int(4.5 * gib), 100)
            c.slice_dir = root
            self.run_with(c, lambda: c.container('img', ['-c', 'x']))  # quiet: starts
            self.slice_dir(d, int(3 * gib), int(4.5 * gib), 2126)  # the slice hit its high again
            before = self.clock.now
            self.run_with(c, lambda: c.container('img', ['-c', 'x']))
        self.assertEqual(len(self.starts), 2)
        self.assertGreaterEqual(self.starts[1] - before, consumer.SLICE_QUIET_SECONDS, 'waited a quiet minute first')

    def test_an_unreadable_slice_cgroup_blocks_starts_and_says_so_once(self):
        gib = 2 ** 30
        with tempfile.TemporaryDirectory() as d:
            c = self.consumer(d)
            c.slice_dir = Path(d) / 'no-such-slice'
            with patch.object(consumer, 'PRESSURE_WAIT_SECONDS', 60), self.assertRaisesRegex(RuntimeError, 'parser_host_pressure'), \
                    patch('builtins.print') as printed:
                self.run_with(c, lambda: c.container('img', ['-c', 'x']))
            self.assertEqual(self.starts, [])
            blind = [call for call in printed.call_args_list if 'slice gate blind' in str(call)]
            self.assertEqual(len(blind), 1, 'one line per transition, not one per poll')
            c.slice_dir = self.slice_dir(d, int(3 * gib), int(4.5 * gib), 7)
            with patch('builtins.print') as printed:
                self.run_with(c, lambda: c.container('img', ['-c', 'x']))
            self.assertTrue(any('sees' in str(call) for call in printed.call_args_list))
        self.assertEqual(len(self.starts), 1)

    def test_an_evaluation_over_budget_is_deferred_whole_before_any_start(self):
        with tempfile.TemporaryDirectory() as d:
            c = self.consumer(d)
            with self.assertRaisesRegex(RuntimeError, 'parser_evaluation_over_budget'):
                self.run_with(c, lambda: c.evaluate(visual(31), binding={'jobId': 'j'}))
        self.assertEqual(self.starts, [])

    def test_an_evaluation_within_budget_runs_paced_and_renews_its_lease(self):
        with tempfile.TemporaryDirectory() as d:
            c = self.consumer(d)
            calls = []
            c.rpc = lambda operation, **args: calls.append(operation) or {'cases': 0}
            with patch.object(c, 'evidence') as evidence:
                evidence.return_value.__enter__.return_value = Path(d)
                self.run_with(c, lambda: c.evaluate(visual(10), binding={'jobId': 'j'}))
        self.assertEqual(len(self.starts), 10, 'one execution container each (staging is mocked here)')
        for start in self.starts:
            self.assertLessEqual(sum(1 for t in self.starts if start <= t < start + 60), 4)
        self.assertIn('renew', calls)
        self.assertEqual(calls[-1], 'judge')
        self.assertIsNone(c.lease)


if __name__ == '__main__':
    unittest.main()
