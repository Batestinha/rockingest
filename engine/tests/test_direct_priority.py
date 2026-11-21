import unittest
from unittest.mock import patch

from rockingest_engine import inference_lanes as lanes


class DirectPriorityTests(unittest.TestCase):
    def test_direct_work_that_wakes_held_climbs_goes_before_other_direct_work(self):
        self.assertLess(lanes.direct_priority({'input': {'stage': 'sector_access', 'blockedClimbs': 6}}), lanes.DIRECT_PRIORITY)
        self.assertEqual(lanes.direct_priority({'input': {'stage': 'sector_access', 'blockedClimbs': 600}}), lanes.WAKING_PRIORITY)
        for unit in ({'input': {'stage': 'sector_access', 'blockedClimbs': 0}}, {'input': {'stage': 'source_map_inventory'}}, {}):
            self.assertEqual(lanes.direct_priority(unit), lanes.DIRECT_PRIORITY, unit)

    def test_all_direct_priorities_stay_behind_interpretation_and_hold_no_slot_while_queued(self):
        # DBOS's default (interpretation, parser work) is 0; held means below the floor.
        self.assertGreater(lanes.DIRECT_FLOOR, 0)
        self.assertLessEqual(lanes.DIRECT_FLOOR, lanes.WAKING_PRIORITY)
        self.assertLess(lanes.WAKING_PRIORITY, lanes.DIRECT_PRIORITY)


class TheLargestReleaseGoesFirst(unittest.TestCase):
    """2026-11-20: 16 outline rounds, dispatched at the flat direct priority and then demoted as holding nothing, sat behind
    map work that woke no one while 2,328 climbs waited on them (guide_outline_pending)."""
    class Db:
        def __init__(self, held):
            self.held, self.seen = held, []

        def execute(self, sql, params=None):
            self.seen.append((sql, params))
            held = self.held

            class R:
                def fetchone(self):
                    return {'held': held}
            return R()

    def test_tiers_follow_the_held_count_and_never_reach_below_the_floor(self):
        # The 07:19 one-off: Penoita 516 at 5; 231, 229 and 150 at 6; 100-149 at 7; the rest (47-91) at 8.
        self.assertEqual([lanes.waking_priority(n) for n in (516, 231, 150, 121, 91, 47, 6, 1, 0, None)],
                         [5, 6, 6, 7, 8, 8, 9, 9, lanes.DIRECT_PRIORITY, lanes.DIRECT_PRIORITY])
        self.assertTrue(all(priority >= lanes.DIRECT_FLOOR for _least, priority in lanes.WAKING_TIERS),
                        'a queued unit never holds an interpretation slot')

    def setUp(self):
        # These units release no climb within climb_release.FEW answers: ranked by the climbs they hold.
        from rockingest_engine import climb_release
        patcher = patch.object(climb_release, 'tiers', return_value={})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_an_outline_round_counts_the_climbs_waiting_on_its_guide(self):
        for kind in lanes.OUTLINE_KINDS:
            db = self.Db(held=516)
            self.assertEqual(lanes.extract_priority(db, {'id': 'u', 'kind': kind, 'version_id': 'v'}), lanes.WAKING_PRIORITY)
            sql, params = db.seen[0]
            self.assertEqual(params, ('u', True, 'v'))
            self.assertIn('w.source_id=v.source_id', sql, "climb_work's index leads with source_id")
            self.assertIn('guide_outline_pending', sql)
            self.assertIn('r.work_ids @> ARRAY[%s::uuid]', sql, 'requirements listing it, on the work_ids index')

    def test_other_work_counts_only_the_climbs_whose_requirements_list_it(self):
        db = self.Db(held=0)
        with patch.object(lanes, 'lane_serves_climbs', return_value=False):  # a source with no live climbs behind it
            # Not a facility unit: since 16i those take the last waking tier (test_facility_tier).
            self.assertEqual(lanes.extract_priority(db, {'id': 'u', 'kind': 'climb_inventory_read', 'version_id': 'v'}), lanes.DIRECT_PRIORITY)
        self.assertEqual(db.seen[0][1], ('u', False, 'v'))
        self.assertEqual(lanes.extract_priority(self.Db(held=3), {'id': 'u', 'kind': 'climb_assess', 'version_id': 'v'}), 9)

    def test_the_extract_dispatcher_uses_it(self):
        import inspect
        from rockingest_engine import db
        self.assertIn('priority=extract_priority(db, row)', inspect.getsource(db))


class LaneTierTests(unittest.TestCase):
    """A source's single queued extract unit carries its lane (2026-11-20: Cabo's lane behind one 0-climb round)."""

    def test_a_unit_releasing_nothing_still_carries_a_lane_with_live_climbs(self):
        with patch.object(lanes, 'held_climbs', return_value=0), patch.object(lanes, 'lane_serves_climbs', return_value=True):
            self.assertEqual(lanes.extract_priority(None, {'version_id': 'v'}), lanes.waking_priority(1))
        with patch.object(lanes, 'held_climbs', return_value=0), patch.object(lanes, 'lane_serves_climbs', return_value=False):
            self.assertEqual(lanes.extract_priority(None, {'version_id': 'v'}), lanes.DIRECT_PRIORITY)

    def test_its_own_release_still_ranks_it_and_rounds_that_release_more_stay_ahead(self):
        with patch.object(lanes, 'held_climbs', return_value=516), patch.object(lanes, 'lane_serves_climbs', return_value=True):
            self.assertEqual(lanes.extract_priority(None, {'version_id': 'v'}), lanes.waking_priority(516))
        self.assertLess(lanes.waking_priority(121), lanes.waking_priority(1), 'a 121-climb round goes before a lane tier')


if __name__ == '__main__':
    unittest.main()
