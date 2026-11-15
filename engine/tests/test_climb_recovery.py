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

    def source(self):
        root,work,packet,graph=self.fixture()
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
        with connect() as db,patch.object(climb_recovery,'recheck',side_effect=lambda *a:requests.append(a[-1])):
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
