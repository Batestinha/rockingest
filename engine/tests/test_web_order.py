"""Isolated database checks for native-reviewed, evidence-preserving reorder."""
import json
import unittest
from unittest.mock import patch

from dbos import DBOS
from psycopg.types.json import Jsonb

from rockingest_engine import blobs, semantics, web_documents, web_order, workflows
from rockingest_engine.db import APP, add_unit, canonical, connect, database_url, migrate, schedule_next, uid


class OrderRepairTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        DBOS(config={'name':APP,'system_database_url':database_url(),'application_version':'engine-v1',
                     'executor_id':'order-tests','sys_db_pool_size':4,'max_executor_threads':4})
        DBOS.listen_queues([]);DBOS.launch();migrate()
        for queue in ('control','capture','extract','delivery'):
            DBOS.register_queue(queue,worker_concurrency=1,global_concurrency=1)

    @classmethod
    def tearDownClass(cls):DBOS.destroy()

    def setUp(self):self.sources=[]

    def tearDown(self):
        with connect() as db:
            db.execute('UPDATE sources SET retired_at=now() WHERE id=ANY(%s::uuid[])',(self.sources,))

    def fixture(self,db, *, already_ordered=False):
        source_id,version_id,document_id=uid(),uid(),uid();self.sources.append(source_id)
        root='https://order-'+source_id+'.example.org/'
        db.execute("INSERT INTO sources(id,identity,kind,display_name,url) VALUES(%s,%s,'web','Order fixture',%s)",
                   (source_id,root,root))
        db.execute('''INSERT INTO versions(id,source_id,number,sha256,capture_closed,web_recipe)
            VALUES(%s,%s,1,%s,true,%s)''',(version_id,source_id,'a'*64,web_documents.RECIPE))
        capture=add_unit(db,version_id,'capture',root,{'url':root})
        original=blobs.put(b'<main>Original fixture capture</main>')
        db.execute("UPDATE units SET receipt='{}',completed_at=now() WHERE id=%s",(capture,))
        db.execute('''INSERT INTO pages(id,version_id,unit_id,number,url,title,text,blob,sha256)
            VALUES(%s,%s,%s,100,%s,'Original','Original fixture capture',%s,%s)''',
            (uid(),version_id,capture,root,original,original))
        groups=[{'key':'intro','role':'welcome','path':[],'url':root},
                {'key':'anchors','role':'general','path':[],'url':root+'anchors'},
                {'key':'photos','role':'gallery','path':[],'url':root+'anchors'},
                {'key':'access','role':'general','path':[],'url':root+'access'},
                {'key':'climbs','role':'climbing','path':['Coast'],'url':root+'coast'}]
        keys=['intro','anchors','photos','access','climbs'] if already_ordered else ['intro','anchors','access','climbs','photos']
        by_key={g['key']:g for g in groups}
        plan={'groups':[{k:by_key[key][k] for k in ('key','role','path')} for key in keys]}
        outline=[{'role':by_key[key]['role'],'path':by_key[key]['path'],'blocks':[key]} for key in keys]
        db.execute('''INSERT INTO review_documents(id,version_id,language,recipe,revision,outline,coverage,complete)
            VALUES(%s,%s,'en',%s,'old',%s,%s,true)''',(document_id,version_id,web_documents.RECIPE,
                Jsonb(outline),Jsonb({'expectedBlocks':keys,'complete':True,'pages':5})))
        accepted=add_unit(db,version_id,'verify_web_outline','old',{'language':'en','groups':groups,
            'planBlob':blobs.put(canonical(plan))})
        db.execute('UPDATE units SET receipt=%s,completed_at=now() WHERE id=%s',
            (Jsonb({'outlineRecipe':'geographic-outline-v2','assessment':{'accepted':True,'issues':[]}}),accepted))
        for number,key in enumerate(keys,1):
            unit=add_unit(db,version_id,'render_document',key,{})
            page=uid();sha=blobs.put(key.encode())
            db.execute("UPDATE units SET receipt='{}',completed_at=now() WHERE id=%s",(unit,))
            evidence={'manifestSha256':sha,'sourceBlocks':[{'id':key}], 'imageRegions':[]}
            db.execute('''INSERT INTO pages(id,version_id,unit_id,number,title,text,blob,sha256,image_blob,
                web_evidence,interpretation_recipe) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)''',
                (page,version_id,unit,number,key,key,sha,sha,sha,Jsonb(evidence),semantics.RECIPE))
            db.execute('''INSERT INTO review_document_pages(document_id,page_id,ordinal,section,source_blocks)
                VALUES(%s,%s,%s,%s,%s)''',(document_id,page,number,Jsonb({**outline[number-1],'order':[number]}),Jsonb([key])))
        first=db.execute('SELECT * FROM pages WHERE version_id=%s AND number=1',(version_id,)).fetchone()
        fact=uid();decision=uid()
        db.execute('''INSERT INTO facts(id,version_id,page_id,unit_id,subject_key,subject_kind,subject_name,
            field,value,citation,fact_sha256,evidence_sha256,ready) VALUES(%s,%s,%s,%s,%s,'area','Intro',
            'name','"Intro"','{}',%s,%s,true)''',(fact,version_id,first['id'],first['unit_id'],uid(),'a'*64,'b'*64))
        db.execute('''INSERT INTO decisions(id,request_id,fact_id,actor_id,decision,fact_sha256,evidence_sha256,value)
            VALUES(%s,%s,%s,%s,'approved',%s,%s,'"Intro"')''',
            (decision,uid(),fact,'11f039ef-2578-436c-8794-9ce3ce8d2657','a'*64,'b'*64))
        pending=add_unit(db,version_id,'extract','pending',{'pageId':str(first['id']),'recipe':semantics.RECIPE})
        return {'source':source_id,'version':version_id,'document':document_id,'plan':plan,
                'groups':groups,'accepted':accepted,'pending':pending,'original':original}

    def protected(self,db,f):
        return {'pages':db.execute('SELECT * FROM pages WHERE version_id=%s ORDER BY id',(f['version'],)).fetchall(),
                'facts':db.execute('SELECT * FROM facts WHERE version_id=%s ORDER BY id',(f['version'],)).fetchall(),
                'decisions':db.execute('SELECT d.* FROM decisions d JOIN facts f ON f.id=d.fact_id WHERE f.version_id=%s',(f['version'],)).fetchall(),
                'verification':db.execute('SELECT * FROM units WHERE id=%s',(f['accepted'],)).fetchone()}

    def test_rejected_order_uses_native_correction_and_independent_review_before_applying(self):
        with connect() as db:
            f=self.fixture(db);before=self.protected(db,f)
            self.assertFalse(web_order.ensure(db,f['version']))
            schedule_next(db,f['version'])
            verifier=db.execute("SELECT * FROM units WHERE version_id=%s AND input ? 'orderingRepair'",(f['version'],)).fetchone()
            self.assertEqual(verifier['kind'],'verify_web_outline');self.assertIsNotNone(verifier['workflow_id'])
            self.assertIsNone(db.execute('SELECT workflow_id FROM units WHERE id=%s',(f['pending'],)).fetchone()['workflow_id'])
            self.assertEqual(db.execute('SELECT revision FROM review_documents WHERE id=%s',(f['document'],)).fetchone()['revision'],'old')
            with patch('rockingest_engine.provider.invoke',return_value={
                'output':{'accepted':False,'issues':['Check the source caption for g3.']},'provider':{'fixture':True}}) as reviewer:
                rejected=web_documents.perform_outline(db,verifier)
                self.assertEqual(reviewer.call_args.args[0],'topo_verification')
            web_documents.commit_plan(db,verifier,rejected)
            db.execute('UPDATE units SET receipt=%s WHERE id=%s',(Jsonb(rejected),verifier['id']))
            self.assertFalse(web_order.ensure(db,f['version']))
            repair=db.execute("SELECT * FROM units WHERE version_id=%s AND kind='outline_web'",(f['version'],)).fetchone()
            self.assertEqual(repair['input']['orderingBeforeBlob'],verifier['input']['orderingBeforeBlob'])
            corrected,_=web_documents.order_outline(f['plan'],f['groups'])
            refs={g['key']:'g'+str(n) for n,g in enumerate(f['groups'],1)}
            response={'groups':[{**g,'key':refs[g['key']]} for g in corrected['groups']]}
            with patch('rockingest_engine.provider.invoke',return_value={'output':response,'provider':{'fixture':True}}) as corrector:
                result=web_documents.perform_outline(db,repair)
                self.assertEqual(corrector.call_args.args[0],'fact_correction')
            web_documents.commit_plan(db,repair,result)
            db.execute('UPDATE units SET receipt=%s WHERE id=%s',(Jsonb(result),repair['id']))
            self.assertFalse(web_order.ensure(db,f['version']))
            accepted=db.execute("SELECT * FROM units WHERE version_id=%s AND kind='verify_web_outline' ORDER BY ordinal DESC LIMIT 1",(f['version'],)).fetchone()
            with patch('rockingest_engine.provider.invoke',return_value={
                'output':{'accepted':True,'issues':[]},'provider':{'fixture':True}}) as reviewer:
                result=web_documents.perform_outline(db,accepted)
                reviewer.assert_called_once()
            db.execute('UPDATE units SET receipt=%s WHERE id=%s',(Jsonb(result),accepted['id']))
            self.assertTrue(web_order.ensure(db,f['version']))
            self.assertFalse(web_order.pending(db,f['version']))
            self.assertTrue(web_order.ensure(db,f['version']))
            doc=db.execute('SELECT * FROM review_documents WHERE id=%s',(f['document'],)).fetchone()
            self.assertNotEqual(doc['revision'],'old')
            self.assertEqual(doc['coverage']['orderingVerifiedBy'],str(accepted['id']))
            old=json.loads(blobs.read(doc['coverage']['orderingBeforeBlob']))
            self.assertEqual(old['revision'],'old');self.assertEqual([p['ordinal'] for p in old['pages']],[1,2,3,4,5])
            pages=db.execute('SELECT source_blocks FROM review_document_pages WHERE document_id=%s ORDER BY ordinal',(f['document'],)).fetchall()
            self.assertEqual([p['source_blocks'][0] for p in pages],['intro','anchors','photos','access','climbs'])
            self.assertEqual(self.protected(db,f),before,'No citation, image, approval, fact, or original receipt may change')
            self.assertEqual(db.execute("SELECT count(*) n FROM audit WHERE action='guidebook.order_repaired' AND resource_id=%s",(f['document'],)).fetchone()['n'],1)
            schedule_next(db,f['version'])
            self.assertIsNotNone(db.execute('SELECT workflow_id FROM units WHERE id=%s',(f['pending'],)).fetchone()['workflow_id'])

    def test_unchanged_order_has_no_manufactured_ai_receipt(self):
        with connect() as db:
            f=self.fixture(db,already_ordered=True);before=self.protected(db,f)
            with patch('rockingest_engine.provider.invoke',side_effect=AssertionError('No artificial review')):
                self.assertTrue(web_order.ensure(db,f['version']))
            self.assertEqual(self.protected(db,f),before)
            self.assertFalse(db.execute("SELECT 1 FROM units WHERE version_id=%s AND input ? 'orderingRepair'",(f['version'],)).fetchone())
            doc=db.execute('SELECT revision,coverage FROM review_documents WHERE id=%s',(f['document'],)).fetchone()
            self.assertEqual(doc['revision'],'old');self.assertNotIn('orderingVerifiedBy',doc['coverage'])

    def test_identical_original_bytes_cannot_reactivate_obsolete_guidebook(self):
        from rockingest_engine.versions import previous_identical
        with connect() as db:
            f=self.fixture(db,already_ordered=True)
            db.execute('UPDATE versions SET complete_at=now() WHERE id=%s',(f['version'],))
            current=db.execute('SELECT * FROM versions WHERE id=%s',(f['version'],)).fetchone()
            current={**current,'number':2}
            self.assertIsNone(previous_identical(db,current))
            self.assertTrue(web_order.ensure(db,f['version']))
            self.assertEqual(str(previous_identical(db,current)['id']),f['version'])
            db.execute("UPDATE versions SET web_recipe='website-guidebook-v2' WHERE id=%s",(f['version'],))
            self.assertIsNone(previous_identical(db,current))

    def test_unmovable_content_or_missing_proof_reconstructs_forward_without_human_retry(self):
        for failure in ('mixed_page','missing_proof','changed_meaning'):
            with self.subTest(failure=failure),connect() as db:
                f=self.fixture(db)
                if failure=='missing_proof':
                    db.execute("UPDATE units SET receipt='{}' WHERE id=%s",(f['accepted'],))
                elif failure=='mixed_page':
                    first=db.execute('SELECT * FROM review_document_pages WHERE document_id=%s AND ordinal=1',(f['document'],)).fetchone()
                    db.execute('UPDATE review_document_pages SET source_blocks=%s WHERE page_id=%s',(Jsonb(['intro','access']),first['page_id']))
                    db.execute('UPDATE pages SET web_evidence=%s WHERE id=%s',
                        (Jsonb({'sourceBlocks':[{'id':'intro'},{'id':'access'}]}),first['page_id']))
                else:
                    self.assertFalse(web_order.ensure(db,f['version']))
                    unit=db.execute("SELECT * FROM units WHERE version_id=%s AND input ? 'orderingRepair'",(f['version'],)).fetchone()
                    changed=json.loads(blobs.read(unit['input']['planBlob']));changed['groups'][-1]['path']=['New geography']
                    db.execute('UPDATE units SET input=%s,receipt=%s WHERE id=%s',
                        (Jsonb({**unit['input'],'planBlob':blobs.put(canonical(changed))}),
                         Jsonb({'assessment':{'accepted':True,'issues':[]}}),unit['id']))
                before=self.protected(db,f)
                schedule_next(db,f['version'])
                current=db.execute('SELECT * FROM versions WHERE source_id=%s AND current',(f['source'],)).fetchone()
                self.assertNotEqual(str(current['id']),f['version']);self.assertEqual(current['number'],2)
                self.assertEqual(self.protected(db,f),before)
                self.assertTrue(db.execute("SELECT 1 FROM units WHERE version_id=%s AND input->>'reuseBlob'=%s AND workflow_id IS NOT NULL",(current['id'],f['original'])).fetchone())
                self.assertFalse(db.execute('SELECT 1 FROM units WHERE version_id=%s AND receipt IS NULL',(f['version'],)).fetchone())
                from rockingest_engine.views import page_status_rows
                self.assertFalse(any(p['extracted'] or p['checked'] for p in page_status_rows(db,f['version'])),
                                 'Superseded technical jobs are not historical AI extraction or verification')
                web_documents.upgrade(db,f['source'],rebuild_version=f['version'])
                self.assertEqual(db.execute('SELECT count(*) n FROM versions WHERE source_id=%s',(f['source'],)).fetchone()['n'],2)
