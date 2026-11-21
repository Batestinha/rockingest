"""A gym's facility reading takes the last waking tier, so the one facility unit allowed in flight can start (16i).

2026-11-21: one facility reading done since 11-19 17:28, 57 waiting across ~30 gyms. Only one facility unit may be queued
or running at a time (facility_reading.another_in_flight), and the one in flight sat at the idle tier p10 from 10:26
while climb work refilled p8/p9: nothing at p10 started in 6 h, so every gym waited behind it."""
import unittest
from unittest.mock import patch

from rockingest_engine import inference_lanes as lanes


class FacilityTier(unittest.TestCase):
    def test_facility_units_take_the_last_waking_tier_at_dispatch_and_retier(self):
        with patch.object(lanes, 'held_climbs', side_effect=AssertionError('a facility unit holds no climb to count')):
            for kind in ('facility_read', 'facility_verify'):
                row = {'kind': kind, 'version_id': 'v', 'input': {}}
                self.assertEqual(lanes.extract_priority(None, row), lanes.LAST_WAKING_TIER)
                self.assertEqual(lanes.live_priority(None, row), lanes.LAST_WAKING_TIER, 'retier keeps it there')
        self.assertLess(lanes.LAST_WAKING_TIER, lanes.AGED_FLOOR, 'above the idle tiers that never start')

    def test_other_extract_work_is_ranked_by_its_climbs_as_before(self):
        with patch.object(lanes, 'held_climbs', return_value=0), patch.object(lanes, 'lane_serves_climbs', return_value=False):
            self.assertEqual(lanes.extract_priority(None, {'kind': 'climb_inventory_read', 'version_id': 'v'}), lanes.waking_priority(0))
        with patch.object(lanes, 'held_climbs', return_value=120):
            self.assertEqual(lanes.extract_priority(None, {'kind': 'climb_assess', 'version_id': 'v'}), lanes.waking_priority(120))


if __name__ == '__main__':
    unittest.main()
