"""Public pressure mirror lag must never admit cleanup from an old reading."""
from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from rockingest_engine import climb_topos


def stamp(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat()


class MirrorCadenceTests(unittest.TestCase):
    NOW = 1_800_000_000.0

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='topo-guard-mirror-')
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'summary.json'
        self.state = {
            'schemaVersion': 'topomare.background-throttle.v1',
            'observedAt': stamp(self.NOW - 2),
            'signals': {'protectedIo': 0.4, 'pressureGuard': {
                'observedAt': stamp(self.NOW - 31.322),
                'consecutiveIoSamples': 0, 'emergencyMode': False}},
            'starving': False, 'throttled': False,
        }
        self.write()

    def write(self):
        self.path.write_text(json.dumps(self.state))

    def busy(self, **options):
        return climb_topos.host_busy(load=lambda: (0, 0, 0),
                                     state_path=self.path, now=self.NOW, **options)

    def test_a_fresh_guard_admits_without_waiting(self):
        self.state['signals']['pressureGuard']['observedAt'] = stamp(self.NOW - 29.9)
        self.write()
        with patch.object(climb_topos.time, 'sleep', side_effect=AssertionError('normal path waited')):
            self.assertIsNone(self.busy())

    def test_a_fresh_unsafe_guard_still_yields_without_waiting(self):
        self.state['signals']['pressureGuard']['observedAt'] = stamp(self.NOW - 2)
        self.state['signals']['protectedIo'] = 6.2
        self.write()
        with patch.object(climb_topos.time, 'sleep', side_effect=AssertionError('unsafe path waited')):
            self.assertIn('io 6.20', self.busy())

    def test_one_bounded_wait_requires_a_new_fresh_guard(self):
        def mirror(seconds):
            self.assertEqual(seconds, 5.5)
            self.state['observedAt'] = stamp(self.NOW + seconds - 1)
            self.state['signals']['pressureGuard']['observedAt'] = stamp(self.NOW + seconds - 1)
            self.write()
        with patch.object(climb_topos.time, 'sleep', side_effect=mirror) as sleeper:
            self.assertIsNone(self.busy())
            sleeper.assert_called_once_with(5.5)

    def test_unavailable_or_unchanged_sample_still_yields(self):
        with patch.object(climb_topos.time, 'sleep') as sleeper:
            self.assertEqual(self.busy(), 'host pressure guard unavailable or stale')
            sleeper.assert_called_once_with(5.5)
        for value in (None, stamp(self.NOW - 45.01), stamp(self.NOW + 31)):
            with self.subTest(value=value), patch.object(climb_topos.time, 'sleep',
                    side_effect=AssertionError('invalid or older sample waited')):
                self.state['signals']['pressureGuard']['observedAt'] = value
                self.write()
                self.assertEqual(self.busy(), 'host pressure guard unavailable or stale')

    def test_unsafe_or_invalid_state_declines_before_wait(self):
        cases = (
            ('io', ('signals', 'protectedIo'), 5.0, 'io 5.00'),
            ('streak', ('signals', 'pressureGuard', 'consecutiveIoSamples'), 1, 'consecutive 1'),
            ('emergency', ('signals', 'pressureGuard', 'emergencyMode'), True, 'emergency True'),
            ('starving', ('starving',), True, 'host background work is being held'),
            ('throttled', ('throttled',), True, 'host background work is being held'),
            ('invalid', ('signals', 'protectedIo'), None, 'host pressure guard invalid'),
        )
        for name, keys, value, reason in cases:
            with self.subTest(name=name), patch.object(climb_topos.time, 'sleep',
                    side_effect=AssertionError('unsafe state waited')):
                state = json.loads(json.dumps(self.state))
                slot = state
                for key in keys[:-1]:
                    slot = slot[key]
                slot[keys[-1]] = value
                self.path.write_text(json.dumps(state))
                self.assertIn(reason, self.busy())

    def test_summary_and_load_gates_remain_immediate(self):
        self.state['observedAt'] = stamp(self.NOW - 31)
        self.write()
        with patch.object(climb_topos.time, 'sleep', side_effect=AssertionError('summary waited')):
            self.assertEqual(self.busy(), 'host pressure summary invalid or stale')
        self.state['observedAt'] = stamp(self.NOW - 2)
        self.write()
        with patch.object(climb_topos.time, 'sleep', side_effect=AssertionError('load waited')):
            self.assertTrue(climb_topos.host_busy(load=lambda: (1_000, 0, 0),
                            state_path=self.path, now=self.NOW).startswith('load '))

    def test_expired_deadline_never_extends_the_run(self):
        with patch.object(climb_topos.time, 'monotonic', return_value=100), \
             patch.object(climb_topos.time, 'sleep', side_effect=AssertionError('deadline waited')):
            self.assertEqual(self.busy(deadline=100), 'host pressure guard unavailable or stale')

    def test_deadline_caps_the_one_wait_and_rechecks_load(self):
        measured = [0, 1_000]
        with patch.object(climb_topos.time, 'monotonic', return_value=100), \
             patch.object(climb_topos.time, 'sleep') as sleeper:
            reason = climb_topos.host_busy(load=lambda: (measured.pop(0), 0, 0),
                state_path=self.path, now=self.NOW, deadline=101)
        sleeper.assert_called_once_with(1)
        self.assertTrue(reason.startswith('load '))


if __name__ == '__main__':
    unittest.main()
