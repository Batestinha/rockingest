"""Native step originals survive correction, review and legacy handoffs."""
import json
import unittest
from unittest.mock import patch

from psycopg.types.json import Jsonb

import test_interpretation_v2 as fixtures
import test_throughput as throughput_fixtures
from rockingest_engine import blobs,interpretation as engine,knowledge as k
from rockingest_engine import image_sources,repair_evidence,source_retrieval,inference_admission as admission
from rockingest_engine.db import canonical,connect,uid


def image(ref,sha):
    return {'id':ref,'kind':'image','imageSha256':sha,'originalImageSha256':sha,'sourceSha256':sha,'pageId':uid()}


class PlanImageTests(unittest.TestCase):
    def hinted(self):
        packet,graph=fixtures.sample();pool=[image('photo'+str(n),str(n)*64) for n in range(5)]
        packet['identities']=[{'key':'key'+str(n),'kind':'problem','name':'Alicate de Crimpar',
            'label':'3','parent_key':None,'citation':{'anchorId':a['id']}} for n,a in enumerate(pool)]
        return packet,graph,pool

    def test_optional_photo_hints_do_not_become_required_comparisons(self):
        packet,graph,pool=self.hinted()
        result=source_retrieval.identity_images(packet,pool,graph,['entity:3'])
        self.assertEqual(result['identityImageContext']['deferred'],['photo4'])
        self.assertEqual(result['identityImageContext']['optionalDeferred'],['photo4'])
        self.assertEqual(result['identityImageContext']['requiredDeferred'],[])
        self.assertEqual(len(image_sources.attached(result)),4)
        self.assertEqual(result['targets'],packet['targets'])

    def test_actual_record_citations_still_require_all_their_originals(self):
        packet,graph,pool=self.hinted();graph['entities'][1]['evidence']+=[a['id'] for a in pool]
        result=source_retrieval.identity_images(packet,pool,graph,['entity:3'])
        self.assertEqual(result['identityImageContext']['requiredDeferred'],['photo4'])
        self.assertEqual(result['identityImageContext']['optionalDeferred'],[])

    def test_native_finding_original_precedes_optional_index_hints(self):
        packet,graph,pool=self.hinted();wanted=image('z-required','z'*64);pool.append(wanted)
        findings=[{'target':'entity:3','evidence':['z-required']}]
        result=source_retrieval.identity_images(packet,pool,graph,['entity:3'],findings)
        self.assertIn('z-required',result['identityImageAttachments'])
        self.assertEqual(result['identityImageContext']['requiredDeferred'],[])
        self.assertEqual(len(result['identityImageContext']['optionalDeferred']),2)

    def test_registered_comparison_original_is_required_even_when_not_cited_by_record(self):
        packet,graph,pool=self.hinted()
        packet['identityComparisons']={'questions':[{'target':'entity:3',
            'candidates':[{'key':'key'+str(n),'anchorId':a['id']} for n,a in enumerate(pool)]}]}
        result=source_retrieval.identity_images(packet,pool,graph,['entity:3'])
        self.assertEqual(result['identityImageContext']['requiredDeferred'],['photo4'])

    def test_requested_original_precedes_optional_hints_for_the_same_entity(self):
        packet,graph=fixtures.sample();pool=[]
        for n in range(6):
            ref='photo'+str(n);pool.append(image(ref,str(n)*64))
            packet['identities'].append({'key':'key'+str(n),'kind':'problem','name':'Alicate de Crimpar',
                'label':'3','parent_key':None,'citation':{'anchorId':ref}})
        result=source_retrieval.identity_images(packet,pool,graph,['entity:3'],evidence_scope=['photo5'])
        self.assertEqual(result['identityImageAttachments'][0],'photo5')
        self.assertEqual(len(result['identityImageAttachments']),4)
        self.assertNotIn('photo5',result['identityImageContext']['deferred'])
        self.assertEqual(result['targets'],packet['targets'])

    def test_primary_original_is_supplied_without_consuming_the_context_budget(self):
        packet,graph=fixtures.sample();pool=[image('primary','p'*64)]
        packet['anchors'].append(pool[0]);packet['targets'].append('primary')
        refs=['primary']
        for n in range(4):pool.append(image('context'+str(n),str(n)*64));refs.append(pool[-1]['id'])
        result=source_retrieval.identity_images(packet,pool,graph,['entity:3'],evidence_scope=refs)
        self.assertEqual(set(result['identityImageAttachments']),set(refs))
        self.assertEqual(result['identityImageContext']['deferred'],[])
        self.assertEqual(result['identityImageContext']['maximumOriginals'],4)

    def test_five_distinct_context_originals_still_require_replanning(self):
        packet,graph=fixtures.sample();pool=[image('photo'+str(n),str(n)*64) for n in range(5)]
        result=source_retrieval.identity_images(packet,pool,graph,['entity:3'],evidence_scope=[a['id'] for a in pool])
        self.assertEqual(len(result['identityImageAttachments']),4)
        self.assertEqual(result['identityImageContext']['deferred'],['photo4'])

    def test_text_only_native_step_clears_stale_optional_image_attachments(self):
        packet,graph=fixtures.sample();packet['anchors'].append(image('old','a'*64))
        packet.update(identityImageAttachments=['old'],identityImageContext={'deferred':['old-deferred']})
        result=source_retrieval.identity_images(packet,[],graph,['claim:grade3'],evidence_scope=['t1'])
        self.assertEqual(result['identityImageAttachments'],[])
        self.assertEqual(result['identityImageContext']['deferred'],[])
        self.assertEqual(result['anchors'],packet['anchors'])


class PausedAdmissionTests(unittest.TestCase):
    def test_paused_capacity_and_io_are_distinguished_and_both_still_defer(self):
        summary=throughput_fixtures.AdmissionTests().summary();summary['state']='paused'
        self.assertEqual(admission.decision(summary),'host_capacity_paused')
        summary['stateReasons']=[{'code':'io_pressure'}]
        self.assertEqual(admission.decision(summary),'host_io_pressure')
        summary['stateReasons']=[{'code':'admission_paused'}]
        self.assertEqual(admission.decision(summary),'host_capacity_paused')

    def test_actual_maintenance_marker_and_exclusive_lock_still_defer(self):
        with patch.dict('os.environ',{'ENGINE_INFERENCE_ADMISSION':'host-v1'}),\
             patch.object(type(admission.MAINTENANCE),'exists',return_value=True):
            self.assertEqual(admission.reason(),'host_maintenance')
        with patch.dict('os.environ',{'ENGINE_INFERENCE_ADMISSION':'host-v1'}),\
             patch.object(admission.os,'open',return_value=37),\
             patch.object(admission.os,'close') as close,\
             patch.object(admission.fcntl,'flock',side_effect=BlockingIOError):
            with self.assertRaisesRegex(admission.Deferred,'host_maintenance'):
                with admission.admission():self.fail('Exclusive host lock must block admission')
            close.assert_called_once_with(37)


class PlanEvidencePersistenceTests(unittest.TestCase):
    setUpClass=classmethod(lambda cls:fixtures.InterpretationPersistenceTests.setUpClass.__func__(cls))
    tearDownClass=classmethod(lambda cls:fixtures.InterpretationPersistenceTests.tearDownClass.__func__(cls))
    setUp=fixtures.InterpretationPersistenceTests.setUp
    tearDown=fixtures.InterpretationPersistenceTests.tearDown
    fixture=fixtures.InterpretationPersistenceTests.fixture
    execute=fixtures.InterpretationPersistenceTests.execute
    next_work=fixtures.InterpretationPersistenceTests.next_work
    accepted=fixtures.InterpretationPersistenceTests.accepted

    def test_optional_hints_allow_direct_native_correction_and_independent_review(self):
        root,work,packet,graph=self.fixture();self.execute(work,graph)
        review=self.next_work(root);self.execute(str(review['id']),self.accepted(review))
        _,_,pool=PlanImageTests().hinted()
        packet['identities']=[{'key':'key'+str(n),'kind':'problem','name':'Alicate de Crimpar',
            'label':'3','parent_key':None,'citation':{'anchorId':a['id']}} for n,a in enumerate(pool)]
        hinted=source_retrieval.identity_images(packet,pool,graph,['entity:3'])
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(root,)).fetchone()
            revisions=db.execute('SELECT * FROM interpretation_revisions WHERE interpretation_id=%s ORDER BY id',(root,)).fetchall()
            checks=db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target,dependency_sha256',(root,)).fetchall()
            correction=engine.work(db,row,'repair_interpretation',packet,_prepared_handoff=hinted)
            self.assertEqual(db.execute('SELECT kind FROM units WHERE id=%s',(correction,)).fetchone()['kind'],'repair_interpretation')
            independent=engine.work(db,row,'review_interpretation',hinted,_prepared_handoff=hinted,targets=['entity:3'])
            self.assertEqual(db.execute('SELECT kind FROM units WHERE id=%s',(independent,)).fetchone()['kind'],'review_interpretation')
            self.assertEqual(revisions,db.execute('SELECT * FROM interpretation_revisions WHERE interpretation_id=%s ORDER BY id',(root,)).fetchall())
            self.assertEqual(checks,db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target,dependency_sha256',(root,)).fetchall())

    def test_five_required_originals_still_require_native_source_grouping(self):
        root,work,packet,graph=self.fixture();self.execute(work,graph)
        review=self.next_work(root);self.execute(str(review['id']),self.accepted(review))
        _,_,pool=PlanImageTests().hinted()
        hinted=source_retrieval.identity_images(packet,pool,graph,['entity:3'],evidence_scope=[a['id'] for a in pool])
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(root,)).fetchone()
            correction=engine.work(db,row,'repair_interpretation',packet,_prepared_handoff=hinted)
            self.assertEqual(db.execute('SELECT kind FROM units WHERE id=%s',(correction,)).fetchone()['kind'],'diagnose_interpretation')

    def planned(self,repeated_scope=False):
        root,work,packet,graph=self.fixture();original=image('wanted',blobs.put(b'isolated native plan original'))
        original['pageId']=packet['anchors'][0]['pageId'];packet['anchors'].append(original)
        packet['identityImageAttachments']=[]
        with connect() as db:
            blob=blobs.put(canonical(packet));db.execute('UPDATE interpretation_units SET evidence_blob=%s WHERE id=%s',(blob,root))
            db.execute("UPDATE units SET input=jsonb_set(input,'{evidenceBlob}',to_jsonb(%s::text)) WHERE id=%s",(blob,work))
        self.execute(work,graph);review=self.next_work(root);self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(root,)).fetchone()
            live=json.loads(blobs.read(row['evidence_blob']))
            diagnosis=engine.work(db,row,'diagnose_interpretation',live)
        steps=[{'targets':['entity:3'],'evidence':['wanted'],'instructions':'Compare the requested original.'},
               {'targets':['entity:3'] if repeated_scope else ['claim:grade3'],'evidence':['t1'],'instructions':'Verify the source wording.'}]
        self.execute(diagnosis,{'reason':'Native source grouping','instructions':'Preserve all other source records.','steps':steps})
        return root,self.next_work(root),steps,original

    def delta(self,work):
        return {'baseRevision':work['input']['revisionId'],
            **{'upsert'+name.title():[] for name in k.COLLECTIONS},
            **{'remove'+name.title():[] for name in k.COLLECTIONS}}

    def legacy_input(self,work):
        data=dict(work['input']);data.pop('evidenceScope',None)
        packet=json.loads(blobs.read(data['evidenceBlob']));packet['identityImageAttachments']=[]
        data['evidenceBlob']=blobs.put(canonical(packet))
        with connect() as db:db.execute('UPDATE units SET input=%s WHERE id=%s',(Jsonb(data),work['id']))
        return {**work,'input':data}

    def test_plan_without_findings_runs_required_native_reviews_without_empty_patches(self):
        root,work,steps,original=self.planned()
        with connect() as db:
            revisions=db.execute('SELECT * FROM interpretation_revisions WHERE interpretation_id=%s ORDER BY id',(root,)).fetchall()
            checks=db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target,dependency_sha256',(root,)).fetchall()
            changed=engine.refresh_pending_handoffs(db,work['version_id'],unit_id=work['id'])
            inspection=db.execute('SELECT * FROM units WHERE id=%s',(changed[str(work['id'])],)).fetchone()
            self.assertEqual(inspection['kind'],'review_interpretation')
            self.assertEqual(inspection['input']['scope'],steps[0]['targets'])
            self.assertEqual(inspection['input']['evidenceScope'],steps[0]['evidence'])
            self.assertEqual(inspection['input']['repairPlan'],steps[1:])
            self.assertIn(steps[0]['instructions'],inspection['input']['instructions'])
            self.assertEqual(db.execute('SELECT input FROM units WHERE id=%s',(work['id'],)).fetchone()['input'],work['input'])
            self.assertEqual(revisions,db.execute('SELECT * FROM interpretation_revisions WHERE interpretation_id=%s ORDER BY id',(root,)).fetchall())
            self.assertEqual(checks,db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target,dependency_sha256',(root,)).fetchall())
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s',(root,)).fetchone()['state'],'verifying')
        self.assertIn(original,image_sources.attached(json.loads(blobs.read(inspection['input']['evidenceBlob']))))
        self.execute(str(inspection['id']),self.accepted(inspection))
        following=self.next_work(root)
        with connect() as db:
            changed=engine.refresh_pending_handoffs(db,following['version_id'],unit_id=following['id'])
            final=db.execute('SELECT * FROM units WHERE id=%s',(changed[str(following['id'])],)).fetchone()
        self.assertEqual(final['kind'],'review_interpretation')
        self.assertEqual(final['input']['evidenceScope'],steps[1]['evidence'])
        self.execute(str(final['id']),self.accepted(final))
        with connect() as db:
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s',(root,)).fetchone()['state'],'complete')
            self.assertEqual(revisions,db.execute('SELECT * FROM interpretation_revisions WHERE interpretation_id=%s ORDER BY id',(root,)).fetchall())
        self.assertIsNone(self.next_work(root))

    def test_existing_findings_preserve_the_native_correction_step(self):
        root,work,_,_=self.planned()
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(root,)).fetchone()
            engine.save_findings(db,row,row['revision_id'],[k.finding('entity:3','record','identity',
                'The changed original requires an actual candidate correction.',['wanted'])],'semantic')
            changed=engine.refresh_pending_handoffs(db,work['version_id'],unit_id=work['id'])
            current=db.execute('SELECT * FROM units WHERE id=%s',(changed.get(str(work['id']),work['id']),)).fetchone()
            self.assertEqual(current['kind'],'repair_interpretation')

    def test_inspection_rejection_withholds_the_affected_facts_and_keeps_its_finding(self):
        root,work,_,_=self.planned()
        with connect() as db:
            changed=engine.refresh_pending_handoffs(db,work['version_id'],unit_id=work['id'])
            inspection=db.execute('SELECT * FROM units WHERE id=%s',(changed[str(work['id'])],)).fetchone()
        assessment=self.accepted(inspection)
        for check in assessment['checks']:
            if check['target']=='entity:3':check['status']='rejected'
        assessment['findings']=[{'target':'entity:3','property':'record','code':'identity',
            'reason':'The newly inspected original disproves this binding.','evidence':['t1','wanted'],
            'resolution':'Correct the source identity and preserve the original values.'}]
        self.execute(str(inspection['id']),assessment)
        with connect() as db:
            self.assertTrue(engine.findings(db,root))
            self.assertFalse(db.execute("SELECT 1 FROM facts f JOIN interpretation_publications p ON p.fact_id=f.id WHERE p.interpretation_id=%s AND f.subject_kind='problem' AND f.ready AND NOT f.superseded",(root,)).fetchone())
            self.assertNotEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s',(root,)).fetchone()['state'],'complete')

    def test_missing_requested_original_still_routes_inspection_to_diagnosis(self):
        root,work,_,_=self.planned()
        packet=json.loads(blobs.read(work['input']['evidenceBlob']))
        packet['identityImageAttachments']=[]
        with connect() as db,patch.object(engine,'handoff_context',return_value=packet):
            changed=engine.refresh_pending_handoffs(db,work['version_id'],unit_id=work['id'])
            current=db.execute('SELECT * FROM units WHERE id=%s',(changed[str(work['id'])],)).fetchone()
            self.assertEqual(current['kind'],'diagnose_interpretation')
            self.assertEqual(current['input']['evidenceScope'],work['input']['evidenceScope'])
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s',(root,)).fetchone()['state'],'diagnosing')

    def test_native_step_original_reaches_correction_and_real_independent_review(self):
        root,work,steps,original=self.planned()
        self.assertEqual(work['input']['evidenceScope'],steps[0]['evidence'])
        self.assertIn(original,image_sources.attached(json.loads(blobs.read(work['input']['evidenceBlob']))))
        self.execute(str(work['id']),self.delta(work));review=self.next_work(root)
        self.assertEqual(review['input']['evidenceScope'],steps[0]['evidence'])
        self.assertIn('entity:3',review['input']['targets'],'New planned source comparison requires independent review')
        self.execute(str(review['id']),self.accepted(review));following=self.next_work(root)
        self.assertEqual(following['input']['evidenceScope'],steps[1]['evidence'])
        self.assertEqual(image_sources.attached(json.loads(blobs.read(following['input']['evidenceBlob']))),[])

    def test_legacy_unattempted_plan_restores_exact_evidence_without_rewriting_input(self):
        root,work,steps,original=self.planned();old=self.legacy_input(work)
        with connect() as db:
            revisions=db.execute('SELECT * FROM interpretation_revisions WHERE interpretation_id=%s',(root,)).fetchall()
            checks=db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target',(root,)).fetchall()
            changed=engine.refresh_pending_handoffs(db,work['version_id'],unit_id=work['id'])
            new=db.execute('SELECT * FROM units WHERE id=%s',(changed[str(work['id'])],)).fetchone()
            self.assertEqual(db.execute('SELECT input FROM units WHERE id=%s',(work['id'],)).fetchone()['input'],old['input'])
            self.assertEqual(revisions,db.execute('SELECT * FROM interpretation_revisions WHERE interpretation_id=%s',(root,)).fetchall())
            self.assertEqual(checks,db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target',(root,)).fetchall())
        self.assertEqual(new['input']['evidenceScope'],steps[0]['evidence'])
        self.assertIn(original,image_sources.attached(json.loads(blobs.read(new['input']['evidenceBlob']))))

    def test_paid_missing_original_is_retained_and_recovered_without_another_blind_call(self):
        root,work,steps,original=self.planned();old=self.legacy_input(work)
        with connect() as db:
            db.execute('''INSERT INTO agent_attempts(id,unit_id,attempt,task,connection_id,provider,model,
                settings_revision,reasoning_settings,prompt_sha256,state)
                VALUES(%s,%s,1,'fact_correction',%s,'fixture','fixture',1,'{}','fixture','failed')''',
                (uid(),work['id'],uid()))
            self.assertEqual(engine.refresh_pending_handoffs(db,work['version_id'],unit_id=work['id']),{})
            version=db.execute('SELECT * FROM versions WHERE id=%s',(work['version_id'],)).fetchone()
            checks=db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target',(root,)).fetchall()
        with patch('rockingest_engine.provider.invoke',side_effect=AssertionError('Missing original must not reach provider')):
            result=engine.perform(old,{'configuration':{}})
        self.assertFalse(result['acceptedCoverage']);self.assertIn('wanted',result['incompletePlanEvidence']['missingOriginals'])
        with connect() as db:
            engine.commit(db,old,version,result)
            self.assertEqual(db.execute('SELECT input FROM units WHERE id=%s',(work['id'],)).fetchone()['input'],old['input'])
            self.assertEqual(checks,db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target',(root,)).fetchall())
            new=db.execute('SELECT * FROM units WHERE id=%s',(result['imageContextRecoveryWorkId'],)).fetchone()
        self.assertEqual(new['input']['evidenceScope'],steps[0]['evidence'])
        self.assertIn(original,image_sources.attached(json.loads(blobs.read(new['input']['evidenceBlob']))))

    def test_repeated_target_scope_restores_the_actual_remaining_step(self):
        root,work,steps,_=self.planned(repeated_scope=True)
        first=self.legacy_input(work)
        with connect() as db:self.assertEqual(repair_evidence.for_unit(db,first),['wanted'])
        # Execute with the correct retained current-step evidence again.
        with connect() as db:db.execute('UPDATE units SET input=%s WHERE id=%s',(Jsonb(work['input']),work['id']))
        self.execute(str(work['id']),self.delta(work));review=self.next_work(root)
        self.execute(str(review['id']),self.accepted(review));last=self.legacy_input(self.next_work(root))
        with connect() as db:self.assertEqual(repair_evidence.for_unit(db,last),['t1'])

    def test_oversized_native_image_step_returns_to_diagnosis_without_checks(self):
        root,work,_,_=self.planned()
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(root,)).fetchone()
            packet=json.loads(blobs.read(row['evidence_blob']))
            refs=[]
            for n in range(5):
                a=image('over'+str(n),blobs.put(('isolated extra'+str(n)).encode()));a['pageId']=packet['anchors'][0]['pageId']
                packet['anchors'].append(a);refs.append(a['id'])
            checks=db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target',(root,)).fetchall()
            queued=engine.work(db,row,'repair_interpretation',packet,scope=['entity:3'],evidenceScope=refs)
            self.assertEqual(db.execute('SELECT kind FROM units WHERE id=%s',(queued,)).fetchone()['kind'],'diagnose_interpretation')
            self.assertEqual(checks,db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target',(root,)).fetchall())
