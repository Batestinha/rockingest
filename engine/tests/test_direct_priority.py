import unittest

from rockingest_engine import inference_lanes as lanes


class DirectPriorityTests(unittest.TestCase):
    def test_direct_work_that_wakes_held_climbs_goes_before_other_direct_work(self):
        self.assertEqual(lanes.direct_priority({'input': {'stage': 'sector_access', 'blockedClimbs': 6}}), lanes.WAKING_PRIORITY)
        for unit in ({'input': {'stage': 'sector_access', 'blockedClimbs': 0}}, {'input': {'stage': 'source_map_inventory'}}, {}):
            self.assertEqual(lanes.direct_priority(unit), lanes.DIRECT_PRIORITY, unit)

    def test_all_direct_priorities_stay_behind_interpretation_and_hold_no_slot_while_queued(self):
        # DBOS's default (interpretation, parser work) is 0; held means below the floor.
        self.assertGreater(lanes.DIRECT_FLOOR, 0)
        self.assertLessEqual(lanes.DIRECT_FLOOR, lanes.WAKING_PRIORITY)
        self.assertLess(lanes.WAKING_PRIORITY, lanes.DIRECT_PRIORITY)


if __name__ == '__main__':
    unittest.main()
