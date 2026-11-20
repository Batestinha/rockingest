import importlib.util
import io
import threading
import time
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('direct_release', Path(__file__).with_name('deploy.py'))
deploy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(deploy)


class EngineFirstTest(unittest.TestCase):
    """An activation must never leave the engine stopped while a worker drains a paid call (2026-11-19)."""

    def test_the_engine_is_recreated_alone_without_its_dependents(self):
        calls = []
        with patch.object(deploy, 'engine_compose_arguments', return_value=['--file', 'compose.engine.yaml']), \
                patch.object(deploy, 'compose', side_effect=lambda *args, **kwargs: calls.append(args)):
            deploy.engine_first()
        self.assertEqual(len(calls), 2)
        engine, services = calls
        self.assertEqual(engine[-1], 'engine', 'the engine goes alone, first')
        for args in calls:
            for flag in ('up', '-d', '--no-deps', '--wait', '--no-build'):
                self.assertIn(flag, args)
            self.assertEqual(args[args.index('--wait-timeout') + 1], str(deploy.ENGINE_FIRST_TIMEOUT))
        named = services[services.index('--wait-timeout') + 2:]
        self.assertEqual(set(named), {'archive', 'api', 'web', 'gateway'}, 'the user-facing services start next')
        self.assertFalse({'database', 'inference-a', 'inference-b'} & set(named), 'workers drain, the database stays')

    def test_without_the_engine_release_nothing_is_recreated_first(self):
        with patch.object(deploy, 'engine_compose_arguments', return_value=[]), \
                patch.object(deploy, 'compose') as compose:
            deploy.engine_first()
        compose.assert_not_called()

    def test_a_worker_held_in_a_call_delays_the_reload_but_not_the_engine(self):
        """Simulated long drain: the graph reload blocks while one worker finishes its call."""
        order, drained = [], threading.Event()
        status = lambda: ('rockingest-engine-1\tUp 3 seconds (healthy)\n'
                          'rockingest-inference-a-1\tUp 30 minutes (unhealthy)\n'
                          'rockingest-inference-b-1\tCreated')

        def compose(*args, **kwargs):
            order.append(('compose', args[-1]))

        def reload_services():
            order.append(('reload', None))
            drained.wait(0.35)  # inference-a still in its paid call

        stderr = io.StringIO()
        with patch.object(deploy, 'engine_compose_arguments', return_value=['--file', 'compose.engine.yaml']), \
                patch.object(deploy, 'compose', side_effect=compose), redirect_stderr(stderr):
            deploy.engine_first()
            with deploy.drain_watch(interval=0.1, status=status):
                reload_services()
        self.assertEqual([o[0] for o in order], ['compose', 'compose', 'reload'], 'engine, then services, then the graph')
        self.assertEqual(order[0][1], 'engine', 'the engine goes first')
        reports = [line for line in stderr.getvalue().splitlines() if 'activation still waiting' in line]
        self.assertGreaterEqual(len(reports), 2, 'a waiting step reports, never silently holds')
        self.assertIn('rockingest-inference-a-1', reports[0])
        self.assertNotIn('rockingest-engine-1', reports[0], 'a healthy engine is not reported as waiting')

    def test_each_worker_swaps_as_soon_as_its_own_call_ends(self):
        """inference-b drains a long call; inference-a, idle, is replaced without waiting for it (train 4, 2026-11-20)."""
        done, calls, started = {}, [], time.monotonic()

        def compose(*args, **kwargs):
            calls.append(args)
            if args[-1] == 'inference-b':
                time.sleep(0.4)  # still in its paid call
            done[args[-1]] = time.monotonic() - started

        with patch.object(deploy, 'engine_compose_arguments', return_value=['--file', 'compose.engine.yaml']), \
                patch.object(deploy, 'compose', side_effect=compose):
            deploy.workers_each()
        self.assertEqual(sorted(a[-1] for a in calls), ['inference-a', 'inference-b'], 'only the workers, one swap each')
        for args in calls:
            for flag in ('up', '-d', '--no-deps', '--no-build'):
                self.assertIn(flag, args)
        self.assertLess(done['inference-a'], 0.2, 'the idle worker is replaced at once')
        self.assertGreaterEqual(done['inference-b'], 0.4)

    def test_a_failed_worker_swap_is_left_to_the_graph_reload(self):
        calls = []
        def compose(*args, **kwargs):
            calls.append(args[-1])
            if args[-1] == 'inference-a':
                raise deploy.subprocess.CalledProcessError(1, 'docker')
        stderr = io.StringIO()
        with patch.object(deploy, 'engine_compose_arguments', return_value=['--file', 'compose.engine.yaml']), \
                patch.object(deploy, 'compose', side_effect=compose), redirect_stderr(stderr):
            deploy.workers_each()
        self.assertEqual(sorted(calls), ['inference-a', 'inference-b'], 'the other worker still swaps')
        self.assertIn('inference-a not replaced on its own', stderr.getvalue())

    def test_without_the_engine_release_no_worker_is_swapped(self):
        with patch.object(deploy, 'engine_compose_arguments', return_value=[]), \
                patch.object(deploy, 'compose') as compose:
            deploy.workers_each()
        compose.assert_not_called()

    def test_a_failing_status_report_never_breaks_the_activation(self):
        def broken():
            raise OSError('docker unavailable')
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            with deploy.drain_watch(interval=0.05, status=broken):
                time.sleep(0.15)
        self.assertIn('status unavailable: OSError', stderr.getvalue())

    def test_the_watch_stops_with_its_step(self):
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            with deploy.drain_watch(interval=0.05, status=lambda: ''):
                pass
            time.sleep(0.15)
        self.assertEqual(stderr.getvalue(), '', 'a quick step reports nothing, and nothing after it ends')


if __name__ == '__main__':
    unittest.main()
