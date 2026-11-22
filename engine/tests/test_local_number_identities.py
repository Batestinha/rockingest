import copy
import json
import unittest
from unittest.mock import patch

from psycopg.types.json import Jsonb

from rockingest_engine import blobs,interpretation as native,knowledge as k,local_number_identities as scope
from rockingest_engine import interpretation_publish as publisher
from rockingest_engine.db import canonical,connect,stable_id,uid
from test_interpretation_v2 import InterpretationPersistenceTests as Helpers,sample


class NumberScopeTests(unittest.TestCase):
    def test_broad_area_number_is_local_but_supported_reuse_is_explicit(self):
        packet,graph=sample();graph['entities'][0]['kind']='area'
        graph['entities'][1].update(name='',label='1',kind='route')
        first={'id':uid(),'version_id':uid()};other={**first,'id':uid()}
        a=publisher.projected_identities(first,graph,packet)
        b=publisher.projected_identities(other,graph,packet)
        self.assertNotEqual(a['3']['key'],b['3']['key'])
        self.assertEqual(a['3']['parentKey'],b['3']['parentKey'])
        graph['entities'][1]['existingKey']=a['3']['key']
        self.assertEqual(publisher.projected_identities(other,graph,packet)['3']['key'],a['3']['key'])

    def test_named_climbs_and_numbered_boulder_problems_keep_existing_scope(self):
        packet,graph=sample();first={'id':uid(),'version_id':uid()};other={**first,'id':uid()}
        for kind,name in [('boulder',''),('sector',''),('area','Alicate de Crimpar')]:
            graph['entities'][0]['kind']=kind;graph['entities'][1]['name']=name
            self.assertEqual(publisher.projected_identities(first,graph,packet)['3']['key'],
                             publisher.projected_identities(other,graph,packet)['3']['key'])

    def test_pitches_inherit_the_distinct_local_route_scope(self):
        packet,graph=sample();graph['entities'][0]['kind']='area'
        graph['entities'][1].update(name='',kind='route')
        graph['entities'].append({**graph['entities'][1],'id':'pitch','kind':'pitch','label':'1','parentId':'3'})
        first={'id':uid(),'version_id':uid()};other={**first,'id':uid()}
        a=publisher.projected_identities(first,graph,packet);b=publisher.projected_identities(other,graph,packet)
        self.assertNotEqual(a['pitch']['key'],b['pitch']['key'])
        self.assertEqual(a['pitch']['parentKey'],a['3']['key'])

    def test_retired_binding_is_invalid_without_asserting_physical_distinction(self):
        packet,graph=sample();graph['entities'][1]['existingKey']='old'
        packet['identities']=[{'key':'old'}];packet[scope.RETIRED]=['old']
        before=copy.deepcopy(graph)
        self.assertIn('retired_local_number_identity',{f['code'] for f in k.validate(graph,packet)})
        self.assertEqual(graph,before)
        graph['entities'][1]['existingKey']=None
        self.assertNotIn('retired_local_number_identity',{f['code'] for f in k.validate(graph,packet)})

    def test_native_prompt_retains_retired_keys_and_their_policy(self):
        packet,_=sample();packet.update(localNumberIdentityPolicy=scope.POLICY)
        packet[scope.RETIRED]=['old-collided-key']
        visible=native.prompt_packet(packet,False)
        self.assertEqual(visible[scope.RETIRED],['old-collided-key'])
        self.assertEqual(visible['localNumberIdentityPolicy'],scope.POLICY)


class NumberScopePersistenceTests(unittest.TestCase):
    setUpClass=classmethod(lambda cls:Helpers.setUpClass.__func__(cls))
    tearDownClass=classmethod(lambda cls:Helpers.tearDownClass.__func__(cls))
    tearDown=Helpers.tearDown

    def setUp(self):
        # The retired keys come from LEGACY publications: numbered, unnamed routes filed directly under an area by the old
        # compiler. That is the very shape the area-number scope exists for (area_number: parent path area:/place:), and
        # today's containment rule (a route belongs to its boulder or cliff) refuses it as a new reading. These tests
        # reproduce the stored legacy shape, so only that containment finding is set aside; every other check applies.
        # Re-filing the routes under a sector and cliff would stop them being area numbers at all. Containment itself is
        # tested elsewhere (invalid_containment in test_interpretation_v2, test_review_preflight, test_review_loop_bound).
        Helpers.setUp(self)
        real=k.validate
        legacy=patch.object(k,'validate',side_effect=lambda graph,packet,*args,**kwargs:[
            f for f in real(graph,packet,*args,**kwargs) if f['code']!='invalid_containment'])
        legacy.start();self.addCleanup(legacy.stop)
    fixture=Helpers.fixture
    execute=Helpers.execute
    next_work=Helpers.next_work
    accepted=Helpers.accepted

    def legacy(self):
        identifier,work,packet,graph=self.fixture(with_topo=True)
        packet['anchors'][0]['text']+=' Another source section: 3. Unnamed - 6a.'
        area={**graph['entities'][0],'kind':'area'}
        routes=[{**graph['entities'][1],'id':ref,'kind':'route','name':'','parentId':area['id']}
                for ref in ('left','right')]
        graph['entities']=[area,*routes]
        graph['claims']=[{**graph['claims'][0],'id':'grade-'+ref,'subjectId':ref,'value':grade,
                         'evidence':['t1'],'featureId':None}
                        for ref,grade in [('left','6c+'),('right','6a')]]
        for feature,ref in zip(graph['features'],('left','right')):
            feature.update(subjectIds=[ref],relatedFeatures=[])
        graph['coverage'][0]['claimIds']=['grade-left','grade-right']
        graph['coverage'][1]['claimIds']=[]
        with connect() as db:
            sha=blobs.put(packet['anchors'][0]['text'].encode());packet['anchors'][0]['sourceSha256']=sha
            db.execute('UPDATE pages SET text=%s,blob=%s,sha256=%s WHERE id=%s',
                (packet['anchors'][0]['text'],sha,sha,packet['anchors'][0]['pageId']))
            blob=blobs.put(canonical(packet))
            db.execute('UPDATE interpretation_units SET evidence_blob=%s WHERE id=%s',(blob,identifier))
            db.execute("UPDATE units SET input=jsonb_set(input,'{evidenceBlob}',%s) WHERE id=%s",(Jsonb(blob),work))
        self.assertEqual(self.execute(work,graph)['validation'],[])
        review=self.next_work(identifier)
        def legacy_key(version,root,item,path):
            return item['existingKey'] or stable_id(version,'entity',*(p for p in path if not p.startswith('source-record:')))
        with patch.object(publisher,'entity_key',side_effect=legacy_key):
            self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            keys={f['subject_key'] for f in db.execute("SELECT subject_key FROM facts WHERE version_id=%s AND field='grade' AND ready",(row['version_id'],)).fetchall()}
        self.assertEqual(len(keys),1,'Reproduce a real legacy key collision')
        return row,packet,graph,next(iter(keys))

    def test_upgrade_splits_local_keys_and_preserves_native_authority(self):
        row,packet,graph,old=self.legacy()
        with connect() as db:
            checks=db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target,dependency_sha256',(row['id'],)).fetchall()
            revisions=db.execute('SELECT * FROM interpretation_revisions WHERE interpretation_id=%s ORDER BY id',(row['id'],)).fetchall()
            work=db.execute('SELECT id,input,receipt FROM units WHERE version_id=%s ORDER BY id',(row['version_id'],)).fetchall()
            scope.refresh(db,row['version_id'])
            self.assertIn(old,scope.inventory(db,row['version_id'])['keys'])
            facts=db.execute("SELECT subject_key,value FROM facts WHERE version_id=%s AND field='grade' AND ready AND NOT superseded",(row['version_id'],)).fetchall()
            self.assertEqual({f['value'] for f in facts},{'6a','6c+'})
            self.assertEqual(len({f['subject_key'] for f in facts}),2)
            self.assertNotIn(old,{f['subject_key'] for f in facts})
            self.assertEqual(checks,db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target,dependency_sha256',(row['id'],)).fetchall())
            self.assertEqual(revisions,db.execute('SELECT * FROM interpretation_revisions WHERE interpretation_id=%s ORDER BY id',(row['id'],)).fetchall())
            self.assertEqual(work,db.execute('SELECT id,input,receipt FROM units WHERE version_id=%s ORDER BY id',(row['version_id'],)).fetchall())
            self.assertEqual(native.graph_for(db,row),graph)
            before=db.execute('SELECT * FROM facts WHERE version_id=%s ORDER BY id',(row['version_id'],)).fetchall()
            scope.refresh(db,row['version_id'])
            self.assertEqual(before,db.execute('SELECT * FROM facts WHERE version_id=%s ORDER BY id',(row['version_id'],)).fetchall())

    def test_completed_legacy_reference_is_withheld_and_queued_for_native_review(self):
        row,packet,graph,old=self.legacy()
        # A prior native candidate explicitly adopted the collided key. The
        # compiler must not silently choose which source subject it meant.
        graph['entities'][1]['existingKey']=old
        with connect() as db:
            packet=native.resolve_existing_references(db,row['version_id'],packet,graph)
            blob=blobs.put(canonical(graph))
            db.execute('UPDATE interpretation_revisions SET graph_blob=%s WHERE id=%s',(blob,row['revision_id']))
            db.execute('UPDATE interpretation_units SET evidence_blob=%s WHERE id=%s',(blobs.put(canonical(packet)),row['id']))
            scope.refresh(db,row['version_id'])
            updated=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(row['id'],)).fetchone()
            self.assertNotEqual(updated['state'],'complete')
            self.assertEqual(native.graph_for(db,updated),graph)
            self.assertFalse(db.execute('SELECT 1 FROM facts WHERE version_id=%s AND subject_key=%s AND ready',(row['version_id'],old)).fetchone())
            queued=db.execute("SELECT * FROM units WHERE input->>'rootId'=%s AND receipt IS NULL",(str(row['id']),)).fetchall()
            self.assertEqual(len(queued),1)
            self.assertIn(queued[0]['kind'],['review_interpretation','repair_interpretation','diagnose_interpretation'])
            self.assertIn('retired_local_number_identity',{f['code'] for f in native.findings(db,row['id'])})
            self.assertIn(old,json.loads(blobs.read(updated['evidence_blob']))[scope.RETIRED])
            checks=db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target,dependency_sha256',(row['id'],)).fetchall()
            scope.refresh(db,row['version_id'])
            self.assertEqual(queued,db.execute("SELECT * FROM units WHERE input->>'rootId'=%s AND receipt IS NULL",(str(row['id']),)).fetchall())
            self.assertEqual(checks,db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target,dependency_sha256',(row['id'],)).fetchall())

    def test_scope_upgrade_preserves_exact_human_approval(self):
        row,packet,graph,old=self.legacy()
        with connect() as db:
            fact=db.execute("SELECT * FROM facts WHERE version_id=%s AND field='grade' AND ready ORDER BY id LIMIT 1",(row['version_id'],)).fetchone()
            decision=uid()
            db.execute('''INSERT INTO decisions(id,request_id,fact_id,actor_id,decision,fact_sha256,evidence_sha256,value)
                VALUES(%s,%s,%s,%s,'approved',%s,%s,%s)''',
                (decision,uid(),fact['id'],uid(),fact['fact_sha256'],fact['evidence_sha256'],Jsonb(fact['value'])))
            approved=db.execute('SELECT * FROM decisions WHERE id=%s',(decision,)).fetchone()
            scope.refresh(db,row['version_id'])
            self.assertEqual(approved,db.execute('SELECT * FROM decisions WHERE id=%s',(decision,)).fetchone())
            self.assertEqual(fact,db.execute('SELECT * FROM facts WHERE id=%s',(fact['id'],)).fetchone())

    def test_unrelated_source_view_is_not_requalified_or_republished(self):
        row,packet,graph,old=self.legacy()
        other=uid();_,unrelated=sample();other_packet={**packet,'targets':['t1']}
        with connect() as db:
            db.execute('''INSERT INTO interpretation_units(id,version_id,source_key,evidence_blob,page_ids,ordinal)
                VALUES(%s,%s,'unrelated-fixture',%s,%s,2)''',
                (other,row['version_id'],blobs.put(canonical(other_packet)),Jsonb(row['page_ids'])))
            source=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(other,)).fetchone()
            work=native.work(db,source,'understand',other_packet)
        self.assertEqual(self.execute(work,unrelated)['validation'],[])
        review=self.next_work(other);self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            before=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(other,)).fetchone()
            facts=db.execute('''SELECT f.* FROM facts f JOIN interpretation_publications p ON p.fact_id=f.id
                WHERE p.interpretation_id=%s ORDER BY f.id''',(other,)).fetchall()
            scope.refresh(db,row['version_id'])
            self.assertEqual(before,db.execute('SELECT * FROM interpretation_units WHERE id=%s',(other,)).fetchone())
            self.assertEqual(facts,db.execute('''SELECT f.* FROM facts f JOIN interpretation_publications p ON p.fact_id=f.id
                WHERE p.interpretation_id=%s ORDER BY f.id''',(other,)).fetchall())
            self.assertNotIn(str(other),scope.inventory(db,row['version_id'])['scopeRoots'])
            self.assertFalse(db.execute('SELECT 1 FROM audit WHERE resource_id=%s AND action=%s',
                (other,scope.APPLIED)).fetchone())
