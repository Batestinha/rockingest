"""A partly read guide's next reading has a floor and its own reserve in the fairness budget (19c, 2026-11-22).

Seven understand units of guides already partly read (Figueirinha 2, Azoia, Outão, AMN, Varandas, Sintra x2) waited 2-8 h
behind higher-value Cabo roots: the first-read floor starts only sources never read, the aged-unit floor needs a climb the
root holds (an unread page holds none), and the shared budget was spent by the aged-unit floor.
"""
import unittest
from datetime import datetime, timezone

from rockingest_engine import fairness_budget as budget, interpretation_schedule as schedule

NOW = 1_800_000_000.0
LIVE = {'kind': {'review_interpretation': 37.0, 'understand': 40.0}, 'version': {}}


def unit(identifier, version, eligible_hours, kind='review_interpretation', lane='recovery', ordinal=1):
    return {'id': identifier, 'version_id': version, 'kind': kind, 'ordinal': ordinal, 'input': {'rootId': identifier, 'lane': lane},
            'eligible_at': datetime.fromtimestamp(NOW - eligible_hours * 3600, timezone.utc)}


def ranked(**extra):
    return {'held': {('cabo', 'c'): {'credit': 50.0}}, 'now': NOW, 'durations': LIVE,
            'read_versions': {'cabo', 'figueirinha', 'sintra'}, 'floor_room': 0, **extra}


class TheReadingFloor(unittest.TestCase):
    def test_a_partly_read_guides_reading_behind_cabo_is_picked_from_the_reading_reserve(self):
        cabo, guide = unit('c', 'cabo', 1), unit('f', 'figueirinha', 3, kind='understand', lane='advance')
        picked = schedule.choose([cabo, guide], {}, {}, ranked=ranked(reading_floor_room=2))
        self.assertIs(picked, guide)
        self.assertTrue(picked['reading_floor'])

    def test_with_the_budget_and_the_reserve_spent_cabo_keeps_its_turn(self):
        cabo, guide = unit('c', 'cabo', 1), unit('f', 'figueirinha', 3, kind='understand')
        self.assertIs(schedule.choose([cabo, guide], {}, {}, ranked=ranked(reading_floor_room=0)), cabo)

    def test_two_guides_both_get_picked_within_the_hour(self):
        cabo = unit('c', 'cabo', 1)
        first, second = unit('f', 'figueirinha', 5, kind='understand'), unit('s', 'sintra', 3, kind='understand')
        # Each scheduling pass starts from the reserve left this hour (fairness_budget.reading_room).
        self.assertIs(schedule.choose([cabo, first, second], {}, {}, ranked=ranked(reading_floor_room=2)), first)
        self.assertIs(schedule.choose([cabo, second], {}, {}, ranked=ranked(reading_floor_room=1)), second)
        self.assertIs(schedule.choose([cabo], {}, {}, ranked=ranked(reading_floor_room=0)), cabo)

    def test_not_before_two_hours_not_for_a_source_never_read_and_once_per_pass(self):
        self.assertIsNone(schedule.reading_floor([unit('f', 'figueirinha', 1.5, kind='understand')], ranked()))
        self.assertIsNone(schedule.reading_floor([unit('n', 'porto', 5, kind='understand')], ranked()), 'a first read, not this floor')
        self.assertIsNone(schedule.reading_floor([unit('f', 'figueirinha', 5, kind='understand')], ranked(reading_floor_used=True)))
        self.assertIsNone(schedule.reading_floor([unit('f', 'figueirinha', 5)], ranked()), 'only understand units')

    def test_a_source_never_read_still_goes_first(self):
        new, guide = unit('n', 'porto', 2, kind='understand'), unit('f', 'figueirinha', 6, kind='understand')
        picked = schedule.choose([guide, new], {}, {}, ranked=ranked(reading_floor_room=2))
        self.assertIs(picked, new)
        self.assertTrue(picked['first_read_floor'])


class Db:
    def __init__(self, n):
        self.n, self.reads = n, 0

    def execute(self, sql, params=None):
        self.reads += 1
        me = self
        assert "details->>'floor'=ANY(%s)" in sql and params[2] == list(budget.READING_FLOORS)

        class R:
            def fetchone(self):
                return {'n': me.n}
        return R()


class TheReserve(unittest.TestCase):
    def test_two_reading_picks_an_hour_whatever_the_shared_budget(self):
        budget._reading_used.update(at=None, value=0)
        self.assertEqual(budget.reading_room(Db(0), clock=lambda: 0), 2)
        budget._reading_used.update(at=None, value=0)
        self.assertEqual(budget.reading_room(Db(2), clock=lambda: 0), 0)

    def test_a_recorded_reading_pick_is_counted_at_once(self):
        budget._reading_used.update(at=0.0, value=1)
        audits = []
        from unittest.mock import patch
        with patch('rockingest_engine.db.audit', side_effect=lambda *a: audits.append(a)):
            budget.record(object(), 'reading_floor', {'id': 'u', 'kind': 'understand', 'version_id': 'v'})
        self.assertEqual(budget._reading_used['value'], 2)
        self.assertEqual(budget.reading_room(Db(9), clock=lambda: 1.0), 0, 'cached: no re-read inside USED_SECONDS')
        self.assertEqual(audits[0][2], budget.PICK)


if __name__ == '__main__':
    unittest.main()
