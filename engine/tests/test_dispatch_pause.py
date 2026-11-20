import unittest
from unittest.mock import patch

from rockingest_engine import inference_admission as admission


class DispatchPauseTests(unittest.TestCase):
    def test_only_positive_pause_states_hold_dispatch(self):
        for code in admission.DISPATCH_PAUSE_CODES:
            with patch.object(admission, 'reason', return_value=code):
                self.assertEqual(admission.dispatch_paused(), code)
        # Missing or stale host state, or one container's own CPU, must never stop dispatch.
        for code in (None, 'host_state_unavailable', 'host_state_stale', 'inference_cpu_capacity', 'inference_memory_capacity'):
            with patch.object(admission, 'reason', return_value=code):
                self.assertIsNone(admission.dispatch_paused(), code)


if __name__ == '__main__':
    unittest.main()
