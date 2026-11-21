import copy,json,unittest
from unittest.mock import patch
from psycopg.types.json import Jsonb

from rockingest_engine import blobs,interpretation as engine,identity_comparisons as comparisons
from rockingest_engine.db import connect,uid,canonical,digest,add_unit
from test_engine import PersistenceTests as DatabaseFixture
from test_interpretation_v2 import InterpretationPersistenceTests as Helpers


class IdentityComparisonTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):DatabaseFixture.setUpClass.__func__(cls)
    @classmethod
    def tearDownClass(cls):DatabaseFixture.tearDownClass.__func__(cls)
    setUp=Helpers.setUp
    tearDown=Helpers.tearDown
    fixture=Helpers.fixture
    execute=Helpers.execute
    next_work=Helpers.next_work
    accepted=Helpers.accepted

    def finish_reviews(self,identifier):
        for _ in range(5):
            review=self.next_work(identifier)
            if not review:return
            self.assertEqual(review['kind'],'review_interpretation')
            self.execute(str(review['id']),self.accepted(review))
        self.fail('Unchanged source/context review did not converge')

    def pair(self,*,different_parent=False,text_definition=False):
        first,work,packet,graph=self.fixture(with_topo=True,definition_policy=True)
        graph['entities'][1].update(evidence=['i1','t1'],definitionEvidence=['i1','t1'])
        self.execute(work,graph)
        review=self.next_work(first);self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            original=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(first,)).fetchone()
            parent=db.execute("SELECT subject_key FROM facts WHERE version_id=%s AND subject_kind='boulder' AND ready LIMIT 1",(original['version_id'],)).fetchone()['subject_key']
            child=db.execute("SELECT subject_key FROM facts WHERE version_id=%s AND field='grade' AND ready LIMIT 1",(original['version_id'],)).fetchone()['subject_key']
            for anchor in packet['anchors']:
                db.execute('INSERT INTO evidence_anchors(id,interpretation_id,page_id,content_sha256,kind,data) VALUES(%s,%s,%s,%s,%s,%s)',
                           (anchor['id'],first,anchor['pageId'],digest(anchor),anchor['kind'],Jsonb(anchor)))
            second=uid();page=uid();other=copy.deepcopy(packet);other['sourceKey']='other-view'
            other['targets']=['t2','i2'];other['anchors'][0].update(id='t2',pageId=page)
            text='Sector Coast. '+other['anchors'][0]['text']
            if different_parent:text=text.replace('Boulder C','Boulder D')
            sha=blobs.put(text.encode());other['anchors'][0].update(text=text,sourceSha256=sha)
            image=blobs.put(b'second isolated photograph')
            other['anchors'][1].update(id='i2',pageId=page,imageSha256=image,sourceSha256=image)
            capture=add_unit(db,original['version_id'],'page','other-view',{})
            db.execute("UPDATE units SET receipt='{}',completed_at=now() WHERE id=%s",(capture,))
            db.execute('INSERT INTO pages(id,version_id,unit_id,number,title,text,blob,sha256) VALUES(%s,%s,%s,2,%s,%s,%s,%s)',
                       (page,original['version_id'],capture,'Another view',text,sha,sha))
            db.execute('INSERT INTO interpretation_units(id,version_id,source_key,evidence_blob,page_ids,ordinal) VALUES(%s,%s,%s,%s,%s,2)',
                       (second,original['version_id'],'other-view',blobs.put(canonical(other)),Jsonb([page])))
            for anchor in other['anchors']:
                db.execute('INSERT INTO evidence_anchors(id,interpretation_id,page_id,content_sha256,kind,data) VALUES(%s,%s,%s,%s,%s,%s)',
                           (anchor['id'],second,anchor['pageId'],digest(anchor),anchor['kind'],Jsonb(anchor)))
            other_graph=json.loads(json.dumps(graph).replace('"t1"','"t2"').replace('"i1"','"i2"'))
            if text_definition:other_graph['entities'][1]['definitionEvidence']=['t2']
            other_graph['entities'][0].update(existingKey=None if different_parent else parent,parentId='coast')
            if different_parent:other_graph['entities'][0].update(name='Boulder D',label='D')
            other_graph['entities'].append({'id':'coast','kind':'sector','name':'Coast','label':'','parentId':None,
                'existingKey':None,'evidence':['t2'],'definitionEvidence':['t2']})
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(second,)).fetchone()
            work=engine.work(db,row,'understand',other)
        self.assertEqual(self.execute(work,other_graph)['validation'],[])
        review=self.next_work(second);self.execute(str(review['id']),self.accepted(review))
        return first,second,original['version_id'],child,other_graph

    def test_normal_preparation_compares_completed_views_without_changing_candidates_or_native_checks(self):
        first,second,version,child,graph=self.pair()
        with connect() as db:
            before=db.execute('SELECT * FROM interpretation_revisions WHERE interpretation_id IN (%s,%s) ORDER BY id',(first,second)).fetchall()
            checks=db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id IN (%s,%s) ORDER BY interpretation_id,target,dependency_sha256',(first,second)).fetchall()
            self.assertEqual(len({r['subject_key'] for r in db.execute("SELECT subject_key FROM facts WHERE version_id=%s AND field='grade' AND ready AND NOT superseded",(version,)).fetchall()}),2)
            engine.prepare(db,db.execute('SELECT * FROM versions WHERE id=%s',(version,)).fetchone())
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s',(second,)).fetchone()['state'],'verifying')
            self.assertIsNone(db.execute('SELECT completed_at FROM interpretation_units WHERE id=%s',(second,)).fetchone()['completed_at'])
            queued=db.execute("SELECT * FROM units WHERE input->>'rootId'=%s AND receipt IS NULL",(second,)).fetchall()
            self.assertEqual(len(queued),1);self.assertEqual(queued[0]['kind'],'review_interpretation')
            supplied=json.loads(blobs.read(queued[0]['input']['evidenceBlob']))
            self.assertEqual({a['id'] for a in engine.attached_images(supplied)},{'i1','i2'})
            self.assertIn('entity:3',queued[0]['input']['targets'])
            self.assertFalse(db.execute('SELECT 1 FROM facts f JOIN interpretation_publications p ON p.fact_id=f.id WHERE p.interpretation_id=%s AND f.ready AND NOT f.superseded AND f.subject_kind=\'problem\'',(second,)).fetchone())
            self.assertTrue(db.execute("SELECT 1 FROM facts WHERE subject_key=%s AND field='grade' AND ready AND NOT superseded",(child,)).fetchone())
            self.assertEqual(before,db.execute('SELECT * FROM interpretation_revisions WHERE interpretation_id IN (%s,%s) ORDER BY id',(first,second)).fetchall())
            self.assertEqual(checks,db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id IN (%s,%s) ORDER BY interpretation_id,target,dependency_sha256',(first,second)).fetchall())
            self.assertFalse(engine.completion(db,version))

    def test_comparison_retrieves_exact_original_and_key_omitted_from_general_identity_context(self):
        _,second,version,child,_=self.pair()
        with connect() as db:
            db.execute("UPDATE entities SET citation=jsonb_set(citation,'{locator,anchorId}','\"t1\"'::jsonb) WHERE version_id=%s AND key=%s",(version,child))
            with patch('rockingest_engine.interpretation.identities',return_value=[]):
                self.assertEqual(comparisons.refresh(db,version),1)
            work=db.execute("SELECT * FROM units WHERE input->>'rootId'=%s AND receipt IS NULL",(second,)).fetchone()
            packet=json.loads(blobs.read(work['input']['evidenceBlob']))
            self.assertIn(child,{item['key'] for item in packet['identities']})
            self.assertEqual({a['id'] for a in engine.attached_images(packet)},{'i1','i2'})
            self.assertEqual(packet['targets'],['t2','i2'])

    def test_a_held_root_waits_for_its_comparison_once_and_is_asked_when_reopened(self):
        """Cabo root 8a67096d, 2026-11-21 15:03-15:31: held, so its question was never stored and every pass queued it
        again (31 audits, findings rewritten, the version reopened)."""
        first,second,version,_,_=self.pair()
        from rockingest_engine.db import audit
        with connect() as db:
            for root in (first,second):
                revision=db.execute('SELECT revision_id FROM interpretation_units WHERE id=%s',(root,)).fetchone()['revision_id']
                audit(db,None,engine.HELD,root,{'revisionId':str(revision),'reason':'review_loop'})
            db.execute("UPDATE versions SET complete_at=now() WHERE id=%s",(version,))
            findings=db.execute("SELECT count(*) n FROM interpretation_findings WHERE interpretation_id IN (%s,%s)",(first,second)).fetchone()['n']
            for _ in range(3):
                self.assertEqual(comparisons.refresh(db,version),0)
            said=db.execute("""SELECT action,count(*) n FROM audit WHERE resource_id IN (%s,%s)
                AND action LIKE 'interpretation.identity_comparison_%%' GROUP BY 1""",(first,second)).fetchall()
            self.assertEqual({r['action']:r['n'] for r in said},{'interpretation.identity_comparison_held':1})
            self.assertEqual(db.execute("SELECT count(*) n FROM interpretation_findings WHERE interpretation_id IN (%s,%s)",(first,second)).fetchone()['n'],findings)
            self.assertIsNotNone(db.execute('SELECT complete_at FROM versions WHERE id=%s',(version,)).fetchone()['complete_at'])
            for root in (first,second):
                audit(db,None,engine.HELD_REOPENED,root,{'reason':'a person asked for a recheck'})
            self.assertEqual(comparisons.refresh(db,version),1)

    def test_equal_numbers_under_different_physical_parents_do_not_queue_a_comparison(self):
        _,second,version,_,_=self.pair(different_parent=True)
        with connect() as db:
            self.assertFalse(comparisons.candidates(db,version))
            self.assertEqual(comparisons.refresh(db,version),0)
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s',(second,)).fetchone()['state'],'complete')

    def test_new_comparison_withholds_old_ready_facts_even_when_both_originals_were_already_supplied(self):
        _,second,version,_,graph=self.pair()
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(second,)).fetchone()
            packet=json.loads(blobs.read(row['evidence_blob']))
            review=engine.work(db,row,'review_interpretation',packet,targets=['entity:3'],scope=['entity:3'],cycle='both-originals')
        queued=self.next_work(second);self.assertEqual(str(queued['id']),review)
        self.execute(review,self.accepted(queued))
        self.finish_reviews(second)
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(second,)).fetchone()
            before=json.loads(blobs.read(row['evidence_blob']))
            self.assertEqual({a['id'] for a in engine.attached_images(before)},{'i1','i2'})
            deps,status=engine.check_status(db,row,engine.graph_for(db,row),before)
            self.assertEqual(status['entity:3'],'accepted')
            self.assertEqual(comparisons.refresh(db,version),1)
            self.assertFalse(db.execute('SELECT 1 FROM facts f JOIN interpretation_publications p ON p.fact_id=f.id WHERE p.interpretation_id=%s AND f.subject_kind=\'problem\' AND f.ready AND NOT f.superseded',(second,)).fetchone())

    def test_native_review_can_preserve_distinct_readings_without_repeated_challenges_or_automatic_merge(self):
        _,second,version,_,_=self.pair()
        with connect() as db:self.assertEqual(comparisons.refresh(db,version),1)
        review=self.next_work(second)
        dispositions=[{'id':f['id'],'status':'not_applicable','reason':'The original views establish distinct physical lines despite the repeated number.'} for f in review['input']['findings']]
        self.execute(str(review['id']),self.accepted(review,dispositions))
        self.finish_reviews(second)
        with connect() as db:
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s',(second,)).fetchone()['state'],'complete')
            self.assertEqual(comparisons.refresh(db,version),0)
            self.assertEqual(len({r['subject_key'] for r in db.execute("SELECT subject_key FROM facts WHERE version_id=%s AND field='grade' AND ready AND NOT superseded",(version,)).fetchall()}),2)

    def corrected_distinction(self):
        _,second,version,_,graph=self.pair(text_definition=True)
        with connect() as db:self.assertEqual(comparisons.refresh(db,version),1)
        review=self.next_work(second);assessment=self.accepted(review)
        for check in assessment['checks']:
            if check['target']=='entity:3':check['status']='rejected'
        assessment['findings']=[{'target':'entity:3','property':'evidence','code':'other',
            'reason':'The current climb definition also needs its actual photograph.',
            'evidence':['i2','t2'],'resolution':'Include the original photograph in the definition.'}]
        self.execute(str(review['id']),assessment)
        repair=self.next_work(second);self.assertEqual(repair['kind'],'repair_interpretation')
        correction={'baseRevision':repair['input']['revisionId'],
            **{'upsert'+key.title():[] for key in engine.k.COLLECTIONS},
            **{'remove'+key.title():[] for key in engine.k.COLLECTIONS}}
        correction['upsertEntities']=[{**graph['entities'][1],'definitionEvidence':['i2','t2']}]
        self.assertEqual(self.execute(str(repair['id']),correction)['validation'],[])
        review=self.next_work(second)
        self.assertEqual(review['kind'],'review_interpretation',review['input'])
        dispositions=[{'id':f['id'],
            'status':'not_applicable' if f['code']=='identity' else 'resolved',
            'reason':'Both original photographs show distinct physical lines. The definition now includes its photograph.'}
            for f in review['input']['findings']]
        self.execute(str(review['id']),self.accepted(review,dispositions))
        following=self.next_work(second)
        self.assertTrue(not following or following['kind']=='review_interpretation',
                        {'review':review['input'],'dispositions':dispositions,'following':following})
        self.finish_reviews(second)
        return second,version

    def test_native_source_ambiguity_can_finish_without_forcing_merge_or_physical_distinction(self):
        first,second,version,_,graph=self.pair()
        with connect() as db:self.assertEqual(comparisons.refresh(db,version),1)
        review=self.next_work(second);assessment=self.accepted(review)
        for check in assessment['checks']:
            if check['target']=='entity:3':check['status']='rejected'
        assessment['findings']=[{'target':'entity:3','property':'record','code':'identity',
            'reason':'The available originals do not establish whether these documentary entries depict the same physical line.',
            'evidence':['t1','t2'],'resolution':'Retain both readings and represent their unresolved correspondence explicitly.'}]
        self.execute(str(review['id']),assessment);repair=self.next_work(second)
        self.assertEqual(repair['kind'],'repair_interpretation')
        correction={'baseRevision':repair['input']['revisionId'],
            **{'upsert'+key.title():[] for key in engine.k.COLLECTIONS},
            **{'remove'+key.title():[] for key in engine.k.COLLECTIONS}}
        ambiguity={'id':'correspondence','subjectId':'3','field':'source_attribute',
            'sourceField':'Identity correspondence','value':None,'targetId':None,
            'evidence':['t1','t2'],'featureId':None,'uncertain':True,
            'note':'These source entries may depict the same physical line or different lines; the originals do not settle that correspondence.',
            'alternatives':[]}
        correction['upsertClaims']=[ambiguity]
        correction['upsertCoverage']=[{**graph['coverage'][0],
            'claimIds':[*graph['coverage'][0]['claimIds'],'correspondence']}]
        self.assertEqual(self.execute(str(repair['id']),correction)['validation'],[])
        review=self.next_work(second)
        dispositions=[{'id':f['id'],'status':'not_applicable',
            'reason':'The uncertainty is correctly represented. Deterministic matching is inapplicable; no physical distinction or equivalence is asserted.'}
            for f in review['input']['findings']]
        self.execute(str(review['id']),self.accepted(review,dispositions));self.finish_reviews(second)
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(second,)).fetchone()
            self.assertEqual(row['state'],'complete')
            current=engine.graph_for(db,row)
            self.assertEqual(current['entities'],graph['entities'])
            self.assertEqual(current['features'],graph['features'])
            self.assertEqual([c for c in current['claims'] if c['id']!='correspondence'],graph['claims'])
            self.assertEqual(comparisons.refresh(db,version),0)
            self.assertEqual(len({r['subject_key'] for r in db.execute("SELECT subject_key FROM facts WHERE version_id=%s AND field='grade' AND ready AND NOT superseded",(version,)).fetchall()}),2)
            fact=db.execute("SELECT f.* FROM facts f JOIN interpretation_publications p ON p.fact_id=f.id WHERE p.interpretation_id=%s AND p.target='claim:correspondence' AND f.uncertain AND f.ready AND NOT f.superseded",(second,)).fetchone()
            self.assertIsNotNone(fact)
            self.assertEqual(fact['verification_note'],ambiguity['note'])

    def test_non_applicable_disposition_cannot_release_a_rejected_identity(self):
        _,second,version,_,_=self.pair()
        with connect() as db:self.assertEqual(comparisons.refresh(db,version),1)
        review=self.next_work(second);assessment=self.accepted(review)
        for check in assessment['checks']:
            if check['target']=='entity:3':check['status']='rejected'
        assessment['dispositions']=[{'id':f['id'],'status':'not_applicable',
            'reason':'The source uncertainty has not been represented correctly.'} for f in review['input']['findings']]
        self.execute(str(review['id']),assessment)
        with connect() as db:
            self.assertTrue(db.execute("SELECT 1 FROM interpretation_findings WHERE interpretation_id=%s AND target='entity:3' AND state='open'",(second,)).fetchone())
            self.assertFalse(db.execute("SELECT 1 FROM facts f JOIN interpretation_publications p ON p.fact_id=f.id WHERE p.interpretation_id=%s AND f.subject_kind='problem' AND f.ready AND NOT f.superseded",(second,)).fetchone())

    def test_reviewed_corrected_definition_does_not_restart_the_same_source_comparison(self):
        second,version=self.corrected_distinction()
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(second,)).fetchone()
            self.assertEqual(row['state'],'complete')
            saved={table:db.execute('SELECT * FROM '+table+' WHERE '+column+'=%s ORDER BY id',
                (second,)).fetchall() for table,column in [('interpretation_revisions','interpretation_id'),('units',"input->>'rootId'")]}
            checks=db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target,dependency_sha256',(second,)).fetchall()
            self.assertEqual(comparisons.refresh(db,version),0)
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s',(second,)).fetchone()['state'],'complete')
            self.assertEqual(checks,db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target,dependency_sha256',(second,)).fetchall())
            for table,column in [('interpretation_revisions','interpretation_id'),('units',"input->>'rootId'")]:
                self.assertEqual(saved[table],db.execute('SELECT * FROM '+table+' WHERE '+column+'=%s ORDER BY id',(second,)).fetchall())

    def test_distinction_reuse_requires_current_check_and_exact_native_receipt(self):
        second,version=self.corrected_distinction()
        with connect() as db:
            for invalidation in ['check','receipt','disposition','evidence','revision']:
                with self.subTest(invalidation=invalidation):
                    db.execute('SAVEPOINT before_missing_proof')
                    if invalidation=='check':
                        db.execute("UPDATE interpretation_checks SET status='pending' WHERE interpretation_id=%s AND target='entity:3'",(second,))
                    elif invalidation=='revision':
                        db.execute("UPDATE interpretation_checks SET revision_id=(SELECT id FROM interpretation_revisions WHERE interpretation_id=%s ORDER BY created_at LIMIT 1) WHERE interpretation_id=%s AND target='entity:3'",(second,second))
                    else:
                        review=db.execute("SELECT u.* FROM units u JOIN interpretation_checks c ON c.work_id=u.id WHERE c.interpretation_id=%s AND c.target='entity:3' ORDER BY u.ordinal DESC LIMIT 1",(second,)).fetchone()
                        receipt=copy.deepcopy(review['receipt'])
                        if invalidation=='receipt':receipt.pop('assessment')
                        elif invalidation=='disposition':receipt['assessment']['dispositions']=[]
                        else:receipt['assessment']['checks']=[]
                        db.execute('UPDATE units SET receipt=%s WHERE id=%s',(Jsonb(receipt),review['id']))
                    self.assertEqual(comparisons.refresh(db,version),1)
                    db.execute('ROLLBACK TO SAVEPOINT before_missing_proof')

    def test_distinction_does_not_skip_new_competing_source_evidence(self):
        second,version=self.corrected_distinction()
        with connect() as db:
            proposed=copy.deepcopy(comparisons.candidates(db,version))
            proposed[second]['entity:3'][0]['anchorId']='t1'
            with patch.object(comparisons,'candidates',return_value=proposed):
                self.assertEqual(comparisons.refresh(db,version),1)

    def test_history_cannot_skip_restoring_a_current_question_after_an_obsolete_replacement(self):
        _,second,version,_,_=self.pair()
        with connect() as db:
            current=copy.deepcopy(comparisons.candidates(db,version))
            self.assertEqual(comparisons.refresh(db,version),1)
            work=db.execute("SELECT * FROM units WHERE input->>'rootId'=%s AND receipt IS NULL",(second,)).fetchone()
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(second,)).fetchone()
            packet=json.loads(blobs.read(row['evidence_blob']))
            packet['identityComparisons']['questions'][0]['candidates'][0]['key']='obsolete-retained-key'
            db.execute('UPDATE interpretation_units SET evidence_blob=%s WHERE id=%s',
                       (blobs.put(canonical(packet)),second))
            # Reproduce the scheduler receiving the original current choices
            # again after a retained historical publication displaced them.
            with patch.object(comparisons,'candidates',return_value=current):
                self.assertEqual(comparisons.refresh(db,version),1)
                self.assertEqual(comparisons.refresh(db,version),0)
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(second,)).fetchone()
            restored=json.loads(blobs.read(row['evidence_blob']))
            self.assertEqual(restored['identityComparisons']['questions'][0]['candidates'],current[second]['entity:3'])
            self.assertEqual(db.execute('SELECT input FROM units WHERE id=%s',(work['id'],)).fetchone()['input'],work['input'])

    def test_native_correction_reuses_supported_identity_and_independent_review_releases_both_views(self):
        first,second,version,child,graph=self.pair()
        with connect() as db:
            retained=db.execute("SELECT f.* FROM facts f JOIN interpretation_publications p ON p.fact_id=f.id WHERE p.interpretation_id=%s AND p.target='entity:3' AND f.field='source_label' AND f.ready",(second,)).fetchone()
            decision=uid()
            db.execute('''INSERT INTO decisions(id,request_id,fact_id,actor_id,decision,fact_sha256,evidence_sha256,value)
                VALUES(%s,%s,%s,%s,'approved',%s,%s,%s)''',
                (decision,uid(),retained['id'],uid(),retained['fact_sha256'],retained['evidence_sha256'],Jsonb(retained['value'])))
            approval=db.execute('SELECT * FROM decisions WHERE id=%s',(decision,)).fetchone()
            original_geometry=db.execute('SELECT id,geometry FROM topo_features WHERE interpretation_id IN (%s,%s) ORDER BY id',(first,second)).fetchall()
            self.assertEqual(comparisons.refresh(db,version),1)
        review=self.next_work(second);assessment=self.accepted(review)
        for check in assessment['checks']:
            if check['target']=='entity:3':check['status']='rejected'
        assessment['findings']=[{'target':'entity:3','property':'record','code':'identity','reason':'The two original views depict the same climb.','evidence':['i1','i2'],'resolution':'Reuse the source-supported existing identity.'}]
        self.execute(str(review['id']),assessment)
        repair=self.next_work(second);self.assertEqual(repair['kind'],'repair_interpretation')
        patch={'baseRevision':repair['input']['revisionId'],**{'upsert'+key.title():[] for key in engine.k.COLLECTIONS},**{'remove'+key.title():[] for key in engine.k.COLLECTIONS}}
        patch['upsertEntities']=[{**graph['entities'][1],'existingKey':child}]
        self.assertEqual(self.execute(str(repair['id']),patch)['validation'],[])
        review=self.next_work(second);dispositions=[{'id':f['id'],'status':'resolved','reason':'Identity and both original view bindings independently checked.'} for f in review['input']['findings']]
        self.execute(str(review['id']),self.accepted(review,dispositions))
        with connect() as db:
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s',(second,)).fetchone()['state'],'complete')
            grades=db.execute("SELECT subject_key FROM facts WHERE version_id=%s AND field='grade' AND ready AND NOT superseded",(version,)).fetchall()
            self.assertEqual({r['subject_key'] for r in grades},{child})
            for feature in original_geometry:self.assertEqual(db.execute('SELECT geometry FROM topo_features WHERE id=%s',(feature['id'],)).fetchone()['geometry'],feature['geometry'])
            self.assertEqual(retained,db.execute('SELECT * FROM facts WHERE id=%s',(retained['id'],)).fetchone())
            self.assertEqual(approval,db.execute('SELECT * FROM decisions WHERE id=%s',(decision,)).fetchone())
            self.assertFalse(comparisons.candidates(db,version))
            self.assertNotIn(retained['subject_key'],{r['key'] for r in comparisons.rehomed_rows(db,version)})
            self.assertEqual(comparisons.refresh(db,version),0)
