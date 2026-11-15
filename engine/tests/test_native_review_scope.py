"""An existing native repair plan must not expand each step into its source."""
import copy
import unittest
from unittest.mock import MagicMock, patch

from rockingest_engine import interpretation as engine, knowledge as k
from test_climb_context_work import fixture


class NativeStepRegression(unittest.TestCase):
    def queued(self, graph, packet, scope, plan):
        row = {'id': 'root', 'version_id': 'version', 'revision_id': 'revision'}
        with patch('rockingest_engine.source_retrieval.from_source', return_value=packet), \
                patch.object(engine, 'check_status', return_value=(k.dependencies(graph, packet), {})), \
                patch.object(engine, 'findings', return_value=[]), \
                patch.object(engine.blobs, 'put', return_value='blob'), \
                patch('rockingest_engine.interpretation_publish.reconcile'), patch.object(engine, 'work') as work:
            engine.next_review(MagicMock(), row, packet, graph, scope=scope,
                               repairPlan=plan, evidenceScope=['t1'])
        return work.call_args.kwargs

    def test_existing_native_step_reviews_only_its_dependency_closure(self):
        packet, graph, _ = fixture()
        plan = [{'targets': ['claim:grade3'], 'evidence': ['t1'], 'instructions': 'Later grade step'}]
        queued = self.queued(graph, packet, ['entity:3'], plan)
        self.assertEqual(set(queued['targets']), {'entity:3', 'entity:c'})
        self.assertEqual(queued['repairPlan'], plan)
        self.assertEqual(queued['evidenceScope'], ['t1'])

    def test_last_native_step_stays_bounded_even_with_no_remaining_steps(self):
        packet, graph, _ = fixture()
        queued = self.queued(graph, packet, ['entity:3'], [])
        self.assertEqual(set(queued['targets']), {'entity:3', 'entity:c'})


class NativeStepTests(unittest.TestCase):
    def test_scope_filter_retains_native_plan_and_immutable_inputs(self):
        from rockingest_engine.native_review_scope import limit
        packet, graph, _ = fixture()
        original = {'targets': list(k.dependencies(graph, packet)), 'scope': ['entity:3'],
            'repairPlan': [{'targets': ['entity:other-climb'], 'instructions': 'Later'}],
            'evidenceScope': ['t1'], 'findings': [{'target': 'entity:other-climb'}, {'target': 'graph'}]}
        before = copy.deepcopy(original)
        bounded = limit(graph, packet, original)
        self.assertEqual(set(bounded['targets']), {'entity:3', 'entity:c'})
        self.assertEqual(bounded['repairPlan'], original['repairPlan'])
        self.assertEqual(bounded['findings'], [{'target': 'graph'}])
        self.assertEqual(original, before)

    def test_deleted_step_target_retains_its_original_coverage(self):
        from rockingest_engine.native_review_scope import limit
        packet, graph, _ = fixture()
        first = limit(graph, packet, {'scope': ['entity:3'], 'repairPlan': []})
        graph['entities'] = [e for e in graph['entities'] if e['id'] != '3']
        graph['claims'] = []
        graph['coverage'][0]['claimIds'] = []
        later = limit(graph, packet, {**first, 'targets': list(k.dependencies(graph, packet))})
        self.assertEqual(later['targets'], ['coverage:t1'])

    def test_explicit_native_anchor_extraction_includes_its_new_records(self):
        from rockingest_engine.native_review_scope import limit
        packet, graph, _ = fixture()
        full = list(k.dependencies(graph, packet))
        bounded = limit(graph, packet, {'scope': ['coverage:t1'], 'repairPlan': [], 'targets': full})
        self.assertEqual(bounded['targets'], full)

    def test_native_step_not_finished_by_an_unchecked_parent(self):
        from rockingest_engine.native_review_scope import continue_step
        packet, graph, _ = fixture()
        unit = {'id': 'unit', 'input': {'scope': ['entity:3'], 'repairPlan': [
            {'targets': ['entity:other-climb'], 'instructions': 'Later'}], 'evidenceScope': ['t1']}}
        with patch.object(engine, 'work') as work:
            pending = continue_step(MagicMock(), {'id': 'root'}, graph, packet, unit, {'entity:3': 'accepted'}, [])
        self.assertTrue(pending)
        self.assertEqual(work.call_args.kwargs['targets'], ['entity:c'])
        self.assertEqual(work.call_args.kwargs['repairPlan'], unit['input']['repairPlan'])
        checked = {'entity:3': 'accepted', 'entity:c': 'accepted'}
        self.assertFalse(continue_step(MagicMock(), {'id': 'root'}, graph, packet, unit, checked,
                                     [{'target': 'entity:other-climb'}]))

    def test_paid_review_and_human_feedback_are_never_replaced(self):
        from rockingest_engine.native_review_scope import admit
        for special in ({}, {'feedbackId': 'human'}, {'imageInspectionStage': {'step': 1}}):
            db = MagicMock();db.execute.return_value.fetchone.return_value = {'paid': True}
            unit = {'id': 'unit', 'kind': 'review_interpretation', 'input': {
                'scope': ['entity:3'], 'repairPlan': [], **special}}
            self.assertIs(admit(db, unit), unit)
            self.assertFalse(any('UPDATE' in c.args[0] or 'INSERT' in c.args[0] for c in db.execute.call_args_list))

    def test_image_inspection_preserves_step_and_remaining_plan(self):
        from rockingest_engine import image_inspections
        packet, graph, _ = fixture()
        unit = {'id': 'unit', 'input': {'scope': ['entity:3'], 'evidenceScope': ['t1'],
            'repairPlan': [{'targets': ['claim:grade3'], 'instructions': 'Later'}],
            image_inspections.STAGE: {'dependencies': {'entity:c': 'hash'}}}}
        for rejected in (False, True):
            with self.subTest(rejected=rejected):
                result = {'imageInspection': {'checks': [{'target': 'entity:c',
                    'status': 'rejected' if rejected else 'accepted', 'reason': 'Synthetic'}], 'findings': []}}
                with patch.object(engine, 'save_findings'), patch.object(engine, 'findings', return_value=[]), \
                        patch.object(engine, 'check_status', return_value=(k.dependencies(graph, packet), {})), \
                        patch.object(engine, 'work') as work, patch.object(engine, 'queue_repair') as repair:
                    image_inspections.commit(MagicMock(), {'id': 'root', 'revision_id': 'rev'}, packet, graph, unit, result)
                queued = repair if rejected else work
                self.assertEqual(queued.call_args.kwargs['scope'], ['entity:3'])
                self.assertEqual(queued.call_args.kwargs['repairPlan'], unit['input']['repairPlan'])
                self.assertFalse(result['acceptedCoverage'])


class NativeStepPersistence(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from test_engine import PersistenceTests
        PersistenceTests.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        from test_engine import PersistenceTests
        PersistenceTests.tearDownClass.__func__(cls)

    def setUp(self):
        from test_interpretation_v2 import InterpretationPersistenceTests
        InterpretationPersistenceTests.setUp(self)

    def tearDown(self):
        from test_interpretation_v2 import InterpretationPersistenceTests
        InterpretationPersistenceTests.tearDown(self)

    def test_unspent_legacy_plan_is_bounded_without_native_acceptance(self):
        from test_interpretation_v2 import InterpretationPersistenceTests
        from rockingest_engine.db import connect, add_unit, digest
        from rockingest_engine.native_review_scope import admit
        root, work_id, packet, graph = InterpretationPersistenceTests.fixture(self)
        with connect() as db:
            original = db.execute('SELECT * FROM units WHERE id=%s', (work_id,)).fetchone()
            version = db.execute('SELECT * FROM versions WHERE id=%s', (original['version_id'],)).fetchone()
            with patch.object(engine, 'handoff_context', side_effect=lambda db, row, packet, **kw: packet):
                engine.commit(db, original, version, {'graph': graph, 'validation': k.validate(graph, packet)})
            general = db.execute("SELECT * FROM units WHERE input->>'rootId'=%s AND kind='review_interpretation' ORDER BY ordinal DESC LIMIT 1", (root,)).fetchone()
            data = {**general['input'], 'scope': ['entity:3'], 'evidenceScope': ['t1'],
                    'repairPlan': [{'targets': ['claim:grade3'], 'evidence': ['t1'], 'instructions': 'Later grade'}]}
            identifier = add_unit(db, version['id'], 'review_interpretation', digest(data), data)
            legacy = db.execute('SELECT * FROM units WHERE id=%s', (identifier,)).fetchone()
            with patch.object(engine, 'handoff_context', side_effect=lambda db, row, packet, **kw: packet):
                bounded = admit(db, legacy)
            self.assertNotEqual(bounded['id'], legacy['id'])
            self.assertEqual(set(bounded['input']['targets']), {'entity:3', 'entity:c'})
            self.assertEqual(bounded['input']['repairPlan'], data['repairPlan'])
            saved = db.execute('SELECT input,receipt FROM units WHERE id=%s', (legacy['id'],)).fetchone()
            self.assertEqual(saved['input'], data)
            self.assertFalse(saved['receipt']['acceptedCoverage'])
            self.assertFalse(db.execute('SELECT 1 FROM interpretation_checks WHERE interpretation_id=%s', (root,)).fetchone())
            self.assertFalse(db.execute('SELECT 1 FROM agent_attempts WHERE unit_id=%s', (bounded['id'],)).fetchone())
            db.rollback()
