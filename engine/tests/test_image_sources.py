"""A cited image must reach the native call before its check has authority."""
import copy
import json
import unittest
from unittest.mock import patch

import test_interpretation_v2 as fixtures
from rockingest_engine import blobs,image_sources,image_review_support,source_retrieval
from rockingest_engine import interpretation as engine,knowledge as k
from rockingest_engine.db import canonical,connect,uid


def image(ref,sha):
    return {'id':ref,'kind':'image','imageSha256':sha,'originalImageSha256':sha,
            'sourceSha256':sha,'pageId':uid()}


class OriginalImageTests(unittest.TestCase):
    def test_direct_definition_and_finding_originals_are_attached_without_identity_hints(self):
        packet,graph=fixtures.sample()
        graph['entities'][1]['definitionEvidence']=['direct']
        originals=[image('direct','a'*64),image('contradiction','b'*64),image('unrelated','c'*64)]
        before=copy.deepcopy(packet)
        result=source_retrieval.identity_images(packet,originals,graph,['entity:3'],[
            {'target':'entity:3','evidence':['contradiction']},
            {'target':'entity:c','evidence':['unrelated']}])
        self.assertEqual(set(result['identityImageAttachments']),{'direct','contradiction'})
        self.assertEqual(result['targets'],packet['targets'])
        self.assertEqual(packet,before)
        self.assertEqual({a['id'] for a in image_sources.attached(result)},{'direct','contradiction'})

    def test_cited_originals_obey_budget_and_deferred_image_is_available_in_its_native_scope(self):
        packet,graph=fixtures.sample();graph['entities']=[];pool=[]
        for i in range(5):
            pool.append(image('photo'+str(i),str(i)*64))
            graph['entities'].append({'id':str(i),'kind':'boulder','name':'Rock '+str(i),
                'label':'','parentId':None,'existingKey':None,'evidence':['photo'+str(i)]})
        result=source_retrieval.identity_images(packet,pool,graph,['entity:'+str(i) for i in range(5)])
        self.assertEqual(len(result['identityImageAttachments']),4)
        self.assertEqual(result['identityImageContext']['deferred'],['photo4'])
        scoped=source_retrieval.identity_images(result,pool,graph,['entity:4'])
        self.assertEqual(scoped['identityImageAttachments'],['photo4'])
        self.assertEqual(scoped['identityImageContext']['deferred'],[])
        self.assertEqual({a['id'] for a in scoped['anchors']},{a['id'] for a in result['anchors']})

    def test_check_authority_uses_the_actual_call_original_not_later_packet_metadata(self):
        packet,graph=fixtures.sample();packet['anchors'].append(image('photo','x'*64))
        graph['entities'][1]['evidence'].append('photo')
        hidden={**packet,'identityImageAttachments':[]}
        visible={**packet,'identityImageAttachments':['photo']}
        checks=[{'target':'entity:3','status':'accepted','work_evidence_blob':'old'},
                {'target':'claim:grade3','status':'accepted','work_evidence_blob':'old'}]
        image_sources.delivered.cache_clear()
        with patch.object(blobs,'read',side_effect=lambda ref:canonical(hidden if ref=='old' else visible)):
            self.assertEqual(image_sources.statuses(graph,visible,checks),{
                'entity:3':'pending','claim:grade3':'accepted'})
            checks[0]['work_evidence_blob']='new'
            self.assertEqual(image_sources.statuses(graph,visible,checks)['entity:3'],'accepted')
        image_sources.delivered.cache_clear()

    def test_original_alias_proves_the_same_pixels_without_requiring_duplicate_attachment(self):
        packet,graph=fixtures.sample();packet['anchors'].append(image('cited','x'*64))
        graph['entities'][1]['definitionEvidence']=['cited']
        supplied={**packet,'anchors':[packet['anchors'][0],image('alias','x'*64)],'identityImageAttachments':['alias']}
        checks=[{'target':'entity:3','status':'accepted','work_evidence_blob':'alias-call'}]
        image_sources.delivered.cache_clear()
        with patch.object(blobs,'read',return_value=canonical(supplied)):
            self.assertEqual(image_sources.unseen(graph,packet,checks),set())
        image_sources.delivered.cache_clear()


class OriginalImagePersistenceTests(unittest.TestCase):
    setUpClass=classmethod(lambda cls:fixtures.InterpretationPersistenceTests.setUpClass.__func__(cls))
    tearDownClass=classmethod(lambda cls:fixtures.InterpretationPersistenceTests.tearDownClass.__func__(cls))
    setUp=fixtures.InterpretationPersistenceTests.setUp
    tearDown=fixtures.InterpretationPersistenceTests.tearDown
    fixture=fixtures.InterpretationPersistenceTests.fixture
    execute=fixtures.InterpretationPersistenceTests.execute
    next_work=fixtures.InterpretationPersistenceTests.next_work
    accepted=fixtures.InterpretationPersistenceTests.accepted

    def test_legacy_unseen_acceptance_is_withheld_and_recovered_only_by_a_new_native_review(self):
        root,work,packet,graph=self.fixture()
        original=image('context-original',blobs.put(b'isolated original image'))
        original['pageId']=packet['anchors'][0]['pageId']
        packet['anchors'].append(original);packet['identityImageAttachments']=[]
        graph['entities'][1]['definitionEvidence']=['t1','context-original']
        graph['entities'][1]['evidence'].append('context-original')
        # Construct the pre-fix native history in this disposable database.
        with connect() as db:
            db.execute('UPDATE interpretation_units SET evidence_blob=%s WHERE id=%s',(blobs.put(canonical(packet)),root))
            db.execute("UPDATE units SET input=jsonb_set(input,'{evidenceBlob}',to_jsonb(%s::text)) WHERE id=%s",
                       (blobs.put(canonical(packet)),work))
        legacy=lambda graph,packet,checks:{c['target']:c['status'] for c in checks}
        with patch.object(source_retrieval,'identity_images',side_effect=lambda packet,*args:packet),\
             patch.object(image_sources,'statuses',side_effect=legacy):
            self.execute(work,graph);old=self.next_work(root)
            self.execute(str(old['id']),self.accepted(old))
        with connect() as db:
            before=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(root,)).fetchone()
            self.assertEqual(before['state'],'complete')
            checks=db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target',(root,)).fetchall()
            revisions=db.execute('SELECT * FROM interpretation_revisions WHERE interpretation_id=%s',(root,)).fetchall()
            self.assertNotIn(original,image_sources.attached(json.loads(blobs.read(old['input']['evidenceBlob']))))
            retained=engine.graph_for(db,before)
            live=json.loads(blobs.read(before['evidence_blob']))
            self.assertEqual(engine.check_status(db,before,retained,live)[1]['entity:3'],'pending')
            image_review_support.refresh(db,before['version_id'])
            current=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(root,)).fetchone()
            self.assertEqual(current['state'],'verifying')
            self.assertEqual(current['revision_id'],before['revision_id'])
            self.assertEqual(checks,db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target',(root,)).fetchall())
            self.assertEqual(revisions,db.execute('SELECT * FROM interpretation_revisions WHERE interpretation_id=%s',(root,)).fetchall())
            self.assertEqual(db.execute('SELECT input FROM units WHERE id=%s',(old['id'],)).fetchone()['input'],old['input'])
            self.assertFalse(db.execute("SELECT 1 FROM facts WHERE version_id=%s AND field='grade' AND ready AND NOT superseded",(before['version_id'],)).fetchone())
        review=self.next_work(root)
        self.assertEqual(review['kind'],'review_interpretation')
        self.assertIn(original,image_sources.attached(json.loads(blobs.read(review['input']['evidenceBlob']))))
        self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s',(root,)).fetchone()['state'],'complete')
            self.assertTrue(db.execute("SELECT 1 FROM facts WHERE version_id=%s AND field='grade' AND ready AND NOT superseded",(before['version_id'],)).fetchone())

    def test_review_with_deferred_originals_uses_native_planning_without_accepting_checks(self):
        root,_,packet,_=self.fixture()
        packet['identityImageContext']={'deferred':['fifth'],'maximumOriginals':4,'groups':[]}
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(root,)).fetchone()
            with patch.object(engine,'handoff_context',return_value=packet):
                work=engine.work(db,row,'review_interpretation',packet,targets=['entity:3'])
            self.assertEqual(db.execute('SELECT kind FROM units WHERE id=%s',(work,)).fetchone()['kind'],'diagnose_interpretation')
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s',(root,)).fetchone()['state'],'diagnosing')
            self.assertFalse(db.execute('SELECT 1 FROM interpretation_checks WHERE interpretation_id=%s',(root,)).fetchone())

    def test_scoped_review_requests_only_checks_whose_originals_are_supplied(self):
        root,work,packet,graph=self.fixture()
        self.execute(work,graph)
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(root,)).fetchone()
            live=json.loads(blobs.read(row['evidence_blob']))
            photos=[image('one','1'*64),image('two','2'*64)]
            for a in photos:a['pageId']=packet['anchors'][0]['pageId']
            live.update(anchors=[*live['anchors'],*photos],identityImageAttachments=['one'])
            live['identityImageContext']={'deferred':['two'],'maximumOriginals':4,'groups':[]}
            graph['entities'][0]['definitionEvidence']=['one']
            graph['entities'][1]['definitionEvidence']=['two']
            with patch.object(engine,'handoff_context',return_value=live),\
                 patch.object(engine,'graph_for',return_value=graph):
                queued=engine.work(db,row,'review_interpretation',live,
                    targets=['entity:c','entity:3','claim:grade3'],scope=['entity:c'])
            unit=db.execute('SELECT * FROM units WHERE id=%s',(queued,)).fetchone()
            self.assertEqual(unit['kind'],'review_interpretation')
            self.assertEqual(unit['input']['targets'],['entity:c','claim:grade3'])
            self.assertEqual(unit['input']['scope'],['entity:c'])

    def test_native_scoped_patch_keeps_its_original_scope_for_independent_review(self):
        root,work,packet,graph=self.fixture()
        self.execute(work,graph);review=self.next_work(root)
        self.execute(str(review['id']),self.accepted(review))
        plan=[{'targets':['claim:grade3'],'evidence':['t1'],'instructions':'Retain the qualifier.'}]
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(root,)).fetchone()
            live=json.loads(blobs.read(row['evidence_blob']))
            repair=engine.work(db,row,'repair_interpretation',live,scope=['entity:3'],repairPlan=plan)
        delta={'baseRevision':str(row['revision_id']),
            **{'upsert'+name.title():[] for name in k.COLLECTIONS},
            **{'remove'+name.title():[] for name in k.COLLECTIONS}}
        self.execute(repair,delta)
        following=self.next_work(root)
        self.assertEqual(following['kind'],'review_interpretation')
        self.assertEqual(following['input']['scope'],['entity:3'])
        self.assertEqual(following['input']['repairPlan'],plan)

    def test_empty_scoped_review_preserves_remaining_native_plan_without_a_paid_call(self):
        root,work,packet,graph=self.fixture()
        self.execute(work,graph);review=self.next_work(root)
        self.execute(str(review['id']),self.accepted(review))
        plan=[{'targets':['claim:grade3'],'evidence':['t1'],'instructions':'Verify the remaining source qualifier.'}]
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(root,)).fetchone()
            live=json.loads(blobs.read(row['evidence_blob']))
            queued=engine.work(db,row,'review_interpretation',live,targets=[],scope=['entity:3'],repairPlan=plan)
        with connect() as db:
            unit=db.execute('SELECT * FROM units WHERE id=%s',(queued,)).fetchone()
            version=db.execute('SELECT * FROM versions WHERE id=%s',(unit['version_id'],)).fetchone()
        with patch('rockingest_engine.provider.invoke',side_effect=AssertionError('No paid empty review')):
            result=engine.perform(unit,{'configuration':{}})
        with connect() as db:
            engine.commit(db,unit,version,result)
            from psycopg.types.json import Jsonb
            db.execute('UPDATE units SET receipt=%s,completed_at=now() WHERE id=%s',(Jsonb(result),queued))
        self.assertTrue(result['retainedCheckCompletion'])
        following=self.next_work(root)
        self.assertEqual(following['kind'],'repair_interpretation')
        self.assertEqual(following['input']['scope'],plan[0]['targets'])
        self.assertEqual(following['input']['instructions'],plan[0]['instructions'])
