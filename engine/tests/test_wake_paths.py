"""A stale question superseded unasked wakes no climb; every wake path is counted hourly (16i, 2026-11-21).

Cabo da Roca: 22,868 climb_assess units superseded under stale-omission-questions-v1 in 24 h, none asked, each waking the
climbs around it; 807 of its 1,422 climbs past generation 50."""
import unittest
from unittest.mock import patch

from rockingest_engine import climb_work as work

STALE = {'policy': work.STALE_SUPERSEDE_POLICY, 'superseded': True,
         'reason': 'No current climb requirement lists this question; a climb asking it again reopens it.'}


class Db:
    def __init__(self, receipt, kind='climb_assess', bumped=3):
        self.receipt, self.kind, self.bumped, self.updates, self.events = receipt, kind, bumped, 0, 0

    def execute(self, sql, params=None):
        db = self
        if sql.startswith('SELECT input,receipt,kind FROM units'):
            rows = [{'input': {'subjectIds': ['s1']}, 'receipt': db.receipt, 'kind': db.kind}]
        elif 'INSERT INTO climb_work_events' in sql:
            db.events += 1
            rows = [{'event_key': 'k'}]
        elif 'UPDATE climb_work w SET generation=generation+1' in sql:
            db.updates += 1
            rows = []
        else:
            raise AssertionError('unexpected query: ' + sql[:80])
        return type('Result', (), {'rowcount': db.bumped, 'fetchone': lambda _s: rows[0] if rows else None,
                                   'fetchall': lambda _s: rows})()


class WakePaths(unittest.TestCase):
    def setUp(self):
        work._wakes.update(since=None, counts={})
        self.addCleanup(work._wakes.update, since=None, counts={})

    def test_a_stale_question_superseded_unasked_wakes_nobody(self):
        db = Db(STALE)
        work.changed(db, 'v', unit_id='u')
        self.assertEqual((db.updates, db.events), (0, 0), 'no bump and no event row')
        self.assertEqual(work._wakes['counts'].get('events:supersede_skipped'), 1)

    def test_a_real_completion_still_wakes_and_is_counted_by_its_kind(self):
        db = Db({'assessments': [{'verdict': 'present'}], 'evidenceSha256': 'e'})
        work.changed(db, 'v', unit_id='u')
        self.assertEqual(db.updates, 1)
        self.assertEqual(work._wakes['counts']['unit:climb_assess'], 3)
        review = Db({'revisionId': 'r'}, kind='review_interpretation', bumped=52)
        work.changed(review, 'v', unit_id='u2')
        self.assertEqual(work._wakes['counts']['unit:review_interpretation'], 52, 'root progress counted as its own path')
        self.assertFalse(work.no_evidence_supersede({'superseded': True, 'policy': 'another-policy'}), 'only the stale-question supersede')

    def test_counts_are_written_once_an_hour_then_restart(self):
        written = []
        with patch('rockingest_engine.db.audit', side_effect=lambda db, actor, action, resource, details: written.append((action, details))):
            clock = iter([0.0, 10.0, work.WAKE_COUNT_SECONDS + 1, work.WAKE_COUNT_SECONDS + 2]).__next__
            work.count_wake(None, 'region', 40, clock=clock)
            work.count_wake(None, 'unit:climb_assess', 3, clock=clock)
            self.assertEqual(written, [])
            work.count_wake(None, 'region', 2, clock=clock)
            self.assertEqual(len(written), 1)
            action, details = written[0]
            self.assertEqual(action, work.WAKE_COUNT_ACTION)
            self.assertEqual(details['counts']['region'], 42)
            self.assertEqual(details['counts']['events:region'], 2)
            work.count_wake(None, 'region', 1, clock=clock)
            self.assertEqual(work._wakes['counts'], {'region': 1, 'events:region': 1}, 'a new hour')

    def test_a_count_never_breaks_the_wake(self):
        with patch('rockingest_engine.db.audit', side_effect=RuntimeError('boom')):
            work._wakes.update(since=-10_000.0, counts={})
            work.count_wake(None, 'region', 1, clock=lambda: 0.0)


if __name__ == '__main__':
    unittest.main()
