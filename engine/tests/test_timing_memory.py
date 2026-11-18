"""No database: a work item that grows its worker is named in the log."""
import unittest
from contextlib import contextmanager
from unittest.mock import MagicMock, patch

from rockingest_engine import timing


@contextmanager
def fake_connect():
    yield MagicMock()


class MemoryGrowthTests(unittest.TestCase):
    unit = {'id': 'u-1', 'version_id': 'v-1', 'attempt': 0, 'kind': 'climb_topo_verify', 'input': {}}

    def run_unit(self, readings):
        with patch.object(timing, 'connect', fake_connect), \
             patch.object(timing, 'resident_mib', side_effect=readings), \
             self.assertLogs('rockingest_engine.timing', level='WARNING') as logs:
            with timing.execution(self.unit):
                pass
            timing.logging.getLogger('rockingest_engine.timing').warning('end')
        return [line for line in logs.output if 'Worker memory grew' in line]

    def test_large_growth_names_the_unit(self):
        lines = self.run_unit([110, 1218])
        self.assertEqual(len(lines), 1)
        self.assertIn('110 -> 1218 MiB during climb_topo_verify verification unit u-1 (completed)', lines[0])

    def test_small_growth_is_quiet(self):
        self.assertEqual(self.run_unit([110, 250]), [])

    def test_unknown_readings_are_quiet(self):
        self.assertEqual(self.run_unit([None, 900]), [])

    def test_resident_set_is_readable_here(self):
        value = timing.resident_mib()
        self.assertTrue(value is None or value > 0)
