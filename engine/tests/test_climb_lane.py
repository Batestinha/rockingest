"""A version's climb lane holds up to SEATS climb units in flight when its climb backlog is large (19b, 2026-11-22).

Cabo da Roca: 3,595 open climb_assess units, one extract-lane unit in flight per version and ~40-45 min of queue wait
at priority 9, so ~1-2 calls an hour and none started after 02:33:46 (sidecar-e7 approved SEATS 3 over BACKLOG 200).
"""
import inspect
import unittest

from rockingest_engine import climb_lane, db as engine_db


class Db:
    def __init__(self, open_units):
        self.open_units, self.reads = open_units, 0

    def execute(self, sql, params=None):
        self.reads += 1
        me = self
        assert "left(kind,6)='climb_'" in sql and 'LIMIT %s' in sql, sql
        limit = params[-1]

        class R:
            def fetchone(self):
                return {'n': min(me.open_units, limit)}
        return R()


class Seats(unittest.TestCase):
    def test_a_large_climb_backlog_gets_three_seats_a_small_one_keeps_one(self):
        self.assertEqual(climb_lane.seats(201), 3)
        self.assertEqual(climb_lane.seats(200), 1)
        self.assertEqual(climb_lane.seats(0), 1)

    def test_an_idle_lane_always_has_room_and_reads_nothing(self):
        db = Db(0)
        self.assertTrue(climb_lane.room(db, 'v-idle', 0))
        self.assertEqual(db.reads, 0)

    def test_cabos_backlog_fills_three_seats_then_waits(self):
        climb_lane._backlog.clear()
        db = Db(3595)
        self.assertTrue(climb_lane.room(db, 'v-cabo', 1, clock=lambda: 0))
        self.assertTrue(climb_lane.room(db, 'v-cabo', 2, clock=lambda: 1))
        self.assertFalse(climb_lane.room(db, 'v-cabo', 3, clock=lambda: 2))
        self.assertEqual(db.reads, 1, 'the backlog is cached per version')

    def test_a_small_backlog_keeps_one_unit_in_flight(self):
        climb_lane._backlog.clear()
        self.assertFalse(climb_lane.room(Db(120), 'v-small', 1, clock=lambda: 0))

    def test_the_count_is_bounded_and_refreshed(self):
        climb_lane._backlog.clear()
        db = Db(10_000)
        self.assertEqual(climb_lane.backlog(db, 'v', clock=lambda: 0), climb_lane.BACKLOG + 1)
        climb_lane.backlog(db, 'v', clock=lambda: climb_lane.CACHE_SECONDS + 1)
        self.assertEqual(db.reads, 2)


class TheDispatcherUsesIt(unittest.TestCase):
    SOURCE = inspect.getsource(engine_db._dispatch_units)

    def test_other_work_in_flight_still_has_the_lane_to_itself(self):
        self.assertIn("if busy['others'] or queue != 'extract' or not room(db, version_id, busy['climbs']):", self.SOURCE)

    def test_an_extra_seat_admits_climb_work_only_and_is_audited(self):
        self.assertIn("kinds = [k for k in kinds if k.startswith('climb_')]", self.SOURCE)
        self.assertIn('record_seat(db, row, extra_seat)', self.SOURCE)
        self.assertEqual(climb_lane.SEAT, 'rocksuite.climb_lane_seat')

    def test_priorities_are_unchanged(self):
        self.assertIn('priority=extract_priority(db, row)', self.SOURCE)


if __name__ == '__main__':
    unittest.main()
