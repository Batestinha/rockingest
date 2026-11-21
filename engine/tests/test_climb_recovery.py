"""A missing climb owner must not repeatedly reopen its shared region's reviews."""
import copy
import unittest
from unittest.mock import patch

from psycopg.types.json import Jsonb

from rockingest_engine import blobs,climb_recovery,interpretation as engine
from rockingest_engine.db import canonical,connect,uid,digest
from test_engine import PersistenceTests as DatabaseFixture
from test_interpretation_v2 import InterpretationPersistenceTests as NativeFixture


class ClimbRecoveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):DatabaseFixture.setUpClass.__func__(cls)
    @classmethod
    def tearDownClass(cls):DatabaseFixture.tearDownClass.__func__(cls)
    setUp=NativeFixture.setUp
    tearDown=NativeFixture.tearDown
    fixture=NativeFixture.fixture
    execute=NativeFixture.execute
    next_work=NativeFixture.next_work
    accepted=NativeFixture.accepted

    def source(self,optional=False):
        root,work,packet,graph=self.fixture()
        if optional:
            graph['claims'].append({**graph['claims'][0],'id':'rock_note','subjectId':'c',
                                   'field':'description','value':'Boulder C'})
            graph['coverage'][0]['claimIds'].append('rock_note')
        self.execute(work,graph)
        review=self.next_work(root);self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(root,)).fetchone()
            subject=str(db.execute('''SELECT DISTINCT b.source_subject_id FROM interpretation_publications p
                JOIN facts f ON f.id=p.fact_id JOIN source_entity_bindings b ON b.entity_key=f.subject_key
                WHERE p.interpretation_id=%s AND p.target='entity:3' ''',(root,)).fetchone()['source_subject_id'])
        return row,packet,graph,{'id':uid(),'subjectId':subject,'dependencies':[subject],'dependencySha256':'a'*64}

    def ancestor(self,row,packet,graph):
        other=uid();packet=copy.deepcopy(packet);graph=copy.deepcopy(graph)
        packet['anchors'][0]['text']='Synthetic Coast region. Historical damaged hardware.'
        packet['anchors'][0]['sourceSha256']=blobs.put(packet['anchors'][0]['text'].encode())
        graph['entities']=[{**graph['entities'][0],'id':'region','kind':'region','name':'Synthetic Coast','label':''}]
        graph['claims']=[{**graph['claims'][0],'id':'hazard','subjectId':'region','field':'hazard',
                         'value':'Historical damaged hardware'}]
        graph['coverage'][0]['claimIds']=['hazard']
        with connect() as db:
            db.execute('''INSERT INTO interpretation_units(id,version_id,source_key,evidence_blob,page_ids,ordinal)
                VALUES(%s,%s,%s,%s,%s,2)''',
                (other,row['version_id'],'ancestor-'+other,blobs.put(canonical(packet)),Jsonb(row['page_ids'])))
            ancestor=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(other,)).fetchone()
            work=engine.work(db,ancestor,'understand',packet)
        self.execute(work,graph)
        review=self.next_work(other);self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            subject=str(db.execute('''SELECT DISTINCT b.source_subject_id FROM interpretation_publications p
                JOIN facts f ON f.id=p.fact_id JOIN source_entity_bindings b ON b.entity_key=f.subject_key
                WHERE p.interpretation_id=%s AND p.target='entity:region' ''',(other,)).fetchone()['source_subject_id'])
        return other,subject

    def test_missing_owner_does_not_reopen_unrelated_ancestor_review(self):
        row,packet,graph,candidate=self.source()
        ancestor,subject=self.ancestor(row,packet,graph);candidate['dependencies'].append(subject)
        with connect() as db:
            before=db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target',
                              (ancestor,)).fetchall()
            climb_recovery.recheck_rock(db,row['version_id'],candidate)
            after=db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target',
                             (ancestor,)).fetchall()
            self.assertEqual(after,before,'Missing physical rock must not invalidate regional hardware evidence')
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s',(ancestor,)).fetchone()['state'],'complete')
        self.assertIsNone(self.next_work(ancestor))
        pending=self.next_work(str(row['id']));self.assertIsNotNone(pending)
        self.assertIn(candidate['subjectId'],pending['input']['instructions'])
        self.assertIn('entity:3',pending['input']['targets'])

    def test_changed_assembly_does_not_repeat_completed_native_recovery(self):
        row,_,_,candidate=self.source()
        with connect() as db:climb_recovery.recheck_rock(db,row['version_id'],candidate)
        review=self.next_work(str(row['id']));self.execute(str(review['id']),self.accepted(review))
        self.assertIsNone(self.next_work(str(row['id'])))
        candidate['dependencySha256']=digest('Another neighbour or ancestor progressed')
        with connect() as db:
            before=db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target',
                              (row['id'],)).fetchall()
            climb_recovery.recheck_rock(db,row['version_id'],candidate)
            self.assertEqual(db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target',
                                       (row['id'],)).fetchall(),before)
        self.assertIsNone(self.next_work(str(row['id'])),'Same source evidence must not create another paid review')

    def test_whereabouts_recovery_has_the_same_climb_scope(self):
        row,packet,graph,candidate=self.source()
        ancestor,subject=self.ancestor(row,packet,graph);candidate['dependencies'].append(subject)
        with connect() as db:climb_recovery.recheck_whereabouts(db,row['version_id'],candidate)
        self.assertIsNone(self.next_work(ancestor))
        self.assertIsNotNone(self.next_work(str(row['id'])))

    def test_retired_native_publications_do_not_request_fresh_recovery(self):
        row,_,_,candidate=self.source()
        with connect() as db:
            db.execute("UPDATE interpretation_projection_heads SET active_fact_ids='[]' WHERE interpretation_id=%s",(row['id'],))
            climb_recovery.recheck_rock(db,row['version_id'],candidate)
        self.assertIsNone(self.next_work(str(row['id'])))

    def test_changed_climb_evidence_creates_a_new_recovery_request(self):
        row,_,_,candidate=self.source();requests=[]
        with connect() as db,patch.object(climb_recovery,'recheck',side_effect=lambda *a,**kw:requests.append(a[-1])):
            climb_recovery.recheck_rock(db,row['version_id'],candidate)
            old=engine.graph_for
            def changed(*args):
                graph=old(*args)
                graph['entities'][1]['name']='A changed source-supported name'
                return graph
            with patch.object(engine,'graph_for',side_effect=changed):
                climb_recovery.recheck_rock(db,row['version_id'],candidate)
        self.assertEqual(len(requests),2)
        self.assertNotEqual(*requests,'Changed source evidence must receive a fresh native review')

    def queued_review(self,row,packet,**extra):
        with connect() as db:
            return engine.work(db,row,'review_interpretation',packet,
                               targets=extra.pop('targets',['claim:grade3']),findings=[],cycle=uid(),**extra)

    def test_required_recovery_replaces_unstarted_page_review_without_waiting_for_page_completion(self):
        row,packet,graph,candidate=self.source(optional=True)
        with connect() as db:
            db.execute("UPDATE interpretation_checks SET status='pending' WHERE interpretation_id=%s AND target='claim:rock_note'",(row['id'],))
        instruction='Retain every supported source detail during this new reading.'
        queued=self.queued_review(row,packet,targets=['claim:rock_note'],instructions=instruction)
        with connect() as db:
            before=db.execute('SELECT * FROM units WHERE id=%s',(queued,)).fetchone()
            graph=engine.graph_for(db,row)
            climb_recovery.recheck_rock(db,row['version_id'],candidate)
            old=db.execute('SELECT * FROM units WHERE id=%s',(queued,)).fetchone()
            self.assertIsNotNone(old['receipt'],'Unstarted page review must yield to required climb work')
            self.assertEqual(old['input'],before['input'],'Historical requests remain immutable')
            self.assertFalse(old['receipt']['acceptedCoverage'])
            recovery=db.execute('SELECT * FROM units WHERE id=%s',
                                (old['receipt']['replacedByClimbRecovery'],)).fetchone()
            self.assertEqual(recovery['input']['climbContext']['climbId'],candidate['id'])
            self.assertIn('entity:3',recovery['input']['targets'])
            self.assertIn('physical rock',recovery['input']['instructions'])
            self.assertTrue(recovery['input']['instructions'].startswith(instruction))
            self.assertEqual(recovery['input']['reviewInstructions'],instruction)
            current=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(row['id'],)).fetchone()
            self.assertEqual(current['budget_from'],row['budget_from'])
            self.assertEqual(current['revision_id'],row['revision_id'])
            self.assertEqual(engine.graph_for(db,current),graph)
            self.assertEqual(db.execute("SELECT count(*) n FROM units WHERE input->>'rootId'=%s AND receipt IS NULL",
                                        (str(row['id']),)).fetchone()['n'],1)
        self.assertNotIn('claim:rock_note',recovery['input']['targets'])
        self.execute(str(recovery['id']),self.accepted(recovery))
        remaining=self.next_work(str(row['id']))
        self.assertIsNotNone(remaining,'The optional page work still owes an independent review')
        self.assertIn('claim:rock_note',remaining['input']['targets'])
        self.assertNotIn('climbContext',remaining['input'],'The completed climb scope must not hide remaining work')
        self.assertEqual(remaining['input']['instructions'],instruction)

    def test_required_recovery_always_keeps_its_climb_context(self):
        row,_,_,candidate=self.source()
        with connect() as db:climb_recovery.recheck_whereabouts(db,row['version_id'],candidate)
        pending=self.next_work(str(row['id']))
        self.assertIsNotNone(pending['input'].get('climbContext'))
        self.assertEqual(pending['input']['climbContext']['climbId'],candidate['id'])

    def test_missing_parent_requests_only_its_current_child_definition_and_reuses_evidence_key(self):
        row,packet,graph,candidate=self.source()
        ancestor,subject=self.ancestor(row,packet,graph);candidate['dependencies'].append(subject)
        with connect() as db,patch.object(climb_recovery,'recheck') as request:
            raw=db.execute('''SELECT r.id revision_id,r.payload FROM source_fact_revisions r
                JOIN facts f ON f.delivery_revision_id=r.id
                JOIN interpretation_publications p ON p.fact_id=f.id
                WHERE p.interpretation_id=%s AND p.target='entity:3' ''',(row['id'],)).fetchall()
            self.assertTrue(raw)
            climb_recovery.recheck_ancestry(db,row['version_id'],candidate,raw)
            self.assertEqual(request.call_count,1)
            call=request.call_args
            self.assertEqual(str(call.args[1]),str(row['id']))
            self.assertEqual(call.args[2],['entity:3'])
            self.assertEqual(call.kwargs['climb_id'],candidate['id'])
            candidate['dependencySha256']=digest('Unrelated parent progress')
            climb_recovery.recheck_ancestry(db,row['version_id'],candidate,raw)
            self.assertEqual(request.call_args.args[-1],call.args[-1])
            request.reset_mock()
            db.execute("UPDATE interpretation_projection_heads SET active_fact_ids='[]' WHERE interpretation_id=%s",(row['id'],))
            climb_recovery.recheck_ancestry(db,row['version_id'],candidate,raw)
            request.assert_not_called()

    def test_required_parent_recovery_checkpoints_and_resumes_an_unattempted_native_plan(self):
        from rockingest_engine.climb_plan_checkpoint import KEY,POLICY
        row,packet,_,candidate=self.source()
        queued=self.queued_review(row,packet,scope=['claim:grade3'],repairPlan=[],
                                  instructions='Review the remaining source grade.')
        with connect() as db:
            before=db.execute('SELECT * FROM units WHERE id=%s',(queued,)).fetchone()
            climb_recovery.recheck_rock(db,row['version_id'],candidate)
            old=db.execute('SELECT * FROM units WHERE id=%s',(queued,)).fetchone()
            self.assertEqual(old['input'],before['input'])
            self.assertEqual(old['receipt']['checkpointedForClimb'],candidate['id'])
            recovery=db.execute('SELECT * FROM units WHERE id=%s',(old['receipt']['replacedByClimbRecovery'],)).fetchone()
            self.assertEqual(recovery['input'][KEY],{'policy':POLICY,'workId':str(queued)})
            self.assertNotIn('Review the remaining source grade.',recovery['input']['instructions'])
            self.assertEqual(db.execute('SELECT budget_from FROM interpretation_units WHERE id=%s',(row['id'],)).fetchone()['budget_from'],row['budget_from'])
        self.execute(str(recovery['id']),self.accepted(recovery))
        resumed=self.next_work(str(row['id']))
        self.assertEqual(resumed['input']['resumedPlanFrom'],str(queued))
        self.assertEqual(resumed['input']['scope'],before['input']['scope'])
        self.assertEqual(resumed['input']['repairPlan'],before['input']['repairPlan'])
        self.assertEqual(resumed['input']['instructions'],before['input']['instructions'])
        self.assertNotIn('climbContext',resumed['input'])

    def test_conflicting_available_parents_request_only_child_relationship_reviews(self):
        import json
        from rockingest_engine.db import add_unit
        row,packet,graph,candidate=self.source()
        other=uid();packet=copy.deepcopy(packet);graph=copy.deepcopy(graph)
        with connect() as db:
            key=db.execute('SELECT entity_key FROM source_entity_bindings WHERE source_subject_id=%s',
                (candidate['subjectId'],)).fetchone()['entity_key']
            graph['entities'][1]['existingKey']=key
            graph['entities'][0].update(name='Boulder D',label='D')
            page=uid();packet['anchors'][0].update(id='t2',pageId=page)
            packet['anchors'][0]['text']=packet['anchors'][0]['text'].replace('Boulder C','Boulder D')
            packet['anchors'][0]['sourceSha256']=blobs.put(packet['anchors'][0]['text'].encode())
            graph=json.loads(json.dumps(graph).replace('"t1"','"t2"'))
            capture=add_unit(db,row['version_id'],'page','competing-parent-original',{})
            db.execute("UPDATE units SET receipt='{}',completed_at=now() WHERE id=%s",(capture,))
            anchor=packet['anchors'][0]
            db.execute('INSERT INTO pages(id,version_id,unit_id,number,title,text,blob,sha256) VALUES(%s,%s,%s,2,%s,%s,%s,%s)',
                (page,row['version_id'],capture,'Second physical parent reading',anchor['text'],anchor['sourceSha256'],anchor['sourceSha256']))
            packet['targets']=['t2']
            packet['identities']=engine.identities(db,row['version_id'],packet)
            db.execute('''INSERT INTO interpretation_units(id,version_id,source_key,evidence_blob,page_ids,ordinal)
                VALUES(%s,%s,%s,%s,%s,2)''',
                (other,row['version_id'],'competing-parent-'+other,blobs.put(canonical(packet)),Jsonb([page])))
            second=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(other,)).fetchone()
            work=engine.work(db,second,'understand',packet)
        self.assertEqual(self.execute(work,graph)['validation'],[])
        for _ in range(4):
            review=self.next_work(other)
            if not review:break
            self.assertEqual(review['kind'],'review_interpretation')
            self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            raw=db.execute('''SELECT r.id revision_id,r.payload FROM source_fact_revisions r
                JOIN facts f ON f.delivery_revision_id=r.id WHERE f.version_id=%s AND f.ready
                AND NOT f.superseded AND NOT f.removed''',(row['version_id'],)).fetchall()
            parents={r['payload']['value']['targetSourceSubjectId'] for r in raw
                if r['payload']['sourceSubjectId']==candidate['subjectId'] and r['payload']['field']=='subject_relation'
                and r['payload']['value'].get('relation')=='parent'}
            self.assertEqual(len(parents),2)
            self.assertTrue(parents<={r['payload']['sourceSubjectId'] for r in raw})
            candidate['errors']=['source_parent_conflict:'+candidate['subjectId']]
            before=db.execute('SELECT * FROM interpretation_checks ORDER BY interpretation_id,target,dependency_sha256').fetchall()
            with patch.object(climb_recovery,'recheck') as request:
                climb_recovery.recheck_ancestry(db,row['version_id'],candidate,raw)
                self.assertEqual({str(c.args[1]) for c in request.call_args_list},{str(row['id']),other})
                for call in request.call_args_list:
                    self.assertEqual(call.args[2],['entity:3'])
                    for parent in parents:self.assertIn(parent,call.args[3])
                    self.assertEqual(call.kwargs['climb_id'],candidate['id'])
                ids={str(c.args[1]):c.args[-1] for c in request.call_args_list}
                request.reset_mock();candidate['dependencySha256']=digest('Unrelated media progress')
                climb_recovery.recheck_ancestry(db,row['version_id'],candidate,list(reversed(raw)))
                self.assertEqual({str(c.args[1]):c.args[-1] for c in request.call_args_list},ids)
            self.assertEqual(before,db.execute('SELECT * FROM interpretation_checks ORDER BY interpretation_id,target,dependency_sha256').fetchall())
    def test_required_recovery_preserves_inflight_or_explicitly_scoped_work(self):
        for mode in ('inflight','scope','feedback','attempted'):
            with self.subTest(mode=mode):
                row,packet,_,candidate=self.source()
                extra=({'scope':['claim:grade3']} if mode=='scope' else
                       {'feedbackId':uid(),'instructions':'Review human feedback'} if mode=='feedback' else {})
                queued=self.queued_review(row,packet,**extra)
                with connect() as db:
                    if mode=='inflight':db.execute('UPDATE units SET workflow_id=%s WHERE id=%s',('reserved-work',queued))
                    if mode=='attempted':
                        db.execute("""INSERT INTO agent_attempts(id,unit_id,attempt,task,connection_id,provider,model,
                            settings_revision,reasoning_settings,prompt_sha256,state,selection)
                            VALUES(%s,%s,0,'fact_verification',%s,'openai','fixture',1,'{}',%s,'succeeded','{}')""",
                            (uid(),queued,uid(),'a'*64))
                    before=db.execute('SELECT * FROM units WHERE id=%s',(queued,)).fetchone()
                    checks=db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target',
                                      (row['id'],)).fetchall()
                    climb_recovery.recheck_rock(db,row['version_id'],candidate)
                    self.assertEqual(db.execute('SELECT * FROM units WHERE id=%s',(queued,)).fetchone(),before)
                    self.assertEqual(db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target',
                                               (row['id'],)).fetchall(),checks)


class APendingRecheckIsSaidOncePerShape(unittest.TestCase):
    """Train 18: model-written reasons differ per claim, so 15 audits in 16 min said one pending state (2026-11-21)."""
    def test_the_same_findings_in_other_words_share_a_key_and_other_pages_do_not(self):
        from rockingest_engine.climb_recovery import pending_key
        one = 'RockSuite assembly found unresolved information: [{"element": "name", "pageIds": ["b", "a"], "reason": "The route is the unnamed line"}]'
        two = 'RockSuite assembly found unresolved information: [{"reason": "The record has an empty name", "pageIds": ["a", "b"], "element": "name"}]'
        other = 'RockSuite assembly found unresolved information: [{"element": "name", "pageIds": ["c"], "reason": "x"}]'
        self.assertEqual(pending_key(one), pending_key(two))
        self.assertNotEqual(pending_key(one), pending_key(other))
        self.assertEqual(pending_key('no findings here'), pending_key(None))

