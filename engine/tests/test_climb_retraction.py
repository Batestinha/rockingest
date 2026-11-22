"""A delivered climb still carrying a held value is re-delivered as exactly that revision minus the value, whatever its
new candidate waits for (Cabo da Roca, 2026-11-21: 17 blocked climbs kept bolt-condition cells as gearNotes)."""
import copy
import inspect
import unittest

from rockingest_engine import climb_assembly, climb_retraction as retraction, climb_work
from rockingest_engine.climb_assembly import stable_id, wire_digest


def record(identifier, kind, revision, **fields):
    return {'id': identifier, 'revision': revision, 'aliases': [], 'replaces': [], 'evidenceIds': [],
            'fields': {'kind': kind, 'name': identifier, **fields}}


def delivered(gear='Good', description='A fine slab.', grade='6a', area_revision=2):
    climb = record('climb', 'ROUTE', 3, grade={'system': 'UNSPECIFIED', 'value': grade}, description=description,
                   roped={'gearNotes': gear, 'boltCount': None, 'schemaVersion': 1}, sources=[{'subjectId': 's1'}])
    return {'schemaVersion': 2, 'contract': 'c', 'idempotencyKey': 'k4', 'sourceId': 'src', 'sourceDocumentId': 'v1',
            'sourceSha256': 'h', 'climbId': 'climb', 'revision': 4, 'revisionId': 'r4', 'previousRevisionId': 'r3',
            'operation': 'UPSERT', 'records': [climb, record('area', 'AREA', area_revision)], 'approvals': [],
            'sources': [{'sourceDocumentId': 'v1', 'sha256': 'h'}], 'releaseContextIds': [],
            'retireLegacyContext': [], 'assembly': {'id': 'a4', 'recipe': 'x', 'rulesVersion': 6, 'dependencySha256': 'd',
                                                    'completedAt': 't', 'assessmentIds': []}}


HEAD = {'climb_id': 'climb', 'operation': 'UPSERT', 'revision': 4, 'revision_id': 'r4', 'context_ids': ['area']}


def revisions(base):
    return {r['id']: {'revision': r['revision'], 'accepted_revision': r['revision'],
                      'content_sha256': wire_digest({k: v for k, v in r.items() if k != 'revision'})}
            for r in base['records']}


def build(base, held, *, revs=None, newer=None, head=HEAD):
    return retraction.build(base, head, held, revs if revs is not None else revisions(base), newer=newer,
                            next_revision=lambda record_id, hashed: 4, stable_id=stable_id, wire_digest=wire_digest)


def climb_of(payload):
    return next(r for r in payload['records'] if r['id'] == payload['climbId'])


class OnlyWholeHeldValuesGo(unittest.TestCase):
    def test_a_line_a_paragraph_and_nothing_else(self):
        fields = {'roped': {'gearNotes': 'Friends.\nGood'}, 'description': 'A slab.\n\nHazards: Bad\n\nHistory: 1998'}
        out, removed = retraction.retract(fields, [('protection', 'Good'), ('hazard', 'Bad')])
        self.assertEqual(out['roped']['gearNotes'], 'Friends.')
        self.assertEqual(out['description'], 'A slab.\n\nHistory: 1998')
        self.assertEqual([r['path'] for r in removed], ['roped.gearNotes', 'description'])
        self.assertTrue(retraction.only_removals(fields, out))

    def test_the_longer_value_goes_first(self):
        # b9558444 "Subida e destrepe sem top": held "No" and "No bolts", delivered "No bolts".
        out, removed = retraction.retract({'roped': {'gearNotes': 'No bolts'}}, [('protection', 'No'), ('protection', 'No bolts')])
        self.assertEqual((out['roped']['gearNotes'], [r['value'] for r in removed]), ('', ['No bolts']))

    def test_a_held_value_merged_into_a_longer_line_is_never_cut_out(self):
        self.assertIsNone(retraction.retract({'roped': {'gearNotes': 'Bolts Good, bring friends'}}, [('protection', 'Good')]))
        out, removed = retraction.retract({'roped': {'gearNotes': 'Nothing fixed.'}}, [('protection', 'No')])
        self.assertEqual((out['roped']['gearNotes'], removed), ('Nothing fixed.', []), 'a word, not a substring')

    def test_any_other_change_is_not_a_removal(self):
        before = {'roped': {'gearNotes': 'Good'}, 'grade': {'value': '6a'}}
        self.assertFalse(retraction.only_removals(before, {'roped': {'gearNotes': ''}, 'grade': {'value': '6b'}}))
        self.assertFalse(retraction.only_removals(before, {'roped': {'gearNotes': 'Great'}, 'grade': {'value': '6a'}}))
        self.assertTrue(retraction.only_removals(before, {'roped': {'gearNotes': ''}, 'grade': {'value': '6a'}}))


class TheEnvelope(unittest.TestCase):
    def test_a_removal_only_climb_goes_out_at_head_plus_one(self):
        """(a) Blocked or not, the climb's work is not consulted: the base is what the owner holds."""
        envelope, reason = build(delivered(), [('f1', 'protection', 'Good')])
        self.assertIsNone(reason)
        payload = envelope['payload']
        self.assertEqual((payload['revision'], payload['previousRevisionId'], payload['operation']), (5, 'r4', 'UPSERT'))
        self.assertEqual(climb_of(payload)['fields']['roped']['gearNotes'], '')
        self.assertEqual(envelope['retraction']['heldFactIds'], ['f1'])
        self.assertEqual((payload['releaseContextIds'], payload['retireLegacyContext']), ([], []))

    def test_nothing_new_goes_out(self):
        """(b) Whatever the new candidate says (a changed grade), the retraction carries the delivered one."""
        base = delivered(grade='6a')
        envelope, _ = build(base, [('f1', 'protection', 'Good')])
        before, after = climb_of(base)['fields'], climb_of(envelope['payload'])['fields']
        self.assertEqual(after['grade'], {'system': 'UNSPECIFIED', 'value': '6a'})
        self.assertEqual({k: v for k, v in after.items() if k != 'roped'}, {k: v for k, v in before.items() if k != 'roped'})
        self.assertEqual(envelope['payload']['records'][1], base['records'][1], 'context exactly as delivered')

    def test_a_value_not_found_whole_sends_nothing(self):
        """(c)"""
        self.assertEqual(build(delivered(gear='Bolts Good, bring friends'), [('f1', 'protection', 'Good')]),
                         (None, 'held_value_inside_text'))
        self.assertEqual(build(delivered(gear='Friends.'), [('f1', 'protection', 'Good')]), (None, 'nothing_held'))

    def test_once_retracted_a_second_pass_finds_nothing(self):
        """(d) The retraction's own payload, as the owner's new head, has nothing left to take out."""
        first, _ = build(delivered(), [('f1', 'protection', 'Good')])
        head = {**HEAD, 'revision': 5, 'revision_id': first['payload']['revisionId']}
        self.assertEqual(build(first['payload'], [('f1', 'protection', 'Good')], head=head), (None, 'nothing_held'))

    def test_the_assembler_never_brings_a_held_value_back(self):
        """(d) The ordinary path reads approved and open readings without held cells (bolt_cells)."""
        self.assertIn('AND NOT {bolt_held}', climb_assembly._APPROVED_SQL)
        from rockingest_engine import climb_proposals
        self.assertIn("held_sql('f')", inspect.getsource(climb_proposals.proposed_rows))

    def test_a_delivery_in_flight_or_a_moved_head_waits(self):
        """(e)"""
        self.assertIn("state IN ('pending','waiting')", inspect.getsource(retraction.plan))
        self.assertEqual(build(delivered(), [('f1', 'protection', 'Good')], head={**HEAD, 'revision_id': 'r5'}),
                         (None, 'owner_head_moved'))
        self.assertEqual(build(delivered(), [('f1', 'protection', 'Good')], head=None), (None, 'owner_head_moved'))

    def test_context_a_sibling_moved_goes_at_its_newer_revision_or_the_climb_waits(self):
        """(f)"""
        base = delivered(area_revision=2)
        moved = record('area', 'AREA', 3, description='Now with a parking.')
        revs = revisions(base)
        revs['area'] = {'revision': 3, 'accepted_revision': 3,
                        'content_sha256': wire_digest({k: v for k, v in moved.items() if k != 'revision'})}
        envelope, reason = build(base, [('f1', 'protection', 'Good')], revs=revs, newer={('area', 3): moved})
        self.assertIsNone(reason)
        self.assertEqual(envelope['payload']['records'][1], moved)
        self.assertEqual(build(base, [('f1', 'protection', 'Good')], revs=revs, newer={}), (None, 'context_moved'))
        revs['area'] = {**revs['area'], 'accepted_revision': 2}
        self.assertEqual(build(base, [('f1', 'protection', 'Good')], revs=revs, newer={('area', 3): moved}),
                         (None, 'context_unsettled'), 'a sent but unaccepted context revision')

    def test_a_reference_or_a_withdrawal_is_left_alone(self):
        base = delivered()
        base['records'][1]['referenceRevision'] = 2
        self.assertEqual(build(base, [('f1', 'protection', 'Good')]), (None, 'context_reference'))
        withdrawn = {**delivered(), 'operation': 'WITHDRAW'}
        self.assertEqual(build(withdrawn, [('f1', 'protection', 'Good')]), (None, 'not_an_upsert'))

    def test_the_same_retraction_has_the_same_identity(self):
        one, _ = build(delivered(), [('f1', 'protection', 'Good')])
        two, _ = build(copy.deepcopy(delivered()), [('f1', 'protection', 'Good')])
        self.assertEqual((one['identifier'], one['payload']['idempotencyKey']), (two['identifier'], two['payload']['idempotencyKey']))


class ItsOwnSealAndNoSideEffects(unittest.TestCase):
    def test_queue_skips_only_the_new_evidence_gates(self):
        source = inspect.getsource(climb_assembly.queue)
        self.assertIn("if payload['operation']=='UPSERT' and not assembly['candidate'].get('retraction'):", source)
        self.assertIn("compiler('validateGraph'", source, "the owner's rules still apply")

    def test_the_seal_proves_the_subset_after_the_source_guards(self):
        source = inspect.getsource(climb_assembly.proof)
        branch = source.index("if candidate['candidate'].get('retraction'):")
        self.assertLess(source.index("compiler('validateGraph'"), branch)
        self.assertLess(source.index("EvidenceChanged('source_withdrawal')"), branch)
        self.assertLess(branch, source.index("processing_gate(db, row['version_id'], settlement_subjects("))
        self.assertIn('verify_retraction(db,row,candidate', source)

    def test_a_delivered_retraction_leaves_the_work_alone_and_wakes_nothing(self):
        accepted = inspect.getsource(climb_assembly.accepted)
        self.assertLess(accepted.index('is_retraction(db,row'), accepted.index('UPDATE climb_work SET state=%s'))
        deliver = inspect.getsource(climb_assembly.deliver_once)
        self.assertEqual(deliver.count('if not quiet:wake(row,subjects=subjects)'), 2)
        self.assertIn("if not quiet:wake(row,climb_id=row['climb_id'])", deliver, 'nor does a refused one')

    def test_a_refused_retraction_is_not_sent_again_unchanged(self):
        source = inspect.getsource(retraction.enqueue_retraction)
        self.assertIn("already_sent(db.execute('SELECT state,error_code FROM climb_outbox WHERE assembly_id=%s', (envelope['identifier'],)).fetchall())", source)

    def test_off_until_switched_on_and_run_from_maintenance(self):
        self.assertIn("guarded(db, 'retraction', retract_held_values, timeout_seconds=RETRACTION_TIMEOUT_SECONDS)", inspect.getsource(climb_work.maintain))
        source = inspect.getsource(retraction.maintain)
        self.assertLess(source.index('if not enabled(db):'), source.index('_checked'))
        with self.assertRaises(ValueError):
            retraction.switch(None, True, '', 'r')



class RotatingPasses(unittest.TestCase):
    """sidecar-e7, 2026-11-21: 293 candidates, 120 read per pass from the same start, and the 10 actionable ones past 120
    were never reached."""
    class Db:
        def __init__(self):
            self.queued = []

        def transaction(self):
            import contextlib
            return contextlib.nullcontext()

    def rows(self):
        return [{'climb_id': 'a%04d' % i, 'source_id': 's', 'work': 'w'} for i in range(150)] + \
            [{'climb_id': 'b0151', 'source_id': 's', 'work': 'w'}]

    def plan(self, db, row, owner):
        if row['climb_id'] != 'b0151':
            return None, 'nothing_held'
        return {'payload': {'revision': 3}, 'retraction': {'removed': ['x']}}, None

    def patched(self, *, on=True):
        from unittest.mock import patch
        import contextlib
        stack = contextlib.ExitStack()
        stack.enter_context(patch.object(retraction, 'candidates', side_effect=lambda db: self.rows()))
        stack.enter_context(patch.object(retraction, 'plan', side_effect=self.plan))
        stack.enter_context(patch.object(retraction, 'enqueue_retraction', return_value=True))
        stack.enter_context(patch.object(retraction, 'enabled', return_value=on))
        stack.enter_context(patch('rockingest_engine.db.audit'))
        stack.enter_context(patch.dict(retraction._cursor, {'after': None}))
        stack.enter_context(patch.dict(retraction._checked, {'at': None}))
        return stack

    def test_a_candidate_past_the_first_reads_is_queued_by_the_second_pass(self):
        with self.patched():
            first = retraction.maintain(self.Db(), clock=lambda: 0, snapshot=lambda source: {})
            self.assertEqual((len(first), [c for c, o in first if o == 'queued']), (retraction.READS_PER_PASS, []))
            second = retraction.maintain(self.Db(), clock=lambda: retraction.EVERY_SECONDS + 1, snapshot=lambda source: {})
            self.assertIn(('b0151', 'queued'), second)
            self.assertEqual(second[0][0], 'a%04d' % retraction.READS_PER_PASS, 'the second pass starts where the first stopped')
            third = retraction.maintain(self.Db(), clock=lambda: 2 * retraction.EVERY_SECONDS + 2, snapshot=lambda source: {})
            # 30 + 1 + 89 read in pass 2 (it wrapped): pass 3 carries on from there.
            self.assertEqual(third[0][0], 'a0089', 'the rotation carries on across the wrap')

    def test_apply_touches_only_the_named_climbs_and_refuses_while_off(self):
        with self.patched(on=False):
            with self.assertRaises(ValueError):
                retraction.apply_climbs(self.Db(), ('b01',), 'sidecar-e7', 'r', snapshot=lambda source: {})
        with self.patched():
            judged = retraction.apply_climbs(self.Db(), ('b01',), 'sidecar-e7', 'r', snapshot=lambda source: {})
            self.assertEqual(judged, [('b0151', 'queued')])
            with self.assertRaises(ValueError):
                retraction.apply_climbs(self.Db(), ('b01',), '', 'r', snapshot=lambda source: {})

    def test_the_preview_judges_every_candidate_by_default(self):
        from unittest.mock import patch
        with self.patched(), patch.object(retraction, 'plan', return_value=(None, 'nothing_held')):
            out = retraction.preview(self.Db(), snapshot=lambda source: {})
            self.assertEqual(len(out), 151)


if __name__ == '__main__':
    unittest.main()


class ARealHeadThroughTheOwnersRealRules(unittest.TestCase):
    """2026-11-21 13:03: --apply failed live for all 10 climbs. build() set withdrawal: base.get('withdrawal'), a delivered UPSERT
    head has no such key, so every envelope carried withdrawal: null, which the owner's strict delivery schema refuses (an
    object or absent). The fixtures above carried 'withdrawal': None themselves, so no test saw it. This one is a real
    delivered head (Cabo 9b896183, rev 9, no withdrawal key), its accepted revisions and held values, and the part of the
    owner snapshot its records reference, run through the bundle's own validateGraph."""
    @classmethod
    def setUpClass(cls):
        import gzip
        import json
        from pathlib import Path
        if not (Path(climb_assembly.__file__).parent / 'assembly' / 'assembler.mjs').exists():
            raise unittest.SkipTest('the assembler bundle is not built here')
        path = Path(__file__).parent / 'fixtures' / 'retraction-head-9b896183.json.gz'
        cls.fixture = json.loads(gzip.decompress(path.read_bytes()))

    def envelope(self):
        """plan()'s own build() arguments for this climb, as captured live (read-only, 2026-11-21 13:20)."""
        fixture = self.fixture
        envelope, reason = retraction.build(
            fixture['base'], fixture['head'], [tuple(h) for h in fixture['held']], fixture['revisions'],
            newer={tuple(key): record for key, record in fixture['newer']}, current=fixture['current'],
            next_revision=lambda record_id, hashed: fixture['nextRevisions'][record_id], stable_id=stable_id, wire_digest=wire_digest)
        self.assertIsNone(reason)
        self.assertEqual([[r['id'], r['revision']] for r in envelope['payload']['records']], fixture['expectedRecords'])
        return envelope

    def test_the_head_carries_no_withdrawal_and_the_envelope_adds_none(self):
        self.assertNotIn('withdrawal', self.fixture['base'])
        payload = self.envelope()['payload']
        self.assertNotIn('withdrawal', payload)
        self.assertEqual(payload['retireLegacyContext'], [])
        self.assertEqual(climb_of(payload)['fields']['roped'].get('gearNotes') or '', '')

    def test_the_owner_s_real_validate_graph_accepts_the_envelope(self):
        climb_assembly.compiler('validateGraph', {'payload': self.envelope()['payload'], 'snapshot': self.fixture['snapshot']})

    def test_the_same_envelope_with_withdrawal_null_is_refused(self):
        payload = {**self.envelope()['payload'], 'withdrawal': None}
        with self.assertRaises(ValueError):
            climb_assembly.compiler('validateGraph', {'payload': payload, 'snapshot': self.fixture['snapshot']})

    def test_a_refusal_is_one_climb_s_outcome_in_the_preview_and_the_apply(self):
        from unittest.mock import patch
        refusal = climb_assembly.CompilerFailure('climb_assembly_failed', 'withdrawal: Expected object, received null')
        with patch('rockingest_engine.climb_assembly.compiler', side_effect=refusal):
            self.assertEqual(retraction.graph_refusal({'payload': {}}, {}),
                             'validate_refused:withdrawal: Expected object, received null')
        rows = [{'climb_id': 'a1', 'source_id': 's', 'work': 'w'}, {'climb_id': 'a2', 'source_id': 's', 'work': 'w'}]
        envelope = {'payload': {'revision': 3}, 'retraction': {'removed': []}}

        class Db:
            def transaction(self):
                import contextlib
                return contextlib.nullcontext()
        with patch.object(retraction, 'candidates', return_value=rows), patch.object(retraction, 'enabled', return_value=True), \
                patch.object(retraction, 'plan', return_value=(envelope, None)), patch('rockingest_engine.db.audit') as audit, \
                patch.object(retraction, 'enqueue_retraction', side_effect=[refusal, True]):
            judged = retraction.apply_climbs(Db(), ('a',), 'sidecar-e7', 'r', snapshot=lambda source: {})
        self.assertEqual([j[0] for j in judged], ['a1', 'a2'])
        self.assertTrue(judged[0][1].startswith('refused:climb_assembly_failed'))
        self.assertEqual(judged[1][1], 'queued')
        self.assertEqual(len(audit.call_args[0][4]['climbs']), 1, 'the apply carries on after a refused climb')


class ARouteOnABoulderGoesOnTheCliffItIs(unittest.TestCase):
    """2026-11-21 13:41: bb0906f4 / f3153fdf refused climb_rock_kind_mismatch (owner core 2.6.3): their heads carry Gaivota
    0907132d as a BOULDER (accepted before 4cade20), and the retraction copied it. 7a5e24c5 / d93ae17a carried their rock at
    its accepted CLIFF revision, and our seal refused them (a context record's kind changed), so they were superseded."""
    @classmethod
    def setUpClass(cls):
        ARealHeadThroughTheOwnersRealRules.setUpClass.__func__(cls)

    def as_boulder(self):
        """The fixture's real head with its route's rock (cb4871ec) read as a BOULDER, as Gaivota's head is."""
        fixture = copy.deepcopy(self.fixture)
        rock = next(r for r in fixture['base']['records'] if r['fields']['kind'] == 'CLIFF')
        rock['fields']['kind'] = 'BOULDER'
        fixture['revisions'][rock['id']]['content_sha256'] = wire_digest({k: v for k, v in rock.items() if k != 'revision'})
        fixture['nextRevisions'][rock['id']] = rock['revision'] + 1
        return fixture, rock

    def envelope(self, fixture):
        envelope, reason = retraction.build(
            fixture['base'], fixture['head'], [tuple(h) for h in fixture['held']], fixture['revisions'],
            newer={tuple(key): record for key, record in fixture['newer']}, current=fixture['current'],
            next_revision=lambda record_id, hashed: fixture['nextRevisions'][record_id], stable_id=stable_id, wire_digest=wire_digest)
        self.assertIsNone(reason)
        return envelope

    def test_the_rock_goes_as_a_cliff_on_the_same_id_at_its_next_revision(self):
        fixture, rock = self.as_boulder()
        envelope = self.envelope(fixture)
        sent = next(r for r in envelope['payload']['records'] if r['id'] == rock['id'])
        self.assertEqual((sent['fields']['kind'], sent['revision']), ('CLIFF', rock['revision'] + 1))
        self.assertEqual({k: v for k, v in sent['fields'].items() if k not in ('kind', 'characteristics')},
                         {k: v for k, v in rock['fields'].items() if k not in ('kind', 'characteristics')})
        self.assertEqual(envelope['retraction']['rockAsCliff'], [rock['id']])
        climb_assembly.compiler('validateGraph', {'payload': envelope['payload'], 'snapshot': fixture['snapshot']})

    def test_the_seal_accepts_exactly_the_converted_rock_and_nothing_else(self):
        fixture, rock = self.as_boulder()
        envelope = self.envelope(fixture)

        class Db:
            def execute(self, sql, params=None):
                class Rows:
                    def fetchone(self):
                        return None
                return Rows()
        retraction.verify_context(Db(), envelope['payload'], fixture['base'], envelope['retraction'])
        tampered = copy.deepcopy(envelope['payload'])
        sent = next(r for r in tampered['records'] if r['id'] == rock['id'])
        sent['fields']['name'] = 'Another rock'
        with self.assertRaises(climb_assembly.EvidenceChanged):
            retraction.verify_context(Db(), tampered, fixture['base'], envelope['retraction'])
        other = copy.deepcopy(envelope['payload'])
        sector = next(r for r in other['records'] if r['fields']['kind'] == 'SECTOR')
        sector['fields']['kind'] = 'AREA'
        with self.assertRaises(climb_assembly.EvidenceChanged):
            retraction.verify_context(Db(), other, fixture['base'], envelope['retraction'])

    def test_the_seal_accepts_the_cliff_revision_the_owner_already_holds(self):
        # 7a5e24c5: the head had Blocos de Gulliver as BOULDER@1; the owner accepted CLIFF@2 since; the envelope carries it.
        payload = {'climbId': 'c', 'sourceId': 's', 'records': [
            {'id': 'c', 'revision': 4, 'fields': {'kind': 'ROUTE', 'parentId': 'rock', 'climb': {'rockId': 'rock'}}},
            {'id': 'rock', 'revision': 2, 'fields': {'kind': 'CLIFF', 'name': 'Blocos de Gulliver', 'characteristics': []}}]}
        mine = {'id': 'rock', 'revision': 1, 'fields': {'kind': 'BOULDER', 'name': 'Blocos', 'characteristics': []}}
        accepted = {'accepted_revision': 2, 'content_sha256': wire_digest({k: v for k, v in payload['records'][1].items() if k != 'revision'})}

        class Db:
            def __init__(self, row):
                self.row = row

            def execute(self, sql, params=None):
                row = self.row

                class Rows:
                    def fetchone(self):
                        return row
                return Rows()
        self.assertTrue(retraction.rock_kind_corrected(Db(accepted), payload, mine, payload['records'][1], wire_digest))
        self.assertFalse(retraction.rock_kind_corrected(Db({**accepted, 'accepted_revision': 1}), payload, mine, payload['records'][1], wire_digest))
        problem = copy.deepcopy(payload)
        problem['records'][0]['fields']['kind'] = 'PROBLEM'
        self.assertFalse(retraction.rock_kind_corrected(Db(accepted), problem, mine, problem['records'][1], wire_digest),
                         'only a route or pitch makes its rock a cliff')

    def test_the_identity_changes_with_the_rock_form(self):
        fixture, _rock = self.as_boulder()
        base = ARealHeadThroughTheOwnersRealRules.envelope(self)
        self.assertNotEqual(self.envelope(fixture)['identifier'], base['identifier'])


class SendOnceKnowsWhoSupersededIt(unittest.TestCase):
    def test_only_a_row_our_own_seal_superseded_lets_the_envelope_go_again(self):
        self.assertFalse(retraction.already_sent([]))
        self.assertFalse(retraction.already_sent([{'state': 'superseded', 'error_code': 'climb_evidence_changed'}]),
                         '7a5e24c5 13:41: our seal, so the next plan may send it')
        self.assertTrue(retraction.already_sent([{'state': 'superseded', 'error_code': 'climb_rules_refused'}]),
                        'bb0906f4: the owner refused it; it stays sent until its identity changes')
        self.assertTrue(retraction.already_sent([{'state': 'delivered', 'error_code': None}]))
        self.assertTrue(retraction.already_sent([{'state': 'pending', 'error_code': None}]))
        self.assertTrue(retraction.already_sent([{'state': 'superseded', 'error_code': 'climb_evidence_changed'},
                                                 {'state': 'waiting', 'error_code': None}]))


class EachRecordFromItsOwnRevision(unittest.TestCase):
    """2026-11-21 13:41-14:45: plan()'s next_revision used the CLIMB's prior row and owner state for every record, so the
    cliff Gaivota became went at a revision the owner held with other contents (DELIVERY_CONFLICT: "A source revision
    cannot change its contents"; bb0906f4, f3153fdf)."""
    def test_the_rock_counts_from_its_own_rows_not_the_climbs(self):
        revisions = {'climb': {'revision': 12, 'accepted_revision': 12, 'content_sha256': 'c'},
                     'rock': {'revision': 8, 'accepted_revision': 8, 'content_sha256': 'r'}}
        owner = {'records': [
            {'record': {'id': 'rock'}, 'contributions': [{'key': 'rocksuite:s:rock', 'revision': 8, 'withdrawn': False}]},
            {'record': {'id': 'climb'}, 'contributions': [{'key': 'rocksuite:s:climb', 'revision': 12, 'withdrawn': False}]}]}
        next_revision = retraction.revisions_for('s', revisions, owner)
        self.assertEqual(next_revision('rock', 'changed'), 9)
        self.assertEqual(next_revision('climb', 'changed'), 13)
        self.assertEqual(next_revision('rock', 'r'), 8, 'unchanged contents keep their revision')

    def test_through_the_bundle_the_owners_revision_with_other_contents_is_refused_and_the_next_is_not(self):
        cls = ARouteOnABoulderGoesOnTheCliffItIs
        if not hasattr(cls, 'fixture'):
            cls.setUpClass()
        fixture, rock = cls.as_boulder(cls)
        source = fixture['base']['sourceId']
        # As Gaivota's owner does: it accepted this source's rock as the BOULDER (before 4cade20) at the head's revision.
        state = next(s for s in fixture['snapshot']['records'] if s['record']['id'] == rock['id'])
        mine = next(c for c in state['contributions'] if c['key'] == 'rocksuite:' + source + ':' + rock['id'])
        fields = {k: v for k, v in rock.items() if k not in ('id', 'revision')}['fields']
        mine.update(revision=rock['revision'], fields=copy.deepcopy(fields))
        state['record'].update(copy.deepcopy(fields))
        good = retraction.revisions_for(source, fixture['revisions'], fixture['snapshot'])
        self.assertEqual(good(rock['id'], 'cliff'), rock['revision'] + 1)
        fixture['nextRevisions'][rock['id']] = good(rock['id'], 'cliff')
        envelope = cls.envelope(cls(), fixture)
        climb_assembly.compiler('validateGraph', {'payload': envelope['payload'], 'snapshot': fixture['snapshot']})
        stale = copy.deepcopy(envelope['payload'])
        next(r for r in stale['records'] if r['id'] == rock['id'])['revision'] = rock['revision']
        with self.assertRaises(climb_assembly.CompilerFailure) as refused:
            climb_assembly.compiler('validateGraph', {'payload': stale, 'snapshot': fixture['snapshot']})
        self.assertIn('A source revision cannot change its contents', refused.exception.detail)
