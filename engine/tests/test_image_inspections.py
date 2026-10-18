"""A five-original subject must progress without inventing native acceptance."""
import copy
import json
import unittest
from unittest.mock import patch

from psycopg.types.json import Jsonb

import test_interpretation_v2 as fixtures
from rockingest_engine import blobs, image_inspections as stages, image_sources
from rockingest_engine import interpretation as engine, knowledge as k
from rockingest_engine.db import canonical, connect
from test_image_sources import image


class CertificationTests(unittest.TestCase):
    def test_exact_accepted_observation_is_required_and_never_covers_another_dependency(self):
        packet, _ = fixtures.sample()
        packet.update(anchors=[image('photo', 'a'*64)], targets=[], identityImageAttachments=['photo'])
        packet[stages.STAGE] = {'policy': stages.POLICY, 'dependencies': {'entity:3': 'current'}}
        source = blobs.put(canonical(packet))
        response = blobs.put(canonical({'checks': [{'target': 'entity:3', 'status': 'accepted'}], 'findings': []}))
        self.assertEqual(stages.certified(source, response, 'entity:3', 'current'), {'a'*64})
        self.assertEqual(stages.certified(source, response, 'entity:3', 'changed'), set())
        rejected = blobs.put(canonical({'checks': [{'target': 'entity:3', 'status': 'rejected'}], 'findings': []}))
        self.assertEqual(stages.certified(source, rejected, 'entity:3', 'current'), set())
        self.assertEqual(stages.prior_originals({stages.HISTORY: [{'target': 'entity:3', 'dependency': 'current',
            'sourcePacketBlob': source, 'responseBlob': rejected}]}, 'entity:3', 'current'), set())


class InspectionPersistenceTests(unittest.TestCase):
    setUpClass = classmethod(lambda cls: fixtures.InterpretationPersistenceTests.setUpClass.__func__(cls))
    tearDownClass = classmethod(lambda cls: fixtures.InterpretationPersistenceTests.tearDownClass.__func__(cls))
    setUp = fixtures.InterpretationPersistenceTests.setUp
    tearDown = fixtures.InterpretationPersistenceTests.tearDown
    fixture = fixtures.InterpretationPersistenceTests.fixture
    execute = fixtures.InterpretationPersistenceTests.execute
    next_work = fixtures.InterpretationPersistenceTests.next_work
    accepted = fixtures.InterpretationPersistenceTests.accepted

    def source(self, wrong_name=False):
        root, work, packet, graph = self.fixture()
        photos = [image('photo'+str(n), blobs.put(('original-'+str(n)).encode())) for n in range(5)]
        for photo in photos:
            photo['pageId'] = packet['anchors'][0]['pageId']
        packet['anchors'].extend(photos)
        graph['entities'][1]['evidence'].extend(p['id'] for p in photos)
        graph['entities'][1]['definitionEvidence'] = ['t1']
        if wrong_name:graph['entities'][1]['name']='Incorrect candidate name'
        with connect() as db:
            sha = blobs.put(canonical(packet))
            db.execute('UPDATE interpretation_units SET evidence_blob=%s WHERE id=%s', (sha, root))
            db.execute("UPDATE units SET input=jsonb_set(input,'{evidenceBlob}',to_jsonb(%s::text)) WHERE id=%s", (sha, work))
        self.execute(work, graph)
        return root, graph

    def test_two_bounded_native_inspections_then_final_review_complete_five_original_subject(self):
        root, original_graph = self.source()
        first = self.next_work(root)
        self.assertEqual(first['input']['responseKind'], 'inspect_interpretation')
        first_bytes = copy.deepcopy(first['input'])
        self.assertLessEqual(len(image_sources.attached(json.loads(blobs.read(first['input']['evidenceBlob'])))), 4)
        result = self.execute(str(first['id']), self.accepted(first))
        self.assertIn('imageInspection', result)
        self.assertFalse(result['acceptedCoverage'])
        with connect() as db:
            self.assertFalse(db.execute('SELECT 1 FROM interpretation_checks WHERE interpretation_id=%s', (root,)).fetchone())
        second = self.next_work(root)
        self.assertEqual(second['input']['responseKind'], 'inspect_interpretation')
        self.assertLessEqual(len(image_sources.attached(json.loads(blobs.read(second['input']['evidenceBlob'])))), 4)
        self.execute(str(second['id']), self.accepted(second))
        final = self.next_work(root)
        self.assertEqual(final['input']['responseKind'], 'review_interpretation')
        self.assertNotIn(stages.STAGE, final['input'])
        packet = json.loads(blobs.read(final['input']['evidenceBlob']))
        with connect() as db:
            current=engine.graph_for(db,db.execute('SELECT * FROM interpretation_units WHERE id=%s',(root,)).fetchone())
        dep = k.dependencies(current, packet)['entity:3']
        self.assertEqual(len(stages.prior_originals(packet, 'entity:3', dep)), 5)
        self.execute(str(final['id']), self.accepted(final))
        # Other ordinary checks may remain after the large subject's synthesis.
        for _ in range(3):
            following = self.next_work(root)
            if not following:
                break
            self.execute(str(following['id']), self.accepted(following))
        with connect() as db:
            row = db.execute('SELECT * FROM interpretation_units WHERE id=%s', (root,)).fetchone()
            self.assertEqual(row['state'], 'complete')
            self.assertEqual(engine.graph_for(db, row), k.bind_coverage(k.salvage(original_graph), packet))
            self.assertEqual(db.execute('SELECT input FROM units WHERE id=%s', (first['id'],)).fetchone()['input'], first_bytes)
            self.assertTrue(db.execute("SELECT 1 FROM facts WHERE version_id=%s AND field='grade' AND ready AND NOT superseded", (row['version_id'],)).fetchone())
            self.assertEqual(db.execute('SELECT count(*) n FROM interpretation_revisions WHERE interpretation_id=%s', (root,)).fetchone()['n'], 1)

    def test_concrete_inspection_rejection_queues_repair_without_full_check_authority(self):
        root, _ = self.source()
        work = self.next_work(root)
        result = self.accepted(work)
        target = work['input']['targets'][0]
        result['checks'][0].update(status='rejected', reason='The original contradicts the selected subject.')
        self.execute(str(work['id']), result)
        with connect() as db:
            self.assertTrue(engine.findings(db, root))
            self.assertFalse(db.execute('SELECT 1 FROM interpretation_checks WHERE interpretation_id=%s AND target=%s', (root, target)).fetchone())
            row = db.execute('SELECT * FROM interpretation_units WHERE id=%s', (root,)).fetchone()
            self.assertNotEqual(row['state'], 'complete')
        self.assertIn(self.next_work(root)['kind'], ('repair_interpretation','diagnose_interpretation'))

    def test_real_repair_preserves_open_finding_through_inspections_until_final_review(self):
        root, graph = self.source(wrong_name=True)
        work=self.next_work(root);rejection=self.accepted(work)
        rejection['checks'][0].update(status='rejected',reason='The printed name is Alicate de Crimpar.')
        self.execute(str(work['id']),rejection)
        repair=self.next_work(root)
        if repair['kind']=='diagnose_interpretation':
            self.execute(str(repair['id']),{'reason':'Correct the unsupported name.','instructions':'Retain all source evidence.',
                'steps':[{'targets':['entity:3'],'evidence':['t1','photo0','photo1','photo2','photo3'],
                          'instructions':'Restore the printed name Alicate de Crimpar.'}]})
            repair=self.next_work(root)
        self.assertEqual(repair['kind'],'repair_interpretation')
        delta={'baseRevision':repair['input']['revisionId'],
            **{'upsert'+name.title():[] for name in k.COLLECTIONS},
            **{'remove'+name.title():[] for name in k.COLLECTIONS}}
        entity=copy.deepcopy(graph['entities'][1]);entity['name']='Alicate de Crimpar'
        delta['upsertEntities']=[entity]
        self.execute(str(repair['id']),delta)
        final_seen=False
        for _ in range(7):
            review=self.next_work(root)
            if not review:break
            with connect() as db:issues=engine.findings(db,root)
            inspecting=review['input'].get('responseKind')=='inspect_interpretation'
            dispositions=[] if inspecting else [{'id':f['id'],'status':'resolved',
                'reason':'The current candidate now has the printed name.'} for f in issues]
            if not inspecting:final_seen=True
            self.execute(str(review['id']),self.accepted(review,dispositions))
            if inspecting:
                with connect() as db:self.assertTrue(engine.findings(db,root))
        with connect() as db:
            self.assertTrue(final_seen)
            self.assertFalse(engine.findings(db,root))
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s',(root,)).fetchone()['state'],'complete')

    def test_changed_candidate_cannot_reuse_prior_image_observations(self):
        root, _ = self.source()
        work = self.next_work(root)
        self.execute(str(work['id']), self.accepted(work))
        with connect() as db:
            row = db.execute('SELECT * FROM interpretation_units WHERE id=%s', (root,)).fetchone()
            packet = json.loads(blobs.read(row['evidence_blob']))
            graph = engine.graph_for(db, row)
            deps = k.dependencies(graph, packet)
            self.assertTrue(stages.observations(db, row, deps))
            graph['entities'][1]['name'] = 'Changed subject'
            self.assertFalse(stages.observations(db, row, k.dependencies(graph, packet)))

    def test_normal_admission_recovers_an_unattempted_legacy_replanning_loop(self):
        root,_=self.source();unit=self.next_work(root)
        legacy={key:value for key,value in unit['input'].items()
                if key not in (stages.STAGE,'responseKind')}
        legacy.update(scope=['entity:3'],targets=['entity:3'],repairPlan=[],
            evidenceScope=['t1','photo0','photo1','photo2','photo3'],
            planInspectionPolicy='native-plan-inspection-without-repair-findings-v1')
        with connect() as db:
            db.execute("UPDATE units SET kind='diagnose_interpretation',input=%s WHERE id=%s",(Jsonb(legacy),unit['id']))
            replacements=engine.refresh_pending_handoffs(db,unit['version_id'],unit['id'])
            self.assertIn(str(unit['id']),replacements)
            replacement=db.execute('SELECT * FROM units WHERE id=%s',(replacements[str(unit['id'])],)).fetchone()
            self.assertEqual(replacement['kind'],'review_interpretation')
            self.assertEqual(replacement['input']['responseKind'],'inspect_interpretation')
            prior=db.execute('SELECT input,receipt FROM units WHERE id=%s',(unit['id'],)).fetchone()
            self.assertEqual(prior['input'],legacy)
            self.assertFalse(prior['receipt']['acceptedCoverage'])
            self.assertFalse(db.execute('SELECT 1 FROM interpretation_checks WHERE interpretation_id=%s',(root,)).fetchone())
