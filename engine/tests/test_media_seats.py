"""A source's photo lane holds up to 3 climb-holding photo checks or topo verifications while many of its photos hold climbs
(19g, 2026-11-22: 3,444 topo verifications waited, ~2,330 on ~300 photos holding ~1,470 climbs, one in flight per source)."""
import contextlib
import inspect
import unittest
from unittest.mock import patch

from rockingest_engine import db as engine_db, climb_work_order, media_seats


class TheSeats(unittest.TestCase):
    def test_a_large_climb_holding_backlog_gets_three_seats_a_small_one_keeps_one(self):
        self.assertEqual(media_seats.seats(media_seats.BACKLOG + 1), 3)
        self.assertEqual(media_seats.seats(media_seats.BACKLOG), 1)
        self.assertEqual(media_seats.seats(0), 1)
        self.assertEqual((media_seats.SEATS, media_seats.BACKLOG), (3, 50))

    def test_holding_units_count_only_photos_that_hold_a_climb(self):
        self.assertEqual(media_seats.holding_units({'a': (12, 40), 'b': (1, 11)}), 51)
        self.assertEqual(media_seats.holding_units({}), 0)


class TheOrderWithinASource(unittest.TestCase):
    def rows(self):
        return [{'id': 1, 'input': {'assetId': 'few'}}, {'id': 2, 'input': {'assetId': 'many'}},
                {'id': 3, 'input': {'assetId': None}}, {'id': 4, 'input': {'assetId': 'many'}}]

    def test_the_photo_holding_the_most_climbs_goes_first(self):
        picked = media_seats.prefer(self.rows(), {'few': (3, 5), 'many': (40, 9)})
        self.assertEqual([r['id'] for r in picked], [2, 4])

    def test_with_no_photo_holding_a_climb_every_candidate_stays(self):
        self.assertEqual([r['id'] for r in media_seats.prefer(self.rows(), {})], [1, 2, 3, 4])
        self.assertEqual([r['id'] for r in media_seats.prefer(self.rows(), {'other': (5, 1)})], [1, 2, 3, 4])

    def test_preparation_applies_it_before_choosing(self):
        source = inspect.getsource(climb_work_order.preparation)
        self.assertIn('def preparation(db, first, kinds, held=None):', source)
        self.assertLess(source.index('rows = prefer(rows, held)'), source.index('selected = choose(rows) or rows[0]'))


class _Result:
    def __init__(self, one=None):
        self.one = one

    def fetchone(self):
        return self.one


class _Db:
    """The queries _dispatch_media makes: the source's queued media count, its first eligible unit, the global tier-free
    count, and the dispatch write."""
    def __init__(self, busy):
        self.busy, self.writes = busy, []

    def transaction(self):
        return contextlib.nullcontext()

    def execute(self, sql, params=None):
        if 'count(*) AS n FROM units u JOIN dbos.workflow_status w' in sql and 'w.priority>' not in sql:
            return _Result({'n': self.busy})
        if 'w.priority>' in sql:
            return _Result({'n': 0})
        if sql.lstrip().startswith('SELECT id,attempt,kind,version_id,ordinal FROM units'):
            return _Result({'id': 'u1', 'attempt': 0, 'kind': 'climb_topo_verify', 'version_id': 'v', 'ordinal': 1})
        if "configuration->'mediaSeats'" in sql:
            return _Result({'m': None})
        if sql.lstrip().startswith('UPDATE units SET workflow_id'):
            self.writes.append(params)
            return _Result()
        raise AssertionError('unexpected query: ' + sql[:90])


class TheRuntimeWidth(unittest.TestCase):
    """19j: settings.configuration.mediaSeats narrows the width without a rebuild, within a minute."""
    def setUp(self):
        media_seats._limits.update(at=None, value=(media_seats.SEATS, media_seats.BACKLOG))

    tearDown = setUp

    class Settings:
        def __init__(self, value): self.value, self.reads = value, 0
        def transaction(self): return contextlib.nullcontext()
        def execute(self, sql, params=None):
            self.reads += 1
            value = self.value
            class R:
                def fetchone(self): return {'m': value}
            return R()

    def test_a_missing_key_keeps_the_defaults(self):
        self.assertEqual(media_seats.limits(self.Settings(None), clock=lambda: 0.0), (3, 50))

    def test_a_change_takes_effect_within_a_minute_and_is_clamped(self):
        db = self.Settings({'seats': 2, 'backlog': 80})
        self.assertEqual(media_seats.limits(db, clock=lambda: 0.0), (2, 80))
        db.value = {'seats': 1}
        self.assertEqual(media_seats.limits(db, clock=lambda: 30.0), (2, 80), 'kept for SETTINGS_SECONDS')
        self.assertEqual(media_seats.limits(db, clock=lambda: 61.0), (1, 50))
        db.value = {'seats': 9, 'backlog': 'x'}
        self.assertEqual(media_seats.limits(db, clock=lambda: 122.0), (3, 50), 'never wider than the approved 3')
        db.value = {'seats': 2, 'backlog': 10}
        self.assertEqual(media_seats.limits(db, clock=lambda: 183.0), (2, 50), 'a lower backlog never widens: clamped to 50')
        db.value = {'seats': 2, 'backlog': 70}
        self.assertEqual(media_seats.limits(db, clock=lambda: 244.0), (2, 70), 'a higher backlog narrows')
        self.assertEqual(db.reads, 5)

    def test_the_dispatch_uses_the_runtime_width(self):
        self.assertEqual(media_seats.seats(60, (2, 50)), 2)
        self.assertEqual(media_seats.seats(60, (3, 80)), 1)
        self.assertIn('media_seats.limits(db)', inspect.getsource(engine_db._dispatch_media))


class AFailedSettingsRead(unittest.TestCase):
    """On real Postgres: the read fails inside the caller's open transaction, the defaults stand and the caller's next
    statement still runs (no "current transaction is aborted")."""
    @classmethod
    def setUpClass(cls):
        import test_engine as fixtures
        fixtures.PersistenceTests.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        import test_engine as fixtures
        fixtures.PersistenceTests.tearDownClass.__func__(cls)

    def setUp(self):
        media_seats._limits.update(at=None, value=(media_seats.SEATS, media_seats.BACKLOG))

    tearDown = setUp

    def test_the_defaults_stand_and_the_transaction_goes_on(self):
        with engine_db.connect() as db:
            self.assertEqual(db.execute('SELECT 1 AS one').fetchone()['one'], 1)  # the caller's transaction is open
            with patch.object(media_seats, 'SETTINGS_SQL', 'SELECT configuration->>no_such_column AS m FROM settings WHERE id=1'):
                self.assertEqual(media_seats.limits(db, clock=lambda: 0.0), (3, 50))
            self.assertEqual(db.execute('SELECT 2 AS two').fetchone()['two'], 2, 'the next statement still runs')
            db.rollback()

    def test_a_real_setting_is_read_through_the_savepoint(self):
        with engine_db.connect() as db:
            db.execute("INSERT INTO settings(id,configuration) VALUES (1,'{}'::jsonb) ON CONFLICT (id) DO NOTHING")
            db.execute("UPDATE settings SET configuration=jsonb_set(coalesce(configuration,'{}'::jsonb),'{mediaSeats}',"
                       "'{\"seats\": 2, \"backlog\": 70}'::jsonb) WHERE id=1")
            self.assertEqual(media_seats.limits(db, clock=lambda: 0.0), (2, 70))
            self.assertEqual(db.execute('SELECT 3 AS three').fetchone()['three'], 3)
            db.rollback()


class TheDispatch(unittest.TestCase):
    """_dispatch_media under steady load: each call is one dispatch attempt with `busy` media units already queued."""
    def attempt(self, busy, held, priority=5):
        row = {'id': 'u1', 'attempt': 0, 'kind': 'climb_topo_verify', 'version_id': 'v', 'ordinal': 1, 'input': {'assetId': 'a'}}
        db, audits = _Db(busy), []
        with patch.object(media_seats, 'photos', return_value=held), \
                patch('rockingest_engine.climb_release.units', return_value=[]), \
                patch('rockingest_engine.climb_work_order.preparation', return_value=row), \
                patch('rockingest_engine.climb_work_order.record_admission'), \
                patch('rockingest_engine.inference_admission.dispatch_paused', return_value=False), \
                patch('rockingest_engine.source_inference_order.blocked', return_value=False), \
                patch('rockingest_engine.inference_lanes.media_priority', return_value=priority), \
                patch.object(engine_db, 'enqueue'), \
                patch.object(engine_db, 'audit', side_effect=lambda *a: audits.append(a)):
            dispatched = engine_db._dispatch_media(db, 'v', ['climb_topo_verify', 'climb_photo_check'])
        return dispatched, audits

    def test_a_big_backlog_source_fills_three_seats_and_no_more(self):
        big = {'a': (120, 60)}
        results = [self.attempt(busy, big) for busy in range(4)]
        self.assertEqual([bool(d) for d, _ in results], [True, True, True, False])
        self.assertEqual([len(a) for _, a in results], [0, 1, 1, 0], 'only extra seats are audited')
        self.assertEqual(results[1][1][0][2], media_seats.SEAT)
        self.assertEqual(results[2][1][0][4]['seat'], 3)
        self.assertEqual(results[2][1][0][4]['climbs'], 120)

    def test_a_small_backlog_source_keeps_one_seat(self):
        small = {'a': (4, 10)}
        self.assertTrue(self.attempt(0, small)[0])
        self.assertIsNone(self.attempt(1, small)[0])

    def test_an_extra_seat_never_takes_work_that_releases_no_climb(self):
        from rockingest_engine.inference_lanes import LAST_WAKING_TIER
        big = {'a': (120, 60)}
        self.assertIsNone(self.attempt(1, big, priority=LAST_WAKING_TIER + 1)[0])
        self.assertTrue(self.attempt(0, big, priority=LAST_WAKING_TIER + 1)[0], 'its own first seat as before')


if __name__ == '__main__':
    unittest.main()
