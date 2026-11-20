"""Scheduling never stops at a row bound (2026-11-20 14:46: 115,711 dependency rows raised
climb_scheduling_requirement_bound in every dispatch pass; no interpretation was admitted)."""
import inspect
import unittest
from unittest.mock import patch

from rockingest_engine import climb_work


class FakeDb:
    def __init__(self, jobs):
        self.jobs, self.seen = jobs, []

    def execute(self, sql, params=None):
        self.seen.append(sql)
        rows = self.jobs if 'FROM climb_work w JOIN sources s' in sql and 'climb_dependencies' not in sql else []

        class R:
            def fetchall(self):
                return list(rows)
        return R()


def job(i):
    return {'id': f'00000000-0000-0000-0000-{i:012d}', 'version_id': 'v', 'climb_id': f'c{i}', 'subject_id': f's{i}',
            'state': 'blocked', 'blocker': ['x'], 'neighbourhood': {}}


class SchedulingBoundTests(unittest.TestCase):
    def test_past_the_job_bound_a_pass_schedules_the_bounded_subset_and_says_so_once(self):
        climb_work._bounded_logged.clear()
        db = FakeDb([job(i) for i in range(4)])
        with patch.object(climb_work, 'JOB_BOUND', 3), self.assertLogs('rockingest_engine.climb_work', level='WARNING') as logged:
            rows = climb_work._scheduling_rows(db, ['v'])
            again = climb_work._scheduling_rows(db, ['v'])
        self.assertEqual((len(rows), len(again)), (3, 3))
        self.assertEqual(len(logged.records), 1, 'logged once per process')
        self.assertIn('LIMIT %s', db.seen[0])

    def test_dependencies_are_counted_in_sql_without_a_bound(self):
        for function in (climb_work._scheduling_rows, climb_work.eligible_units):
            source = inspect.getsource(function)
            self.assertNotIn("raise ValueError('climb_scheduling", source)
            self.assertNotIn('LIMIT 100001', source)
        self.assertIn('GROUP BY d.work_id', inspect.getsource(climb_work._scheduling_rows))
        self.assertIn('MATERIALIZED', inspect.getsource(climb_work.eligible_units))


if __name__ == '__main__':
    unittest.main()
