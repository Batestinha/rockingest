"""Language choice is capture policy, never another paid interpretation pass."""
import json
import unittest
from unittest.mock import patch

from psycopg.types.json import Jsonb

from rockingest_engine import blobs, interpretation_evidence as evidence, interpretation_views, views, web_documents, web_languages
from rockingest_engine.db import add_unit, canonical, connect, uid
from test_engine import PersistenceTests as DatabaseFixture


def translations():
    alternates=[{'url':'https://example.org/en/boulder','language':'en-gb'},
                {'url':'https://example.org/boulder','language':'pt-pt'},
                {'url':'https://example.org/','language':'x-default'}]
    return [dict(id=uid(),language=lang,metadata={'url':url,'alternates':alternates})
            for lang,url in [('en','https://example.org/en/boulder'),('pt','https://example.org/boulder')]]


class SelectionTests(unittest.TestCase):
    def test_portuguese_wins_independent_of_capture_order(self):
        en,pt=translations()
        self.assertEqual(web_languages.choose([en,pt]),{en['id']:pt['id']})
        self.assertEqual(web_languages.choose([pt,en]),{en['id']:pt['id']})

    def test_no_counterpart_or_only_similar_path_is_not_a_duplicate(self):
        en,pt=translations()
        self.assertEqual(web_languages.choose([en]),{})
        pt['metadata']['alternates']=[]
        self.assertEqual(web_languages.choose([en,pt]),{})
        en['metadata']['alternates']=[]
        self.assertEqual(web_languages.choose([en,pt]),{})

    def test_x_default_and_language_mismatch_do_not_merge_unrelated_articles(self):
        en,pt=translations()
        pt['metadata']['url']='https://example.org/'
        self.assertEqual(web_languages.choose([en,pt]),{})
        en,pt=translations();pt['language']='fr'
        self.assertEqual(web_languages.choose([en,pt]),{})

    def test_portuguese_regional_tag_and_trailing_slash(self):
        en,pt=translations();pt['language']='pt-PT';pt['metadata']['url']+='/'
        self.assertEqual(web_languages.choose([en,pt]),{en['id']:pt['id']})


class LanguagePersistenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls): DatabaseFixture.setUpClass.__func__(cls)
    @classmethod
    def tearDownClass(cls): DatabaseFixture.tearDownClass.__func__(cls)

    def fixture(self,db,old=False):
        source,version=uid(),uid();sha=blobs.put(b'original fixture');captures=translations()
        db.execute("INSERT INTO sources(id,identity,kind,display_name,url) VALUES(%s,%s,'web','Language fixture','https://example.org/')",(source,source))
        db.execute('''INSERT INTO versions(id,source_id,number,sha256,original_blob,capture_closed,web_recipe)
            VALUES(%s,%s,1,%s,%s,true,%s)''',(version,source,sha,sha,web_documents.RECIPE))
        image=uid();asset=add_unit(db,version,'asset','https://example.org/map.jpg',{'url':'https://example.org/map.jpg'})
        db.execute("UPDATE units SET receipt='{}' WHERE id=%s",(asset,))
        db.execute('''INSERT INTO pages(id,version_id,unit_id,number,title,text,blob,sha256,image_blob,width,height)
            VALUES(%s,%s,%s,100,'Shared image','',%s,%s,%s,600,400)''',(image,version,asset,sha,sha,sha))
        for number,capture in enumerate(captures,1):
            url=capture['metadata']['url'];lang=capture['language'];text='Boulder A. Climb 1.' if lang=='en' else 'Bloco A. Problema 1.'
            html=blobs.put(('<main><p>'+text+'</p><img src="https://example.org/map.jpg"></main>').encode())
            inventory=blobs.put(canonical({'url':url,'assembledHtmlSha256':html}))
            work=add_unit(db,version,'capture',url,{'url':url});db.execute("UPDATE units SET receipt='{}' WHERE id=%s",(work,))
            db.execute('''INSERT INTO pages(id,version_id,unit_id,number,title,text,blob,sha256,url)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)''',(capture['id'],version,work,number,text,text,sha,sha,url))
            db.execute('''INSERT INTO captured_documents(id,version_id,language,inventory_blob,coverage,metadata)
                VALUES(%s,%s,%s,%s,%s,%s)''',(capture['id'],version,lang,inventory,
                Jsonb({'complete':True,'imagePlacements':1,'tableRows':0}),Jsonb(capture['metadata'])))
            blocks=[]
            for ordinal,kind in enumerate(('text','image')):
                key=uid();blocks.append(key)
                block={'kind':kind,'text':text if kind=='text' else '', 'html':'<p>'+text+'</p>' if kind=='text' else '<img>',
                       'ordinal':ordinal,'headings':[],'sourceUrl':url,'sourceSha256':sha,
                       'assets':['https://example.org/map.jpg'] if kind=='image' else [],'sourceLinks':[]}
                db.execute('INSERT INTO web_blocks(id,document_id,ordinal,block) VALUES(%s,%s,%s,%s)',(key,capture['id'],ordinal,Jsonb(block)))
            document,page=uid(),uid();capture.update(document=document,review=page,blocks=blocks)
            db.execute('''INSERT INTO review_documents(id,version_id,language,recipe,revision,outline,coverage,complete)
                VALUES(%s,%s,%s,%s,'fixture','[]',%s,true)''',(document,version,lang,web_documents.RECIPE,
                Jsonb({'expectedBlocks':blocks,'orderingRecipe':web_documents.OUTLINE_RECIPE})))
            work=add_unit(db,version,'render_document',lang,{'language':lang,'documentId':document})
            db.execute("UPDATE units SET receipt='{}' WHERE id=%s",(work,))
            db.execute('''INSERT INTO pages(id,version_id,unit_id,number,title,text,blob,sha256,image_blob)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)''',(page,version,work,number+10,text,text,sha,sha,sha))
            db.execute('''INSERT INTO review_document_pages(document_id,page_id,ordinal,section,source_blocks)
                VALUES(%s,%s,1,%s,%s)''',(document,page,Jsonb({'path':[],'role':'climbing'}),Jsonb(blocks)))
        row=db.execute('SELECT * FROM versions WHERE id=%s',(version,)).fetchone()
        if old:
            with patch.object(web_languages,'choose',return_value={}):evidence.prepare(db,row)
        else:evidence.prepare(db,row)
        # Arbitration receives PostgreSQL UUID objects, not API path strings.
        return source,row['id'],captures

    def test_new_inventory_extracts_only_portuguese_and_shared_image_once(self):
        with connect() as db, patch('rockingest_engine.provider.invoke',side_effect=AssertionError('Selection must not call AI')):
            _,version,captures=self.fixture(db)
            units=db.execute('SELECT * FROM interpretation_units WHERE version_id=%s',(version,)).fetchall()
            self.assertEqual(len(units),2)
            packets=[json.loads(blobs.read(u['evidence_blob'])) for u in units]
            self.assertEqual({p['language'] for p in packets},{'pt'})
            self.assertEqual(sum(p['sourceKey'].startswith('image:') for p in packets),1)
            self.assertEqual({p['pageId'] for packet in packets for p in packet['anchors'] if p['kind']=='text'},{captures[1]['id']})
            book=views.guidebook_projection(db,version,'en')
            self.assertEqual(book['language'],'pt')
            self.assertEqual([(e['language'],e['pages']) for e in book['editions']],[('pt',1)])
            self.assertEqual({str(p['id']) for p in interpretation_views.page_status(db,version)},{captures[1]['review']})

    def test_existing_work_is_excluded_without_rewriting_verified_images(self):
        from rockingest_engine import interpretation as engine
        with connect() as db, patch('rockingest_engine.provider.invoke',side_effect=AssertionError('Selection must not call AI')):
            _,version,captures=self.fixture(db,old=True)
            units=db.execute('SELECT * FROM interpretation_units WHERE version_id=%s',(version,)).fetchall()
            image=next(u for u in units if u['source_key'].startswith('image:'))
            english=next(u for u in units if json.loads(blobs.read(u['evidence_blob']))['language']=='en')
            work=engine.work(db,english,'understand',json.loads(blobs.read(english['evidence_blob'])))
            rev=uid();graph=blobs.put(b'{"retained":true}')
            db.execute('''INSERT INTO interpretation_revisions(id,interpretation_id,work_id,graph_blob,validation)
                VALUES(%s,%s,%s,%s,'[]')''',(rev,image['id'],work,graph))
            db.execute("UPDATE interpretation_units SET state='complete',revision_id=%s,completed_at=now() WHERE id=%s",(rev,image['id']))
            db.execute('''INSERT INTO interpretation_checks(interpretation_id,target,dependency_sha256,revision_id,work_id,status,evidence)
                VALUES(%s,'feature:line','fixture',%s,%s,'accepted','{}')''',(image['id'],rev,work))
            facts=[]
            for name in ('unreviewed','human-reviewed'):
                fact=uid();facts.append(fact)
                db.execute('''INSERT INTO facts(id,version_id,page_id,unit_id,subject_key,subject_kind,subject_name,
                    field,value,citation,fact_sha256,evidence_sha256,ready)
                    VALUES(%s,%s,%s,%s,%s,'boulder',%s,'name',%s,'{}',%s,'fixture',true)''',
                    (fact,version,captures[0]['id'],work,name,name,Jsonb(name),name))
                db.execute('''INSERT INTO interpretation_publications(interpretation_id,target,dependency_sha256,fact_id,revision_id)
                    VALUES(%s,%s,'fixture',%s,%s)''',(english['id'],name,fact,rev))
            db.execute('''INSERT INTO decisions(id,request_id,fact_id,actor_id,decision,fact_sha256,evidence_sha256,value)
                VALUES(%s,%s,%s,%s,'approved','fixture','fixture','"human-reviewed"')''',(uid(),uid(),facts[1],uid()))
            before=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(image['id'],)).fetchone()
            checks=db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s',(image['id'],)).fetchall()
            original_captures=db.execute('SELECT * FROM captured_documents WHERE version_id=%s ORDER BY id',(version,)).fetchall()
            selected,excluded=web_languages.inventory(db,version)
            self.assertTrue(web_languages.apply(db,version,selected,excluded))
            self.assertEqual(db.execute('SELECT * FROM interpretation_units WHERE id=%s',(image['id'],)).fetchone(),before)
            self.assertEqual(db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s',(image['id'],)).fetchall(),checks)
            self.assertEqual(db.execute('SELECT * FROM captured_documents WHERE version_id=%s ORDER BY id',(version,)).fetchall(),original_captures)
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s',(english['id'],)).fetchone()['state'],'excluded')
            self.assertEqual(db.execute('SELECT ready,superseded FROM facts WHERE id=%s',(facts[0],)).fetchone(),{'ready':False,'superseded':True})
            self.assertEqual(db.execute('SELECT ready,superseded FROM facts WHERE id=%s',(facts[1],)).fetchone(),{'ready':True,'superseded':False})
            self.assertIn('excludedByLanguageSelection',db.execute('SELECT receipt FROM units WHERE id=%s',(work,)).fetchone()['receipt'])
            status=interpretation_views.progress(db,version)
            self.assertEqual(status['units']['total'],2);self.assertEqual(status['units']['complete'],1)
            self.assertFalse(engine.completion(db,version),'Portuguese work is still required')
            self.assertTrue(web_languages.apply(db,version,selected,excluded))
            self.assertEqual(db.execute("SELECT count(*) n FROM audit WHERE resource_id=%s AND action='website.language_selected'",(version,)).fetchone()['n'],1)
            db.execute("UPDATE interpretation_units SET state='complete',revision_id=%s WHERE version_id=%s AND state='pending'",(rev,version))
            # This language-only fixture marks synthetic candidates complete;
            # publication/link qualification is exercised by interpretation tests.
            with patch('rockingest_engine.interpretation_reconcile.prepare',return_value=False), \
                 patch('rockingest_engine.interpretation_publish.pending',return_value=False), \
                 patch('rockingest_engine.source_links.pending',return_value=False):
                self.assertTrue(engine.completion(db,version),'Excluded English must not prevent completion')

    def test_pending_shared_images_use_portuguese_context_with_stable_ids(self):
        from rockingest_engine.source_retrieval import from_source
        with connect() as db:
            _,version,captures=self.fixture(db,old=True)
            before=db.execute("SELECT * FROM interpretation_units WHERE version_id=%s AND source_key LIKE 'image:%%'",(version,)).fetchone()
            selected,excluded=web_languages.inventory(db,version)
            web_languages.apply(db,version,selected,excluded)
            after=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(before['id'],)).fetchone()
            self.assertEqual(before['source_key'],after['source_key'])
            old=json.loads(blobs.read(before['evidence_blob']));new=json.loads(blobs.read(after['evidence_blob']))
            self.assertEqual(old['targets'],new['targets']);self.assertEqual(new['language'],'pt')
            new=from_source(db,version,new)
            self.assertEqual({a['pageId'] for a in new['anchors'] if a['kind']=='text'},{captures[1]['id']})
            self.assertEqual(after['page_ids'],[captures[1]['review']])

    def test_guidebook_plans_only_selected_captures(self):
        with connect() as db:
            _,version,captures=self.fixture(db)
            db.execute('DELETE FROM review_document_pages WHERE document_id=ANY(%s::uuid[])',([c['document'] for c in captures],))
            db.execute('DELETE FROM review_documents WHERE version_id=%s',(version,))
            with patch.object(web_documents,'prepare_plans') as plan:
                self.assertFalse(web_documents.prepare(db,version))
            self.assertEqual([str(c['id']) for c in plan.call_args.args[2]],[captures[1]['id']])

    def test_fresh_selected_guidebook_advances_to_v2_without_legacy_page_jobs(self):
        with connect() as db:
            _,version,_=self.fixture(db)
            with patch('rockingest_engine.interpretation.enabled',return_value=True), \
                 patch('rockingest_engine.workflows.interpret_page',side_effect=AssertionError('V2 owns interpretation')):
                self.assertTrue(web_documents.prepare(db,version))
            self.assertFalse(db.execute("SELECT 1 FROM units WHERE version_id=%s AND kind IN ('extract','correct','verify')",(version,)).fetchone())

    def test_active_native_attempt_drains_before_policy_is_applied(self):
        from rockingest_engine import interpretation as engine
        with connect() as db:
            _,version,_=self.fixture(db,old=True)
            row=db.execute("SELECT * FROM interpretation_units WHERE version_id=%s ORDER BY ordinal LIMIT 1",(version,)).fetchone()
            work=engine.work(db,row,'understand',json.loads(blobs.read(row['evidence_blob'])))
            attempt=uid()
            db.execute('''INSERT INTO agent_attempts(id,unit_id,attempt,task,connection_id,provider,model,settings_revision,
                reasoning_settings,prompt_sha256,state) VALUES(%s,%s,0,'fixture',%s,'fixture','fixture',1,'{}','fixture','running')''',
                (attempt,work,uid()))
            captures,excluded=web_languages.inventory(db,version)
            self.assertFalse(web_languages.apply(db,version,captures,excluded))
            self.assertEqual(db.execute("SELECT count(*) n FROM interpretation_units WHERE version_id=%s AND state='excluded'",(version,)).fetchone()['n'],0)
            db.execute("UPDATE agent_attempts SET state='complete',finished_at=now() WHERE id=%s",(attempt,))
            self.assertTrue(web_languages.apply(db,version,captures,excluded))

