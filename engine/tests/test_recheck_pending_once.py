"""A recheck that finds the same work still in progress is recorded once, not on every poll (b9, 2026-11-20).

Since train 18 the pending state is its code and the shape of its findings (climb_recovery.pending_key: the sorted element
and page ids), not the model's wording, which differs per claim (Forca na Verga: 15 audits in 16 min, 2026-11-21)."""
import unittest
from unittest.mock import patch

from rockingest_engine import climb_recovery


class FakeDb:
    """Holds the audit rows climb_recovery.recheck writes and answers its one lookup."""
    def __init__(self):
        self.rows = []

    def execute(self, sql, params=()):
        db = self

        class Result:
            def fetchone(self):
                if 'FROM audit' in sql:
                    identifier, code, key = params
                    return next(({'?': 1} for r in db.rows if (r['resource'], r['code'], r['key']) == (identifier, code, key)), None)
                return None
        return Result()


class RecheckPendingOnceTests(unittest.TestCase):
    def recheck(self, db, request_id, reason="identify this climb's physical rock", code='recheck_work_in_progress'):
        def audit(db_, actor, action, resource, details):
            self.assertEqual(action, 'rocksuite.recheck_pending')
            db.rows.append({'resource': resource, 'code': details['code'], 'key': details['key'], 'reason': details['reason'],
                            'requestId': details['requestId']})
        with patch('rockingest_engine.interpretation.request_claim_recheck', side_effect=ValueError(code)), \
                patch.object(climb_recovery, 'audit', side_effect=audit):
            return climb_recovery.recheck(db, 'unit-1', ['claim:a'], reason, request_id)

    def test_the_same_pending_state_polled_under_new_request_ids_is_recorded_once(self):
        db = FakeDb()
        for request_id in ('r1', 'r2', 'r3', 'r4'):
            self.assertIsNone(self.recheck(db, request_id))
        self.assertEqual([r['requestId'] for r in db.rows], ['r1'])

    def test_a_different_findings_shape_or_code_is_its_own_state_but_new_wording_is_not(self):
        rock = 'Identify the rock: [{"element": "rock", "pageIds": ["p2", "p1"]}]'
        db = FakeDb()
        self.recheck(db, 'r1', reason=rock)
        self.recheck(db, 'r2', reason='Name the physical boulder this climb is on: [{"element": "rock", "pageIds": ["p1", "p2"]}]')
        self.recheck(db, 'r3', reason='Locate it: [{"element": "location", "pageIds": ["p1"]}]')
        self.recheck(db, 'r4', reason=rock, code='recheck_requires_interpretation')
        self.recheck(db, 'r5', reason=rock)
        self.assertEqual([r['requestId'] for r in db.rows], ['r1', 'r3', 'r4'],
                         'reworded r2 and repeated r5 are the same state; a new element or a new code is not')

    def test_other_errors_still_raise(self):
        with patch('rockingest_engine.interpretation.request_claim_recheck', side_effect=ValueError('something_else')):
            with self.assertRaises(ValueError):
                climb_recovery.recheck(FakeDb(), 'unit-1', ['claim:a'], 'x', 'r1')


if __name__ == '__main__':
    unittest.main()
