"""No database: which accepted climbs fall short of rules 5 and are withheld."""
import unittest

from rockingest_engine.pending_completion import incomplete


def upsert(climb=None, records=(), rules=5):
    return {'operation': 'UPSERT', 'assembly': {'rulesVersion': rules},
            'records': [{'id': 'c', 'fields': {'kind': 'PROBLEM', 'climb': {'ownership': 'ROCK', **(climb or {})}}}, *records]}


def segment(**comparison):
    return {'id': 's', 'fields': {'kind': 'PATH_SEGMENT', 'traceComparisons': [comparison] if comparison else []}}


class PendingCompletionTests(unittest.TestCase):
    def test_a_complete_rules_5_climb_stays(self):
        self.assertEqual(incomplete(upsert(records=[segment(graphSha256='g', traceSha256='t')])), [])

    def test_pending_work_rock_unknown_and_old_rules_are_withheld(self):
        reasons = incomplete(upsert({'processing': [{'element': 'access'}, {'element': 'source_review'}], 'ownership': 'SECTOR'}, rules=4))
        self.assertIn('processing:access,source_review', reasons)
        self.assertIn('rock_unestablished', reasons)
        self.assertIn('rules_4', reasons)

    def test_an_uncompared_approach_segment_is_withheld(self):
        self.assertEqual(incomplete(upsert(records=[segment()])), ['approach_uncompared:s'])
        self.assertEqual(incomplete(upsert(records=[segment(graphSha256=None, traceSha256='t')])), ['approach_uncompared:s'])

    def test_referenced_context_and_withdrawals_are_not_judged(self):
        reference = {'id': 's', 'referenceRevision': 3, 'fields': {'kind': 'PATH_SEGMENT'}}
        self.assertEqual(incomplete(upsert(records=[reference])), [])
        self.assertEqual(incomplete({'operation': 'WITHDRAW'}), [])
