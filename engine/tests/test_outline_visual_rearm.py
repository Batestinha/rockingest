"""An evidence-changed operator retry retains the original held outline history."""
import os
import unittest
from unittest.mock import patch

from psycopg.types.json import Jsonb

from rockingest_engine import climb_requirements, guide_outline as outline, outline_visual_rearm
from rockingest_engine.db import connect, digest, migrate, uid
from rockingest_engine.fact_revisions import wire_digest


@unittest.skipUnless(os.environ.get('ENGINE_DATABASE_URL')=='postgres://postgres@127.0.0.1/rockingest_test',
                     'isolated producer PostgreSQL is required')
class VisualRearmDatabase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):migrate()

    def setUp(self):
        self.session=connect();self.db=self.session.__enter__()
        self.addCleanup(lambda:self.session.__exit__(ValueError,ValueError('rollback'),None))
        self.source,self.version,self.work=uid(),uid(),uid()
        self.sha=digest(self.version)
        self.db.execute("INSERT INTO settings(id,configuration,paused) VALUES(1,'{}',false) ON CONFLICT DO NOTHING")
        self.db.execute('''INSERT INTO sources(id,identity,kind,display_name,climb_workflow,structure_policy)
            VALUES(%s,%s,'file','301-300.pdf','requirements-v1',%s)''',
            (self.source,self.source,outline.POLICY))
        self.db.execute('''INSERT INTO versions(id,source_id,number,sha256,capture_closed)
            VALUES(%s,%s,1,%s,true)''',(self.version,self.source,self.sha))
        self.old={'policy':outline.POLICY,'sourceDocumentId':self.version,'pageCount':3,
                  'textPages':[],'imageDocuments':[{'title':'original','pages':'1-3','count':3}],
                  'legacyPlaces':[],'mapInventory':{'inspectedCandidatePages':2,'results':[],
                    'note':'source map inspection'}}
        self.new={**self.old,'mapInventory':{**self.old['mapInventory'],'inspectedCandidatePages':3},
                  'structuralOriginals':[{'pageNumber':1,'imageBlob':digest('original-1'),
                                          'ocr':'Guide contents','truncated':False}]}
        original=outline.add_unit(self.db,self.version,outline.READ,wire_digest(self.old)+':11',
                                  {'policy':outline.POLICY,'round':11,'outlineInput':self.old,
                                   'inputSha256':wire_digest(self.old)})
        self.db.execute("UPDATE units SET receipt='{}' WHERE id=%s",(original,))
        req=outline.requirement(self.db,{'id':self.version})
        self.requirement=req['id']
        climb_requirements.finish(self.db,req['id'],'blocked',reason=outline.UNVERIFIED)
        self.db.execute('''INSERT INTO climb_work(id,source_id,version_id,subject_id,state,generation,blocker)
            VALUES(%s,%s,%s,%s,'blocked',4,%s)''',
            (self.work,self.source,self.version,uid(),Jsonb([f'{outline.UNVERIFIED}:{self.version}','operator_held:fixture'])))

    def test_exact_visual_input_preview_and_idempotent_normal_retry(self):
        with patch.object(outline,'inputs',return_value=self.new):
            preview=outline_visual_rearm.plan(self.db,self.source,self.version,'operator','visual-301')
            self.assertFalse(preview['applied'])
            self.assertEqual(preview['openingOriginals'][0]['imageBlob'],digest('original-1'))
            self.assertEqual(preview['inspectedCandidatePages'],[2,3])
            with self.assertRaisesRegex(ValueError,'preview_changed'):
                outline_visual_rearm.plan(self.db,self.source,self.version,'operator','visual-301',
                                          apply=True,expected=digest('stale'))
            result=outline_visual_rearm.plan(self.db,self.source,self.version,'operator','visual-301',
                                             apply=True,expected=preview['planHash'])
            self.assertTrue(result['applied'])
            again=outline_visual_rearm.plan(self.db,self.source,self.version,'operator','visual-301',
                                            apply=True,expected=preview['planHash'])
            self.assertTrue(again['alreadyApplied'])
        held=self.db.execute('SELECT state,reason,receipt FROM climb_requirements WHERE id=%s',
                             (self.requirement,)).fetchone()
        self.assertEqual((held['state'],held['reason'],held['receipt']),('blocked',outline.UNVERIFIED,None))
        work=self.db.execute('SELECT generation,blocker FROM climb_work WHERE id=%s',(self.work,)).fetchone()
        self.assertEqual(work['generation'],5)
        self.assertIn('operator_held:fixture',work['blocker'])
        self.assertEqual(self.db.execute('SELECT count(*) n FROM units WHERE version_id=%s AND kind=%s',
                                         (self.version,outline.READ)).fetchone()['n'],2)
        self.assertEqual(self.db.execute('SELECT count(*) n FROM audit WHERE resource_id=%s AND action=%s',
                                         (self.version,outline_visual_rearm.ACTION)).fetchone()['n'],1)

    def test_unrelated_or_unproved_input_change_is_refused(self):
        with patch.object(outline,'inputs',return_value={**self.new,'legacyPlaces':[{'subjectId':uid()}]}):
            with self.assertRaisesRegex(ValueError,'no_qualifying_evidence_change'):
                outline_visual_rearm.plan(self.db,self.source,self.version,'operator','visual-301')
        with patch.object(outline,'inputs',return_value={**self.old,'mapInventory':{
                **self.old['mapInventory'],'inspectedCandidatePages':3}}):
            with self.assertRaisesRegex(ValueError,'no_qualifying_evidence_change'):
                outline_visual_rearm.plan(self.db,self.source,self.version,'operator','visual-301')
        self.assertEqual(self.db.execute('SELECT count(*) n FROM units WHERE version_id=%s AND kind=%s',
                                         (self.version,outline.READ)).fetchone()['n'],1)
