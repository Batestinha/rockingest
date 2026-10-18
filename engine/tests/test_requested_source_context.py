"""Exact native source requests use captured originals, never generated values."""
import copy
import json
import unittest
from unittest.mock import patch

from psycopg.types.json import Jsonb

from rockingest_engine import blobs,interpretation as engine,source_retrieval
from rockingest_engine.db import connect,digest
import test_identity_comparisons as fixtures


class RequestedSourceContextTests(unittest.TestCase):
    setUpClass=classmethod(lambda cls:fixtures.IdentityComparisonTests.setUpClass.__func__(cls))
    tearDownClass=classmethod(lambda cls:fixtures.IdentityComparisonTests.tearDownClass.__func__(cls))
    setUp=fixtures.IdentityComparisonTests.setUp
    tearDown=fixtures.IdentityComparisonTests.tearDown
    fixture=fixtures.IdentityComparisonTests.fixture
    execute=fixtures.IdentityComparisonTests.execute
    next_work=fixtures.IdentityComparisonTests.next_work
    accepted=fixtures.IdentityComparisonTests.accepted

    def original(self,db,root,identifier,text):
        row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(root,)).fetchone()
        page=row['page_ids'][0]
        source={'id':identifier,'kind':'text','text':text,'pageId':page,
            'sourceSha256':blobs.put(text.encode()),'headings':[]}
        db.execute('''INSERT INTO evidence_anchors(id,interpretation_id,page_id,content_sha256,kind,data)
            VALUES(%s,%s,%s,%s,'text',%s)''',(identifier,root,page,digest(source),Jsonb(source)))
        return row,source

    def test_full_handoff_supplies_passage_named_only_in_native_resolution_without_changing_checks(self):
        root,work,_,graph=self.fixture(definition_policy=True)
        self.execute(work,graph)
        review=self.next_work(root);self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            row,original=self.original(db,root,'t222222222222222',
                'Access is permitted only with the landowner present.')
            packet=json.loads(blobs.read(row['evidence_blob']))
            engine.save_findings(db,row,row['revision_id'],[{
                'target':'entity:3','property':'evidence','code':'missing_information',
                'reason':'The required original is absent from the supplied context.',
                'evidence':['t1'],'resolution':'Read t222222222222222 before correcting this record.'}],'semantic')
            checks=db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target,dependency_sha256',(root,)).fetchall()
            revisions=db.execute('SELECT * FROM interpretation_revisions WHERE interpretation_id=%s ORDER BY id',(root,)).fetchall()
            inputs=db.execute('SELECT id,input FROM units WHERE version_id=%s ORDER BY id',(row['version_id'],)).fetchall()
            stored_graph=engine.graph_for(db,row)
            result=engine.handoff_context(db,row,packet)
            self.assertIn(original,result['anchors'])
            self.assertEqual(result['targets'],packet['targets'])
            self.assertIn(original['text'],[a.get('text') for a in engine.prompt_packet(result,False)['anchors']])
            self.assertEqual(engine.handoff_context(db,row,result),result)
            self.assertEqual(stored_graph,engine.graph_for(db,row))
            self.assertEqual(checks,db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target,dependency_sha256',(root,)).fetchall())
            self.assertEqual(revisions,db.execute('SELECT * FROM interpretation_revisions WHERE interpretation_id=%s ORDER BY id',(root,)).fetchall())
            self.assertEqual(inputs,db.execute('SELECT id,input FROM units WHERE version_id=%s ORDER BY id',(row['version_id'],)).fetchall())

    def test_requested_original_never_crosses_version_language_or_excluded_root_boundaries(self):
        root,_,packet,graph=self.fixture()
        other,_,_,_=self.fixture()
        ref='t222222222222222'
        finding={'reason':'Read '+ref,'resolution':'','evidence':[]}
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(root,)).fetchone()
            self.original(db,other,ref,'A passage from another source version.')
            self.assertEqual(source_retrieval.from_identity_source(db,row['version_id'],packet,graph,
                findings=[finding]),packet)
            _,original=self.original(db,root,ref,'The original from this source version.')
            with patch('rockingest_engine.web_languages.inventory',return_value=([],{original['pageId']})):
                self.assertEqual(source_retrieval.from_identity_source(db,row['version_id'],packet,graph,
                    findings=[finding]),packet)
            db.execute("UPDATE interpretation_units SET state='excluded' WHERE id=%s",(root,))
            self.assertEqual(source_retrieval.from_identity_source(db,row['version_id'],packet,graph,
                findings=[finding]),packet)
            db.execute("UPDATE interpretation_units SET state='queued' WHERE id=%s",(root,))
            result=source_retrieval.from_identity_source(db,row['version_id'],packet,graph,findings=[finding])
            self.assertIn(original,result['anchors'])
            self.assertNotIn('A passage from another source version.',[a.get('text') for a in result['anchors']])

    def test_native_plan_can_request_a_nonmatching_passage_by_its_exact_anchor_id(self):
        root,_,packet,graph=self.fixture()
        before=copy.deepcopy((packet,graph))
        with connect() as db:
            row,original=self.original(db,root,'t222222222222222','ZZZ: no lexical match.')
            result=source_retrieval.from_identity_source(db,row['version_id'],packet,graph,
                evidence_scope=[original['id'],'not-captured'])
            self.assertIn(original,result['anchors'])
            self.assertNotIn('not-captured',{a['id'] for a in result['anchors']})
            self.assertEqual((packet,graph),before)
            self.assertEqual(result['targets'],packet['targets'])
