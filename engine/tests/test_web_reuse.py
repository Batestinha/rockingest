import io
import json
import unittest
from unittest.mock import patch

from PIL import Image
from dbos import DBOS
from psycopg.types.json import Jsonb

from rockingest_engine import blobs, web_documents, web_inventory, web_reuse, workflows
from rockingest_engine.db import APP, add_unit, canonical, connect, database_url, migrate, uid


class ForwardReuseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        DBOS(config={'name':APP,'system_database_url':database_url(),'application_version':'engine-v1',
                     'executor_id':'reuse-tests','sys_db_pool_size':4,'max_executor_threads':4})
        DBOS.listen_queues([]);DBOS.launch();migrate()
        for queue in ('control','capture','extract','delivery'):
            DBOS.register_queue(queue,worker_concurrency=1,global_concurrency=1)

    @classmethod
    def tearDownClass(cls):DBOS.destroy()

    def setUp(self):self.sources=[]

    def tearDown(self):
        with connect() as db:db.execute('UPDATE sources SET retired_at=now() WHERE id=ANY(%s::uuid[])',(self.sources,))

    def fixture(self,db):
        source=uid();self.sources.append(source);root='https://reuse-'+source+'.example.org/'
        db.execute("INSERT INTO sources(id,identity,kind,display_name,url) VALUES(%s,%s,'web','Reuse fixture',%s)",(source,root,root))
        markup=b'<main><h1>Welcome</h1><h2>Anchor history</h2><img src="photo.png"><p>Historical photo</p></main>'
        original=blobs.put(markup)
        inventory=web_inventory.inventory(markup,root,original_sha=original)
        inventory_sha=blobs.put(canonical(inventory));versions=[];captures=[];assets=[]
        for number in (1,2,3):
            version=uid();capture=uid();versions.append(version);captures.append(capture)
            db.execute('INSERT INTO versions(id,source_id,number,current,web_recipe) VALUES(%s,%s,%s,%s,%s)',
                       (version,source,number,number==3,web_documents.RECIPE))
            unit=add_unit(db,version,'capture',root,{'url':root,**({'reuseBlob':original} if number==3 else {})})
            db.execute('''INSERT INTO pages(id,version_id,unit_id,number,url,title,text,blob,sha256)
                VALUES(%s,%s,%s,1,%s,'Welcome','Welcome',%s,%s)''',(capture,version,unit,root,original,original))
            db.execute('''INSERT INTO captured_documents(id,version_id,language,inventory_blob,coverage,metadata)
                VALUES(%s,%s,'en',%s,'{}',%s)''',(capture,version,inventory_sha,Jsonb({'url':root,'title':'Welcome'})))
            if number<3:
                image=io.BytesIO();Image.new('RGB',(300,400),'red' if number==1 else 'green').save(image,format='PNG');sha=blobs.put(image.getvalue())
                image_unit=add_unit(db,version,'asset',root+'photo.png',{'url':root+'photo.png'})
                asset=uid();assets.append(asset)
                db.execute('''INSERT INTO pages(id,version_id,unit_id,number,url,title,text,blob,sha256,image_blob,width,height,geometry)
                    VALUES(%s,%s,%s,2,%s,'Photo','',%s,%s,%s,300,400,'{}')''',(asset,version,image_unit,root+'photo.png',sha,sha,sha))
        pending=add_unit(db,versions[-1],'asset',root+'photo.png',{'url':root+'photo.png','referrer':root,'componentOnly':True})
        return {'source':source,'root':root,'versions':versions,'captures':captures,'assets':assets,'pending':pending,
                'inventory':inventory,'inventorySha':inventory_sha}

    def accepted(self,db,f):
        plan={'groups':[{'role':'welcome','path':[],'blocks':['1']},{'role':'general','path':[],'blocks':['2']},
                        {'role':'gallery','path':['Old geographic placement'],'blocks':['3','4']}]}
        unit=add_unit(db,f['versions'][1],'verify_web_plan','accepted',{
            'captureId':f['captures'][1],'planBlob':blobs.put(canonical(plan))})
        # Early native receipts did not carry organizationPolicy. They remain
        # useful drafts, without being accepted as a current-policy review.
        receipt={'assessment':{'accepted':True,'issues':[]},'evidenceRecipe':web_documents.PLANNING_EVIDENCE,
                 'provider':{'fixture':True}}
        db.execute('UPDATE units SET receipt=%s WHERE id=%s',(Jsonb(receipt),unit))
        # This represents the independently accepted native correction, which
        # must survive remapping to the next version's capture identifiers.
        corrected={'groups':[{'key':f['captures'][1]+':'+str(i),'role':g['role'],'path':[]} for i,g in enumerate(plan['groups'])]}
        outline=add_unit(db,f['versions'][1],'verify_web_outline','corrected',{'language':'en','planBlob':blobs.put(canonical(corrected))})
        db.execute('UPDATE units SET receipt=%s WHERE id=%s',(Jsonb(receipt),outline))
        return plan,unit,outline

    def test_pending_asset_uses_latest_matching_snapshot_without_network_or_input_rewrite(self):
        with connect() as db:
            f=self.fixture(db);unit=db.execute('SELECT * FROM units WHERE id=%s',(f['pending'],)).fetchone()
            source=db.execute('SELECT * FROM sources WHERE id=%s',(f['source'],)).fetchone()
            version=db.execute('SELECT * FROM versions WHERE id=%s',(f['versions'][-1],)).fetchone()
        with patch('rockingest_engine.capture.fetch',side_effect=AssertionError('No redownload')), \
             patch('rockingest_engine.capture.render_page',side_effect=AssertionError('No rerender')):
            result=workflows.perform(unit,source,version)
        self.assertEqual(result['reusedPageId'],f['assets'][1])
        with connect() as db:
            self.assertEqual(db.execute('SELECT * FROM units WHERE id=%s',(f['pending'],)).fetchone(),unit)
            newest=db.execute('SELECT blob,image_blob FROM pages WHERE id=%s',(f['assets'][1],)).fetchone()
            self.assertEqual({k:result[k] for k in newest},newest)
            # An interrupted immediate ancestor can lack the asset; fall back
            # only to an older version with the same captured inventory.
            db.execute('DELETE FROM pages WHERE id=%s',(f['assets'][1],))
            self.assertEqual(str(web_reuse.saved_asset(db,version['id'],unit['input'])['id']),f['assets'][0])

    def test_changed_or_fresh_capture_cannot_reuse_historical_image_bytes(self):
        with connect() as db:
            f=self.fixture(db);asset={'url':f['root']+'photo.png','referrer':f['root']};version=f['versions'][-1]
            self.assertIsNotNone(web_reuse.saved_asset(db,version,asset))
            db.execute("UPDATE units SET input=input-'reuseBlob' WHERE version_id=%s AND kind='capture'",(version,))
            self.assertIsNone(web_reuse.saved_asset(db,version,asset))
            db.execute("UPDATE units SET input=input||'{\"reuseBlob\":\"fixture\"}' WHERE version_id=%s AND kind='capture'",(version,))
            db.execute('UPDATE captured_documents SET inventory_blob=%s WHERE id=%s',('f'*64,f['captures'][-1]))
            self.assertIsNone(web_reuse.saved_asset(db,version,asset))
            # Matching URLs/inventory belonging to another source confer no reuse.
            unrelated=uid();self.sources.append(unrelated)
            db.execute("INSERT INTO sources(id,identity,kind,display_name,url) VALUES(%s,%s,'web','Other',%s)",(unrelated,uid(),f['root']))
            db.execute('UPDATE captured_documents SET inventory_blob=%s WHERE id=%s',(f['inventorySha'],f['captures'][-1]))
            db.execute('UPDATE versions SET source_id=%s WHERE id=%s',(unrelated,version))
            self.assertIsNone(web_reuse.saved_asset(db,version,asset))

    def test_actual_native_drafts_require_fresh_independent_review_and_preserve_corrections(self):
        with connect() as db:
            f=self.fixture(db);plan,prior_plan,prior_outline=self.accepted(db,f)
            current=db.execute('SELECT * FROM captured_documents WHERE id=%s',(f['captures'][-1],)).fetchone()
            old=db.execute('SELECT * FROM units WHERE id=ANY(%s::uuid[]) ORDER BY id',([prior_plan,prior_outline],)).fetchall()
            web_documents.prepare_plans(db,f['versions'][-1],[current]);web_documents.prepare_plans(db,f['versions'][-1],[current])
            units=db.execute("SELECT * FROM units WHERE version_id=%s AND kind IN ('plan_web','verify_web_plan')",(f['versions'][-1],)).fetchall()
            self.assertEqual(len(units),1);review=units[0]
            self.assertEqual(review['kind'],'verify_web_plan');self.assertIsNone(review['receipt'])
            self.assertEqual(review['input']['reusedDraftFromUnit'],prior_plan)
            # The current asset is prepared by its normal reuse handler.
            asset=db.execute('SELECT * FROM units WHERE id=%s',(f['pending'],)).fetchone()
            saved=web_reuse.saved_asset(db,f['versions'][-1],asset['input'])
            db.execute('''INSERT INTO pages(id,version_id,unit_id,number,url,title,text,blob,sha256,image_blob,width,height,geometry)
                VALUES(%s,%s,%s,2,%s,'Photo','',%s,%s,%s,300,400,'{}')''',
                (uid(),f['versions'][-1],asset['id'],saved['url'],saved['blob'],saved['sha256'],saved['image_blob']))
            with patch('rockingest_engine.provider.invoke',return_value={'output':{'accepted':True,'issues':[]},'provider':{'fixture':True}}) as reviewer:
                result=web_documents.perform_plan(db,review)
                self.assertEqual(reviewer.call_args.args[0],'topo_verification')
                self.assertTrue(reviewer.call_args.kwargs['image_blobs'])
            self.assertTrue(result['assessment']['accepted'])
            by_key={b['key']:b for b in f['inventory']['blocks']}
            groups=[{**g,'key':f['captures'][-1]+':'+str(i),'url':f['root'],
                     'blocks':[by_key[k] for k in g['blocks']]} for i,g in enumerate(plan['groups'])]
            draft=web_reuse.outline_draft(db,f['versions'][-1],'en',groups)
            self.assertEqual(draft['reusedDraftFromUnit'],prior_outline)
            self.assertEqual((draft['reusedDraftGroups'],draft['newDraftGroups']),(3,0))
            mapped=json.loads(blobs.read(draft['planBlob']))
            self.assertEqual([g['key'] for g in mapped['groups']],[g['key'] for g in groups])
            self.assertEqual(mapped['groups'][-1]['path'],[],'Do not discard the native correction')
            self.assertNotIn('assessment',draft)
            self.assertEqual(db.execute('SELECT * FROM units WHERE id=ANY(%s::uuid[]) ORDER BY id',([prior_plan,prior_outline],)).fetchall(),old)
            # Repartitioned or changed source blocks cannot inherit the old binding.
            groups[-1]['blocks']=groups[-1]['blocks'][:1]
            partial=web_reuse.outline_draft(db,f['versions'][-1],'en',groups)
            self.assertEqual((partial['reusedDraftGroups'],partial['newDraftGroups']),(2,1))
            self.assertEqual(json.loads(blobs.read(partial['planBlob']))['groups'][-1]['path'],['Old geographic placement'])
            db.execute('UPDATE captured_documents SET inventory_blob=%s WHERE id=%s',('f'*64,current['id']))
            current['inventory_blob']='f'*64
            self.assertIsNone(web_reuse.plan_draft(db,current))
            self.assertIsNone(web_reuse.outline_draft(db,f['versions'][-1],'en',groups))
