"""The location follow-through (19l; sidecar-e7's ruling, 2026-11-22): a PRESENT location answer whose recovery has
completed on the climb's OWN rock / sector reading, while the climb holds that reading's sketch point, is a verified
gap; never through an area or region, never before the recovery completed, never on another root."""
import datetime
import unittest
from unittest import mock

from rockingest_engine import location_follow_through as follow

SOURCE = 'ba738439-e504-4cb2-a8cd-e9e6832f952d'
POINT = {'type': 'Point', 'coordinates': [-9.4093777, 38.7701713]}


def record(rid, kind, parent, spatial=None, subject=None):
    return {'id': rid, 'fields': {'kind': kind, 'name': rid, 'parentId': parent,
                                  'spatial': spatial or {'point': None, 'precision': 'UNKNOWN', 'evidenceIds': []},
                                  'sources': [{'sourceId': SOURCE, 'subjectId': subject or 'subj-' + rid}]}}


def sketch(evidence=('a5ba0a63',), precision='SKETCH', point=POINT):
    return {'point': point, 'precision': precision, 'evidenceIds': list(evidence)}


def meca(climb_spatial=None, rock_spatial=None):
    """Fábrica de Titãs on Boulder B in sector Meca (b1068d1e), area Albarrasintra."""
    return {'id': 'df8dc826', 'records': [
        record('df8dc826', 'PROBLEM', 'f0fd9bc3', climb_spatial or sketch()),
        record('f0fd9bc3', 'BOULDER', 'b1068d1e', rock_spatial or sketch(), subject='98d485ba'),
        record('b1068d1e', 'SECTOR', '802a3356', sketch(('1308a280',), 'APPROXIMATE', {'type': 'Point', 'coordinates': [-9.4095, 38.7700]})),
        record('802a3356', 'AREA', '48a640f1'),
        record('48a640f1', 'REGION', None)]}


class TheOwner(unittest.TestCase):
    def test_the_climbs_own_rock_when_its_point_is_the_rocks_sketch(self):
        self.assertEqual(follow.owner(meca())['id'], 'f0fd9bc3')

    def test_never_when_the_point_is_already_approximate_or_precise(self):
        self.assertIsNone(follow.owner(meca(sketch(precision='APPROXIMATE'), sketch(precision='APPROXIMATE'))))

    def test_a_rock_position_with_other_evidence_is_not_the_climbs_source(self):
        self.assertIsNone(follow.owner(meca(sketch(('other',)))))

    def test_the_own_sector_when_the_point_is_the_sectors(self):
        sector_point = sketch(('sector-ev',), 'SKETCH', {'type': 'Point', 'coordinates': [1, 2]})
        candidate = meca(sector_point, sketch(('rock-ev',)))
        candidate['records'][2]['fields']['spatial'] = sector_point
        self.assertEqual(follow.owner(candidate)['id'], 'b1068d1e')

    def test_never_an_area_or_region(self):
        area_point = sketch(('area-ev',), 'SKETCH', {'type': 'Point', 'coordinates': [3, 4]})
        candidate = meca(area_point, sketch(('rock-ev',)))
        candidate['records'][2]['fields']['spatial'] = sketch(('sector-ev',))
        candidate['records'][3]['fields']['spatial'] = area_point
        self.assertIsNone(follow.owner(candidate))


class Db:
    """Answers the few key reads settle() makes: a unit's input (its root), a root's revision, the root's latest
    revision audit and whether anything on it is still open."""
    def __init__(self, roots_of, revisions, revised=None, open_units=()):
        self.roots_of, self.revisions, self.revised, self.open_units = roots_of, revisions, revised, set(open_units)

    def execute(self, sql, params=None):
        key = str(params[0]) if params else None
        if "action='interpretation.revision'" in sql:
            row = {'at': self.revised}
        elif 'receipt IS NULL AND (input' in sql:
            row = {'open': 1} if key in self.open_units else None
        elif 'SELECT input FROM units' in sql:
            row = {'input': {'interpretationId': self.roots_of.get(key)}}
        elif 'FROM interpretation_units' in sql:
            row = {'revision_id': self.revisions.get(key)}
        else:
            row = None
        return type('R', (), {'fetchone': lambda s: row, 'fetchall': lambda s: []})()


def AT(hour, minute):
    return datetime.datetime(2026, 11, 22, hour, minute, tzinfo=datetime.timezone.utc)


def unit(uid, done=True, ordinal=1):
    return {'id': uid, 'kind': 'review_interpretation', 'receipt': {'progress': {}} if done else None,
            'completed_at': datetime.datetime(2026, 11, 22, 10, 58, tzinfo=datetime.timezone.utc) if done else None,
            'ordinal': ordinal}


class Settle(unittest.TestCase):
    VERSION = {'id': '5297c4af', 'source_id': SOURCE}
    ANSWER = {'id': '06fc6077', 'receipt': {'assessments': [{'element': 'location', 'status': 'PRESENT', 'pageIds': ['p35']}]}}

    def run_settle(self, rechecks, roots=('a171f6ce',), roots_of=None, joined=(), revised=None, open_units=(),
                   assembled_at=AT(11, 30)):
        units = {u['id']: u for u in [*rechecks, *joined]}
        with mock.patch('rockingest_engine.recovery_stalls._roots', lambda db, v, subjects, pages: list(roots)), \
                mock.patch('rockingest_engine.recovery_stalls._answer_rechecks', lambda db, v, answers, memo: [u['id'] for u in rechecks]), \
                mock.patch('rockingest_engine.recovery_stalls._units', lambda db, ids: [units[str(i)] for i in ids if str(i) in units]):
            return follow.settle(Db(roots_of or {'3b563d0e': 'a171f6ce'}, {'a171f6ce': '85615128'}, revised, open_units),
                                 self.VERSION, meca(), {'id': 'c6d89151', 'work_ids': [u['id'] for u in joined]}, self.ANSWER,
                                 assembled_at=assembled_at)

    def test_meca_a_completed_recheck_on_the_rocks_reading_is_a_verified_gap(self):
        receipt = self.run_settle([unit('3b563d0e')])
        self.assertEqual(receipt['held'], {'id': 'f0fd9bc3', 'kind': 'BOULDER', 'name': 'f0fd9bc3', 'subjectIds': ['98d485ba']})
        self.assertEqual(receipt['reviews'][0]['workId'], '3b563d0e')
        self.assertEqual(receipt['reviews'][0]['revisionId'], '85615128')
        self.assertEqual((receipt['precision'], receipt['evidenceIds']), ('SKETCH', ['a5ba0a63']))
        entry = follow.entry(receipt)
        self.assertEqual(entry['id'], '3b563d0e')
        self.assertEqual(entry['receipt']['assessments'][0]['element'], 'location')
        self.assertIn('boulder', entry['receipt']['assessments'][0]['reason'])

    def test_a_joined_recovery_counts_as_well(self):
        self.assertIsNotNone(self.run_settle([], joined=[unit('3b563d0e')]))

    def test_never_while_the_recovery_is_open(self):
        self.assertIsNone(self.run_settle([unit('3b563d0e', done=False)]))

    def test_never_without_a_recovery(self):
        self.assertIsNone(self.run_settle([]))

    def test_never_a_recheck_on_another_reading(self):
        self.assertIsNone(self.run_settle([unit('3b563d0e')], roots_of={'3b563d0e': 'elsewhere'}))

    def test_never_when_no_reading_of_the_rock_holds_the_cited_pages(self):
        self.assertIsNone(self.run_settle([unit('3b563d0e')], roots=()))

    # sidecar-e7's guard: a candidate assembled before the held reading's new revision (Meca: review 10:20, identity
    # corrections, revision 85615128 at 10:53) still carries the old sketch point.
    def test_never_on_a_candidate_assembled_before_the_roots_latest_revision(self):
        self.assertIsNone(self.run_settle([unit('3b563d0e')], revised=AT(11, 40)))
        self.assertIsNotNone(self.run_settle([unit('3b563d0e')], revised=AT(10, 53)), 'the re-assembled candidate settles')

    def test_never_while_anything_on_the_root_is_still_open(self):
        self.assertIsNone(self.run_settle([unit('3b563d0e')], open_units=('a171f6ce',)))

    def test_never_on_a_candidate_assembled_before_a_counted_review_completed(self):
        self.assertIsNone(self.run_settle([unit('3b563d0e')], assembled_at=AT(10, 30)))


class OneOpenRecheckPerRoot(unittest.TestCase):
    def test_a_second_location_question_joins_the_open_recheck(self):
        audits = [{'details': {'workId': 'w-open', 'requestId': 'r' * 36}}]
        rows = {'w-open': {'open': True}, 'r' * 36: {'kind': 'climb_assess', 'elements': ['location']}}

        class FakeDb:
            def execute(self, sql, params=None):
                if 'FROM audit' in sql:
                    return type('R', (), {'fetchall': lambda s: audits})()
                return type('R', (), {'fetchone': lambda s: rows.get(str(params[0]))})()
        self.assertEqual(follow.open_location_recheck(FakeDb(), 'root'), 'w-open')
        rows['w-open'] = {'open': False}
        self.assertIsNone(follow.open_location_recheck(FakeDb(), 'root'), 'a completed one is the follow-through, not a join')
        rows['w-open'] = {'open': True}
        rows['r' * 36] = {'kind': 'climb_assess', 'elements': ['line']}
        self.assertIsNone(follow.open_location_recheck(FakeDb(), 'root'), 'only a location question')


class AssemblySeal(unittest.TestCase):
    def test_reuses_exact_verified_location_proof_without_writing_at_seal(self):
        from contextlib import ExitStack
        from rockingest_engine import (climb_approach_routing, climb_assembly, climb_assessment,
            climb_omission_evidence, climb_preparation, climb_proposals, climb_requirements,
            climb_work, original_signals)
        from rockingest_engine.fact_revisions import wire_digest

        version = {**Settle.VERSION, 'capture_closed': True, 'sha256': 'source-hash'}
        candidate = {**meca(), 'missing': ['location'], 'dependencies': [],
                     'evidenceRevisionIds': [], 'mediaSha256': wire_digest([])}
        question = {'elements': ['location'], 'subjectIds': ['rock-subject'], 'pages': ['p35']}
        receipt = {'policy': follow.POLICY, 'held': {'id': 'rock', 'kind': 'BOULDER', 'name': 'Rock'},
                   'precision': 'SKETCH', 'reviews': [{'workId': 'completed-review'}]}
        requirements = {}
        row = {}
        assembled = {'state': 'ready', 'candidate': candidate, 'dependency_sha256': 'dependency-hash'}
        db = mock.Mock()
        phase = 'plan'

        def execute(sql, params=()):
            result = mock.Mock()
            result.fetchone.return_value = None
            if sql.startswith('INSERT INTO climb_requirements') and phase == 'plan':
                req_id, _, _, _, fingerprint, _, _ = params
                requirements[req_id] = {'id': req_id, 'state': 'verified', 'receipt': receipt,
                                        'input_sha256': fingerprint}
            elif sql.startswith('UPDATE climb_requirements') and phase == 'plan':
                pass
            elif 'FROM climb_requirements WHERE id=%s' in sql:
                result.fetchone.return_value = requirements.get(params[0])
            elif 'FROM climb_requirements WHERE id=ANY' in sql:
                result.fetchall.return_value = [requirements[i] for i in params[0]]
            elif 'FROM climb_outbox' in sql:
                result.fetchone.return_value = row
            elif 'FROM climb_assemblies' in sql:
                result.fetchone.return_value = assembled
            elif 'FROM versions' in sql:
                result.fetchone.return_value = version
            elif 'FROM units' not in sql and 'FROM climb_withdrawal_requests' not in sql:
                self.fail(sql)
            return result

        db.execute.side_effect = execute
        with ExitStack() as patches:
            for module, overrides in (
                (climb_omission_evidence, {'questions': [question], 'manifest': ['p35'],
                    'batches': [['p35']], 'evidence': ([{'id': 'p35'}], [])}),
                (climb_work, {'outline_structure': None, 'media': ([], [])}),
                (original_signals, {'absence_blockers': [], 'unreadable_note': '', 'unattributed_note': ''}),
                (climb_assessment, {'add_unit': 'assessment'}),
                (climb_preparation, {'reopen_superseded': None}),
                (climb_assembly, {'snapshot': {}, 'compiler': None, 'source_rebuild_held': False,
                    'processing_gate': True, 'inventory_current': True, 'bound_rows': []}),
                (climb_proposals, {'review_held': False}),
                (climb_approach_routing, {'verify_receipts': None}),
            ):
                for name, value in overrides.items():
                    patches.enter_context(mock.patch.object(module, name, return_value=value))

            omissions = climb_assessment.omissions(db, version, candidate, 'assembly')
            self.assertEqual(omissions[0]['assessmentId'], 'completed-review')
            candidate['requirementProofs'] = climb_requirements.proofs(db, requirements)
            payload = {'operation': 'UPSERT', 'approvals': [],
                       'records': [{'fields': {'climb': {'omissions': omissions}}}]}
            digest = wire_digest(payload)
            row.update(id='outbox', state='pending', source_id=SOURCE, version_id=version['id'],
                       assembly_id='assembly', payload=payload, payload_sha256=digest)
            request = {'schemaVersion': 1, 'contract': 'rocksuite.climb-seal.request.v1',
                       'idempotencyKey': 'outbox', 'payloadSha256': digest}
            phase = 'seal'
            self.assertEqual(climb_assembly.proof(db, request, recent=False)['payloadSha256'], digest)

            # A different question snapshot must not retrieve the old answer.
            question['subjectIds'] = ['changed-subject']
            with self.assertRaises(climb_assembly.EvidenceChanged) as error:
                climb_assembly.proof(db, request, recent=False)
            self.assertEqual(error.exception.check, 'omissions')


if __name__ == '__main__':
    unittest.main()
