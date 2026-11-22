"""Value-check reuse cannot substitute for current identity/coverage review."""
import copy
import json
import unittest
from unittest.mock import patch

from psycopg.types.json import Jsonb

from rockingest_engine import blobs, interpretation as engine, knowledge as k, support_scope as scope
from rockingest_engine.db import canonical, connect, uid
from test_interpretation_v2 import sample
from test_identity_comparisons import IdentityComparisonTests as Helpers


def supported_sample():
    packet, graph = sample()
    graph['entities'][0]['existingKey'] = 'known-rock'
    packet['identities'] = [{'key':'known-rock','kind':'boulder','name':'Boulder C',
        'label':'C','parent_key':None,'citation':{'pageId':'old-page','pageNumber':1}}]
    packet['anchors'].append({'id':'image','kind':'image','pageId':uid(),'imageSha256':'b'*64})
    packet['targets'].append('image')
    graph['features'] = [{'id':'line','anchorId':'image','kind':'route_line','label':'3',
        'geometry':{'type':'polyline','points':[{'x':.1,'y':.2},{'x':.3,'y':.4}]},
        'subjectIds':['3'],'relatedFeatures':[],'meaning':'The printed line for problem3.'}]
    graph['coverage'].append({'anchorId':'image','classification':'represented','claimIds':[],
        'featureIds':['line'],'reason':'Printed line3.'})
    return packet, graph


class SupportScopeTests(unittest.TestCase):
    def test_external_parent_name_label_and_citation_changes_keep_local_checks(self):
        packet, graph = supported_sample()
        pinned = scope.pin(packet)
        changed = copy.deepcopy(pinned)
        changed['identities'][0].update(name='A changed suggestion', label='D', parent_key='other')
        changed['identities'][0]['citation']['pageNumber'] = 99
        a, b = k.dependencies(graph, pinned), k.dependencies(graph, changed)
        for target in ('claim:grade3','feature:line','coverage:t1','coverage:image'):
            self.assertEqual(a[target], b[target], target)
        self.assertNotEqual(a['entity:c'], b['entity:c'])
        self.assertEqual(scope.pin(pinned), pinned)
        self.assertNotIn('independentSupportPolicy', packet)

    def test_legacy_packet_fingerprints_remain_readable(self):
        packet, graph = supported_sample()
        changed = copy.deepcopy(packet)
        changed['identities'][0]['citation']['pageNumber'] = 99
        self.assertNotEqual(k.dependencies(graph, packet)['claim:grade3'],
                            k.dependencies(graph, changed)['claim:grade3'])

    def test_local_value_source_and_geometry_edits_still_need_native_checks(self):
        packet, graph = supported_sample(); packet = scope.pin(packet)
        before = k.dependencies(graph, packet)
        changed = copy.deepcopy(graph); changed['claims'][0]['value']='6a'
        self.assertNotEqual(before['claim:grade3'], k.dependencies(changed, packet)['claim:grade3'])
        changed = copy.deepcopy(packet); changed['anchors'][0]['text']+=' Changed source qualification.'
        self.assertNotEqual(before['claim:grade3'], k.dependencies(graph, changed)['claim:grade3'])
        changed = copy.deepcopy(graph); changed['features'][0]['geometry']['points'][0]['x']=.2
        self.assertNotEqual(before['feature:line'], k.dependencies(changed, packet)['feature:line'])

    def test_declared_name_parent_and_key_changes_still_need_native_checks(self):
        packet, graph = supported_sample(); packet=scope.pin(packet)
        before=k.dependencies(graph, packet)
        for field,value in [('name','Different physical rock'),('kind','sector'),('label','D')]:
            changed=copy.deepcopy(graph);changed['entities'][0][field]=value
            after=k.dependencies(changed,packet)
            for target in ('claim:grade3','feature:line'):
                self.assertNotEqual(before[target],after[target],(field,target))
        changed=copy.deepcopy(graph);changed['entities'][1]['parentId']=None
        self.assertNotEqual(before['claim:grade3'],k.dependencies(changed,packet)['claim:grade3'])

    def test_technical_key_changes_preserve_values_and_coverage_but_recheck_identity(self):
        packet,graph=supported_sample();packet=scope.pin(packet)
        before=k.dependencies(graph,packet)
        changed=copy.deepcopy(graph);changed['entities'][0]['existingKey']='another-key'
        after=k.dependencies(changed,packet)
        for target in ('claim:grade3','feature:line','coverage:t1','coverage:image'):
            self.assertEqual(before[target],after[target],target)
        self.assertNotEqual(before['entity:c'],after['entity:c'])
        legacy={**packet,'independentSupportPolicy':scope.LEGACY_POLICY}
        self.assertNotEqual(k.dependencies(graph,legacy)['claim:grade3'],
                            k.dependencies(changed,legacy)['claim:grade3'])

    def test_only_additional_identity_evidence_can_retain_value_checks(self):
        packet,graph=supported_sample();packet=scope.pin(packet)
        for entity in graph['entities']:entity['definitionEvidence']=['t1']
        before=k.dependencies(graph,packet)
        changed=copy.deepcopy(graph)
        for entity in changed['entities']:entity['evidence'].append('image')
        after=k.dependencies(changed,packet)
        for target in ('claim:grade3','feature:line'):
            self.assertEqual(before[target],after[target],target)
        self.assertNotEqual(before['entity:3'],after['entity:3'])
        changed['entities'][1]['definitionEvidence'].append('image')
        self.assertNotEqual(before['claim:grade3'],k.dependencies(changed,packet)['claim:grade3'])
        changed=copy.deepcopy(graph);changed['claims'][0]['evidence'].append('image')
        self.assertNotEqual(before['claim:grade3'],k.dependencies(changed,packet)['claim:grade3'])
        changed=copy.deepcopy(graph);changed['features'][0]['meaning']='Different physical line.'
        self.assertNotEqual(before['feature:line'],k.dependencies(changed,packet)['feature:line'])

    def test_map_link_values_still_depend_on_captured_destination(self):
        packet,graph=supported_sample();packet=scope.pin(packet)
        graph['claims'][0]['field']='location'
        packet['anchors'][0]['sourceLinks']=[{'url':'https://example.test/map-a'}]
        before=k.dependencies(graph,packet)
        changed=copy.deepcopy(packet);changed['anchors'][0]['sourceLinks'][0]['url']='https://example.test/map-b'
        self.assertNotEqual(before['claim:grade3'],k.dependencies(graph,changed)['claim:grade3'])


class SupportScopePersistenceTests(unittest.TestCase):
    setUpClass=classmethod(lambda cls: Helpers.setUpClass.__func__(cls))
    tearDownClass=classmethod(lambda cls: Helpers.tearDownClass.__func__(cls))
    setUp=Helpers.setUp
    tearDown=Helpers.tearDown
    fixture=Helpers.fixture
    execute=Helpers.execute
    next_work=Helpers.next_work
    accepted=Helpers.accepted
    pair=Helpers.pair
    finish_reviews=Helpers.finish_reviews

    def retired_alternative(self):
        _,identifier,_,_,_=self.pair()
        self.finish_reviews(identifier)
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            graph=engine.graph_for(db,row);packet=json.loads(blobs.read(row['evidence_blob']))
            # This source reading must have no earlier narrower acceptance.
            # Its first native check sees the unused alternative below.
            graph=copy.deepcopy(graph);graph['entities'][0]['name']='Synthetic inspected rock'
            packet=copy.deepcopy(packet)
            cited=next(a for a in packet['anchors'] if a['id']=='t2')
            cited['text']+=' Synthetic inspected rock.'
            cited['sourceSha256']=blobs.put(cited['text'].encode())
            row=self.append_revision(db,row,graph)
            key=graph['entities'][0]['existingKey']
            alternative={**next(i for i in packet['identities'] if i['key']==key),'key':uid(),
                         'name':graph['entities'][0]['name']}
            wide={**packet,'identities':[*packet['identities'],alternative]}
            row={**row,'evidence_blob':blobs.put(canonical(wide))}
            db.execute('UPDATE interpretation_units SET evidence_blob=%s WHERE id=%s',
                (row['evidence_blob'],row['id']))
            with patch.object(engine,'handoff_context',return_value=wide):
                work=engine.work(db,row,'review_interpretation',wide,_prepared_handoff=wide,
                    targets=['entity:c','entity:3'],cycle='synthetic-unused-alternative')
            review=db.execute('SELECT * FROM units WHERE id=%s',(work,)).fetchone()
        with patch.object(engine,'handoff_context',return_value=wide):
            self.execute(work,self.accepted(review))
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            graph=engine.graph_for(db,row)
            wide=json.loads(blobs.read(review['input']['evidenceBlob']))
            checked=engine.check_status(db,row,graph,wide)[1]
            self.assertEqual(checked.get('entity:c'),'accepted',{'checks':checked,
                'findings':engine.findings(db,row['id']),'requested':review['input'].get('targets')})
        narrow={**wide,'identities':[i for i in wide['identities'] if i['key']!=alternative['key']]}
        return row,graph,wide,narrow,work

    def test_retired_unused_identity_preserves_the_actual_stronger_native_check(self):
        row,graph,before,after,work=self.retired_alternative()
        with connect() as db:
            original=db.execute('SELECT * FROM units WHERE id=%s',(work,)).fetchone()
            revision=db.execute('SELECT * FROM interpretation_revisions WHERE id=%s',(row['revision_id'],)).fetchone()
            self.assertNotEqual(k.dependencies(graph,before)['entity:c'],k.dependencies(graph,after)['entity:c'])
            proofs=scope.proof_sources(db,row,graph,before,after)
            self.assertIn('entity:c',proofs)
            self.assertTrue(proofs['entity:c']['retiredIdentityKeys'])
            self.assertFalse(any(t.startswith('coverage:') for t in proofs))
            old=db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s AND target=%s AND dependency_sha256=%s',
                (row['id'],'entity:c',proofs['entity:c']['oldDependency'])).fetchone()
            self.assertIn('entity:c',scope.adopt(db,row,graph,before,after))
            new=db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s AND target=%s AND dependency_sha256=%s',
                (row['id'],'entity:c',proofs['entity:c']['newDependency'])).fetchone()
            for field in ('revision_id','work_id','status','evidence'):self.assertEqual(old[field],new[field],field)
            self.assertEqual(engine.check_status(db,row,graph,after)[1]['entity:c'],'accepted')
            self.assertEqual(scope.adopt(db,row,graph,before,after),set())
            self.assertEqual(original,db.execute('SELECT * FROM units WHERE id=%s',(work,)).fetchone())
            self.assertEqual(revision,db.execute('SELECT * FROM interpretation_revisions WHERE id=%s',(row['revision_id'],)).fetchone())

    def test_identity_narrowing_cannot_hide_changed_keys_relationships_originals_or_suggestions(self):
        row,graph,before,after,_=self.retired_alternative()
        with connect() as db:
            for field,value in [('name','Different rock'),('parentId',None),('existingKey','unverified-key')]:
                changed=copy.deepcopy(graph);changed['entities'][0][field]=value
                self.assertNotIn('entity:c',scope.proof_sources(db,row,changed,before,after),field)
            for field,value in [('name','Different suggestion'),('parent_key','other-parent'),('citation',{'pageId':'other-original','pageNumber':99})]:
                changed=copy.deepcopy(after);key=graph['entities'][0]['existingKey']
                next(i for i in changed['identities'] if i['key']==key)[field]=value
                self.assertNotIn('entity:c',scope.proof_sources(db,row,graph,before,changed),field)
            changed=copy.deepcopy(after);changed['identities'].append({**changed['identities'][0],'key':uid(),'name':graph['entities'][0]['name']})
            self.assertNotIn('entity:c',scope.proof_sources(db,row,graph,before,changed))
            changed=copy.deepcopy(after)
            next(a for a in changed['anchors'] if a['id']=='t2')['text']+=' A new original qualification.'
            self.assertNotIn('entity:c',scope.proof_sources(db,row,graph,before,changed))
            changed=copy.deepcopy(after);changed['identities']=[i for i in changed['identities'] if i['key']!=graph['entities'][0]['existingKey']]
            self.assertNotIn('entity:c',scope.proof_sources(db,row,graph,before,changed),'The selected identity cannot be retired')

    def test_identity_narrowing_requires_native_receipt_and_yields_to_later_challenges(self):
        from rockingest_engine.db import add_unit
        row,graph,before,after,work=self.retired_alternative()
        with connect() as db:
            self.assertIn('entity:c',scope.proof_sources(db,row,graph,before,after))
            for block in ('receipt','rejected','pending','finding','graph'):
                db.execute('SAVEPOINT challenge')
                if block=='receipt':
                    db.execute("UPDATE units SET receipt=jsonb_set(receipt,'{assessment,checks}','[]') WHERE id=%s",(work,))
                elif block in ('finding','graph'):
                    engine.save_findings(db,row,row['revision_id'],[k.finding('graph' if block=='graph' else 'entity:c',
                        'record','source_contradiction','Synthetic new source contradiction.')],'structural')
                else:
                    newer=add_unit(db,row['version_id'],'review_interpretation','synthetic-later-identity:'+block,{})
                    db.execute('INSERT INTO interpretation_checks(interpretation_id,target,dependency_sha256,revision_id,work_id,status,evidence) VALUES(%s,%s,%s,%s,%s,%s,%s)',
                        (row['id'],'entity:c','f'*64,row['revision_id'],newer,block,Jsonb({})))
                self.assertNotIn('entity:c',scope.proof_sources(db,row,graph,before,after),block)
                db.execute('ROLLBACK TO SAVEPOINT challenge');db.execute('RELEASE SAVEPOINT challenge')

    def test_climb_recovery_reuses_retained_identity_without_source_wide_upkeep(self):
        from rockingest_engine import climb_work
        from rockingest_engine.db import add_unit
        row,graph,before,after,_=self.retired_alternative()
        with connect() as db:
            db.execute('UPDATE interpretation_units SET evidence_blob=%s WHERE id=%s',(blobs.put(canonical(after)),row['id']))
            pending=add_unit(db,row['version_id'],'repair_interpretation','synthetic-pending-climb',{'rootId':str(row['id'])})
            untouched=db.execute('SELECT * FROM units WHERE id=%s',(pending,)).fetchone()
            climb_work.ensure_native(db,row['version_id'],{'id':uid(),'requiredWork':{
                str(row['id']):{'revisionId':str(row['revision_id']),'targets':['entity:c']}}})
            self.assertEqual(engine.check_status(db,row,graph,after)[1]['entity:c'],'accepted')
            self.assertEqual(untouched,db.execute('SELECT * FROM units WHERE id=%s',(pending,)).fetchone())

    def legacy(self):
        with patch.object(scope,'pin',side_effect=lambda p:p):
            first,second,version,child,graph=self.pair()
        return second,version,graph

    def frame(self,db,identifier):
        row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
        graph=engine.graph_for(db,row)
        before=json.loads(blobs.read(row['evidence_blob']))
        after=scope.pin(copy.deepcopy(before))
        self.assertTrue(graph['entities'][0]['existingKey'])
        key=graph['entities'][0]['existingKey']
        next(e for e in after['identities'] if e['key']==key)['citation']['pageNumber']=999
        return row,graph,before,after

    def test_reuses_exact_native_history_without_accepting_identity_or_coverage(self):
        identifier,version,_=self.legacy()
        with connect() as db:
            row,graph,before,after=self.frame(db,identifier)
            revisions=db.execute('SELECT * FROM interpretation_revisions WHERE interpretation_id=%s ORDER BY id',(identifier,)).fetchall()
            old_checks=db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target,dependency_sha256',(identifier,)).fetchall()
            proof=scope.proof_sources(db,row,graph,before,after)
            self.assertIn('claim:grade3',proof)
            self.assertFalse(any(t.startswith(('entity:','coverage:')) for t in proof))
            coverage_before=engine.check_status(db,row,graph,after)[1].get('coverage:t2')
            reused=scope.adopt(db,row,graph,before,after)
            self.assertEqual(reused,set(proof))
            deps,checks=engine.check_status(db,row,graph,after)
            self.assertEqual(checks['claim:grade3'],'accepted')
            self.assertNotEqual(checks.get('entity:c'),'accepted')
            self.assertEqual(checks.get('coverage:t2'),coverage_before,'Coverage keeps its own previous native status')
            for target,p in proof.items():
                old=next(c for c in old_checks if c['target']==target and c['dependency_sha256']==p['oldDependency'])
                new=db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s AND target=%s AND dependency_sha256=%s',(identifier,target,p['newDependency'])).fetchone()
                for field in ('revision_id','work_id','status','evidence'):
                    self.assertEqual(old[field],new[field],field)
            self.assertEqual(revisions,db.execute('SELECT * FROM interpretation_revisions WHERE interpretation_id=%s ORDER BY id',(identifier,)).fetchall())
            db.execute('UPDATE interpretation_units SET evidence_blob=%s WHERE id=%s',(blobs.put(canonical(after)),identifier))
            from rockingest_engine.interpretation_publish import reconcile
            reconcile(db,row)
            self.assertFalse(db.execute("SELECT 1 FROM interpretation_publications p JOIN facts f ON f.id=p.fact_id WHERE p.interpretation_id=%s AND p.target='claim:grade3' AND f.ready AND NOT f.superseded",(identifier,)).fetchone())

    def test_changed_value_or_original_cannot_inherit_an_earlier_check(self):
        identifier,_,_=self.legacy()
        with connect() as db:
            row,graph,before,after=self.frame(db,identifier)
            changed=copy.deepcopy(graph);changed['claims'][0]['value']='6a'
            self.assertNotIn('claim:grade3',scope.proof_sources(db,row,changed,before,after))
            changed=copy.deepcopy(after);changed['anchors'][0]['text']+=' New qualification.'
            self.assertNotIn('claim:grade3',scope.proof_sources(db,row,graph,before,changed))

    def append_revision(self,db,row,graph):
        from rockingest_engine.db import add_unit
        work=add_unit(db,row['version_id'],'repair_interpretation','isolated-support-fixture:'+uid(),{})
        revision=uid()
        db.execute('INSERT INTO interpretation_revisions(id,interpretation_id,parent_id,work_id,graph_blob,validation) VALUES(%s,%s,%s,%s,%s,%s)',
            (revision,row['id'],row['revision_id'],work,blobs.put(canonical(graph)),Jsonb([])))
        db.execute("UPDATE interpretation_units SET revision_id=%s,state='verifying',completed_at=NULL WHERE id=%s",
            (revision,row['id']))
        return db.execute('SELECT * FROM interpretation_units WHERE id=%s',(row['id'],)).fetchone()

    def test_immutable_native_revision_proves_values_after_an_identity_only_patch(self):
        identifier,_,_=self.legacy()
        with connect() as db:
            row,graph,before,after=self.frame(db,identifier)
            old_revision=db.execute('SELECT * FROM interpretation_revisions WHERE id=%s',(row['revision_id'],)).fetchone()
            changed=copy.deepcopy(graph);changed['entities'][0]['existingKey']='different-technical-key'
            row=self.append_revision(db,row,changed)
            proof=scope.proof_sources(db,row,changed,before,after)
            self.assertIn('claim:grade3',proof)
            self.assertEqual(str(proof['claim:grade3']['nativeRevisionId']),str(old_revision['id']))
            self.assertFalse(any(t.startswith(('entity:','coverage:')) for t in proof))
            scope.adopt(db,row,changed,before,after)
            self.assertEqual(old_revision,db.execute('SELECT * FROM interpretation_revisions WHERE id=%s',(old_revision['id'],)).fetchone())
            self.assertNotEqual(engine.check_status(db,row,changed,after)[1].get('entity:c'),'accepted')

    def test_later_rejection_of_another_fingerprint_cannot_revive_older_acceptance(self):
        from rockingest_engine.db import add_unit
        for status in ('pending','rejected'):
            identifier,_,_=self.legacy()
            with connect() as db:
                row,graph,before,after=self.frame(db,identifier)
                self.assertIn('claim:grade3',scope.proof_sources(db,row,graph,before,after))
                work=add_unit(db,row['version_id'],'review_interpretation','isolated-later-block:'+uid(),{})
                db.execute('INSERT INTO interpretation_checks(interpretation_id,target,dependency_sha256,revision_id,work_id,status,evidence) VALUES(%s,%s,%s,%s,%s,%s,%s)',
                    (identifier,'claim:grade3','f'*64,row['revision_id'],work,status,Jsonb({})))
                self.assertNotIn('claim:grade3',scope.proof_sources(db,row,graph,before,after),status)

    def test_global_open_finding_cannot_reuse_local_value_checks(self):
        identifier,_,_=self.legacy()
        with connect() as db:
            row,graph,before,after=self.frame(db,identifier)
            engine.save_findings(db,row,row['revision_id'],[k.finding('graph','record','source_contradiction','Synthetic unresolved whole-source contradiction.')],'structural')
            self.assertEqual(scope.proof_sources(db,row,graph,before,after),{})

    def test_current_rejection_pending_recheck_and_open_finding_prevent_reuse(self):
        for block in ('rejected','pending','finding'):
            identifier,_,_=self.legacy()
            with connect() as db:
                row,graph,before,after=self.frame(db,identifier)
                deps=k.dependencies(graph,before)
                if block=='finding':
                    engine.save_findings(db,row,row['revision_id'],[k.finding('claim:grade3','field','pitch_grade_sequence_on_route','Synthetic current source-scope rejection.')],'structural')
                else:
                    db.execute('UPDATE interpretation_checks SET status=%s WHERE interpretation_id=%s AND target=%s AND dependency_sha256=%s',(block,identifier,'claim:grade3',deps['claim:grade3']))
                self.assertNotIn('claim:grade3',scope.adopt(db,row,graph,before,after),block)

    def test_normal_handoff_removes_only_reused_value_targets(self):
        identifier,_,_=self.legacy()
        with connect() as db:
            row,graph,before,after=self.frame(db,identifier)
            work=engine.work(db,row,'review_interpretation',before,_prepared_handoff=after,
                targets=['claim:grade3','entity:c','coverage:t2'],findings=[])
            queued=db.execute('SELECT input FROM units WHERE id=%s',(work,)).fetchone()['input']
            self.assertNotIn('claim:grade3',queued['targets'])
            self.assertIn('entity:c',queued['targets'])
            self.assertIn('coverage:t2',queued['targets'])

    def test_explicit_review_instructions_keep_the_requested_targets(self):
        identifier,_,_=self.legacy()
        with connect() as db:
            row,graph,before,after=self.frame(db,identifier)
            work=engine.work(db,row,'review_interpretation',before,_prepared_handoff=after,
                targets=['claim:grade3'],instructions='Explicit independent recheck of this claim.')
            self.assertIn('claim:grade3',db.execute('SELECT input FROM units WHERE id=%s',(work,)).fetchone()['input']['targets'])

    def test_automatic_upgrade_is_idempotent_and_keeps_paid_request_input(self):
        identifier,version,_=self.legacy()
        with connect() as db:
            row,graph,before,_=self.frame(db,identifier)
            original=db.execute("SELECT * FROM units WHERE input->>'rootId'=%s ORDER BY ordinal LIMIT 1",(identifier,)).fetchone()
            scope.refresh(db,version)
            self.assertEqual(original,db.execute('SELECT * FROM units WHERE id=%s',(original['id'],)).fetchone())
            first=db.execute('SELECT count(*) n FROM interpretation_checks WHERE interpretation_id=%s',(identifier,)).fetchone()['n']
            scope.refresh(db,version)
            self.assertEqual(first,db.execute('SELECT count(*) n FROM interpretation_checks WHERE interpretation_id=%s',(identifier,)).fetchone()['n'])

    def test_missing_original_acceptance_queues_native_review_instead_of_false_completion(self):
        identifier,version,_=self.legacy()
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            self.assertEqual(row['state'],'complete')
            # Simulate a legacy status row lacking the actual receipt acceptance.
            # A status alone cannot prove a native review of this target.
            db.execute("""UPDATE units SET receipt=jsonb_set(receipt,'{assessment,checks}',
                coalesce((SELECT jsonb_agg(c) FROM jsonb_array_elements(receipt->'assessment'->'checks') c
                    WHERE c->>'target'<>'claim:grade3'),'[]'::jsonb))
                WHERE id IN (SELECT work_id FROM interpretation_checks
                    WHERE interpretation_id=%s AND target='claim:grade3')""",(identifier,))
            packet=json.loads(blobs.read(row['evidence_blob']))
            engine.work(db,row,'review_interpretation',packet,_prepared_handoff=packet,
                        targets=['claim:grade3'],cycle='legacy-waiting-review')
            scope.refresh(db,version)
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()['state'],'verifying')
            queued=db.execute("SELECT input FROM units WHERE input->>'rootId'=%s AND receipt IS NULL",(identifier,)).fetchone()
            self.assertIn('claim:grade3',queued['input']['targets'])
            self.assertFalse(db.execute("SELECT 1 FROM interpretation_publications p JOIN facts f ON f.id=p.fact_id WHERE p.interpretation_id=%s AND p.target='claim:grade3' AND f.ready AND NOT f.superseded",(identifier,)).fetchone())

    def test_blocked_root_with_missing_proof_is_left_to_settle_instead_of_requeued(self):
        # Cabo root #7 (2026-11-01): a spent root reopened by a technical recheck
        # was blocked again; refresh queued fresh review each pass, so
        # settle_blocked never found it idle and it cycled for an hour.
        identifier,version,_=self.legacy()
        from rockingest_engine.completion_policy import settle_blocked
        with connect() as db:
            row,graph,before,after=self.frame(db,identifier)
            db.execute("""UPDATE units SET receipt=jsonb_set(receipt,'{assessment,checks}',
                coalesce((SELECT jsonb_agg(c) FROM jsonb_array_elements(receipt->'assessment'->'checks') c
                    WHERE c->>'target'<>'claim:grade3'),'[]'::jsonb))
                WHERE id IN (SELECT work_id FROM interpretation_checks
                    WHERE interpretation_id=%s AND target='claim:grade3')""",(identifier,))
            db.execute("""UPDATE interpretation_units SET evidence_blob=%s,state='blocked',completed_at=NULL,
                technical_blocker='interpretation_budget_exhausted',blocked_at=now() WHERE id=%s""",
                (blobs.put(canonical(after)),identifier))
            self.assertFalse(db.execute("SELECT 1 FROM units WHERE input->>'interpretationId'=%s AND receipt IS NULL",(identifier,)).fetchone())
            self.assertEqual(scope.refresh(db,version),0)
            self.assertFalse(db.execute("SELECT 1 FROM units WHERE input->>'interpretationId'=%s AND receipt IS NULL",(identifier,)).fetchone())
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()['state'],'blocked')
            self.assertEqual(settle_blocked(db,version),[str(identifier)])
            settled=db.execute('SELECT state,settled_reason FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            # Settlement holds by default (interpretation_budget.settlement_mode, the user's "hold until marked").
            from rockingest_engine.interpretation_budget import HELD_PREFIX
            self.assertEqual((settled['state'],settled['settled_reason']),('complete',HELD_PREFIX+'interpretation_budget_exhausted'))
            # The settled root keeps its unaccepted checks; refresh must not reopen it.
            self.assertEqual(scope.refresh(db,version),0)
            self.assertFalse(db.execute("SELECT 1 FROM units WHERE input->>'interpretationId'=%s AND receipt IS NULL",(identifier,)).fetchone())
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()['state'],'complete')

    def test_idle_completed_source_keeps_its_original_packet_and_native_fact_ids(self):
        identifier,version,_=self.legacy()
        with connect() as db:
            before=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            facts=db.execute('SELECT * FROM facts WHERE version_id=%s ORDER BY id',(version,)).fetchall()
            self.assertEqual(scope.refresh(db,version),0)
            self.assertEqual(before,db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone())
            self.assertEqual(facts,db.execute('SELECT * FROM facts WHERE version_id=%s ORDER BY id',(version,)).fetchall())

    def test_waiting_review_satisfied_by_real_retained_checks_closes_without_a_model(self):
        identifier,version,_=self.legacy()
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            packet=json.loads(blobs.read(row['evidence_blob']))
            work=engine.work(db,row,'review_interpretation',packet,_prepared_handoff=packet,
                targets=['claim:grade3'],findings=[],cycle='stale-normal-review')
            db.execute("UPDATE interpretation_units SET state='verifying',completed_at=NULL WHERE id=%s",(identifier,))
            count=db.execute('SELECT count(*) n FROM agent_attempts').fetchone()['n']
            scope.refresh(db,version)
            receipt=db.execute('SELECT receipt FROM units WHERE id=%s',(work,)).fetchone()['receipt']
            self.assertEqual(receipt['satisfiedByRetainedChecks'],scope.POLICY)
            self.assertFalse(receipt['newAgentResponse'])
            self.assertEqual(count,db.execute('SELECT count(*) n FROM agent_attempts').fetchone()['n'])
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()['state'],'complete')

    def test_zero_target_handoff_evaluates_real_checks_without_invoking_provider(self):
        identifier,version,_=self.legacy()
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            packet=json.loads(blobs.read(row['evidence_blob']))
            work=engine.work(db,row,'review_interpretation',packet,_prepared_handoff=scope.pin(packet),
                targets=['claim:grade3'],findings=[],cycle='zero-target-handoff')
            unit=db.execute('SELECT * FROM units WHERE id=%s',(work,)).fetchone()
            self.assertEqual(unit['input']['targets'],[])
            version_row=db.execute('SELECT * FROM versions WHERE id=%s',(version,)).fetchone()
        with patch('rockingest_engine.provider.invoke',side_effect=AssertionError('No new model call needed')):
            result=engine.perform(unit,{'configuration':{}})
        with connect() as db:
            engine.commit(db,unit,version_row,result)
            self.assertFalse(result['newAgentResponse'])
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()['state'],'complete')

    def test_late_legacy_review_cannot_complete_against_obsolete_packet(self):
        identifier,version,_=self.legacy()
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            packet=json.loads(blobs.read(row['evidence_blob']))
            graph=engine.graph_for(db,row)
            work=engine.work(db,row,'review_interpretation',packet,_prepared_handoff=packet,
                targets=sorted(k.dependencies(graph,packet)),findings=[],cycle='paid-legacy-replay')
            unit=db.execute('SELECT * FROM units WHERE id=%s',(work,)).fetchone()
            original_input=copy.deepcopy(unit['input'])
            db.execute("UPDATE interpretation_units SET evidence_blob=%s,state='verifying',completed_at=NULL WHERE id=%s",
                (blobs.put(canonical(scope.pin(packet))),identifier))
        # Native work keeps its exact historical input even when preparation
        # has already moved the canonical packet forward.
        with patch.object(engine,'handoff_context',side_effect=lambda db,row,p,**kw:p):
            self.execute(work,self.accepted(unit))
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            self.assertNotEqual(row['state'],'complete')
            self.assertEqual(original_input,db.execute('SELECT input FROM units WHERE id=%s',(work,)).fetchone()['input'])
            native=db.execute('SELECT receipt FROM units WHERE id=%s',(work,)).fetchone()['receipt']
            self.assertEqual(scope.refresh(db,version),1)
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            self.assertEqual(row['state'],'complete')
            live=json.loads(blobs.read(row['evidence_blob']))
            deps,checks=engine.check_status(db,row,graph,live)
            self.assertTrue(all(checks.get(t)=='accepted' for t in deps))
            self.assertFalse(db.execute("SELECT 1 FROM units WHERE input->>'rootId'=%s AND receipt IS NULL",(identifier,)).fetchone())
            self.assertEqual(native,db.execute('SELECT receipt FROM units WHERE id=%s',(work,)).fetchone()['receipt'])
            self.assertEqual(scope.refresh(db,version),0)

    def test_already_pinned_false_completion_recovers_real_proofs_and_reprojects(self):
        identifier,version,_=self.legacy()
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            graph=engine.graph_for(db,row)
            before=json.loads(blobs.read(row['evidence_blob']));after=scope.pin(before)
            db.execute('UPDATE interpretation_units SET evidence_blob=%s WHERE id=%s',
                (blobs.put(canonical(after)),identifier))
            from rockingest_engine.interpretation_publish import reconcile
            # Even a current projection marker does not replace check authority.
            reconcile(db,row)
            self.assertEqual(scope.refresh(db,version),1)
            deps,checks=engine.check_status(db,row,graph,after)
            self.assertTrue(all(checks.get(t)=='accepted' for t in deps))
            ready=db.execute("""SELECT p.target,p.dependency_sha256 FROM interpretation_publications p
                JOIN facts f ON f.id=p.fact_id WHERE p.interpretation_id=%s
                AND f.ready AND NOT f.superseded AND NOT f.removed""",(identifier,)).fetchall()
            self.assertTrue(any(r['target']=='claim:grade3' for r in ready))
            self.assertTrue(all(deps.get(r['target'])==r['dependency_sha256'] for r in ready))
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()['state'],'complete')
            self.assertFalse(db.execute("SELECT 1 FROM units WHERE input->>'rootId'=%s AND receipt IS NULL",(identifier,)).fetchone())

    def test_pinned_missing_or_explicitly_pending_native_proof_cannot_close(self):
        for block in ('missing_receipt_acceptance','pending'):
            identifier,version,_=self.legacy()
            with connect() as db:
                row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
                packet=scope.pin(json.loads(blobs.read(row['evidence_blob'])))
                db.execute('UPDATE interpretation_units SET evidence_blob=%s WHERE id=%s',
                    (blobs.put(canonical(packet)),identifier))
                if block=='missing_receipt_acceptance':
                    db.execute("""UPDATE units SET receipt=jsonb_set(receipt,'{assessment,checks}',
                        coalesce((SELECT jsonb_agg(c) FROM jsonb_array_elements(receipt->'assessment'->'checks') c
                            WHERE c->>'target'<>'claim:grade3'),'[]'::jsonb))
                        WHERE id IN (SELECT work_id FROM interpretation_checks
                            WHERE interpretation_id=%s AND target='claim:grade3')""",(identifier,))
                else:
                    source=db.execute("SELECT * FROM interpretation_checks WHERE interpretation_id=%s AND target='claim:grade3' LIMIT 1",(identifier,)).fetchone()
                    db.execute("""INSERT INTO interpretation_checks
                        (interpretation_id,target,dependency_sha256,revision_id,work_id,status,evidence)
                        VALUES(%s,%s,%s,%s,%s,'pending',%s)""",
                        (identifier,'claim:grade3',k.dependencies(engine.graph_for(db,row),packet)['claim:grade3'],
                         row['revision_id'],source['work_id'],Jsonb(source['evidence'])))
                scope.refresh(db,version)
                self.assertNotEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()['state'],'complete',block)
                self.assertTrue(db.execute("SELECT 1 FROM units WHERE input->>'rootId'=%s AND receipt IS NULL",(identifier,)).fetchone())
