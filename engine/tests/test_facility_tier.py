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


class AUnitWhoseAnswerReleasesAClimbComesFirst(unittest.TestCase):
    """Train 18: ~98 climbs one answer away waited behind units ranked by every climb they hold (lift 1784746). The first
    set (a requirement lists the unit) released nothing, as a container-map requirement lists hundreds of units: units
    are ranked by the answers their climbs still need (p3 = 1, p4 = 2..5), as the operator selector did that night."""
    def test_one_answer_and_few_answer_units_go_above_the_waking_tiers_in_both_lanes(self):
        from rockingest_engine import climb_release
        with patch.object(climb_release, 'tiers', return_value={'unit-1': 3, 'unit-3': 4}), \
                patch.object(lanes, 'held_climbs', return_value=3), patch.object(lanes, 'media_climbs', return_value=3):
            self.assertEqual(lanes.extract_priority(None, {'id': 'unit-1', 'kind': 'climb_assess', 'version_id': 'v'}), 3)
            self.assertEqual(lanes.media_priority(None, {'id': 'unit-1', 'kind': 'climb_topo_verify'}), lanes.DIRECT_PRIORITY,
                             'topo cleaning waits behind climb-releasing work')
            self.assertEqual(lanes.extract_priority(None, {'id': 'unit-3', 'kind': 'climb_assess', 'version_id': 'v'}), 4)
            self.assertEqual(lanes.media_priority(None, {'id': 'unit-3', 'kind': 'climb_photo_check'}), 4)
            self.assertEqual(lanes.extract_priority(None, {'id': 'unit-2', 'kind': 'climb_assess', 'version_id': 'v'}),
                             lanes.waking_priority(3), 'a unit that releases none keeps its held-climbs tier')
        self.assertLess(climb_release.FEW_ANSWERS_PRIORITY, lanes.WAKING_PRIORITY, 'above the first waking tier')
        self.assertLess(climb_release.ONE_ANSWER_PRIORITY, climb_release.FEW_ANSWERS_PRIORITY)
        self.assertGreater(climb_release.ONE_ANSWER_PRIORITY, 0, 'still behind interpretation work at p0')

    def test_answers_still_needed_decide_the_tier(self):
        from rockingest_engine import climb_release
        rows = [{'climb': 'a', 'open_units': ['u1']},                            # one answer away
                {'climb': 'b', 'open_units': ['u1', 'u2']},                      # u1 stays at p3 (its best climb)
                {'climb': 'c', 'open_units': ['u3', 'u4', 'u5', 'u6', 'u7']},    # five answers: p4
                {'climb': 'd', 'open_units': ['u%d' % i for i in range(10, 16)]},  # six: the container-map shape, none
                {'climb': 'e', 'open_units': None}]                              # nothing open: nothing to rank
        self.assertEqual(climb_release.tiers_from(rows),
                         {'u1': 3, 'u2': 4, 'u3': 4, 'u4': 4, 'u5': 4, 'u6': 4, 'u7': 4})

    def test_the_set_is_read_once_per_interval(self):
        from rockingest_engine import climb_release
        calls = []

        class Db:
            def execute(self, sql, params=None):
                calls.append(sql)
                return type('R', (), {'fetchall': lambda _s: [
                    {'climb': 'a', 'state': 'blocked', 'open_units': ['unit-1']},
                    {'climb': 'b', 'state': 'pending', 'open_units': ['unit-2'], 'only_line': True},
                ]})()
        climb_release._cache.update(at=None, tiers={})
        self.addCleanup(climb_release._cache.update, at=None, tiers={})
        self.assertEqual(climb_release.units(Db(), clock=lambda: 0.0), frozenset({'unit-1'}))
        climb_release.units(Db(), clock=lambda: climb_release.RELEASE_SECONDS - 1)
        self.assertEqual(climb_release._cache['line_climbs'], ['b'])
        self.assertEqual(climb_release._cache['one_answer_climbs'], ['a'])
        self.assertEqual(len(calls), 1, 'cached within RELEASE_SECONDS')
        climb_release.units(Db(), clock=lambda: climb_release.RELEASE_SECONDS + 1)
        self.assertEqual(len(calls), 2)
        self.assertIn('jsonb_array_length(cw.blocker)=1', calls[0])
        self.assertIn('d.blocking', calls[0])
        self.assertIn('u.receipt IS NULL', calls[0], 'answers still needed are the open units')

    def test_a_queued_few_answer_unit_is_retiered_when_one_answer_away(self):
        import inspect
        self.assertIn('min(DIRECT_FLOOR, FEW_ANSWERS_PRIORITY)', inspect.getsource(lanes.retier_queued))

    def test_dispatch_and_admission_order_by_release_first(self):
        import inspect
        from rockingest_engine import climb_execution, db as engine_db
        self.assertIn('ORDER BY id=ANY(%s::uuid[]) DESC,ordinal', inspect.getsource(engine_db._dispatch_units))
        self.assertIn('ORDER BY id=ANY(%s::uuid[]) DESC,ordinal', inspect.getsource(engine_db._dispatch_media))
        self.assertIn('u.id=ANY(%s::uuid[])', inspect.getsource(climb_execution.preparation))


if __name__ == '__main__':
    unittest.main()
