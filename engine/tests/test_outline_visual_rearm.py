"""An evidence-changed operator retry retains the original held outline history."""
import os
import json
import unittest
from contextlib import nullcontext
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
        self.old={'policy':outline.POLICY,'sourceDocumentId':self.version,'pageCount':4,
                  'textPages':[],'imageDocuments':[{'title':'original','pages':'1-3,79','count':4}],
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

    def late_map(self):
        self.page = uid()
        self.late_image = digest('publisher-index-79')
        page_unit = outline.add_unit(self.db,self.version,'page','79',{})
        self.db.execute("""INSERT INTO pages(id,version_id,unit_id,number,title,text,blob,sha256,image_blob)
            VALUES(%s,%s,%s,79,'Own publisher index','BEZAS Bouldering AREA',%s,%s,%s)""",
            (self.page,self.version,page_unit,self.late_image,self.late_image,self.late_image))
        self.new = self.old
        self.reference = {'sourceId':self.source,'sourceDocumentId':self.version,
                          'sourceSha256':self.sha,'pageId':self.page,'pageNumber':79,
                          'imageBlob':self.late_image,'role':'area_sector_index'}

    def test_reviewed_own_edition_late_map_is_pinned_for_reader_and_verifier(self):
        self.late_map()
        actor = (self.db,self.source,self.version,'operator','late-bezas')
        with patch.object(outline,'inputs',return_value=self.new):
            preview = outline_visual_rearm.plan(*actor,reviewed_late_map=self.reference)
            self.assertEqual(preview['reviewedLateMap'],self.reference)
            self.assertEqual(preview['openingOriginals'],[])
            with self.assertRaisesRegex(ValueError,'preview_changed'):
                outline_visual_rearm.plan(*actor,reviewed_late_map=self.reference,apply=True,expected=digest('wrong'))
            result = outline_visual_rearm.plan(*actor,reviewed_late_map=self.reference,apply=True,expected=preview['planHash'])
            again = outline_visual_rearm.plan(*actor,reviewed_late_map=self.reference,apply=True,expected=preview['planHash'])
            self.assertTrue(again['alreadyApplied'])
            self.assertEqual(again['readUnitId'],result['readUnitId'])
            with self.assertRaisesRegex(ValueError,'request_already_used'):
                outline_visual_rearm.plan(*actor,reviewed_late_map={**self.reference,'pageId':uid()},
                                          apply=True,expected=preview['planHash'])
        native = self.db.execute('SELECT * FROM units WHERE id=%s',(result['readUnitId'],)).fetchone()
        self.assertEqual(native['input']['inputSha256'],preview['toInputSha256'])
        self.assertEqual(native['input']['outlineInput']['reviewedLateMap'],preview['reviewedLateMap'])
        proposal={'summary':'area only', 'legacy':[], 'nodes':[{
            'id':'bezas','kind':'AREA','name':'Bezas','aliases':[], 'parentId':None,
            'evidence':[{'pageNumber':79,'quote':'BEZAS Bouldering AREA'}],'whereabouts':None,
            'guideMaps':{'status':'UNRESOLVED','pageNumbers':[],'reason':'Fixture only'},
        }]}
        for kind, output in ((outline.READ,proposal),
                             (outline.VERIFY,{'verified':False,'findings':[],'summary':'Missing region'})):
            unit = {**native,'kind':kind,'input':{**native['input'],'proposal':proposal}}
            with patch.object(outline,'connect',side_effect=lambda:nullcontext(self.db)), \
                    patch('rockingest_engine.provider.invoke',return_value={'output':output,'provider':{}}) as invoke:
                outline.perform(unit)
                self.assertEqual(invoke.call_args.kwargs['image_blobs'],[self.late_image])
                guide=json.loads(invoke.call_args.args[1].rsplit('\n',1)[1])['guide']
                self.assertEqual(guide['suppliedOriginalImagePageOrder'],[79])
                self.assertEqual(guide['reviewedLateMap'],{k:v for k,v in self.reference.items() if k!='imageBlob'})
        self.assertIn('outline: a region is required',outline.structural_errors(native['input']['outlineInput'],proposal))
        region = {**proposal['nodes'][0],'id':'invented','kind':'REGION','name':'Teruel'}
        self.assertIn('node:invented: the reviewed AREA map alone does not establish a REGION',
                      outline.structural_errors(native['input']['outlineInput'],{**proposal,'nodes':[region]}))
        self.db.execute('UPDATE pages SET image_blob=%s WHERE id=%s',(digest('different'),self.page))
        with patch.object(outline,'connect',side_effect=lambda:nullcontext(self.db)), \
                patch('rockingest_engine.provider.invoke') as invoke:
            with self.assertRaisesRegex(ValueError,'late_map_image_changed'):
                outline.perform(native)
            invoke.assert_not_called()

    def test_late_map_refuses_foreign_edition_full_budget_and_prior_map(self):
        self.late_map()
        version = self.db.execute('SELECT * FROM versions WHERE id=%s',(self.version,)).fetchone()
        with self.assertRaisesRegex(ValueError,'scope_changed'):
            outline.with_reviewed_late_map(self.db,{**version,'sha256':digest('older-edition')},self.old,self.reference)
        for key in ('sourceId','sourceDocumentId'):
            with self.assertRaisesRegex(ValueError,'scope_changed'):
                outline.with_reviewed_late_map(self.db,version,self.old,{**self.reference,key:uid()})
        with self.assertRaisesRegex(ValueError,'late_map_image_changed'):
            outline.with_reviewed_late_map(self.db,version,self.old,{**self.reference,'pageId':uid()})
        for key, invalid in (('role','region_map'), ('pageNumber', True), ('imageBlob', 'wrong')):
            with self.assertRaisesRegex(ValueError,'reference_invalid'):
                outline.with_reviewed_late_map(self.db,version,self.old,{**self.reference,key:invalid})
        for numbers in (range(1,9), (79,)):
            data={**self.old,'mapInventory':{**self.old['mapInventory'],'results':[{'pageNumber':n} for n in numbers]}}
            with self.assertRaisesRegex(ValueError,'already_supplied_or_no_image_slot'):
                outline.with_reviewed_late_map(self.db,version,data,self.reference)
        self.assertEqual(self.db.execute('SELECT count(*) n FROM units WHERE version_id=%s AND kind=%s',
                                         (self.version,outline.READ)).fetchone()['n'],1)
