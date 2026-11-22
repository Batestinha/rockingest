"""The climb lane's aged share (19g, 2026-11-22): an old climb-holding question gets its turn, within its caps."""
import inspect
import unittest
from datetime import datetime, timedelta, timezone

from rockingest_engine import climb_aged


class _Db:
    """Units of several versions; the pick audit kept in memory as the caps read it."""
    def __init__(self, aged):
        self.aged = aged            # {version: [unit dicts], oldest first, only climb-holding aged ones}
        self.picks = []             # [(version, unit id)]
        self.candidate_reads = 0

    def execute(self, sql, params=()):
        db = self

        class R:
            def __init__(self, one): self.one = one
            def fetchone(self): return self.one
        if 'FROM audit' in sql:
            version = params[0]
            return R({'n': len(db.picks), 'mine': sum(1 for v, _ in db.picks if v == version)})
        if sql.lstrip().startswith('SELECT u.id FROM units u'):
            db.candidate_reads += 1
            version = params[0]
            left = [u for u in db.aged.get(version, []) if (version, u['id']) not in db.picks]
            return R({'id': left[0]['id']} if left else None)
        if sql.lstrip().startswith('SELECT * FROM units WHERE id='):
            unit = next(u for us in db.aged.values() for u in us if u['id'] == params[0])
            return R(unit)
        raise AssertionError('unexpected query: ' + sql[:80])


def unit(identifier, version, hours):
    return {'id': identifier, 'version_id': version, 'kind': 'climb_assess',
            'eligible_at': datetime.now(timezone.utc) - timedelta(hours=hours)}


class TheAgedShare(unittest.TestCase):
    def setUp(self):
        climb_aged._empty.clear()

    tearDown = setUp

    def steady(self, db, versions, rounds):
        """`rounds` scheduling passes over every version, as the extract lane makes them; each pick is recorded."""
        got = []
        for _ in range(rounds):
            for v in versions:
                row = climb_aged.pick(db, v, ['climb_assess', 'climb_verify_absence'], clock=lambda: 0.0)
                if row:
                    db.picks.append((v, row['id']))
                    got.append(row['id'])
        return got

    def test_the_oldest_climb_holding_question_is_picked_and_each_source_gets_one_an_hour(self):
        db = _Db({'penha': [unit('p-oldest', 'penha', 70), unit('p2', 'penha', 40)], 'serra': [unit('s1', 'serra', 30)]})
        got = self.steady(db, ['penha', 'serra'], rounds=5)
        self.assertEqual(got, ['p-oldest', 's1'], 'one per source in the hour, the oldest first')

    def test_at_most_six_an_hour_in_all(self):
        versions = ['v%d' % i for i in range(10)]
        db = _Db({v: [unit(v + '-a', v, 20)] for v in versions})
        got = self.steady(db, versions, rounds=3)
        self.assertEqual(len(got), climb_aged.PER_HOUR)
        self.assertEqual((climb_aged.PER_HOUR, climb_aged.PER_SOURCE_HOUR, climb_aged.AGED_SECONDS), (6, 1, 12 * 3600))

    def test_a_version_with_nothing_aged_is_not_read_again_for_a_while(self):
        db = _Db({})
        self.assertIsNone(climb_aged.pick(db, 'cabo', ['climb_assess'], clock=lambda: 0.0))
        self.assertIsNone(climb_aged.pick(db, 'cabo', ['climb_assess'], clock=lambda: 10.0))
        self.assertEqual(db.candidate_reads, 1)
        self.assertIsNone(climb_aged.pick(db, 'cabo', ['climb_assess'], clock=lambda: climb_aged.EMPTY_SECONDS + 1.0))
        self.assertEqual(db.candidate_reads, 2)

    def test_no_kind_it_shares_means_no_pick_and_no_read(self):
        db = _Db({'cabo': [unit('c1', 'cabo', 30)]})
        self.assertIsNone(climb_aged.pick(db, 'cabo', ['climb_verify_absence', 'climb_topo_verify'], clock=lambda: 0.0))
        self.assertEqual(db.candidate_reads, 0)

    def test_only_a_question_a_live_climb_waits_on_is_a_candidate(self):
        source = inspect.getsource(climb_aged.pick)
        self.assertIn('r.work_ids @> ARRAY[u.id]', source)
        self.assertIn("cw.state NOT IN ('imported','withdrawn','superseded')", source)
        self.assertIn("NOT (r.state IN ('verified','absent') AND r.receipt IS NOT NULL)", source)
        self.assertIn('d.blocking', source)
        self.assertIn('ORDER BY u.eligible_at, u.ordinal LIMIT 1', source)
        self.assertNotIn('climb_verify_absence', climb_aged.KINDS)

    def test_the_extract_lane_takes_it_only_where_no_source_prerequisite_ranks_first(self):
        from rockingest_engine import db as engine_db
        source = inspect.getsource(engine_db._dispatch_units)
        self.assertIn("if queue == 'extract' and climb_kinds and (row is None or row.get('dispatch_rank', 5) == 5):", source)
        self.assertIn('row=row if aged else preparation(db,row,kinds)', source)
        self.assertIn('climb_aged.record(db, row)', source)
        self.assertLess(source.index('climb_aged.record(db, row)'), source.index('if extra_seat:\n                from .climb_lane import record'))


if __name__ == '__main__':
    unittest.main()
