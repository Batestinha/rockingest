"""19m (2026-11-22): the live photo-cleanup lane yields to a busy host before each next cleanup."""
import inspect
import json
import os
import tempfile
import unittest

from rockingest_engine import climb_topos, topo_repair


def gate(**state):
    handle = tempfile.NamedTemporaryFile('w', suffix='.json', delete=False)
    json.dump(state, handle)
    handle.close()
    return handle.name


class TheHostGate(unittest.TestCase):
    def tearDown(self):
        for path in getattr(self, 'paths', []):
            os.unlink(path)

    def path(self, **state):
        self.paths = getattr(self, 'paths', []) + [gate(**state)]
        return self.paths[-1]

    def test_a_high_load_stops_before_the_next_page(self):
        quiet = self.path(ioFullAvg10=0.4, consecutiveIoSamples=0)
        self.assertIn('load', climb_topos.host_busy(load=lambda: (topo_repair.WORK_LOAD_LIMIT + 0.1, 0, 0), state_path=quiet))
        self.assertIsNone(climb_topos.host_busy(load=lambda: (topo_repair.WORK_LOAD_LIMIT - 0.1, 0, 0), state_path=quiet))

    def test_high_io_a_streak_or_an_emergency_stops(self):
        calm = lambda: (0.5, 0, 0)
        self.assertIn('io', climb_topos.host_busy(load=calm, state_path=self.path(ioFullAvg10=5.2, consecutiveIoSamples=0)))
        self.assertIn('io', climb_topos.host_busy(load=calm, state_path=self.path(ioFullAvg10=1.0, consecutiveIoSamples=2)))
        self.assertIn('io', climb_topos.host_busy(load=calm, state_path=self.path(ioFullAvg10=1.0, consecutiveIoSamples=0, emergency=True)))

    def test_a_missing_or_unreadable_gate_file_leaves_the_load_check_alone(self):
        calm, busy = (lambda: (0.5, 0, 0)), (lambda: (topo_repair.WORK_LOAD_LIMIT + 1, 0, 0))
        self.assertIsNone(climb_topos.host_busy(load=calm, state_path='/nonexistent/pressure-state.json'))
        bad = tempfile.NamedTemporaryFile('w', suffix='.json', delete=False); bad.write('{not json'); bad.close()
        self.paths = getattr(self, 'paths', []) + [bad.name]
        self.assertIsNone(climb_topos.host_busy(load=calm, state_path=bad.name))
        self.assertIn('load', climb_topos.host_busy(load=busy, state_path='/nonexistent/pressure-state.json'))

    def test_the_live_lane_checks_before_each_next_cleanup(self):
        source = inspect.getsource(climb_topos.work)
        self.assertLess(source.index('while time.monotonic() < deadline:'), source.index('busy = host_busy()'))
        self.assertLess(source.index('busy = host_busy()'), source.index("SELECT paused FROM settings"))
        self.assertEqual(topo_repair.WORK_LOAD_LIMIT, float(os.environ.get('TOPO_REPAIR_MAX_LOAD', '3.5')))


if __name__ == '__main__':
    unittest.main()
