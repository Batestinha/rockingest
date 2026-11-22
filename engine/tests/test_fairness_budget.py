"""One fairness budget for every floor, and the aged-unit floor (train 18, items 8 and 12).

2026-11-21: floors were bounded one by one against ~125 starts an hour, but the real rate was ~30 AI calls an hour; and a
short unit holding climbs waited for days behind higher-value roots (Cabo review 87496f74 from 11-20 05:39; FHM review
a8f9feaf from 15:10 with no call)."""
import datetime
import unittest
from unittest.mock import patch

from rockingest_engine import fairness_budget as fb
from rockingest_engine import inference_lanes as lanes
from rockingest_engine import interpretation_schedule as schedule
from rockingest_engine import root_value

NOW = 1_800_000_000.0
DAY = 24 * 3600


def unit(i, kind='review_interpretation', waited=2 * DAY, version='v'):
    return {'id': i, 'kind': kind, 'version_id': version, 'ordinal': 1, 'input': {'rootId': i, 'lane': 'recovery'},
            'eligible_at': datetime.datetime.fromtimestamp(NOW - waited, datetime.timezone.utc), 'root_activated_seconds': 0.0}


KNOWN = {'kind': {'review_interpretation': 49.0, 'understand': 700.0}, 'version': {}}
SERVED = {('v', 'served-now'): NOW}  # the source was served just now: its source floor does not apply, only the aged-unit one


class TheBudget(unittest.TestCase):
    def test_a_quarter_of_the_last_hours_calls_never_fewer_than_one_per_30_minutes(self):
        self.assertEqual(fb.budget(30), 7, '30 calls an hour: floors <= 8')
        self.assertEqual(fb.budget(127), 31)
        self.assertEqual(fb.budget(0), fb.MIN_PER_HOUR)
        self.assertEqual(fb.MIN_PER_HOUR, 2)

    def test_room_counts_aged_lifts_and_scheduler_picks_through_the_audit_index(self):
        class Db:
            def execute(self, sql, params=None):
                self.sql, self.params = sql, params
                return type('R', (), {'fetchall': lambda _s: [{'kind': 'map_calibration', 'n': 3}, {'kind': None, 'n': 2}]})()
        db = Db()
        fb._used.update(at=None, value=0, kinds={})
        self.addCleanup(fb._used.update, at=None, value=0, kinds={})
        # No seconds known: every pick and call counts the default length, so this is the old pick count (7 - 5).
        self.assertEqual(fb.room(db, {'recent_calls': 30}, clock=lambda: 0.0), 2)
        self.assertIn('resource_id IS NULL AND action=%s', db.sql)
        self.assertEqual(db.params, (fb.AGED_LIFT, fb.RESOURCE, fb.PICK))

    def test_the_durations_read_carries_the_last_hours_calls(self):
        rows = [{'kind': 'understand', 'version_id': None, 'provider': 'openai', 'n': 21, 'recent': 14, 'by_kind_only': 1, 'no_provider': 0, 'p50': 112.0},
                {'kind': 'review_interpretation', 'version_id': None, 'provider': 'openai', 'n': 900, 'recent': 19, 'by_kind_only': 1, 'no_provider': 0, 'p50': 49.0}]
        self.assertEqual(root_value.durations_from(rows)['recent_calls'], 33)
        self.assertEqual(root_value.durations_from(rows)['recent_seconds'], 14 * 112.0 + 19 * 49.0)


class FloorsInsideTheBudget(unittest.TestCase):
    def ranked(self, room, held_any=1):
        return {'held': {('v', 'old'): {'credit': 0.1, 'held_any': held_any}, ('v', 'new'): {'credit': 40.0, 'held_any': 9}},
                'now': NOW, 'durations': KNOWN, 'floor_room': room}

    def test_a_short_aged_unit_holding_a_climb_takes_the_pick(self):
        old, new = unit('old'), unit('new', waited=60)
        self.assertIs(schedule.choose([old, new], {}, SERVED, ranked=self.ranked(1)), old)
        self.assertTrue(old.get('aged_unit_floor'))

    def test_not_when_the_budget_is_spent(self):
        old, new = unit('old'), unit('new', waited=60)
        self.assertIs(schedule.choose([old, new], {}, SERVED, ranked=self.ranked(0)), new, 'ranked by value instead')

    def test_not_for_a_long_call_a_unit_holding_nothing_or_one_under_six_hours(self):
        new = unit('new', waited=60)
        self.assertIs(schedule.choose([unit('old', kind='understand'), new], {}, SERVED, ranked=self.ranked(1)), new)
        self.assertIs(schedule.choose([unit('old'), new], {}, SERVED, ranked=self.ranked(1, held_any=0)), new)
        self.assertIs(schedule.choose([unit('old', waited=schedule.AGED_UNIT_SECONDS - 60), new], {}, SERVED, ranked=self.ranked(1)), new)

    def test_six_hours_is_aged_for_climb_holding_work(self):
        # 19e, 2026-11-22: reviews/repairs of three smaller guides held climbs 2-14 h behind Cabo's backlog (24 h before).
        self.assertEqual(schedule.AGED_UNIT_SECONDS, 6 * 3600)
        old, new = unit('old', waited=6 * 3600 + 60), unit('new', waited=60)
        self.assertIs(schedule.choose([old, new], {}, SERVED, ranked=self.ranked(1)), old)


    def test_once_per_pass_and_every_floor_pick_is_audited(self):
        ranked = dict(self.ranked(1), aged_unit_floor_used=True)
        old, new = unit('old'), unit('new', waited=60)
        self.assertIs(schedule.choose([old, new], {}, SERVED, ranked=ranked), new)
        import inspect
        source = inspect.getsource(schedule.schedule)
        self.assertIn("record(db,floor,selected)", source)
        self.assertIn("'floor_room':room(db,known)", source)

    def test_the_aged_lift_stops_when_the_budget_is_spent(self):
        class Db:
            def execute(self, sql, params=None):
                raise AssertionError('no lift query when the budget is spent')
        with patch.object(fb, 'room', return_value=0), patch.object(root_value, 'durations', return_value={}):
            self.assertIsNone(lanes.lift_aged(Db()))


class TheAgedReserve(unittest.TestCase):
    """19e: climb-holding aged work has its own reserve, as readings have (19c), whatever the shared budget says."""
    def ranked(self, room, reserve):
        return {'held': {('v', 'old'): {'credit': 0.1, 'held_any': 2}, ('v', 'cabo'): {'credit': 40.0, 'held_any': 900}},
                'now': NOW, 'durations': KNOWN, 'floor_room': room, 'aged_floor_room': reserve}

    def test_with_the_shared_budget_spent_the_reserve_still_picks_it(self):
        old, cabo = unit('old', waited=7 * 3600), unit('cabo', waited=60)
        self.assertIs(schedule.choose([cabo, old], {}, SERVED, ranked=self.ranked(0, 2)), old)
        self.assertIs(schedule.choose([cabo, unit('old', waited=7 * 3600)], {}, SERVED, ranked=self.ranked(0, 0)), cabo,
                      'reserve spent too: ranked by value')

    def test_steady_higher_value_load_cannot_keep_it_waiting_past_its_hour(self):
        # Every pass Cabo offers more valuable work and the shared budget is spent; the aged reserve takes its two picks.
        reserve, picked = 2, []
        for minute in range(0, 60, 5):
            candidates = [unit('cabo-%d' % minute, waited=60), unit('old-a', waited=7 * 3600), unit('old-b', waited=6.5 * 3600)]
            candidates = [c for c in candidates if c['id'] not in picked]
            ranked = dict(self.ranked(0, reserve), held={('v', 'old-a'): {'credit': 0.1, 'held_any': 1},
                                                          ('v', 'old-b'): {'credit': 0.1, 'held_any': 1},
                                                          **{('v', c['id']): {'credit': 40.0, 'held_any': 900} for c in candidates if c['id'].startswith('cabo')}})
            choice = schedule.choose(candidates, {}, SERVED, ranked=ranked)
            if choice.get('aged_unit_floor'):
                picked.append(choice['id']); reserve -= 1
        self.assertEqual(picked, ['old-a', 'old-b'], 'both aged climb-holding units within the hour, oldest first')

    def test_the_reserve_counts_aged_picks_through_the_audit_index(self):
        class Db:
            def execute(self, sql, params=None):
                self.sql, self.params = sql, params
                return type('R', (), {'fetchone': lambda _s: {'n': 1}})()
        db = Db()
        fb._aged_used.update(at=None, value=0)
        self.addCleanup(fb._aged_used.update, at=None, value=0)
        self.assertEqual(fb.aged_room(db, clock=lambda: 0.0), 1)
        self.assertIn("details->>'floor'=ANY(%s)", db.sql)
        self.assertEqual(db.params[2], ['aged_unit_floor'])
        from unittest.mock import patch as _patch
        with _patch('rockingest_engine.db.audit'):
            fb.record(object(), 'aged_unit_floor', {'id': 'u', 'kind': 'repair_interpretation', 'version_id': 'v'})
        self.assertEqual(fb.aged_room(db, clock=lambda: 1.0), 0, 'counted at once, cached')

    def test_the_schedule_passes_the_reserve_and_charges_it(self):
        import inspect
        source = inspect.getsource(schedule.schedule)
        self.assertIn("'aged_floor_room':aged_room(db)", source)
        self.assertIn("ranked['aged_floor_room']=max(0,ranked.get('aged_floor_room',0)-1)", source)


if __name__ == '__main__':
    unittest.main()
