import unittest
from unittest.mock import patch

from rockingest_engine import interpretation_schedule as schedule


def candidate(identifier, lane, ordinal):
    return {'id': identifier, 'version_id': 'v', 'ordinal': ordinal, 'input': {'lane': lane, 'rootId': identifier}}


class LaneFloorTests(unittest.TestCase):
    """An un-hinted lane with eligible work gets a turn before the climb preference (2026-11-19)."""

    def setUp(self):
        self.repair = candidate('repair', 'recovery', 5)
        self.read = candidate('read', 'advance', 9)
        self.older_read = candidate('older', 'advance', 2)

    def test_a_starved_lane_takes_its_oldest_unit_before_the_climb_preference(self):
        with patch('rockingest_engine.climb_work_order.choose', return_value=self.repair):
            chosen = schedule.choose([self.repair, self.read, self.older_read], {}, starved={'advance'})
        self.assertIs(chosen, self.older_read)

    def test_without_a_starved_lane_the_climb_preference_stands(self):
        with patch('rockingest_engine.climb_work_order.choose', return_value=self.repair):
            self.assertIs(schedule.choose([self.repair, self.read], {}), self.repair)
            self.assertIs(schedule.choose([self.repair, self.read], {}, starved=set()), self.repair)

    def test_a_starved_lane_with_no_candidate_lends_its_turn(self):
        with patch('rockingest_engine.climb_work_order.choose', return_value=self.repair):
            self.assertIs(schedule.choose([self.repair], {}, starved={'advance'}), self.repair)


class StarvedLanesTests(unittest.TestCase):
    """Starvation is relative to the lanes that were served."""
    def lanes(self, served, candidates):
        class Db:
            def execute(self, sql, params):
                class Rows:
                    def fetchall(self_inner): return [{'lane': lane} for lane in served]
                return Rows()
        return schedule.starved_lanes(Db(), candidates)

    def test_a_lane_unserved_while_another_is_served_is_starved(self):
        work = [candidate('repair', 'recovery', 1), candidate('read', 'advance', 2)]
        self.assertEqual(self.lanes(['recovery'], work), {'advance'})

    def test_with_no_lane_served_at_all_none_is_starved(self):
        work = [candidate('repair', 'recovery', 1), candidate('read', 'advance', 2)]
        self.assertEqual(self.lanes([], work), set())


if __name__ == '__main__':
    unittest.main()
