"""A version's shared sector questions are read once per SHARED_SECONDS, not on every dispatch attempt (16i, 2026-11-21).

climb_work_order.preparation computed them in its own statement: 683 ms and 5.35 GB of buffer reads per call on Cabo da
Roca, ~30 calls a minute (159 GB/min of reads on climb_requirements). They only order the preparation window."""
import unittest

from rockingest_engine import climb_work_order as order

V1, V2 = '11111111-1111-4111-8111-111111111111', '22222222-2222-4222-8222-222222222222'
SHARED = '33333333-3333-4333-8333-333333333333'


class Db:
    def __init__(self):
        self.shared_reads, self.windows = [], []

    def execute(self, sql, params=None):
        if 'WITH shared AS MATERIALIZED' in sql:
            self.windows.append((sql, params))
            rows = []
        elif 'FROM climb_requirements cr' in sql:
            self.shared_reads.append(params[0])
            rows = [{'id': SHARED, 'access': 1, 'climbs': 7}]
        else:
            raise AssertionError('unexpected query: ' + sql[:80])
        return type('Result', (), {'fetchall': lambda _s: rows, 'fetchone': lambda _s: rows[0] if rows else None})()


class SharedQuestionsAreReadOncePerWindow(unittest.TestCase):
    def setUp(self):
        order._shared.clear()
        self.addCleanup(order._shared.clear)

    def test_one_read_per_version_per_window(self):
        db = Db()
        clock = iter([0.0, 30.0, 31.0, order.SHARED_SECONDS + 1]).__next__
        self.assertEqual(order.shared_questions(db, V1, clock=clock), {SHARED: (1, 7)})
        order.shared_questions(db, V1, clock=clock)
        order.shared_questions(db, V2, clock=clock)
        self.assertEqual(db.shared_reads, [V1, V2], 'reused within the window; another version reads its own')
        order.shared_questions(db, V1, clock=clock)
        self.assertEqual(db.shared_reads, [V1, V2, V1], 'read again once the window passed')

    def test_preparation_ranks_with_the_cached_set_and_never_reads_requirements_itself(self):
        db = Db()
        first = {'id': 'u', 'kind': 'climb_assess', 'version_id': V1}
        self.assertIsNone(order.preparation(db, first, ['climb_assess']))
        self.assertIsNone(order.preparation(db, first, ['climb_assess']))
        self.assertEqual(db.shared_reads, [V1], 'two dispatch attempts, one read')
        sql, params = db.windows[0]
        self.assertNotIn("cr.kind IN ('omission:approach','omission:location')", sql, 'the shared set is passed in, not read')
        self.assertEqual(params, {'ids': [SHARED], 'access': [1], 'climbs': [7],
                                  'version': V1, 'kinds': ['climb_assess']})
        self.assertEqual(sql.count('version_id=%(version)s::uuid'), 4,
                         'units, inventory and both dependency sets share the same fixed version')

    def test_non_climb_work_is_returned_untouched(self):
        first = {'id': 'u', 'kind': 'extract', 'version_id': V1}
        self.assertIs(order.preparation(Db(), first, ['extract']), first)


if __name__ == '__main__':
    unittest.main()
