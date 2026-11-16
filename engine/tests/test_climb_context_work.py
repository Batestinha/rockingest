"""One climb's native work stays scoped across correction and review."""
import copy
import json
import unittest
from unittest.mock import MagicMock, patch

from rockingest_engine import interpretation as engine, knowledge as k
from test_interpretation_v2 import sample

POLICY = 'climb-context-work-v1'


def fixture():
    packet, graph = sample()
    graph['entities'] += [
        {**graph['entities'][0], 'id': 'other-rock', 'name': 'Other rock', 'label': 'D'},
        {**graph['entities'][1], 'id': 'other-climb', 'name': 'Other climb', 'label': '7', 'parentId': 'other-rock'},
    ]
    context = {'policy': POLICY, 'climbId': 'climb', 'rootId': 'root',
               'originRevisionId': 'first', 'targets': ['entity:3']}
    return packet, graph, context


class ContextReviewRegression(unittest.TestCase):
    def queued(self, packet, graph, context):
        db = MagicMock()
        row = {'id': 'root', 'revision_id': 'current', 'version_id': 'version'}
        deps = k.dependencies(graph, packet)
        with patch('rockingest_engine.source_retrieval.from_source', return_value=packet), \
                patch.object(engine, 'check_status', return_value=(deps, {})), \
                patch.object(engine, 'findings', return_value=[]), \
                patch.object(engine.blobs, 'put', return_value='blob'), \
                patch.object(engine, 'work', return_value='work') as work, \
                patch('rockingest_engine.interpretation_publish.reconcile'):
            engine.next_review(db, row, packet, graph, climbContext=context)
        return work.call_args.kwargs

    def test_corrected_climb_does_not_reopen_the_whole_source_for_review(self):
        packet, graph, context = fixture()
        queued = self.queued(packet, graph, context)
        self.assertEqual(set(queued['targets']), {'entity:3', 'entity:c'})
        self.assertEqual(queued['climbContext']['climbId'], 'climb')

    def test_new_parent_is_verified_without_adding_unrelated_climbs(self):
        packet, graph, context = fixture()
        graph['entities'].append({**graph['entities'][0], 'id': 'sector', 'kind': 'sector',
                                  'name': 'Sector', 'label': '', 'parentId': None})
        graph['entities'][0]['parentId'] = 'sector'
        queued = self.queued(packet, graph, context)
        self.assertEqual(set(queued['targets']), {'entity:3', 'entity:c', 'entity:sector'})

    def test_removed_required_target_still_requires_source_coverage(self):
        packet, graph, context = fixture()
        context['evidence'] = ['t1']
        graph['entities'] = [e for e in graph['entities'] if e['id'] != '3']
        graph['claims'] = []
        graph['coverage'][0]['claimIds'] = []
        queued = self.queued(packet, graph, context)
        self.assertEqual(set(queued['targets']), {'coverage:t1'})


class ContextScopeTests(unittest.TestCase):
    def test_anonymous_identity_keeps_its_whereabouts_and_coverage(self):
        from rockingest_engine.climb_context_work import targets
        packet, graph, context = fixture()
        graph['entities'][1].update(name='', label='', definitionEvidence=['t1'])
        graph['claims'][0].update(id='where', field='location_description', value='At the west face beside the stream')
        graph['coverage'][0]['claimIds'] = ['where']
        self.assertEqual(targets(graph, packet, context),
                         {'entity:3', 'entity:c', 'claim:where', 'coverage:t1'})

    def test_context_version_ignores_other_climbs_but_tracks_its_parent(self):
        from rockingest_engine.climb_context_work import manifest
        packet, graph, context = fixture()
        original = copy.deepcopy(graph)
        first = manifest(graph, packet, context)
        graph['entities'][3]['name'] = 'A changed neighbour'
        self.assertEqual(manifest(graph, packet, context), first)
        graph['entities'][0]['name'] = 'Changed parent'
        self.assertNotEqual(manifest(graph, packet, context), first)
        self.assertEqual(original['entities'][3]['name'], 'Other climb')

    def test_related_line_dependencies_remain_in_scope(self):
        from rockingest_engine.climb_context_work import targets
        packet, graph, context = fixture()
        graph['features'] = [dict(id='line', kind='route_line', anchorId='t1', label='3',
            geometry={'type': 'polyline', 'points': []}, subjectIds=['3'], relatedFeatures=['belay'], meaning='line'),
            dict(id='belay', kind='annotation', anchorId='t1', label='', geometry={'type': 'point','points': []},
                 subjectIds=['c'], relatedFeatures=[], meaning='belay')]
        context['targets'] = ['feature:line']
        self.assertEqual(targets(graph, packet, context), {'feature:line', 'feature:belay', 'entity:3', 'entity:c'})

    def test_coverage_does_not_accept_or_expand_every_other_record(self):
        from rockingest_engine.climb_context_work import targets
        packet, graph, context = fixture()
        context['targets'] = ['coverage:t1']
        self.assertEqual(targets(graph, packet, context), {'coverage:t1'})

    def test_handoff_cannot_add_unrelated_renewed_checks_to_the_context(self):
        from rockingest_engine.climb_context_work import scoped
        packet, graph, context = fixture()
        original = {'climbContext': context, 'targets': list(k.dependencies(graph, packet)),
                    'findings': [{'target': 'entity:other-climb'}, {'target': 'entity:c'}, {'target': 'graph'}]}
        before = copy.deepcopy(original)
        result = scoped(graph, packet, original)
        self.assertEqual(set(result['targets']), {'entity:3', 'entity:c'})
        self.assertEqual(result['findings'], [{'target': 'entity:c'}, {'target': 'graph'}])
        self.assertEqual(original, before, 'The previous immutable request stays exact')

    def test_paid_requests_and_explicit_native_plans_are_never_replaced(self):
        from rockingest_engine.climb_context_work import admit
        for held in ({'scope': ['entity:3']}, {'repairPlan': [{'targets': ['entity:3']}]},
                     {'feedbackId': 'human'}, {'imageInspectionStage': {'stage': 'inspection'}},
                     {'reconciliationProtocol': 'native'}, {'imageVariantComparison': True}, {}):
            with self.subTest(held=held):
                unit = {'id': 'unit', 'kind': 'review_interpretation', 'input': {
                    'revisionId': 'current', **held}, 'climb_focus': {'climbId': 'climb',
                    'requiredTargets': ['entity:3'], 'requiredRevisionId': 'current'}}
                before = copy.deepcopy(unit)
                db = MagicMock()
                db.execute.return_value.fetchone.return_value = {'paid': True}
                self.assertIs(admit(db, unit), unit)
                self.assertEqual(unit, before)
                self.assertFalse(any('UPDATE' in call.args[0] or 'INSERT' in call.args[0]
                                     for call in db.execute.call_args_list))

    def test_no_scope_conveys_native_acceptance(self):
        from rockingest_engine.climb_context_work import manifest, targets
        from rockingest_engine.interpretation_publish import verification_closure
        packet, graph, context = fixture()
        required = targets(graph, packet, context)
        self.assertEqual(verification_closure(graph, packet, lambda t: t == 'entity:3'), set(),
                         'An accepted child with an unverified parent is still blocked')
        verified = verification_closure(graph, packet, required.__contains__)
        self.assertEqual(verified, {'entity:3', 'entity:c'})
        self.assertNotIn('accepted', json.dumps(manifest(graph, packet, context)))

    def test_only_finished_context_can_yield_to_other_source_work(self):
        from rockingest_engine.climb_context_work import pending
        packet, graph, context = fixture()
        data = {'climbContext': context}
        self.assertTrue(pending(graph, packet, data, {'entity:3': 'accepted'}, []))
        checked = {'entity:3': 'accepted', 'entity:c': 'accepted'}
        self.assertTrue(pending(graph, packet, data, checked, [{'target': 'entity:c'}]))
        self.assertTrue(pending(graph, packet, data, checked, [{'target': 'graph'}]))
        self.assertFalse(pending(graph, packet, data, checked, [{'target': 'entity:other-climb'}]))

    def test_native_image_observations_keep_context_without_authored_checks(self):
        from rockingest_engine import image_inspections
        packet, graph, context = fixture()
        for rejected in (False, True):
            with self.subTest(rejected=rejected):
                db = MagicMock()
                row = {'id': 'root', 'revision_id': 'revision'}
                unit = {'id': 'unit', 'input': {'climbContext': context,
                    image_inspections.STAGE: {'dependencies': {'entity:c': 'hash'}}}}
                result = {'imageInspection': {'checks': [{'target': 'entity:c',
                    'status': 'rejected' if rejected else 'accepted', 'reason': 'Synthetic observation'}], 'findings': []}}
                with patch.object(engine, 'save_findings'), patch.object(engine, 'findings', return_value=[]), \
                        patch.object(engine, 'check_status', return_value=(k.dependencies(graph, packet), {})), \
                        patch.object(engine, 'work') as work, patch.object(engine, 'queue_repair') as repair:
                    image_inspections.commit(db, row, packet, graph, unit, result)
                queued = repair if rejected else work
                self.assertEqual(queued.call_args.kwargs['climbContext'], context)
                self.assertFalse(result['acceptedCoverage'])
                self.assertFalse(result['nativeChecksAuthored'])

    def test_diagnosis_after_stagnation_retains_climb_boundary(self):
        packet, graph, context = fixture()
        row = {'id': 'root', 'stagnant_rounds': 2, 'strategy': 1}
        with patch.object(engine, 'findings', return_value=[{'target': 'entity:c'}]), \
                patch.object(engine, 'expanded_context', return_value=packet), patch.object(engine, 'work') as work:
            engine.queue_repair(MagicMock(), row, packet, graph, climbContext=context, cycle='unit')
        self.assertEqual(work.call_args.args[2], 'diagnose_interpretation')
        self.assertEqual(work.call_args.kwargs['climbContext'], context)

    def test_efficiency_counts_the_selected_context_not_every_climb_on_a_page(self):
        from rockingest_engine.climb_work_order import choose
        from test_climb_work_order import work
        near = work('near', 'one', rockId='near-rock')
        near['climb_anchor'] = {'climbId': 'previous', 'rockId': 'near-rock'}
        large = work('whole-page', 'many-0', 4)
        large['climb_work'] = {f'many-{i}': {'climbId': f'many-{i}', 'blockers': 4,
                                            'requiredTargets': [f'entity:rock-{i}']} for i in range(8)}
        self.assertIs(choose([near, large]), near, 'Eight unrelated scopes do not make one request eight times as productive')
        for info in large['climb_work'].values():
            info['requiredTargets'] = ['entity:shared-parent']
            info['blockers'] = 1
        self.assertIs(choose([near, large]), large, 'At equal completion cost a shared required parent helps all eight climbs')


class ContextNativePersistence(unittest.TestCase):
    def recovery_fixture(self, db, fixture):
        identifier, work_id, packet, graph = fixture
        original = db.execute('SELECT * FROM units WHERE id=%s', (work_id,)).fetchone()
        version = db.execute('SELECT * FROM versions WHERE id=%s', (original['version_id'],)).fetchone()
        db.execute("UPDATE sources SET climb_workflow='requirements-v1' WHERE id=%s", (version['source_id'],))
        with patch.object(engine, 'handoff_context', side_effect=lambda db, row, packet, **kw: packet):
            engine.commit(db, original, version, {'graph': graph, 'validation': k.validate(graph, packet)})
        job = db.execute('SELECT * FROM climb_work WHERE version_id=%s', (version['id'],)).fetchone()
        root = db.execute('SELECT * FROM interpretation_units WHERE id=%s', (identifier,)).fetchone()
        review = db.execute("SELECT * FROM units WHERE input->>'rootId'=%s AND kind='review_interpretation' ORDER BY ordinal DESC LIMIT 1", (identifier,)).fetchone()
        context = {'policy': 'climb-context-work-v1', 'climbId': str(job['id']), 'rootId': identifier,
                   'originRevisionId': str(root['revision_id']), 'targets': ['entity:c']}
        return version, job, root, {**review, 'input': {**review['input'], 'climbContext': context}}

    def test_current_climb_recovery_survives_replaced_native_requirements(self):
        from rockingest_engine import climb_work
        from rockingest_engine.db import connect, add_unit, uid
        fixture = self.fixture()
        with connect() as db:
            version, job, root, unit = self.recovery_fixture(db, fixture)
            self.assertFalse(db.execute('SELECT 1 FROM climb_dependencies WHERE work_id=%s', (job['id'],)).fetchone())
            broad = {**unit, 'input': {k: v for k, v in unit['input'].items() if k != 'climbContext'}}
            self.assertEqual(climb_work.eligible_units(db, [broad]), [], 'A claimed page still cannot resume optional work')
            before = copy.deepcopy(unit)
            for kind in ('review_interpretation', 'repair_interpretation', 'diagnose_interpretation'):
                selected = {**unit, 'kind': kind}
                self.assertEqual(climb_work.eligible_units(db, [selected]), [selected])
            self.assertEqual(unit, before)
            self.assertEqual(db.execute('SELECT * FROM interpretation_units WHERE id=%s', (root['id'],)).fetchone(), root)
            self.assertFalse(db.execute('SELECT 1 FROM interpretation_checks WHERE interpretation_id=%s', (root['id'],)).fetchone())
            self.assertFalse(db.execute('SELECT 1 FROM climb_outbox WHERE version_id=%s', (version['id'],)).fetchone())
            # A repaired graph retains its original selected context.
            revision = uid(); work = add_unit(db, version['id'], 'repair_interpretation', uid(), {})
            db.execute('''INSERT INTO interpretation_revisions(id,interpretation_id,parent_id,work_id,graph_blob,validation)
                SELECT %s,interpretation_id,id,%s,graph_blob,validation FROM interpretation_revisions WHERE id=%s''',
                (revision, work, root['revision_id']))
            db.execute('UPDATE interpretation_units SET revision_id=%s WHERE id=%s', (revision, root['id']))
            self.assertEqual(climb_work.eligible_units(db, [unit]), [unit])
            canonical = uid()
            db.execute('UPDATE climb_work SET climb_id=%s WHERE id=%s', (canonical, job['id']))
            self.assertEqual(climb_work.eligible_units(db, [unit]), [unit], 'A selected work ID remains bound after canonical assembly')
            unit['input']['climbContext']['climbId'] = canonical
            self.assertEqual(climb_work.eligible_units(db, [unit]), [unit])
            db.rollback()

    def test_recovery_context_rejects_stale_foreign_and_outside_cohort_work(self):
        from rockingest_engine import climb_work
        from rockingest_engine.db import connect, uid
        fixture = self.fixture(); foreign = self.fixture()
        with connect() as db:
            version, job, root, unit = self.recovery_fixture(db, fixture)
            other_version, _, other_root, _ = self.recovery_fixture(db, foreign)
            for changes in ({'policy': 'other'}, {'climbId': uid()}, {'rootId': str(other_root['id'])},
                            {'originRevisionId': str(other_root['revision_id'])}, {'originRevisionId': 'bad'},
                            {'targets': []}, {'targets': ['graph']}, {'targets': 'entity:c'}):
                with self.subTest(context=changes):
                    bad = {**unit, 'input': {**unit['input'], 'climbContext': {**unit['input']['climbContext'], **changes}}}
                    self.assertEqual(climb_work.eligible_units(db, [bad]), [])
            foreign_unit = {**unit, 'version_id': other_version['id']}
            self.assertEqual(climb_work.recovery_context_units(db, [foreign_unit]), set())
            for state in ('imported', 'withdrawn', 'superseded'):
                db.execute('UPDATE climb_work SET state=%s WHERE id=%s', (state, job['id']))
                self.assertEqual(climb_work.eligible_units(db, [unit]), [])
            db.execute("UPDATE climb_work SET state='blocked' WHERE id=%s", (job['id'],))
            db.execute('UPDATE sources SET climb_rollout_subjects=%s WHERE id=%s', ([uid()], version['source_id']))
            self.assertEqual(climb_work.eligible_units(db, [unit]), [])
            db.execute('UPDATE sources SET climb_rollout_subjects=%s WHERE id=%s', ([job['subject_id']], version['source_id']))
            self.assertEqual(climb_work.eligible_units(db, [unit]), [unit])
            db.execute('UPDATE sources SET retired_at=now() WHERE id=%s', (version['source_id'],))
            self.assertEqual(climb_work.eligible_units(db, [unit]), [])
            db.execute('UPDATE sources SET retired_at=NULL WHERE id=%s', (version['source_id'],))
            db.execute('UPDATE versions SET current=false WHERE id=%s', (version['id'],))
            self.assertEqual(climb_work.eligible_units(db, [unit]), [])
            db.execute('UPDATE versions SET current=true WHERE id=%s', (version['id'],))
            db.execute('UPDATE climb_work SET source_id=%s WHERE id=%s', (other_version['source_id'], job['id']))
            self.assertEqual(climb_work.eligible_units(db, [unit]), [])
            db.rollback()

    def test_unverified_entry_owns_work_and_finished_context_does_not_resume_whole_page(self):
        from rockingest_engine.climb_context_work import admit
        from rockingest_engine.db import connect
        identifier,work_id,packet,graph=self.fixture()
        with connect() as db,patch.object(engine,'handoff_context',side_effect=lambda db,row,packet,**kw:packet):
            original=db.execute('SELECT * FROM units WHERE id=%s',(work_id,)).fetchone()
            version=db.execute('SELECT * FROM versions WHERE id=%s',(original['version_id'],)).fetchone()
            db.execute("UPDATE sources SET climb_workflow='requirements-v1' WHERE id=%s",(version['source_id'],))
            engine.commit(db,original,version,{'graph':graph,'validation':k.validate(graph,packet)})
            jobs=db.execute('SELECT * FROM climb_work WHERE version_id=%s',(version['id'],)).fetchall()
            self.assertEqual(len(jobs),1,'Discovery must precede native acceptance')
            self.assertFalse(db.execute('SELECT 1 FROM facts WHERE version_id=%s',(version['id'],)).fetchone())
            self.assertFalse(db.execute('SELECT 1 FROM source_entity_bindings WHERE source_subject_id=%s',(jobs[0]['subject_id'],)).fetchone())
            root=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            general=db.execute("SELECT * FROM units WHERE input->>'rootId'=%s AND kind='review_interpretation' ORDER BY ordinal DESC LIMIT 1",(identifier,)).fetchone()
            general['climb_focus']={'climbId':str(jobs[0]['id']),'requiredTargets':['entity:3'],'requiredRevisionId':str(root['revision_id'])}
            selected=admit(db,general)
            before=db.execute('SELECT count(*) n FROM units WHERE version_id=%s',(version['id'],)).fetchone()['n']
            assessment={'checks':[{'target':t,'status':'accepted','reason':'Synthetic independent identity check'}
                for t in selected['input']['targets']],'findings':[],'dispositions':[]}
            engine.commit(db,selected,version,{'assessment':assessment})
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()['state'],'waiting_requirements')
            self.assertEqual(db.execute('SELECT count(*) n FROM units WHERE version_id=%s',(version['id'],)).fetchone()['n'],before)
            self.assertFalse(db.execute('SELECT 1 FROM climb_outbox WHERE version_id=%s',(version['id'],)).fetchone())
            # The unit workflow records its response after native commit.
            db.execute("UPDATE units SET receipt='{}',completed_at=now() WHERE id=ANY(%s::uuid[])",([str(work_id),str(selected['id'])],))
            from rockingest_engine.climb_work import resume_details
            resume_details(db)
            self.assertEqual(db.execute('SELECT count(*) n FROM units WHERE version_id=%s',(version['id'],)).fetchone()['n'],before,
                'First finish planning the climb requirements')
            db.execute('UPDATE climb_work SET completed_generation=generation,queued_generation=generation WHERE id=%s',(jobs[0]['id'],))
            db.execute('UPDATE sources SET climb_rollout_subjects=%s WHERE id=%s',([jobs[0]['subject_id']],version['source_id']))
            resume_details(db)
            self.assertEqual(db.execute('SELECT count(*) n FROM units WHERE version_id=%s',(version['id'],)).fetchone()['n'],before,
                'A qualification cohort does not admit unrelated source work')
            db.execute('UPDATE sources SET climb_rollout_subjects=NULL WHERE id=%s',(version['source_id'],))
            resume_details(db)
            followup=db.execute("SELECT * FROM units WHERE input->>'rootId'=%s ORDER BY ordinal DESC LIMIT 1",(identifier,)).fetchone()
            self.assertNotEqual(followup['id'],selected['id'])
            self.assertIn('claim:grade3',followup['input']['targets'],'Optional grades must continue automatically')
            self.assertNotIn('entity:3',followup['input']['targets'],'Accepted identity is retained')
            self.assertEqual(db.execute('SELECT budget_from FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()['budget_from'],root['budget_from'])
            db.rollback()

    def setUp(self):
        from test_interpretation_v2 import InterpretationPersistenceTests
        InterpretationPersistenceTests.setUp(self)

    def tearDown(self):
        from test_interpretation_v2 import InterpretationPersistenceTests
        InterpretationPersistenceTests.tearDown(self)

    @classmethod
    def setUpClass(cls):
        from test_engine import PersistenceTests
        PersistenceTests.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        from test_engine import PersistenceTests
        PersistenceTests.tearDownClass.__func__(cls)

    def fixture(self):
        from test_interpretation_v2 import InterpretationPersistenceTests
        return InterpretationPersistenceTests.fixture(self)

    def test_unspent_diagnosis_uses_selected_climb_without_becoming_a_repair(self):
        from rockingest_engine.climb_context_work import admit
        from rockingest_engine.db import connect
        identifier,work_id,packet,graph=self.fixture()
        with connect() as db, patch.object(engine,'handoff_context',side_effect=lambda db,row,packet,**kw:packet):
            original=db.execute('SELECT * FROM units WHERE id=%s',(work_id,)).fetchone()
            version=db.execute('SELECT * FROM versions WHERE id=%s',(original['version_id'],)).fetchone()
            engine.commit(db,original,version,{'graph':graph,'validation':k.validate(graph,packet)})
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            diagnosis=engine.work(db,row,'diagnose_interpretation',packet,
                                  instructions='Diagnose the stalled source relationship.')
            unit=db.execute('SELECT * FROM units WHERE id=%s',(diagnosis,)).fetchone()
            before=copy.deepcopy(unit['input'])
            unit['climb_focus']={'climbId':'fixture-climb','requiredTargets':['entity:3'],
                                 'requiredRevisionId':str(row['revision_id'])}
            selected=admit(db,unit)
            self.assertNotEqual(selected['id'],unit['id'],'Diagnosis must receive the selected climb boundary')
            self.assertEqual(selected['kind'],'diagnose_interpretation')
            self.assertEqual(set(selected['input']['scope']),{'entity:3','entity:c'})
            self.assertEqual(selected['input']['instructions'],before['instructions'])
            self.assertEqual(db.execute('SELECT input FROM units WHERE id=%s',(diagnosis,)).fetchone()['input'],before)
            self.assertEqual(db.execute('SELECT budget_from FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()['budget_from'],row['budget_from'])
            self.assertEqual(db.execute('SELECT count(*) n FROM interpretation_checks WHERE interpretation_id=%s',(identifier,)).fetchone()['n'],0)
            db.rollback()

    def test_scoped_native_patch_applies_to_full_retained_candidate(self):
        from rockingest_engine.db import connect
        identifier,work_id,packet,graph=self.fixture()
        other={**graph['entities'][1],'id':'unrelated','name':'Other climb','parentId':None}
        graph['entities'].append(other)
        with connect() as db, patch.object(engine,'handoff_context',side_effect=lambda db,row,packet,**kw:packet):
            original=db.execute('SELECT * FROM units WHERE id=%s',(work_id,)).fetchone()
            version=db.execute('SELECT * FROM versions WHERE id=%s',(original['version_id'],)).fetchone()
            engine.commit(db,original,version,{'graph':graph,'validation':k.validate(graph,packet)})
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            context={'policy':POLICY,'climbId':'fixture-climb','rootId':identifier,
                     'originRevisionId':str(row['revision_id']),'targets':['entity:3'],'evidence':['t1']}
            work=engine.work(db,row,'repair_interpretation',packet,climbContext=context)
            unit=db.execute('SELECT * FROM units WHERE id=%s',(work,)).fetchone()
            retained=engine.graph_for(db,row)
        output={'baseRevision':unit['input']['revisionId'],
                **{'upsert'+key.title():[] for key in k.COLLECTIONS},
                **{'remove'+key.title():[] for key in k.COLLECTIONS}}
        with patch('rockingest_engine.provider.invoke',return_value={'output':output,'provider':{}}) as invoke:
            result=engine.perform(unit,{'configuration':{}})
        sent=invoke.call_args.kwargs['structured_input']
        self.assertEqual(sent['climbPrompt']['authority'],'transport_view_only')
        self.assertNotIn('unrelated',{e['id'] for e in sent['candidate']['entities']})
        self.assertEqual(result['graph'],retained)
        self.assertEqual(result['validation'],k.validate(retained,packet))
        with connect() as db:
            self.assertFalse(db.execute('SELECT 1 FROM interpretation_checks WHERE interpretation_id=%s',(identifier,)).fetchone())

    def test_selected_context_publishes_only_checked_targets_without_finishing_source(self):
        from rockingest_engine.climb_context_work import admit
        from rockingest_engine.db import connect
        identifier, work_id, packet, graph = self.fixture()
        with connect() as db:
            original = db.execute('SELECT * FROM units WHERE id=%s', (work_id,)).fetchone()
            version = db.execute('SELECT * FROM versions WHERE id=%s', (original['version_id'],)).fetchone()
            # Synthetic native proposal; no provider invocation or paid input.
            with patch.object(engine, 'handoff_context', side_effect=lambda db, row, packet, **kw: packet):
                engine.commit(db, original, version, {'graph': graph, 'validation': k.validate(graph, packet)})
            row = db.execute('SELECT * FROM interpretation_units WHERE id=%s', (identifier,)).fetchone()
            general = db.execute("SELECT * FROM units WHERE input->>'rootId'=%s AND kind='review_interpretation' ORDER BY ordinal DESC LIMIT 1", (identifier,)).fetchone()
            general['climb_focus'] = {'climbId': 'fixture-climb', 'requiredTargets': ['entity:3'],
                                      'requiredRevisionId': str(row['revision_id'])}
            before_input = copy.deepcopy(general['input'])
            with patch.object(engine, 'handoff_context', side_effect=lambda db, row, packet, **kw: packet):
                selected = admit(db, general)
            self.assertNotEqual(selected['id'], general['id'])
            self.assertEqual(set(selected['input']['targets']), {'entity:3', 'entity:c'})
            saved = db.execute('SELECT input,receipt FROM units WHERE id=%s', (general['id'],)).fetchone()
            self.assertEqual(saved['input'], before_input)
            self.assertFalse(saved['receipt']['acceptedCoverage'])
            self.assertEqual(db.execute('SELECT count(*) n FROM interpretation_checks WHERE interpretation_id=%s', (identifier,)).fetchone()['n'], 0)
            assessment = {'checks': [{'target': target, 'status': 'accepted', 'reason': 'Synthetic original supports this target'}
                                     for target in selected['input']['targets']], 'findings': [], 'dispositions': []}
            with patch.object(engine, 'handoff_context', side_effect=lambda db, row, packet, **kw: packet):
                engine.commit(db, selected, version, {'assessment': assessment})
            self.assertEqual({r['target'] for r in db.execute('SELECT target FROM interpretation_checks WHERE interpretation_id=%s', (identifier,)).fetchall()}, {'entity:3', 'entity:c'})
            self.assertNotEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s', (identifier,)).fetchone()['state'], 'complete')
            self.assertTrue(db.execute("SELECT 1 FROM facts WHERE version_id=%s AND field='name' AND ready", (version['id'],)).fetchone())
            self.assertFalse(db.execute("SELECT 1 FROM facts WHERE version_id=%s AND field='grade' AND ready", (version['id'],)).fetchone())
            self.assertFalse(db.execute('SELECT 1 FROM decisions d JOIN facts f ON f.id=d.fact_id WHERE f.version_id=%s', (version['id'],)).fetchone())
            db.rollback()

    def test_native_plan_resumes_after_required_context_review_with_fresh_revision(self):
        from rockingest_engine.climb_context_work import admit
        from rockingest_engine.db import connect
        identifier,work_id,packet,graph=self.fixture()
        with connect() as db, patch.object(engine,'handoff_context',side_effect=lambda db,row,packet,**kw:packet):
            original=db.execute('SELECT * FROM units WHERE id=%s',(work_id,)).fetchone()
            version=db.execute('SELECT * FROM versions WHERE id=%s',(original['version_id'],)).fetchone()
            engine.commit(db,original,version,{'graph':graph,'validation':k.validate(graph,packet)})
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            issue=k.finding('entity:c','name','identity','Synthetic name needs source review',['t1'],
                            'Check the original boulder heading.')
            engine.save_findings(db,row,row['revision_id'],[issue],'semantic')
            plan=[{'targets':['coverage:t1'],'evidence':['t1'],'instructions':'Inspect the remaining source coverage.'}]
            planned=engine.work(db,row,'repair_interpretation',packet,scope=['claim:grade3'],
                evidenceScope=['t1'],repairPlan=plan,instructions='Check the printed grade.',cycle='saved-plan')
            unit=db.execute('SELECT * FROM units WHERE id=%s',(planned,)).fetchone()
            saved_input=copy.deepcopy(unit['input'])
            unit['climb_focus']={'climbId':'fixture-climb','requiredTargets':['entity:3'],
                'requiredRevisionId':str(row['revision_id']),'nativePlanCheckpoint':True}
            selected=admit(db,unit)
            self.assertNotEqual(selected['id'],unit['id'],'An unrelated native plan must be resumable at an unspent boundary')
            self.assertEqual(selected['kind'],'repair_interpretation')
            self.assertEqual(set(selected['input']['scope']),{'entity:3','entity:c'})
            self.assertNotIn('repairPlan',selected['input'])
            self.assertNotIn('Check the printed grade.',selected['input'].get('instructions',''))
            saved=db.execute('SELECT input,receipt FROM units WHERE id=%s',(planned,)).fetchone()
            self.assertEqual(saved['input'],saved_input)
            self.assertFalse(saved['receipt']['acceptedCoverage'])
            self.assertEqual(db.execute('SELECT count(*) n FROM interpretation_checks WHERE interpretation_id=%s',
                                       (identifier,)).fetchone()['n'],0)
            # Synthetic native correction, followed by its independent review.
            engine.commit(db,selected,version,{'graph':graph,'validation':k.validate(graph,packet)})
            review=db.execute("SELECT * FROM units WHERE input->>'rootId'=%s AND kind='review_interpretation' ORDER BY ordinal DESC LIMIT 1",(identifier,)).fetchone()
            self.assertEqual(review['input']['climbPlanCheckpoint']['workId'],str(planned))
            self.assertNotEqual(review['input']['revisionId'],saved_input['revisionId'])
            issues=engine.findings(db,identifier)
            assessment={'checks':[{'target':target,'status':'accepted','reason':'Synthetic original supports the identity'}
                                   for target in review['input']['targets']], 'findings':[],
                'dispositions':[{'id':f['id'],'status':'resolved','reason':'Synthetic source review confirms the correction'}
                                for f in issues if f['target']=='entity:c']}
            engine.commit(db,review,version,{'assessment':assessment})
            resumed=db.execute("SELECT * FROM units WHERE input->>'rootId'=%s ORDER BY ordinal DESC LIMIT 1",(identifier,)).fetchone()
            self.assertEqual(resumed['kind'],'repair_interpretation')
            for key in ('scope','evidenceScope','repairPlan','instructions'):
                self.assertEqual(resumed['input'][key],saved_input[key],key)
            self.assertEqual(resumed['input']['revisionId'],review['input']['revisionId'])
            self.assertNotIn('climbContext',resumed['input'])
            self.assertNotIn('climbPlanCheckpoint',resumed['input'])
            self.assertNotEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()['state'],'complete')
            self.assertFalse(db.execute('SELECT 1 FROM decisions d JOIN facts f ON f.id=d.fact_id WHERE f.version_id=%s',
                                       (version['id'],)).fetchone())
            self.assertEqual(db.execute('SELECT input FROM units WHERE id=%s',(planned,)).fetchone()['input'],saved_input)
            self.assertEqual(db.execute('SELECT budget_from FROM interpretation_units WHERE id=%s',
                                       (identifier,)).fetchone()['budget_from'],row['budget_from'])
            db.rollback()


if __name__ == '__main__':
    unittest.main()
