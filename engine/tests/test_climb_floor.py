"""19k (2026-11-22): the fairness budget is a quarter of call SECONDS, and the climb lanes have a floor.

From 14:54 climb questions (p9) and photo checks (p6/p8) had no model start for over 30 min: interpretation held one slot by
design, and strict priority gave the other to aged-lifted map calibrations (~196 s each on Grok), which a budget counted in
picks let take about half the capacity (sidecar-e7)."""
import inspect
import unittest
from unittest.mock import patch

from rockingest_engine import fairness_budget as fb
from rockingest_engine import inference_lanes as lanes

KNOWN = {'kind': {'map_calibration': 196.0, 'review_interpretation': 49.0}, 'version': {},
         'provider': {('map_calibration', 'xai'): 196.0, ('review_interpretation', 'openai'): 49.0},
         'primary': {'map_calibration': 'xai', 'review_interpretation': 'openai'}, 'primary_any': 'openai',
         'recent_calls': 76, 'recent_seconds': 76 * 60.0}


class _Used:
    """Patch the last hour's picks by kind."""
    def __init__(self, kinds):
        self.kinds = kinds

    def __enter__(self):
        self.p = patch.object(fb, 'used_kinds', side_effect=lambda db, clock=None: dict(self.kinds))
        return self.p.__enter__()

    def __exit__(self, *a):
        return self.p.__exit__(*a)


class TheDurationCharge(unittest.TestCase):
    def test_a_200_s_lift_costs_about_four_50_s_ones(self):
        self.assertAlmostEqual(fb.call_seconds(KNOWN, 'map_calibration') / fb.call_seconds(KNOWN, 'review_interpretation'), 4.0, places=1)
        self.assertEqual(fb.call_seconds(KNOWN, 'unknown_kind'), 120.0, 'an unknown kind counts the default length')

    def test_room_is_in_typical_calls_after_charging_each_pick_its_seconds(self):
        # 0.25 x 4,560 s = 1,140 s; typical 60 s. Five map calibrations (980 s) leave 2 picks; five reviews (245 s) leave 14.
        with _Used({'map_calibration': 5}):
            self.assertEqual(fb.room(None, KNOWN), 2)
        with _Used({'review_interpretation': 5}):
            self.assertEqual(fb.room(None, KNOWN), 14)

    def test_without_seconds_it_is_the_old_pick_count(self):
        for calls, picks in ((30, 0), (30, 5), (127, 10), (0, 1)):
            with _Used({'anything': picks}):
                self.assertEqual(fb.room(None, {'recent_calls': calls}), max(0, fb.budget(calls) - picks))

    def test_over_a_simulated_hour_the_quarter_holds_in_seconds(self):
        # Aged map calibrations are lifted while room() allows (lift_aged's rule); the seconds charged never pass the quarter
        # by more than one pick, where a pick count let 19 of them (3,724 s, 82 % of the hour's 4,560 call seconds) through.
        kinds = {}
        with _Used(kinds):
            while fb.room(None, KNOWN) > 0:
                kinds['map_calibration'] = kinds.get('map_calibration', 0) + 1
        charged = kinds['map_calibration'] * 196.0
        self.assertLessEqual(charged, 0.25 * KNOWN['recent_seconds'] + 196.0)
        self.assertEqual(kinds['map_calibration'], 6)
        self.assertEqual(fb.budget(KNOWN['recent_calls']), 19, 'counted in picks it would have been 19')


class _Queue:
    """The inference queue as lift_climb_floor reads it: queued workflows {id: [priority, created, kind]}, starts, lifts."""
    def __init__(self):
        self.queued, self.starts, self.lifts, self.now = {}, [], [], 0.0

    def floor_queued(self, db):
        return any(p == lanes.CLIMB_FLOOR_PRIORITY for p, _, _ in self.queued.values())

    def lifted(self, db, now):
        return any(self.now - t < lanes.CLIMB_FLOOR_SECONDS for t in self.lifts)

    def starved(self, db, now):
        lo, hi = lanes.CLIMB_FLOOR_TIERS
        queued = {p for p, _, _ in self.queued.values() if lo <= p <= hi}
        started = {p for t, p in self.starts if self.now - t < lanes.CLIMB_FLOOR_SECONDS}
        return sorted(queued - started)

    def oldest(self, db, tiers):
        rows = sorted((c, w) for w, (p, c, k) in self.queued.items() if p in tiers)
        if not rows:
            return None
        c, w = rows[0]
        return {'workflow_uuid': w, 'priority': self.queued[w][0], 'created_at': c, 'id': w, 'kind': self.queued[w][2], 'version_id': 'v'}

    def execute(self, sql, params=None):
        assert sql.startswith('UPDATE dbos.workflow_status SET priority=%s'), sql
        self.queued[params[1]][0] = params[0]

    def record(self, db, floor, unit, extra=None):
        assert floor == lanes.CLIMB_FLOOR
        self.lifts.append(self.now)

    def patches(self, room=0, reserve=None):
        reserve_left = (lambda db: fb.CLIMB_PER_HOUR - sum(1 for t in self.lifts if self.now - t < 3600)) if reserve is None else (lambda db: reserve)
        return [patch.object(lanes, '_climb_floor_queued', side_effect=self.floor_queued),
                patch.object(lanes, '_climb_floor_lifted', side_effect=self.lifted),
                patch.object(lanes, '_climb_tiers_starved', side_effect=self.starved),
                patch.object(lanes, '_climb_tiers_oldest', side_effect=self.oldest),
                patch.object(fb, 'room', return_value=room), patch.object(fb, 'climb_room', side_effect=reserve_left),
                patch.object(fb, 'record', side_effect=self.record),
                patch('rockingest_engine.root_value.durations', return_value=KNOWN)]


def _with(patches, fn):
    for p in patches:
        p.start()
    try:
        return fn()
    finally:
        for p in reversed(patches):
            p.stop()


class TheClimbFloor(unittest.TestCase):
    def test_its_priority_holds_the_next_slot_ahead_of_aged_lifts(self):
        self.assertEqual(lanes.CLIMB_FLOOR_PRIORITY, lanes.DIRECT_FLOOR - 1)
        self.assertLess(lanes.CLIMB_FLOOR_PRIORITY, lanes.WAKING_PRIORITY, 'ahead of the aged lifts')
        self.assertGreater(lanes.CLIMB_FLOOR_PRIORITY, 0, 'behind work queued at DBOS default priority')
        self.assertIn('<%s' % lanes.DIRECT_FLOOR, lanes._HELD, 'a queued one counts as holding a slot (occupancy)')
        self.assertEqual(lanes.CLIMB_FLOOR_TIERS, (6, 9))
        self.assertEqual(lanes.CLIMB_FLOOR_SECONDS, 300)

    def test_after_a_window_without_a_start_the_oldest_is_lifted_once(self):
        q = _Queue()
        q.queued = {'p9-new': [9, 500.0, 'climb_assess'], 'p9-old': [9, 100.0, 'climb_assess'], 'p6': [6, 300.0, 'climb_photo_check'],
                    'mapcal': [5, 10.0, 'map_calibration']}
        q.starts = [(0.0, 9), (0.0, 6)]
        q.now = lanes.CLIMB_FLOOR_SECONDS * 2 / 3
        self.assertIsNone(_with(q.patches(room=5), lambda: lanes.lift_climb_floor(q)), 'both tiers served within the window')
        q.now = lanes.CLIMB_FLOOR_SECONDS + 1.0
        lifted = _with(q.patches(room=5), lambda: lanes.lift_climb_floor(q))
        self.assertEqual((lifted['workflowId'], lifted['from'], lifted['to']), ('p9-old', 9, lanes.CLIMB_FLOOR_PRIORITY))
        self.assertEqual(lifted['starvedTiers'], [6, 9], 'the oldest among the starved tiers')
        q.now = lanes.CLIMB_FLOOR_SECONDS + 200.0
        self.assertIsNone(_with(q.patches(room=5), lambda: lanes.lift_climb_floor(q)), 'one waits at the floor already')
        del q.queued['p9-old']
        self.assertIsNone(_with(q.patches(room=5), lambda: lanes.lift_climb_floor(q)), 'one lift per CLIMB_FLOOR_SECONDS')

    def test_a_budget_spent_by_aged_lifts_still_leaves_the_floor_its_reserve(self):
        q = _Queue()
        q.queued = {'p9': [9, 100.0, 'climb_assess']}
        q.now = 5000.0
        self.assertIsNotNone(_with(q.patches(room=0), lambda: lanes.lift_climb_floor(q)), 'reserve')
        q = _Queue()
        q.queued = {'p9': [9, 100.0, 'climb_assess']}
        q.now = 5000.0
        self.assertIsNone(_with(q.patches(room=0, reserve=0), lambda: lanes.lift_climb_floor(q)), 'reserve spent too')
        self.assertEqual(fb.CLIMB_PER_HOUR, 12)
        self.assertEqual(fb.CLIMB_PER_HOUR, 3600 // lanes.CLIMB_FLOOR_SECONDS, 'the reserve equals the floor\'s max rate')

    def test_another_tiers_starts_never_reset_a_tiers_clock(self):
        # sidecar-e7's review (15:44): p6 started every few minutes while p8 waited 148 min and p9 60 min.
        q = _Queue()
        q.queued = {'p9-a': [9, -5000.0, 'climb_assess'], 'p6-x': [6, 0.0, 'climb_topo_verify']}
        q.starts = [(-60.0, 9)]
        lifted_at = None
        while q.now < 3600 and lifted_at is None:
            if q.now % 300 == 0:  # a p6 start every 5 min, and its tier refilled at once
                q.starts.append((q.now, 6))
            if q.now % lanes.RETIER_EVERY_SECONDS == 0:
                got = _with(q.patches(room=5), lambda: lanes.lift_climb_floor(q))
                if got:
                    self.assertEqual((got['workflowId'], got['starvedTiers']), ('p9-a', [9]))
                    lifted_at = q.now
            q.now += 10.0
        self.assertIsNotNone(lifted_at, 'p9 was lifted although p6 kept starting')
        self.assertLessEqual(lifted_at - (-60.0), lanes.CLIMB_FLOOR_SECONDS + lanes.RETIER_EVERY_SECONDS)

    def test_the_floor_takes_the_budget_before_an_aged_lift(self):
        source = inspect.getsource(lanes.retier_queued)
        self.assertLess(source.index('_climb_floor_guarded(db, now)'), source.index('lift_aged(db, now)'))
        self.assertIn('lift_climb_floor(db, now)', inspect.getsource(lanes._climb_floor_guarded))
        self.assertIn('with db.transaction():', inspect.getsource(lanes._climb_floor_guarded))

    def test_its_time_bounds_are_stable_so_the_indexes_apply(self):
        # clock_timestamp() is volatile: on live it kept started_at_epoch_ms / created_at out of the index conditions.
        for fn in (lanes._climb_tiers_starved, lanes._climb_floor_lifted):
            self.assertNotIn('clock_timestamp()', inspect.getsource(fn))
        self.assertNotIn('JOIN units', inspect.getsource(lanes._climb_tiers_starved))

    def test_a_saturated_p0_and_aged_lifts_still_yield_a_climb_start(self):
        # Two slots: interpretation holds one throughout (by design it leaves the other to direct work). The other serves
        # direct work by DBOS order (priority, then age): an aged map calibration (196 s) is always waiting at
        # WAKING_PRIORITY, and the shared budget is spent. The retier pass runs every RETIER_EVERY_SECONDS.
        q = _Queue()
        q.queued = {'p9-a': [9, -3000.0, 'climb_assess'], 'p9-b': [9, -2000.0, 'climb_assess']}
        last_climb_start = -60.0
        q.starts = [(last_climb_start, 9)]
        slot_free_at, mapcal_n, climb_started = 0.0, 0, None
        while q.now < 4 * 3600 and climb_started is None:
            if q.now % lanes.RETIER_EVERY_SECONDS == 0:
                _with(q.patches(room=0), lambda: lanes.lift_climb_floor(q))
            if q.now >= slot_free_at:
                mapcal_n += 1
                q.queued['mapcal-%d' % mapcal_n] = [lanes.WAKING_PRIORITY, -50000.0 + mapcal_n, 'map_calibration']
                w = min(q.queued, key=lambda k: (q.queued[k][0], q.queued[k][1]))
                p, _, kind = q.queued.pop(w)
                q.starts.append((q.now, p))
                if kind != 'map_calibration':
                    climb_started = q.now
                slot_free_at = q.now + (196.0 if kind == 'map_calibration' else 60.0)
            q.now += 10.0
        self.assertIsNotNone(climb_started, 'a climb question started')
        bound = lanes.CLIMB_FLOOR_SECONDS + lanes.RETIER_EVERY_SECONDS + 196.0
        self.assertLessEqual(climb_started - last_climb_start, bound,
                             '15 min + one retier pass + one map calibration (one slot-time)')


if __name__ == '__main__':
    unittest.main()
