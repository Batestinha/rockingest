"""A worker retry and a parked ink check are waits. A repeated recovery is not."""
import unittest

from rockingest_engine.views import issue_kind


class IssueKind(unittest.TestCase):
    def test_recovery_and_parked_ink_wait_and_stops_stay_defects(self):
        self.assertEqual(issue_kind('worker_recovery'), 'wait')
        self.assertEqual(issue_kind('topo_ink_region_parked'), 'wait')
        self.assertEqual(issue_kind('worker_recovery_repeated'), 'defect')
        self.assertEqual(issue_kind('agent_timeout'), 'defect')
        self.assertEqual(issue_kind('operator_held:something'), 'wait')


if __name__ == '__main__':
    unittest.main()
