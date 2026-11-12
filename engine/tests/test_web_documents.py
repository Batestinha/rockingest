import io
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image

from rockingest_engine import blobs, web_inventory, web_documents
from climbing_web_capture.visual_evidence import render_pages
from dbos import DBOS
from psycopg.types.json import Jsonb
from rockingest_engine import intake, workflows, views, semantics
from rockingest_engine.db import APP, connect, database_url, migrate, uid, canonical, add_unit, schedule_next


class InventoryTests(unittest.TestCase):
    def test_srcset_preserves_commas_in_complete_cdn_urls(self):
        from rockingest_engine.web_images import source_candidates
        low='https://static.wixstatic.com/media/map.jpg/v1/fit/w_1440,h_811,q_90,enc_avif,quality_auto/map.jpg'
        high='https://static.wixstatic.com/media/map.jpg/v1/fit/w_1806,h_1017,q_90,enc_avif,quality_auto/map.jpg'
        srcset=f'{low} 1x, {high} 2x,{high} 3x'
        self.assertEqual([c[2] for c in source_candidates(srcset,'https://example.org/en/boulder')],[low,high,high])
        markup=f'<picture><source srcset="{srcset}"><img src="{low}"></picture>'.encode()
        result=web_inventory.inventory(markup,'https://example.org/en/boulder',original_sha='a'*64)
        self.assertEqual(result['assets'],[high])
        self.assertIn('src="'+high+'"',result['blocks'][0]['html'])
        # A descriptorless URL and a data URL cannot turn their comma-separated
        # suffixes into invented relative image references.
        self.assertEqual([c[2] for c in source_candidates('/plain.jpg, /wide.jpg 2x','https://example.org/')],
                         ['https://example.org/plain.jpg','https://example.org/wide.jpg'])
        self.assertEqual(source_candidates('data:image/png;base64,AAAA 1x, /bad.jpg calc(2, 3)x',
                                          'https://example.org/'),[])

    def test_declared_full_image_replaces_blurred_preview_with_provenance(self):
        source=b'''<main><h1>Area map</h1><wow-image data-image-info='{"imageData":{"uri":"map~mv2.jpg","width":5450,"height":3106}}'>
        <picture><img src="https://static.wixstatic.com/media/map~mv2.jpg/v1/fill/w_147,h_84,blur_2/map.jpg" alt="Area"></picture>
        </wow-image><p>Access from the north.</p></main>'''
        result=web_inventory.inventory(source,'https://example.org/',original_sha='a'*64)
        original='https://static.wixstatic.com/media/map~mv2.jpg'
        self.assertEqual(result['assets'],[original])
        self.assertEqual(result['coverage']['imagePlacements'],1)
        self.assertIn('src="'+original+'"',result['blocks'][1]['html'])
        selection=result['imageSelections'][0]
        self.assertEqual(selection['width'],5450)
        self.assertIn('blur_2',selection['original'])
        self.assertEqual(selection['kind'],'declared_original')
        self.assertEqual(result['blocks'][1]['sourceSha256'],'a'*64)

    def test_responsive_images_use_declared_rendition_without_inventing_media_urls(self):
        source=b'''<main><picture><source srcset="/map-800.jpg 800w, /map-2400.jpg 2400w"><img src="/preview.jpg"></picture>
        <img src="/small.jpg" data-src="/lazy.jpg" data-srcset="/normal.jpg 1x, /large.jpg 2x">
        <wow-image data-image-info='{"imageData":{"uri":"unrelated.jpg"}}'><img src="https://static.wixstatic.com/media/other.jpg/v1/preview.jpg"></wow-image>
        <img src="/plain.jpg"></main>'''
        result=web_inventory.inventory(source,'https://example.org/',original_sha='a'*64)
        self.assertEqual(result['assets'],['https://example.org/map-2400.jpg','https://example.org/large.jpg',
            'https://static.wixstatic.com/media/other.jpg/v1/preview.jpg','https://example.org/plain.jpg'])

    def test_inventory_upgrade_reuses_complete_table_snapshots_without_recrawling(self):
        original=blobs.put(b'<main><table><tr><td>First</td></tr></table><button>Next</button></main>')
        assembled=blobs.put(b'<main><table><tr><td>First</td></tr><tr data-capture-state-sha="abc" data-capture-row="1"><td>Second</td></tr></table></main>')
        prior=web_inventory.inventory(blobs.read(assembled),'https://example.org/',original_sha=original,
            browser={'required':True,'complete':True,'tables':[{'rows':2,'pages':2}],'states':[],'datasets':[]})
        prior.update(assembledHtmlSha256=assembled,browserPdfChoices=['https://example.org/opaque'])
        inventory_sha=blobs.put(canonical(prior))
        with patch('rockingest_engine.browser_capture.capture_document',side_effect=AssertionError('Must reuse saved pagination')), \
             patch('rockingest_engine.capture.fetch',side_effect=AssertionError('Must not crawl')):
            result=web_documents.capture_page({'url':'https://example.org/','blob':original},prior_inventory=inventory_sha)
        self.assertEqual(result['inventory']['coverage']['tableRows'],2)
        self.assertEqual(result['inventory']['blocks'][1]['stateSha256'],'abc')
        self.assertEqual(result['reusedInventoryBlob'],inventory_sha)
        self.assertIn('https://example.org/opaque',[p['url'] for p in result['pdfs']])
        self.assertEqual(blobs.read(original),b'<main><table><tr><td>First</td></tr></table><button>Next</button></main>')

    def test_hidden_gallery_and_table_columns_survive(self):
        source=b'''<html lang="pt"><body><main><h1>Welcome</h1><h2>Moedinhas</h2>
        <div><img src="/a.png"><div aria-hidden="true"><img src="/b.png"></div></div>
        <table><thead><tr><th>#</th><th>Route</th><th>Hazard</th></tr></thead><tbody>
        <tr><td>1</td><td>Unknown</td><td>Loose rock</td></tr>
        <tr><td>1</td><td>Unknown</td><td>Loose rock</td></tr></tbody></table>
        <p>History and access.</p></main><nav>Menu</nav></body></html>'''
        result=web_inventory.inventory(source,'https://example.org/',original_sha='a'*64)
        self.assertEqual(result['language'],'pt')
        self.assertEqual(result['coverage']['imagePlacements'],2)
        self.assertEqual(result['coverage']['tableRows'],2)
        self.assertEqual(len([b for b in result['blocks'] if b['kind']=='row']),2,
                         'Identical-looking entries are not evidence of duplicate identities')
        self.assertIn('Loose rock',' '.join(b['text'] for b in result['blocks']))
        self.assertIn('History and access.',' '.join(b['text'] for b in result['blocks']))
        self.assertNotIn('Menu',' '.join(b['text'] for b in result['blocks']))

    def test_plan_cannot_drop_or_duplicate_content(self):
        content=web_inventory.inventory(b'<h1>Welcome</h1><p>Access</p>','https://example.org/',original_sha='a'*64)
        self.assertTrue(web_documents.validate_plan({'groups':[{'role':'welcome','path':[],'blocks':['1']}]},content))
        self.assertTrue(web_documents.validate_plan({'groups':[{'role':'welcome','path':[],'blocks':['1','1','2']}]},content))
        # Whether a root page opens with an introduction is the independent check's judgement, not a fixed rule
        # (it contradicted the check for 52 rounds, 2026-11-12).
        self.assertEqual(web_documents.validate_plan({'groups':[{'role':'climbing','path':[],'blocks':['1','2']}]},content),[])
        self.assertEqual(web_documents.validate_plan({'groups':[{'role':'welcome','path':[],'blocks':['1','2']}]},content),[])

    def test_state_provenance_and_language_alternatives(self):
        source=b'<html lang="en"><head><link rel="alternate" hreflang="pt" href="/"/><link rel="next" href="?page=2"/></head><body><table><tr data-capture-state-sha="abc" data-capture-row="7"><td>8</td><td>Route</td></tr></table></body></html>'
        result=web_inventory.inventory(source,'https://example.org/en/',original_sha='a'*64)
        self.assertEqual(result['blocks'][0]['stateSha256'],'abc')
        self.assertEqual(result['blocks'][0]['stateRow'],7)
        self.assertEqual(result['nextLinks'],['https://example.org/en/?page=2'])
        self.assertEqual(result['alternates'][0]['url'],'https://example.org/')


class OutlineTests(unittest.TestCase):
    def test_introductory_illustrations_keep_native_roles_and_stay_with_their_source(self):
        groups=[{'key':'intro','role':'welcome','path':[],'url':'https://example.org/'},
                {'key':'history','role':'general','path':[],'url':'https://example.org/anchors'},
                {'key':'examples','role':'gallery','path':[],'url':'https://example.org/anchors'},
                {'key':'access','role':'general','path':[],'url':'https://example.org/access'},
                {'key':'climbs','role':'climbing','path':['Coast'],'url':'https://example.org/coast'},
                {'key':'photos','role':'gallery','path':['Coast'],'url':'https://example.org/coast'},
                {'key':'appendix','role':'gallery','path':[],'url':'https://example.org/gallery'}]
        keys=['intro','history','access','climbs','photos','examples','appendix']
        original={'groups':[{k:v for k,v in next(g for g in groups if g['key']==key).items() if k!='url'} for key in keys]}
        self.assertTrue(web_documents.validate_outline(original,groups),'Detached illustrations cannot pass review')
        ordered,issues=web_documents.order_outline(original,groups)
        self.assertEqual(issues,[])
        self.assertEqual([g['key'] for g in ordered['groups']],['intro','history','examples','access','climbs','photos','appendix'])
        self.assertEqual({g['key']:g for g in ordered['groups']},{g['key']:g for g in original['groups']})
        self.assertEqual(web_documents.order_outline(ordered,groups),(ordered,[]))

    def test_compiler_preserves_native_meaning_and_coverage_with_contiguous_chapters(self):
        groups=[
            {'key':'a-map','role':'climbing','path':['Coast','A']},
            {'key':'b-route','role':'climbing','path':['Coast','B','Problem 1']},
            {'key':'a-photo','role':'gallery','path':['Coast','A']},
            {'key':'a-route','role':'climbing','path':['Coast','A','Problem 2']},
            {'key':'welcome','role':'welcome','path':[]},
            {'key':'b-intro','role':'sector','path':['Coast','B']},
            {'key':'general','role':'general','path':['Coast']},
            {'key':'coast-intro','role':'area','path':['Coast']},
            {'key':'a-intro','role':'sector','path':['Coast','A']},
            {'key':'end','role':'other','path':[]},
        ]
        original=canonical(groups)
        self.assertTrue(web_documents.validate_outline({'groups':groups},groups))
        plan,issues=web_documents.order_outline({'groups':groups},groups)
        self.assertEqual(issues,[])
        self.assertEqual([g['key'] for g in plan['groups']],
            ['welcome','general','coast-intro','a-intro','a-map','a-route','a-photo','b-intro','b-route','end'])
        self.assertEqual({g['key']:g for g in groups},{g['key']:g for g in plan['groups']})
        self.assertEqual(canonical(groups),original,'Compilation cannot mutate native evidence')
        self.assertEqual(web_documents.order_outline(plan,groups),(plan,[]),'Compilation is idempotent')

    def test_compiler_rejects_missing_repeated_unknown_and_invalid_groups(self):
        groups=[{'key':'root','role':'welcome','path':[]},{'key':'area','role':'area','path':['Coast']}]
        for candidate in [groups[:1],[groups[0],groups[0]],
                          [groups[0],{**groups[1],'key':'invented'}],
                          [{**groups[0],'role':'general'},groups[1]],
                          [groups[0],{**groups[1],'path':[' ']}],
                          [groups[0],{**groups[1],'path':['x']*9}]]:
            original={'groups':candidate}
            with self.subTest(candidate=candidate):
                plan,issues=web_documents.order_outline(original,groups)
                self.assertTrue(issues)
                self.assertEqual(plan,original,'Invalid candidates cannot be silently repaired or reduced')
        issues=web_documents.validate_outline({'groups':[groups[0],groups[0]]},groups)
        self.assertIn('area',issues[0]);self.assertIn('root',issues[0])

    def test_short_references_are_bound_and_compiled_before_independent_native_review(self):
        from unittest.mock import MagicMock
        import json
        groups=[{'key':'long-immutable-source-id:0','role':'climbing','path':['Coast','A']},
                {'key':'another-long-source-id:0','role':'welcome','path':[]}]
        native={'groups':[{'key':'g1','role':'climbing','path':['Coast','A']},
                          {'key':'g2','role':'welcome','path':[]}]}
        unit={'id':uid(),'kind':'outline_web','attempt':1,'input':{'groups':groups,'language':'en'}}
        db=MagicMock();db.execute.return_value.fetchone.return_value={}
        with patch('rockingest_engine.provider.invoke',return_value={'output':native,'provider':{'fixture':True}}) as invoke:
            result=web_documents.perform_outline(db,unit)
        self.assertNotIn(groups[0]['key'],invoke.call_args.args[1])
        self.assertIn('g1',invoke.call_args.args[1])
        self.assertNotIn('assessment',result,'Mechanical ordering must still require native verification')
        self.assertEqual(result['issues'],[])
        self.assertTrue(result['orderingChanged'])
        self.assertEqual(json.loads(blobs.read(result['nativePlanBlob'])),native)
        self.assertEqual(json.loads(blobs.read(result['groupBindingsBlob'])),
                         {'g1':groups[0]['key'],'g2':groups[1]['key']})
        compiled=json.loads(blobs.read(result['planBlob']))
        self.assertEqual([g['key'] for g in compiled['groups']],[groups[1]['key'],groups[0]['key']])
        verifier={**unit,'id':uid(),'kind':'verify_web_outline',
                  'input':{**unit['input'],'planBlob':result['planBlob']}}
        with patch('rockingest_engine.provider.invoke',return_value={
                'output':{'accepted':False,'issues':['g1 belongs to a different source-supported region']},
                'provider':{'fixture':True}}) as invoke:
            checked=web_documents.perform_outline(db,verifier)
        self.assertEqual(invoke.call_args.args[0],'topo_verification')
        self.assertFalse(checked['assessment']['accepted'])
        self.assertEqual(checked['planBlob'],result['planBlob'])
        prompt=invoke.call_args.args[1].split('OUTLINE:\n')[1]
        self.assertEqual([g['key'] for g in json.loads(prompt)['groups']],['g2','g1'])

    def test_short_references_do_not_confuse_numeric_key_prefixes(self):
        from unittest.mock import MagicMock
        import json
        groups=[{'key':f'one-immutable-source:{n}','role':'climbing','path':['Coast']} for n in (1,10,100,2)]
        unit={'id':uid(),'kind':'outline_web','attempt':1,'input':{'groups':groups,'language':'en'}}
        native={'groups':[{**g,'key':f'g{i+1}'} for i,g in enumerate(groups)]}
        db=MagicMock();db.execute.return_value.fetchone.return_value={}
        with patch('rockingest_engine.provider.invoke',return_value={'output':native,'provider':{}}) as invoke:
            result=web_documents.perform_outline(db,unit)
        sent=json.loads(invoke.call_args.args[1].split('EDITION:\n')[1])
        self.assertEqual([g['key'] for g in sent],['g1','g2','g3','g4'])
        self.assertEqual(json.loads(blobs.read(result['planBlob'])),{'groups':groups})


class PaginationTests(unittest.TestCase):
    def test_camera_mpo_keeps_primary_image_and_original_evidence(self):
        primary=Image.new('RGB',(400,600),(230,40,30))
        auxiliary=Image.new('RGB',(400,600),(20,40,230))
        output=io.BytesIO();primary.save(output,format='MPO',save_all=True,append_images=[auxiliary])
        original=output.getvalue();sha=blobs.put(original)
        with Image.open(io.BytesIO(original)) as captured:
            self.assertEqual(captured.format,'MPO');self.assertEqual(captured.n_frames,2)
        url='https://example.org/camera-photo.jpg'
        asset=SimpleNamespace(url=url,final_url=url,sha256=sha,storage_path=blobs.path(sha),
            media_type=Image.MIME['MPO'],size_bytes=len(original))
        normalized=blobs.put(f'<html><body><article data-source-block="photo"><img src="{url}"></article></body></html>'.encode())
        pages=render_pages(SimpleNamespace(normalized_storage_path=blobs.path(normalized),normalized_sha256=normalized,relevant_assets=[asset]))
        self.assertEqual(len(pages),1)
        png,layout=pages[0];self.assertEqual(len(layout['images']),1)
        region=layout['images'][0];self.assertEqual((region['url'],region['blockId']),(url,'photo'))
        box=region['boundingBox'];self.assertLessEqual(box['y']+box['height'],1)
        with Image.open(io.BytesIO(png)) as rendered:
            x=int((box['x']+box['width']/2)*rendered.width);y=int((box['y']+box['height']/2)*rendered.height)
            red,green,blue=rendered.convert('RGB').getpixel((x,y))
            self.assertGreater(red,200);self.assertLess(blue,80)
        self.assertEqual(blobs.read(sha),original,'Rendering must not replace the captured MPO bytes')

    def test_adjacent_map_and_route_groups_flow_without_crossing_semantic_boundaries(self):
        groups=[
            {'key':'map','role':'climbing','path':['Coast','A'],'blocks':[{'id':'map','kind':'image'}]},
            {'key':'table','role':'climbing','path':['Coast','A'],'blocks':[{'id':'route','kind':'row'}]},
            {'key':'photo','role':'gallery','path':['Coast','A'],'blocks':[{'id':'photo','kind':'image'}]},
            {'key':'next','role':'climbing','path':['Coast','B'],'blocks':[{'id':'next','kind':'row'}]},
        ]
        original=canonical(groups);sections=list(web_documents.layout_sections(groups))
        self.assertEqual([s['groupKeys'] for s in sections],[['map','table'],['photo'],['next']])
        self.assertEqual([[b['id'] for b in s['blocks']] for s in sections],[['map','route'],['photo'],['next']])
        self.assertEqual(original,canonical(groups))

    def test_print_pages_have_independent_coordinates_and_complete_images(self):
        image=Image.new('RGB',(900,1300),'#d0d8e0');out=io.BytesIO();image.save(out,format='PNG');data=out.getvalue()
        sha=blobs.put(data)
        assets=[SimpleNamespace(url=f'https://example.org/{i}.png',final_url=f'https://example.org/{i}.png',
            sha256=sha,storage_path=blobs.path(sha),media_type='image/png',size_bytes=len(data)) for i in range(3)]
        markup='<html><body><header data-generated="true">Generated navigation</header>'+''.join(
            f'<article data-source-block="block-{i}"><p>Evidence {i}</p><img src="{asset.url}"></article>' for i,asset in enumerate(assets))+'</body></html>'
        normalized=blobs.put(markup.encode())
        pages=render_pages(SimpleNamespace(normalized_storage_path=blobs.path(normalized),normalized_sha256=normalized,relevant_assets=assets))
        self.assertGreaterEqual(len(pages),3)
        self.assertEqual(sum(len(layout['images']) for _,layout in pages),3)
        self.assertEqual({s['blockId'] for _,layout in pages for s in layout['segments']},{'block-0','block-1','block-2'})
        for png,layout in pages:
            with Image.open(io.BytesIO(png)) as actual:self.assertEqual(actual.size,(1200,1700))
            for fragment in [*layout['segments'],*layout['images']]:
                b=fragment['boundingBox'];self.assertGreaterEqual(b['y'],0);self.assertLessEqual(b['y']+b['height'],1.00001)
            self.assertNotIn('Generated navigation',' '.join(s['text'] for s in layout['segments']))


class BrowserCaptureTests(unittest.TestCase):
    def test_portuguese_pagination_is_enumerated_and_pdf_responses_are_choices(self):
        from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
        from threading import Thread
        from rockingest_engine.browser_capture import capture_document
        import hashlib
        pdf=b'%PDF-test-body-must-not-be-evidence'
        markup='''<html lang="pt"><body><main><section><table><thead><tr><th>Name</th></tr></thead>
          <tbody><tr><td>First</td></tr></tbody></table><span id="counter">Página 1 de 3</span>
          <button aria-label="Próxima" data-testid="page-next">Next</button></section>
          <a href="/guide.pdf">Choose PDF</a></main><script>
          fetch('/opaque').catch(()=>{});let i=0;
          document.querySelector('button').onclick=()=>{i++;document.querySelector('td').textContent=['First','Second','Third'][i];
            document.querySelector('#counter').textContent=`Página ${i+1} de 3`;if(i===2)document.querySelector('button').disabled=true;};
          </script></body></html>'''.encode()
        requests=[]
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args):pass
            def do_GET(self):
                requests.append(self.path);data=pdf if self.path=='/opaque' else markup
                self.send_response(200);self.send_header('Content-Type','application/pdf' if self.path=='/opaque' else 'text/html; charset=utf-8')
                self.send_header('Content-Length',str(len(data)));self.end_headers()
                try:self.wfile.write(data)
                except BrokenPipeError:pass
        server=ThreadingHTTPServer(('127.0.0.1',0),Handler);worker=Thread(target=server.serve_forever,daemon=True);worker.start()
        url=f'http://127.0.0.1:{server.server_port}/'
        try:
            with patch('rockingest_engine.capture.public_url',side_effect=lambda url:url):
                rendered,coverage,pdfs=capture_document(url,markup)
            self.assertEqual(coverage['tables'][0]['rows'],3)
            self.assertEqual(coverage['tables'][0]['pages'],3)
            self.assertEqual(coverage['tables'][0]['declaredPages'],3)
            self.assertIn(b'Third',rendered)
            self.assertIn(url+'opaque',pdfs)
            self.assertNotIn('/guide.pdf',requests)
            self.assertFalse(blobs.path(hashlib.sha256(pdf).hexdigest()).exists())
        finally:server.shutdown();server.server_close();worker.join(timeout=2)


class GuidebookLifecycleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        DBOS(config={'name':APP,'system_database_url':database_url(),'application_version':'engine-v1',
                     'executor_id':'guidebook-tests','sys_db_pool_size':4,'max_executor_threads':4})
        DBOS.listen_queues([]);DBOS.launch();migrate()
        for queue in ('control','capture','extract','delivery'):DBOS.register_queue(queue,worker_concurrency=1,global_concurrency=1)

    @classmethod
    def tearDownClass(cls):DBOS.destroy()

    def test_sparse_layout_reflows_before_interpretation_and_retains_original_evidence(self):
        import json
        root='https://reflow-'+uid()+'.example.org/'
        with connect() as db:
            source=intake.accept(db,'11f039ef-2578-436c-8794-9ce3ce8d2657','web:'+root,'web','Reflow',
                url=root,scope='website',web_recipe=web_inventory.RECIPE)
            version=db.execute('SELECT * FROM versions WHERE source_id=%s AND current',(source['id'],)).fetchone()
            capture=db.execute("SELECT * FROM units WHERE version_id=%s AND kind='capture'",(version['id'],)).fetchone()
            result=web_documents.capture_page({'url':root,'blob':blobs.put(
                '<main><h2>Boulder A</h2><img src="map.png"><p>Caption below the map</p><p>\u200b</p><h2>Another geographic section</h2></main>'.encode())})
            workflows.commit_result(db,capture,source,version,result)
            asset=db.execute("SELECT * FROM units WHERE version_id=%s AND kind='asset'",(version['id'],)).fetchone()
            output=io.BytesIO();Image.new('RGB',(900,700),'#d0d8e0').save(output,format='PNG');sha=blobs.put(output.getvalue())
            workflows.commit_result(db,asset,source,version,{'url':asset['input']['url'],'blob':sha,'image_blob':sha,
                'text':'','width':900,'height':700,'geometry':{'layers':[]}})
            rows=db.execute('''SELECT b.* FROM web_blocks b JOIN captured_documents c ON c.id=b.document_id
                WHERE c.version_id=%s ORDER BY b.ordinal''',(version['id'],)).fetchall()
            self.assertEqual(len(rows),5)
            blocks=[{**b['block'],'id':str(b['id']),'captureId':str(b['document_id'])} for b in rows]
            document_id=uid();outline=[{'path':['A'],'role':'sector'},{'path':['A'],'role':'climbing'},{'path':['A'],'role':'other'},{'path':['B'],'role':'sector'}]
            db.execute('''INSERT INTO review_documents(id,version_id,language,recipe,revision,outline,coverage)
                VALUES(%s,%s,'en',%s,'fixture',%s,%s)''',(document_id,version['id'],web_inventory.RECIPE,
                    Jsonb(outline),Jsonb({'expectedBlocks':[b['id'] for b in blocks]})))
            batches=[[blocks[0]],blocks[1:3],[blocks[3]],[blocks[4]]]
            for index,batch in enumerate(batches):
                unit_id=add_unit(db,version['id'],'render_document','fixture:'+str(index),
                    {'documentId':document_id,'language':'en','batch':index,'path':outline[index]['path'],
                     'role':outline[index]['role'],'blocks':batch})
                unit=db.execute('SELECT * FROM units WHERE id=%s',(unit_id,)).fetchone()
                # Reproduce the old renderer's whitespace-only page, using real
                # rendering. This fixture never calls a provider or the live DB.
                visible=web_documents.visible_text
                with patch.object(web_documents,'visible_text',side_effect=lambda b:visible(b) or 'legacy empty markup'):
                    rendered=web_documents.render(db,unit)
                web_documents.commit_render(db,unit,rendered)
                db.execute("UPDATE units SET receipt='{}',completed_at=now() WHERE id=%s",(unit_id,))
            original=db.execute('SELECT r.page_id,p.image_blob FROM review_document_pages r JOIN pages p ON p.id=r.page_id WHERE r.document_id=%s ORDER BY r.ordinal',(document_id,)).fetchall()
            self.assertEqual(len(original),4)
            mixed=db.execute('SELECT source_blocks FROM review_document_pages WHERE page_id=%s',(original[1]['page_id'],)).fetchone()
            self.assertEqual(mixed['source_blocks'],[blocks[2]['id'],blocks[1]['id']],'Text/image indexes deliberately differ from source order')
            document=db.execute('SELECT * FROM review_documents WHERE id=%s',(document_id,)).fetchone()
            with patch('rockingest_engine.provider.invoke',side_effect=AssertionError('Layout must not author facts')):
                for _ in range(2):
                    self.assertTrue(web_documents.prepare_reflow(db,document))
                    repair=db.execute("SELECT * FROM units WHERE version_id=%s AND input ? 'layoutReflow' AND receipt IS NULL",(version['id'],)).fetchone()
                    rendered=web_documents.render(db,repair)
                    web_documents.commit_render(db,repair,rendered)
                    db.execute('UPDATE units SET receipt=%s,completed_at=now() WHERE id=%s',(Jsonb({'before':rendered['layoutReflowBeforeBlob']}),repair['id']))
                self.assertFalse(web_documents.prepare_reflow(db,document))
            current=sorted(db.execute('''SELECT r.*,p.text,p.web_evidence FROM review_document_pages r
                JOIN pages p ON p.id=r.page_id WHERE r.document_id=%s''',(document_id,)).fetchall(),key=web_documents.page_order)
            self.assertEqual(len(current),2)
            self.assertIn('Boulder A',current[0]['text'])
            self.assertEqual(len(current[0]['web_evidence']['imageRegions']),1)
            self.assertEqual([b['id'] for b in current[0]['web_evidence']['sourceBlocks']],[b['id'] for b in blocks[:3]])
            normalized=blobs.read(current[0]['web_evidence']['normalizedHtmlSha256']).decode()
            self.assertLess(normalized.index('<img'),normalized.index('Caption below the map'))
            self.assertEqual(current[0]['section']['roles'],['sector','climbing'])
            self.assertEqual(current[1]['page_id'],original[-1]['page_id'],'Do not cross geographic boundaries')
            coverage=db.execute('SELECT coverage,outline FROM review_documents WHERE id=%s',(document_id,)).fetchone()
            self.assertEqual(coverage['outline'],outline)
            self.assertEqual(set(coverage['coverage']['nonVisualBlocks']),{blocks[3]['id']})
            represented={b for page in current for b in page['source_blocks']}|set(coverage['coverage']['nonVisualBlocks'])
            self.assertEqual(represented,set(coverage['coverage']['expectedBlocks']))
            retained=db.execute('SELECT id AS page_id,image_blob FROM pages WHERE id=ANY(%s::uuid[])',([str(p['page_id']) for p in original],)).fetchall()
            self.assertEqual({str(p['page_id']):p['image_blob'] for p in original},{str(p['page_id']):p['image_blob'] for p in retained})
            receipts=db.execute("SELECT receipt FROM units WHERE version_id=%s AND input ? 'layoutReflow'",(version['id'],)).fetchall()
            self.assertEqual(sum(len(json.loads(blobs.read(r['receipt']['before']))) for r in receipts),3)
            self.assertFalse(db.execute('SELECT 1 FROM facts WHERE version_id=%s',(version['id'],)).fetchone())
            self.assertFalse(db.execute("SELECT 1 FROM units WHERE version_id=%s AND kind='extract'",(version['id'],)).fetchone())

    def test_forward_media_upgrade_reuses_capture_and_asset_bytes_in_new_durable_units(self):
        root='https://media-upgrade-'+uid()+'.example.org/'
        with connect() as db:
            source=intake.accept(db,'11f039ef-2578-436c-8794-9ce3ce8d2657','web:'+root,'web','Media',
                url=root,scope='website',web_recipe='website-guidebook-v2')
            old=db.execute('SELECT * FROM versions WHERE source_id=%s AND current',(source['id'],)).fetchone()
            capture=db.execute("SELECT * FROM units WHERE version_id=%s AND kind='capture'",(old['id'],)).fetchone()
            result=web_documents.capture_page({'url':root,'blob':blobs.put(b'<main><h1>Welcome</h1><img src="/map.png"></main>')})
            workflows.commit_result(db,capture,source,old,result)
            asset=db.execute("SELECT * FROM units WHERE version_id=%s AND kind='asset'",(old['id'],)).fetchone()
            data=io.BytesIO();Image.new('RGB',(400,600),'red').save(data,format='PNG');sha=blobs.put(data.getvalue())
            workflows.commit_result(db,asset,source,old,{'url':root+'map.png','blob':sha,'image_blob':sha,
                'text':'','width':400,'height':600,'geometry':{'layers':[]}})
            db.execute("UPDATE units SET receipt=%s,completed_at=now() WHERE version_id=%s AND kind='discover_web'",
                (Jsonb({'discoveryRecords':[],'facts':0}),old['id']))
            original=db.execute('SELECT id,blob,image_blob FROM pages WHERE unit_id=%s',(asset['id'],)).fetchone()
            web_documents.upgrade(db,source['id'])
            new=db.execute('SELECT * FROM versions WHERE source_id=%s AND current',(source['id'],)).fetchone()
            capture=db.execute("SELECT * FROM units WHERE version_id=%s AND kind='capture'",(new['id'],)).fetchone()
            self.assertEqual(capture['input']['reuseInventoryBlob'],result['inventoryBlob'])
        with patch('rockingest_engine.capture.fetch',side_effect=AssertionError('Must reuse capture')), \
             patch('rockingest_engine.browser_capture.capture_document',side_effect=AssertionError('Must reuse browser')):
            recaptured=workflows.perform(capture,source,new)
        with connect() as db:
            workflows.commit_result(db,capture,source,new,recaptured)
            asset=db.execute("SELECT * FROM units WHERE version_id=%s AND kind='asset'",(new['id'],)).fetchone()
            self.assertEqual(asset['input']['reusePageId'],str(original['id']))
            discovery=db.execute("SELECT * FROM units WHERE version_id=%s AND kind='discover_web'",(new['id'],)).fetchone()
        with patch('rockingest_engine.capture.fetch',side_effect=AssertionError('Must reuse asset')), \
             patch('rockingest_engine.capture.render_page',side_effect=AssertionError('Must reuse normalization')):
            reused=workflows.perform(asset,source,new)
            discovered=workflows.perform(discovery,source,new)
        self.assertEqual(reused['blob'],sha);self.assertEqual(reused['image_blob'],sha)
        self.assertIn(root,discovered['links'])
        self.assertNotIn('facts',discovered,'A committed receipt count is not a list of extracted facts')
        with connect() as db:
            workflows.commit_result(db,asset,source,new,reused)
            workflows.commit_result(db,discovery,source,new,discovered)
            self.assertEqual(db.execute('SELECT id,blob,image_blob FROM pages WHERE id=%s',(original['id'],)).fetchone(),original)
            self.assertEqual(db.execute('SELECT count(*) AS n FROM versions WHERE source_id=%s',(source['id'],)).fetchone()['n'],2)
            # A second forward fix can arrive before discovery/assets finish.
            # It must retain their valid ancestor references, without a recrawl.
            db.execute("UPDATE versions SET web_recipe='intermediate-recipe' WHERE id=%s",(new['id'],))
            db.execute('UPDATE units SET receipt=NULL,completed_at=NULL WHERE id=%s',(discovery['id'],))
            web_documents.upgrade(db,source['id'])
            latest=db.execute('SELECT id FROM versions WHERE source_id=%s AND current',(source['id'],)).fetchone()['id']
            next_capture=db.execute("SELECT input FROM units WHERE version_id=%s AND kind='capture'",(latest,)).fetchone()['input']
            next_discovery=db.execute("SELECT input FROM units WHERE version_id=%s AND kind='discover_web'",(latest,)).fetchone()['input']
            self.assertEqual(next_capture['reuseAssetsFromVersion'],str(new['id']))
            self.assertEqual(next_discovery['reuseUnitId'],discovery['input']['reuseUnitId'])

    def test_planning_and_verification_receive_saved_images_without_network_access(self):
        root='https://offline-'+uid()+'.example.org/'
        with connect() as db:
            source=intake.accept(db,'11f039ef-2578-436c-8794-9ce3ce8d2657','web:'+root,'web','Images',
                                 url=root,scope='website',web_recipe=web_inventory.RECIPE)
            version=db.execute('SELECT * FROM versions WHERE source_id=%s AND current',(source['id'],)).fetchone()
            db.execute("UPDATE units SET receipt='{}',completed_at=now() WHERE version_id=%s AND kind='discover_web'",(version['id'],))
            capture=db.execute("SELECT * FROM units WHERE version_id=%s AND kind='capture'",(version['id'],)).fetchone()
            markup=b'<html lang="en"><body><h1>Welcome</h1><img src="a.jpg"><img src="b.jpg"></body></html>'
            result=web_documents.capture_page({'url':root,'blob':blobs.put(markup)})
            workflows.commit_result(db,capture,source,version,result)
            for asset,color in zip(db.execute("SELECT * FROM units WHERE version_id=%s AND kind='asset' ORDER BY ordinal",(version['id'],)).fetchall(),('red','blue')):
                data=io.BytesIO();Image.new('RGB',(300,500),color).save(data,format='PNG');sha=blobs.put(data.getvalue())
                workflows.commit_result(db,asset,source,version,{'url':asset['input']['url'],'blob':sha,'image_blob':sha,
                    'text':'','width':300,'height':500,'geometry':{'layers':[]}})
            seal=db.execute("SELECT * FROM units WHERE version_id=%s AND kind='seal_source'",(version['id'],)).fetchone()
        sealed=workflows.perform(seal,source,version)
        with connect() as db:
            workflows.commit_result(db,seal,source,version,sealed)
            plan=db.execute("SELECT * FROM units WHERE version_id=%s AND kind='plan_web'",(version['id'],)).fetchone()
        sheets=[]
        for unit,output in [(plan,{'groups':[{'role':'welcome','path':[],'blocks':['1','2','3']}]})]:
            with patch('rockingest_engine.provider.invoke',return_value={'output':output,'provider':{'fixture':True}}) as invoke, \
                 patch('httpx.Client',side_effect=AssertionError('No live image retrieval')):
                result=workflows.perform(unit,source,version)
                sheets=invoke.call_args.kwargs['image_blobs']
                self.assertEqual(len(sheets),1)
                self.assertEqual([x['blocks'] for x in result['visualContext']['images']],[['2'],['3']])
                with Image.open(io.BytesIO(blobs.read(sheets[0]))) as image:
                    self.assertEqual(image.format,'JPEG');self.assertLessEqual(max(image.size),2400)
                    self.assertGreater(image.getpixel((400,300))[0],200)
                    self.assertGreater(image.getpixel((1200,300))[2],200)
            with connect() as db:workflows.commit_result(db,unit,source,version,result)
        with connect() as db:
            verifier=db.execute("SELECT * FROM units WHERE version_id=%s AND kind='verify_web_plan'",(version['id'],)).fetchone()
        with patch('rockingest_engine.provider.invoke',return_value={'output':{'accepted':True,'issues':[]},'provider':{'fixture':True}}) as invoke:
            reviewed=workflows.perform(verifier,source,version)
            self.assertEqual(invoke.call_args.kwargs['image_blobs'],sheets)
            self.assertEqual(reviewed['evidenceRecipe'],web_documents.PLANNING_EVIDENCE)

    def test_legacy_draft_is_rechecked_without_rewriting_its_attempt_input_or_result(self):
        root='https://legacy-plan-'+uid()+'.example.org/'
        with connect() as db:
            source=intake.accept(db,'11f039ef-2578-436c-8794-9ce3ce8d2657','web:'+root,'web','Old draft',url=root)
            version=db.execute('SELECT id FROM versions WHERE source_id=%s AND current',(source['id'],)).fetchone()['id']
            capture_id=uid();input={'captureId':capture_id,'planBlob':'a'*64}
            previous=add_unit(db,version,'verify_web_plan','old-accepted',input)
            receipt={'assessment':{'accepted':True,'issues':[]},'planBlob':'a'*64}
            db.execute('UPDATE units SET receipt=%s WHERE id=%s',(Jsonb(receipt),previous))
            pending=add_unit(db,version,'verify_web_plan','old-pending',input)
            web_documents.prepare_plans(db,version,[{'id':capture_id}]);web_documents.prepare_plans(db,version,[{'id':capture_id}])
            self.assertEqual(db.execute('SELECT input,receipt FROM units WHERE id=%s',(previous,)).fetchone(),{'input':input,'receipt':receipt})
            self.assertEqual(db.execute('SELECT input FROM units WHERE id=%s',(pending,)).fetchone()['input'],input)
            replacement=db.execute("SELECT * FROM units WHERE version_id=%s AND input->>'evidenceRecipe'=%s",(version,web_documents.PLANNING_EVIDENCE)).fetchall()
            self.assertEqual(len(replacement),1);self.assertEqual(replacement[0]['kind'],'verify_web_plan')
            self.assertIsNone(replacement[0]['receipt'])
            self.assertEqual(replacement[0]['input']['planBlob'],'a'*64)
            from rockingest_engine.processing import history
            records=history(db,source['id'])
            self.assertEqual(next(row for row in records['items'] if row['id']==str(pending))['outcome'],'replaced')

    def test_correction_keeps_prior_reviews_without_later_or_other_capture_feedback(self):
        root='https://review-history-'+uid()+'.example.org/'
        with connect() as db:
            source=intake.accept(db,'11f039ef-2578-436c-8794-9ce3ce8d2657','web:'+root,'web','History',
                                 url=root,scope='website',web_recipe=web_inventory.RECIPE)
            version=db.execute('SELECT * FROM versions WHERE source_id=%s AND current',(source['id'],)).fetchone()
            capture=db.execute("SELECT * FROM units WHERE version_id=%s AND kind='capture'",(version['id'],)).fetchone()
            result=web_documents.capture_page({'url':root,'blob':blobs.put(b'<main><h1>Welcome</h1><p>Source context.</p></main>')})
            workflows.commit_result(db,capture,source,version,result)
            document=db.execute('SELECT id FROM captured_documents WHERE version_id=%s',(version['id'],)).fetchone()['id']
            output={'groups':[{'role':'welcome','path':[],'blocks':['1','2']}]}
            plan_blob=blobs.put(canonical(output));past=[]
            for index,issue in enumerate(('Shared topos must stay climbing material.','Keep the distinct subsection identities.')):
                identifier=add_unit(db,version['id'],'verify_web_plan','past:'+str(index),{'captureId':str(document),'planBlob':plan_blob})
                db.execute('UPDATE units SET receipt=%s WHERE id=%s',(Jsonb({'assessment':{'accepted':False,'issues':[issue]}}),identifier))
                past.append(identifier)
            foreign=add_unit(db,version['id'],'verify_web_plan','other-capture',{'captureId':uid(),'planBlob':plan_blob})
            db.execute('UPDATE units SET receipt=%s WHERE id=%s',(Jsonb({'assessment':{'accepted':False,'issues':['UNRELATED REVIEW']}}),foreign))
            repair_id=add_unit(db,version['id'],'plan_web','repair-history',{'captureId':str(document),'planBlob':plan_blob,
                'issues':['Keep the distinct subsection identities.'],'round':2})
            repair=db.execute('SELECT * FROM units WHERE id=%s',(repair_id,)).fetchone()
            original=repair['input'].copy()
        with patch('rockingest_engine.provider.invoke',return_value={'output':output,'provider':{'fixture':True}}) as invoke:
            result=workflows.perform(repair,source,version)
            prompt=invoke.call_args.args[1]
        self.assertEqual(result['reviewHistoryUnits'],past)
        self.assertIn('Shared topos must stay climbing material.',prompt)
        self.assertIn('Keep the distinct subsection identities.',prompt)
        self.assertNotIn('UNRELATED REVIEW',prompt)
        self.assertEqual(result['organizationPolicy'],web_documents.ORGANIZATION_POLICY)
        with connect() as db:
            later=add_unit(db,version['id'],'verify_web_plan','later-review',{'captureId':str(document),'planBlob':plan_blob})
            db.execute('UPDATE units SET receipt=%s WHERE id=%s',(Jsonb({'assessment':{'accepted':False,'issues':['LATER REVIEW']}}),later))
            self.assertEqual(db.execute('SELECT input FROM units WHERE id=%s',(repair_id,)).fetchone()['input'],original)
        with patch('rockingest_engine.provider.invoke',return_value={'output':output,'provider':{'fixture':True}}) as invoke:
            replay=workflows.perform(repair,source,version)
            self.assertEqual(invoke.call_args.args[1],prompt,'A replay must not acquire feedback created after its durable input')
            self.assertEqual(replay['reviewHistoryUnits'],past)
        with connect() as db:
            workflows.commit_result(db,repair,source,version,result)
            verifier=db.execute("SELECT * FROM units WHERE version_id=%s AND kind='verify_web_plan' AND input_key=%s",
                                (version['id'],repair_id)).fetchone()
        with patch('rockingest_engine.provider.invoke',return_value={'output':{'accepted':True,'issues':[]},'provider':{'fixture':True}}) as invoke:
            checked=workflows.perform(verifier,source,version)
            self.assertEqual(checked['reviewHistoryUnits'],[],'Independent verification judges source and current plan')
            self.assertNotIn('PRIOR REVIEW FEEDBACK',invoke.call_args.args[1])
        with connect() as db:
            outlines=[]
            for index in range(8):
                identifier=add_unit(db,version['id'],'verify_web_outline','history:'+str(index),{'language':'en'})
                db.execute('UPDATE units SET receipt=%s WHERE id=%s',
                    (Jsonb({'assessment':{'accepted':False,'issues':['English outline '+str(index)]}}),identifier))
                outlines.append(identifier)
            other=add_unit(db,version['id'],'verify_web_outline','history:pt',{'language':'pt'})
            db.execute('UPDATE units SET receipt=%s WHERE id=%s',
                (Jsonb({'assessment':{'accepted':False,'issues':['Portuguese outline']}}),other))
            identifier=add_unit(db,version['id'],'outline_web','history-repair',{'language':'en','issues':['Current issue']})
            outline=db.execute('SELECT * FROM units WHERE id=%s',(identifier,)).fetchone()
            self.assertEqual([r['unitId'] for r in web_documents.correction_history(db,outline)],outlines[-6:])

    def test_guidebook_verification_and_repairs_precede_unchecked_planning_backlog(self):
        for kind in ('verify_web_plan','verify_web_outline','plan_web','outline_web'):
            with self.subTest(kind=kind), connect() as db:
                root='https://priority-'+uid()+'.example.org/'
                source=intake.accept(db,'11f039ef-2578-436c-8794-9ce3ce8d2657','web:'+root,'web','Queue fixture',url=root)
                version=db.execute('SELECT id FROM versions WHERE source_id=%s AND current',(source['id'],)).fetchone()['id']
                backlog=[add_unit(db,version,'plan_web','draft:'+str(i),{}) for i in range(3)]
                priority=add_unit(db,version,kind,'check-or-repair',{'issues':['Wrong geographic grouping'],'round':1}
                                  if kind in ('plan_web','outline_web') else {})
                schedule_next(db,version)
                self.assertIsNotNone(db.execute('SELECT workflow_id FROM units WHERE id=%s',(priority,)).fetchone()['workflow_id'])
                self.assertFalse(db.execute('SELECT 1 FROM units WHERE id=ANY(%s::uuid[]) AND workflow_id IS NOT NULL',(backlog,)).fetchone())

    def test_rendering_releases_the_database_before_browser_layout(self):
        from psycopg.pq import TransactionStatus
        with connect() as db:
            db.execute("SET idle_in_transaction_session_timeout='1s'")
            def checked_render(document):
                self.assertEqual(db.info.transaction_status,TransactionStatus.IDLE)
                return render_pages(document)
            unit={'version_id':uid(),'input':{'path':['Welcome'],'blocks':[
                {'id':uid(),'kind':'paragraph','html':'<p>Access and history.</p>','assets':[]}]}}
            with patch('climbing_web_capture.visual_evidence.render_pages',side_effect=checked_render):
                result=web_documents.render(db,unit)
            self.assertEqual(len(result['pages']),1)
            self.assertTrue(db.execute('SELECT true AS alive').fetchone()['alive'])

    def test_packaging_failure_keeps_capture_and_recovers_without_an_open_transaction(self):
        root='https://seal-'+uid()+'.example.org/'
        with connect() as db:
            source=intake.accept(db,'11f039ef-2578-436c-8794-9ce3ce8d2657','web:'+root,'web','Guide',
                                 url=root,scope='website',web_recipe=web_inventory.RECIPE)
            version=db.execute('SELECT * FROM versions WHERE source_id=%s AND current',(source['id'],)).fetchone()
            db.execute("UPDATE units SET receipt='{}',completed_at=now() WHERE version_id=%s AND kind='discover_web'",(version['id'],))
            capture=db.execute("SELECT * FROM units WHERE version_id=%s AND kind='capture'",(version['id'],)).fetchone()
            result=web_documents.capture_page({'url':root,'blob':blobs.put(b'<html lang="en"><body><h1>Welcome</h1></body></html>')})
            with patch('rockingest_engine.blobs.bundle',side_effect=AssertionError('Packaging inside capture commit')):
                workflows.commit_result(db,capture,source,version,result)
            seal=db.execute("SELECT * FROM units WHERE version_id=%s AND kind='seal_source'",(version['id'],)).fetchone()
        with patch('rockingest_engine.blobs.bundle',side_effect=OSError('fixture interrupted write')):
            workflows.attempt_unit(str(seal['id']),0)
        with connect() as db:
            self.assertIsNotNone(db.execute('SELECT receipt FROM units WHERE id=%s',(capture['id'],)).fetchone()['receipt'])
            self.assertIsNone(db.execute('SELECT complete_at FROM versions WHERE id=%s',(version['id'],)).fetchone()['complete_at'])
            self.assertFalse(db.execute("SELECT 1 FROM units WHERE version_id=%s AND kind='plan_web'",(version['id'],)).fetchone())
            seal=db.execute('SELECT * FROM units WHERE id=%s',(seal['id'],)).fetchone()
            self.assertEqual(seal['attempt'],1)
            self.assertIsNone(seal['receipt'])
        opened=[];native_bundle=blobs.bundle
        def tracked_connect():
            connection=connect();opened.append(connection);return connection
        def independent_bundle(manifest,hashes):
            self.assertTrue(opened)
            self.assertTrue(all(c.closed for c in opened),'No database transaction may survive into packaging')
            with connect() as db:
                db.execute('SELECT id FROM versions WHERE id=%s FOR UPDATE NOWAIT',(version['id'],))
            return native_bundle(manifest,hashes)
        with patch('rockingest_engine.workflows.connect',side_effect=tracked_connect), \
             patch('rockingest_engine.blobs.bundle',side_effect=independent_bundle):
            first=workflows.perform(seal,source,version)
            replay=workflows.perform(seal,source,version)
        self.assertEqual(first,replay,'A crash after blob creation must replay deterministically')
        with connect() as db:
            workflows.commit_result(db,seal,source,version,replay)
            current=db.execute('SELECT * FROM versions WHERE id=%s',(version['id'],)).fetchone()
            self.assertTrue(current['capture_closed'])
            self.assertEqual(current['original_blob'],replay['originalBlob'])
            self.assertIsNone(current['complete_at'])
            self.assertTrue(db.execute("SELECT 1 FROM units WHERE version_id=%s AND kind='plan_web'",(version['id'],)).fetchone())
            schedule_next(db,version['id'])
            self.assertEqual(db.execute("SELECT count(*) AS n FROM units WHERE version_id=%s AND kind='seal_source'",(version['id'],)).fetchone()['n'],1)

    def test_two_editions_require_verified_order_and_complete_layout_before_extraction(self):
        root='https://guide-'+uid()+'.example.org/'
        actor='11f039ef-2578-436c-8794-9ce3ce8d2657'
        with connect() as db:
            source=intake.accept(db,actor,'web:'+root+':website','web','Guide',url=root,scope='website',web_recipe=web_inventory.RECIPE)
            version=db.execute('SELECT * FROM versions WHERE source_id=%s AND current',(source['id'],)).fetchone()
            db.execute("UPDATE units SET receipt='{}',completed_at=now() WHERE version_id=%s AND kind='discover_web'",(version['id'],))
            # Deliberately construct climb captures before the welcome captures.
            for path,language in [('boulder','pt'),('en/boulder','en'),('','pt'),('en','en')]:
                unit_id=add_unit(db,version['id'],'capture',root+path,{'url':root+path})
                unit=db.execute('SELECT * FROM units WHERE id=%s',(unit_id,)).fetchone()
                markup=f'<html lang="{language}"><body><main><h1>{"Moedinhas" if "boulder" in path else "Welcome"}</h1><p>Access and history.</p><p>\u200b</p></main></body></html>'.encode()
                result=web_documents.capture_page({'url':root+path,'blob':blobs.put(markup)})
                workflows.commit_result(db,unit,source,version,result)
                if path=='boulder':
                    alias_blob=blobs.put(markup+b'<!-- distinct immutable redirect response -->')
                    alias_id=add_unit(db,version['id'],'capture',root+'alias',{'url':root+'alias'})
                    alias=db.execute('SELECT * FROM units WHERE id=%s',(alias_id,)).fetchone()
                    workflows.commit_result(db,alias,source,version,
                        web_documents.capture_page({'url':root+path,'blob':alias_blob}))
            self.assertFalse(db.execute("SELECT 1 FROM units WHERE version_id=%s AND kind='extract'",(version['id'],)).fetchone())
        # These are deterministic provider fixtures, never production agent output.
        repaired=False;rendered_once=False;checked_partial=False
        for _ in range(50):
            with connect() as db:
                unit=db.execute("SELECT * FROM units WHERE version_id=%s AND receipt IS NULL AND kind=ANY(%s) ORDER BY ordinal LIMIT 1",
                    (version['id'],['seal_source',*web_documents.DOCUMENT_KINDS])).fetchone()
            if not unit:break
            if unit['kind']=='plan_web':
                with connect() as db:
                    doc=db.execute('SELECT * FROM captured_documents WHERE id=%s',(unit['input']['captureId'],)).fetchone()
                import json
                content=json.loads(blobs.read(doc['inventory_blob']))
                climb='boulder' in content['url']
                keys=[b['key'] for b in content['blocks']]
                if not repaired:keys=keys[:-1];repaired=True
                output={'groups':[{'role':'climbing' if climb else 'welcome','path':['Moedinhas'] if climb else [],'blocks':keys}]}
                if climb and len(keys)>1:
                    # Separate native planning groups must not turn a heading
                    # and its adjacent description into separate printed pages.
                    output={'groups':[{**output['groups'][0],'blocks':[key]} for key in keys]}
            elif unit['kind']=='outline_web':
                # Native fixture deliberately returns captures before welcome;
                # compiler orders them, and a separate native fixture verifies.
                output={'groups':[{'key':f'g{index+1}','role':g['role'],'path':g['path']}
                                  for index,g in enumerate(unit['input']['groups'])]}
            else:output={'accepted':True,'issues':[]}
            with patch('rockingest_engine.provider.invoke',return_value={'output':output,'provider':{'fixture':True}}):
                result=workflows.perform(unit,source,version)
                if unit['kind']=='render_document' and not rendered_once:
                    replay=workflows.perform(unit,source,version)
                    self.assertEqual([p['image_blob'] for p in result['pages']],[p['image_blob'] for p in replay['pages']])
                    rendered_once=True
            with connect() as db:
                workflows.commit_result(db,unit,source,version,result)
                if unit['kind']=='render_document' and not checked_partial:
                    current=db.execute('SELECT * FROM versions WHERE id=%s',(version['id'],)).fetchone()
                    progress=views.source_row(db,source,current,processing_details=True)['progress']
                    conversion=next(s for s in progress['details']['stages'] if s['key']=='conversion')
                    self.assertEqual(conversion['completed'],len(result['pages']))
                    self.assertIsNone(conversion['total'])
                    self.assertNotEqual(conversion['state'],'complete')
                    self.assertEqual(progress['presentation'],{'completed':0,'total':None})
                    self.assertEqual(progress['verification']['completed'],0)
                    checked_partial=True
        else:self.fail('The fixture pipeline did not finish construction')
        with connect() as db:
            current=db.execute('SELECT * FROM versions WHERE id=%s',(version['id'],)).fetchone()
            self.assertIsNone(current['complete_at'],'Document construction alone must not imply completed ingestion')
            self.assertIsNotNone(current['original_blob'])
            import io,zipfile
            with zipfile.ZipFile(io.BytesIO(blobs.read(current['original_blob']))) as archive:
                self.assertEqual(archive.read('sha256/'+alias_blob),blobs.read(alias_blob))
            for language in ('pt','en'):
                book=views.guidebook_projection(db,version['id'],language)
                self.assertTrue(book['document']['constructed'])
                pages=book['document']['pages']
                self.assertEqual([p['ordinal'] for p in pages],list(range(1,len(pages)+1)))
                self.assertEqual(pages[0]['role'],'welcome')
                self.assertEqual(pages[-1]['path'],['Moedinhas'])
                self.assertEqual(book['document']['coverage']['renderedBlocks'],6)
                self.assertEqual(len(book['document']['coverage']['nonVisualBlocks']),2)
            progress=views.source_row(db,source,current,processing_details=True)['progress']
            self.assertEqual(progress['capture']['pages'],4)
            self.assertEqual(progress['verification']['completed'],0)
            self.assertFalse(progress['automatedComplete'])
            conversion=next(s for s in progress['details']['stages'] if s['key']=='conversion')
            self.assertEqual((conversion['completed'],conversion['total'],conversion['state']),(4,4,'complete'))
            groups=views.workspace(db,source['id'],language='pt',guidebook=True)['reviewGroups']
            self.assertEqual(len(groups),2)
            self.assertEqual([g['pageIds'] for g in groups],[[g['key']] for g in groups])
            self.assertTrue(db.execute("SELECT 1 FROM units WHERE version_id=%s AND kind='plan_web' AND input ? 'issues'",(version['id'],)).fetchone())
            self.assertTrue(db.execute("SELECT 1 FROM units WHERE version_id=%s AND kind='extract' AND receipt IS NULL",(version['id'],)).fetchone())
            self.assertFalse(db.execute('SELECT 1 FROM decisions d JOIN facts f ON f.id=d.fact_id WHERE f.version_id=%s',(version['id'],)).fetchone())
            original=None
            for language in ('pt','en'):
                book=views.guidebook_projection(db,version['id'],language)
                page=db.execute('SELECT * FROM pages WHERE id=%s',(book['document']['pages'][0]['id'],)).fetchone()
                identifier=add_unit(db,version['id'],'verify','shared-fixture:'+language,
                    {'pageId':str(page['id']),'recipe':semantics.RECIPE,'webEvidence':page['web_evidence']['manifestSha256']})
                unit=db.execute('SELECT * FROM units WHERE id=%s',(identifier,)).fetchone()
                raw={'entities':[{'ref':'area','kind':'area','name':'Welcome','label':'','parentRef':None,
                    'citation':{'pageNumber':page['number'],'quote':'Welcome'},'facts':[
                        {'field':'history','sourceField':'','value':'Access and history.','pageNumber':page['number'],
                         'quote':'Access and history.','uncertain':False,'note':''}]}]}
                compiled=semantics.compile_graph(raw,page,identifier)
                workflows.commit_result(db,unit,source,current,{**compiled,'assessment':{'accepted':True,'issues':[]},'provider':{'fixture':True}})
                facts=db.execute("SELECT * FROM facts WHERE version_id=%s AND field='history' AND NOT superseded",(version['id'],)).fetchall()
                self.assertEqual(len(facts),1,'Identical checked evidence in another language shares the same fact')
                if original:self.assertEqual((facts[0]['id'],facts[0]['fact_sha256'],facts[0]['citation']),original)
                else:original=(facts[0]['id'],facts[0]['fact_sha256'],facts[0]['citation'])
            self.assertEqual(db.execute('SELECT count(*) AS n FROM fact_evidence WHERE fact_id=%s',(original[0],)).fetchone()['n'],1)
            # Export the isolated fixture for read-only browser qualification.
            import base64,json
            from pathlib import Path
            for language in ('pt','en'):
                workspace=views.workspace(db,source['id'],language=language,guidebook=True)
                history=next(f for s in workspace['subjects'] for f in s['facts'] if f['field']=='history')
                self.assertEqual(history['factSha256'],original[1])
                self.assertEqual(len(history['reviewPageIds']),1)
                for p in workspace['pages']:
                    image=db.execute('SELECT image_blob FROM pages WHERE id=%s',(p['id'],)).fetchone()['image_blob']
                    p['imageUrl']='data:image/png;base64,'+base64.b64encode(blobs.read(image)).decode()
                Path('/tmp/guidebook-workspace-'+language+'.json').write_text(json.dumps(workspace))

    def test_forward_upgrade_retains_originals_and_pdf_choices_and_enqueues_itself(self):
        actor='11f039ef-2578-436c-8794-9ce3ce8d2657';host='forward-'+uid()+'.example.org'
        with connect() as db:
            source=intake.accept(db,actor,'web:'+uid(),'web','Legacy',url='https://www.'+host+'/en/boulder',scope='website')
            old=db.execute('SELECT * FROM versions WHERE source_id=%s AND current',(source['id'],)).fetchone()
            unit=db.execute("SELECT * FROM units WHERE version_id=%s AND kind='capture'",(old['id'],)).fetchone()
            blob=blobs.put(b'<html lang="en"><body>Captured original</body></html>')
            workflows.register_page(db,unit,{'blob':blob,'text':'Captured original','title':'Boulder','url':source['url']})
            workflows.pdf_link(db,source['id'],old['id'],'https://'+host+'/guide.pdf','Guide',source['url'])
            web_documents.upgrade(db,source['id']);web_documents.upgrade(db,source['id'])
            new=db.execute('SELECT * FROM versions WHERE source_id=%s AND current',(source['id'],)).fetchone()
            self.assertNotEqual(new['id'],old['id']);self.assertEqual(new['number'],old['number']+1)
            changed=db.execute('SELECT * FROM sources WHERE id=%s',(source['id'],)).fetchone()
            self.assertEqual(changed['url'],'https://'+host+'/');self.assertIn(source['url'],changed['url_aliases'])
            self.assertEqual(db.execute('SELECT blob FROM pages WHERE version_id=%s',(old['id'],)).fetchone()['blob'],blob)
            self.assertEqual(db.execute('SELECT decision FROM discovered_pdfs WHERE source_id=%s',(source['id'],)).fetchone()['decision'],'pending')
            self.assertFalse(db.execute('SELECT 1 FROM units WHERE version_id=%s AND receipt IS NULL',(old['id'],)).fetchone())
            self.assertTrue(db.execute('SELECT 1 FROM units WHERE version_id=%s AND workflow_id IS NOT NULL',(new['id'],)).fetchone())
            self.assertTrue(db.execute("SELECT 1 FROM units WHERE version_id=%s AND input->>'reuseBlob'=%s",(new['id'],blob)).fetchone())
            duplicate=intake.accept(db,actor,'web:'+changed['url']+':website','web','Again',url=changed['url'],scope='website',web_recipe=web_inventory.RECIPE)
            self.assertEqual(duplicate['id'],source['id'])


class ReviewPageTitleTests(unittest.TestCase):
    def test_front_matter_is_named_after_its_website_page_and_heading(self):
        row={'title':'general','section':{'path':[],'role':'general'},'heading_blocks':[
            {'kind':'image','headings':['Legendas'],'text':'Praia da Aroeira'},{'kind':'text','headings':['Legendas'],'text':'x'}]}
        self.assertEqual(views.review_page_title(row,'Ethics & Style | Cabo da Roca Climb'),'Ethics & Style · Legendas')
        heading={'title':'general','section':{'path':[],'role':'general'},'heading_blocks':[
            {'kind':'heading','headings':['A very long introductory sentence that is clearly not a heading at all, really','Transporte'],'text':'Transporte'}]}
        self.assertEqual(views.review_page_title(heading,'Intro | Cabo da Roca Climb'),'Intro · Transporte')
        self.assertEqual(views.review_page_title({'title':'general','section':{'path':[],'role':'general'},'heading_blocks':None}),'General')

    def test_section_pages_drop_repeated_path_names_and_add_their_website_page(self):
        row={'title':'x','section':{'path':['Praia da Adraga','Praia da Adraga'],'role':'climbing'},'heading_blocks':[]}
        self.assertEqual(views.review_page_title(row,'Praia do Cavalo'),'Praia da Adraga · Praia do Cavalo')
        self.assertEqual(views.review_page_title(row,'Praia da Adraga'),'Praia da Adraga')
        self.assertEqual(views.distinct_path(['A','A','B','A']),['A','B','A'])


class ReviewEvidenceTests(unittest.TestCase):
    def test_a_short_value_keeps_only_passages_that_state_it_and_highlights_one(self):
        main={'pageId':'p1','sourceText':'É impossível permanecer indiferente ao ponto mais ocidental da Europa.','locator':{}}
        heading={'pageId':'p1','sourceText':'BEM-VINDO AO CABO DA ROCA','locator':{}}
        noise={'pageId':'p2','sourceText':'Contactos de Emergência','locator':{}}
        photo={'pageId':'p3','sourceText':'Captured image','locator':{'evidenceKind':'visual'}}
        kept,shown=views.review_evidence('name','Cabo da Roca',main,[heading,noise,photo])
        self.assertEqual(kept,[heading,photo])
        self.assertIs(shown,heading)
        long_value='Território selvagem de falésias íngremes, eternamente castigado por ondas colossais.'
        self.assertEqual(views.review_evidence('description',long_value,main,[noise]),([noise],main))
