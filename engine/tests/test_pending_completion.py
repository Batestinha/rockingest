"""No database: which accepted climbs fall short of rules 5 and are withheld."""
import unittest

from rockingest_engine.pending_completion import authorization, incomplete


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

    def test_a_source_without_a_recorded_actor_is_withdrawn_for_its_approver(self):
        class Rows:
            def __init__(self, row): self.row = row
            def fetchone(self): return self.row
        class Db:
            def __init__(self, actor): self.actor = actor
            def execute(self, sql, params):
                if 'FROM sources' in sql:
                    return Rows({'actor_id': self.actor})
                return Rows({'payload': {'approvals': [{'actorId': 'a1', 'kind': 'SYSTEM'}, {'actorId': 'a2', 'kind': 'HUMAN'}]}})
        head = {'revision_id': '00000000-0000-4000-8000-000000000001'}
        self.assertEqual(authorization(Db('owner-actor'), 's', head)['actorId'], 'owner-actor')
        self.assertEqual(authorization(Db(None), 's', head)['actorId'], 'a2')
        self.assertEqual(authorization(Db(None), 's', head), authorization(Db(None), 's', head), 'the seal check derives the same')

    def test_a_sector_without_placed_parking_or_approach_is_withheld(self):
        # Access belongs to the sector the climb names; Praia da Ursa went out with neither.
        payload = upsert(records=[segment(graphSha256='g', traceSha256='t')])
        payload['records'][0]['fields']['climb']['sectorId'] = 'sector'
        sector = {'id': 'sector', 'fields': {'kind': 'SECTOR', 'container': {'access': {'complete': False,
                  'missing': ['parking', 'parking_connection', 'sector_border'], 'parkingIds': [], 'approachIds': ['a']}}}}
        payload['records'].append(sector)
        self.assertEqual(incomplete(payload), ['sector_access_incomplete:parking'])
        sector['fields']['container']['access'].update(complete=True, missing=[])
        self.assertEqual(incomplete(payload), [])

    def test_referenced_context_and_withdrawals_are_not_judged(self):
        reference = {'id': 's', 'referenceRevision': 3, 'fields': {'kind': 'PATH_SEGMENT'}}
        self.assertEqual(incomplete(upsert(records=[reference])), [])
        self.assertEqual(incomplete({'operation': 'WITHDRAW'}), [])
