"""Climb maintenance steps: the retraction read gets 120 s, and a step failing three passes in a row says so (train 18).

2026-11-21: the retraction candidates timed out at the connection's 30 s at 17:54 and 21:04, both restart waves, and no
count or alert said a duty had stopped running."""
import contextlib
import unittest
from unittest.mock import patch

from rockingest_engine import climb_work


class FakeDb:
    def __init__(self):
        self.sql = []

    @contextlib.contextmanager
    def transaction(self):
        yield

    def execute(self, sql, params=None):
        self.sql.append((sql, params))
        return type('R', (), {'fetchone': lambda _s: {'t': '30s'}})()


class Guarded(unittest.TestCase):
    def setUp(self):
        climb_work._failures.clear()
        self.addCleanup(climb_work._failures.clear)

    def test_a_step_runs_with_its_own_timeout_and_the_pass_gets_its_own_back(self):
        db = FakeDb()
        climb_work.guarded(db, 'retraction', lambda d: None, timeout_seconds=120)
        sets = [params for sql, params in db.sql if 'set_config' in sql]
        self.assertEqual(sets, [('120s',), ('30s',)])

    def test_three_failures_in_a_row_log_and_audit_once_and_a_success_resets(self):
        def fail(_db):
            raise RuntimeError('canceling statement due to statement timeout')
        with patch('rockingest_engine.db.audit') as audited:
            for _ in range(4):
                climb_work.guarded(FakeDb(), 'retraction', fail)
            self.assertEqual(audited.call_count, 1, 'once per streak, at the third')
            self.assertEqual(audited.call_args[0][2], climb_work.FAILING)
            climb_work.guarded(FakeDb(), 'retraction', lambda d: None)
            self.assertNotIn('retraction', climb_work._failures)
            for _ in range(3):
                climb_work.guarded(FakeDb(), 'retraction', fail)
            self.assertEqual(audited.call_count, 2, 'a new streak alerts again')

    def test_the_retraction_step_is_given_120_seconds(self):
        import inspect
        self.assertIn("guarded(db, 'retraction', retract_held_values, timeout_seconds=RETRACTION_TIMEOUT_SECONDS)",
                      inspect.getsource(climb_work.maintain))
        self.assertEqual(climb_work.RETRACTION_TIMEOUT_SECONDS, 120)


if __name__ == '__main__':
    unittest.main()
