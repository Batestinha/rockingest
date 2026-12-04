from copy import deepcopy
from io import BytesIO
import json
from unittest import TestCase
from unittest.mock import MagicMock, patch
from uuid import uuid4
from zipfile import ZipFile

from PIL import Image

from rockingest_engine import capture, source_readers, website_sector_overview as overview


SECTION = 'https://guide.test/sector/ledge'
OTHER_SECTION = 'https://guide.test/sector/forest'
TRANSLATION = 'https://guide.test/en/sector/ledge'
ASSET = 'https://static.wixstatic.com/media/a_limestone-frame.jpg'
LINK = ASSET + '/v1/fit/w_348,h_348/Wall.jpg'
IMG = '<a href="' + LINK + '"><img src="' + ASSET + '" alt="The Ledge"/></a>'
HTML = '<html><body><main><section>' + IMG + '</section></main></body></html>'
DOM = 'body > main > section > a > img'
UPLOAD = '8' * 64
SOURCE = '5' * 64


def book(html=HTML, translations=(SECTION, TRANSLATION), gallery=False):
    captured = {}

    def add(data):
        sha = overview.sha256(data).hexdigest()
        captured[sha] = data
        return sha

    docs = []
    for i, url in enumerate(translations):
        language = ('pt', 'en')[i]
        block = {'kind':'image', 'text':'The Ledge','headings':['The Ledge'],
                 'assets':[ASSET],'domPath':DOM}
        if gallery:
            block['galleryItem'] = {'index':0}
        inv = {'url':url,'language':language,'originalSha256':add(html.encode()),
               'alternates':[{'url':SECTION,'language':'x-default'}],
               'blocks':[block, {'kind':'row','headers':['#','Sub Sector','Route Name','Grade']}]}
        docs.append({'url':url,'language':language,'inventory': add(json.dumps(inv).encode())})
    return docs, captured


def photo():
    buf = BytesIO()
    Image.new('RGB',(348,348), '#a4b082').save(buf,'JPEG')
    return buf.getvalue()


def zip_assets(files):
    stream = BytesIO()
    with ZipFile(stream,'w') as archive:
        for sha, raw in files.items():
            archive.writestr('sha256/'+sha,raw)
    return ZipFile(stream)


def image(placement, raw, *, requested=ASSET):
    return {'url':ASSET,'pages':placement['pages'],
            **overview.image_metadata(raw),'requestedUrl':requested,'finalUrl':requested,
            'capturedAt':'2026-03-08T01:02:03+00:00'}


def allowlisted_evidence():
    docs, source = book()
    placement, = overview.placements(docs, lambda sha, _:source[sha])
    return placement


class SectorOverviewTests(TestCase):
    def test_native_bilingual_body_and_exact_link_bind_original_or_rendition(self):
        placement = allowlisted_evidence()
        self.assertEqual(placement['section'], SECTION)
        self.assertEqual(placement['linkUrls'], [LINK])
        self.assertEqual([p['url'] for p in placement['pages']], [TRANSLATION,SECTION])
        raw = photo()
        for address, expected in ((ASSET,'publisher_original'),(LINK,'publisher_linked_rendition')):
            with self.subTest(address=address), zip_assets({overview.sha256(raw).hexdigest():raw}) as inputs, \
                 patch.object(overview.blobs,'put',side_effect=lambda b:overview.sha256(b).hexdigest()):
                receipt, = overview.verify([image(placement, raw, requested=address)],
                                           placement, inputs, SOURCE, supplement_sha=UPLOAD)
            self.assertEqual((receipt['acquisition'], receipt['supplementSha256']), (expected,UPLOAD))
            self.assertEqual(receipt['redirectUrls'], [address])

    def test_unrelated_gallery_navigation_and_unreadable_dom_do_not_become_captures(self):
        docs, data = book(gallery=True)
        self.assertEqual(list(overview.placements(docs, lambda sha,_:data[sha])), [])
        for html in (
            HTML.replace('alt="The Ledge"', 'alt="The Forest"'),
            HTML.replace('<section>', '<section><nav>').replace('</section>', '</nav></section>'),
            HTML.replace(LINK,'https://example.net/not-a-map.jpg'),
        ):
            docs, data = book(html)
            capture, = overview.placements(docs, lambda sha,_:data[sha])
            self.assertEqual(capture['code'], 'sector_overview_native_placement_unresolved')
            self.assertEqual(len(capture['pages']),2)

    def test_distinct_bytes_in_linked_rendition_are_not_an_original_alias(self):
        placement = allowlisted_evidence()
        raw = photo()
        buf = BytesIO()
        Image.new('RGB',(348,348), '#a4b082').save(buf,'WEBP')
        alternate = buf.getvalue()
        with zip_assets({overview.sha256(body).hexdigest():body for body in (raw,alternate)}) as inputs, \
             patch.object(overview.blobs,'put',side_effect=lambda b:overview.sha256(b).hexdigest()):
            original, = overview.verify([{**image(placement,raw),'renditions':[image(placement,alternate,requested=LINK)]}],
                                        placement,inputs,SOURCE)
        self.assertEqual(original['linkUrls'],[])
        self.assertEqual(original['authoredLinkUrls'],[LINK])
        self.assertEqual([(i['url'],i['sha256']) for i in original['renditions']],[(LINK,overview.sha256(alternate).hexdigest())])

    def test_wrong_page_redirect_digest_and_wrong_jpeg_dimensions_are_rejected(self):
        placement = allowlisted_evidence()
        good = photo()
        sha = overview.sha256(good).hexdigest()
        for field,value, code in (
            ('pages',placement['pages'][1:],'sector_overview_capture_placement_mismatch'),
            ('requestedUrl','https://other.test/map.jpg','sector_overview_capture_url_unbound'),
            ('finalUrl',ASSET+'/different-rendition.jpg','sector_overview_capture_url_unbound'),
            ('redirectUrls',[ASSET,'https://other.test/relay.jpg',ASSET],'sector_overview_capture_url_unbound'),
            ('width',349,'sector_overview_capture_receipt_mismatch'),
        ):
            with self.subTest(field=field), zip_assets({sha:good}) as zinc, self.assertRaisesRegex(ValueError,code):
                overview.verify([{**image(placement, good),field:value}],placement,zinc,SOURCE)
        with zip_assets({sha:b'falsified image'}) as zinc, self.assertRaisesRegex(ValueError,'sector_overview_evidence_digest_mismatch'):
            overview.verify([image(placement, good)],placement,zinc,SOURCE)

    def test_cold_freeze_uses_authored_rendition_on_failure_and_preserves_reason(self):
        docs, data = book()
        raw = photo()
        fake_blob = MagicMock()
        fake_blob.stat.return_value.st_size = 100
        seen = []

        def cached(version, kind, url, function):
            seen.append((version,kind,url,function))
            if url==ASSET:
                raise capture.CaptureError('website_http_404')
            return {k:v for k,v in image(allowlisted_evidence(),raw,requested=LINK).items() if k not in ('url','pages')}

        with patch.object(overview.blobs,'path',return_value=fake_blob), \
             patch.object(overview.blobs,'read',side_effect=data.__getitem__):
            ready, = overview.freeze(docs,'version',cached)
        self.assertEqual([row[2] for row in seen],[ASSET,LINK])
        self.assertEqual(ready['captureAttempts'],[{'requestedUrl':ASSET,'reason':'website_http_404'}])
        self.assertEqual(ready['images'][0]['requestedUrl'],LINK)


class SectorOverviewSchedulingTests(TestCase):
    def test_detached_attachment_uses_normal_submit_for_the_exact_sector_and_replay_is_a_noop(self):
        actor, version = uuid4(), uuid4()
        job = {'id':uuid4(),'input':{'reader':'pinned','sha256':SOURCE,'step':'website:'+SECTION,
                                    'section':SECTION, 'overviews':[],'linkedMap':'unchanged'},
               'state':'blocked','due_at':None}
        parent = {'id':version,'actor_id':actor}
        meta = {'schema':overview.SCHEMA, 'sourceArchiveSha256':SOURCE,'section':SECTION}
        db = MagicMock()
        generic = MagicMock(); generic.rowcount=1
        db.execute.side_effect=[MagicMock(fetchall=lambda:[parent]),generic,MagicMock(fetchall=lambda:[]),MagicMock(fetchall=lambda:[job]),generic]
        with patch.object(source_readers,'ZipFile'), patch.object(source_readers,'json_member',return_value={
                'recipe':source_readers.WEBSITE,'documents':[{'url':SECTION},{'url':OTHER_SECTION}]}), \
             patch.object(source_readers,'sections',return_value=({SECTION:[SECTION],OTHER_SECTION:[OTHER_SECTION]},[],[])), \
             patch.object(overview,'read_supplement',return_value=[{'sha256':'4'*64}]) as validate, \
             patch.object(source_readers,'foreground_unit'), patch.object(source_readers,'submit',return_value='new') as submit:
            state, result = source_readers.sector_component(db,object(),UPLOAD,meta,actor)
        self.assertEqual((state,result['sectorJobId']),('completed','new'))
        self.assertEqual(validate.call_args.args[3],[{'url':SECTION}])
        submit.assert_called_once_with(db,version,'website:'+SECTION,section=SECTION,sectorPages=[SECTION],overviews=[],
                                       linkedMap='unchanged',sectorOverviewSupplement=UPLOAD)
        replay = deepcopy(job)
        replay['input']['sectorOverviewSupplement'] = UPLOAD
        db.execute.side_effect=[MagicMock(fetchall=lambda:[parent]),generic,MagicMock(fetchall=lambda:[{'input_key':UPLOAD}]),MagicMock(fetchall=lambda:[replay])]
        with patch.object(source_readers,'submit') as submit:
            state, _ = source_readers.sector_component(db,object(),UPLOAD,meta,actor)
        self.assertEqual(state,'completed')
        submit.assert_not_called()

    def test_other_actor_and_new_supplement_for_same_sector_cannot_replace_existing_capture(self):
        actor = uuid4()
        parent = {'id':uuid4(),'actor_id':actor}
        meta = {'schema':overview.SCHEMA,'section':SECTION,'sourceArchiveSha256':SOURCE}
        db = MagicMock()
        other = uuid4()
        db.execute.side_effect=[MagicMock(fetchall=lambda:[])]
        state, reason = source_readers.sector_component(db,None,UPLOAD,meta,other)
        self.assertEqual((state,reason['reason']),('blocked','companion_source_missing'))
        self.assertIn('s.actor_id=%s',db.execute.call_args.args[0])
        self.assertEqual(db.execute.call_args.args[1][-1],other)
        db.execute.side_effect=[MagicMock(fetchall=lambda:[parent]),MagicMock(),
                                MagicMock(fetchall=lambda:[{'input_key':'1'*64}])]
        state, reason = source_readers.sector_component(db,None,UPLOAD,meta,actor)
        self.assertEqual((state,reason['reason']),('blocked','sector_overview_supplement_conflict'))
        self.assertEqual((reason['previousSha256'],reason['submittedSha256']),('1'*64,UPLOAD))

    def test_map_capture_preserves_authored_overview_and_is_validated_before_queue(self):
        from rockingest_engine import website_map_capture, website_map_topo

        actor, version = uuid4(), uuid4()
        parent = {'id':version}
        job = {'id':uuid4(),'input':{'sha256':SOURCE,'section':SECTION,
                                    'sectorOverviewSupplement':'4'*64,'linkedMapHold':{'code':'old'}},
               'state':'blocked','due_at':None}
        meta = {'schema':website_map_topo.SUPPLEMENT,'sectorPage':SECTION,'sourceArchiveSha256':SOURCE}
        db = MagicMock()
        updated = MagicMock(rowcount=1)
        db.execute.side_effect=[MagicMock(fetchall=lambda:[parent]),MagicMock(),MagicMock(fetchall=lambda:[]),
                                MagicMock(fetchall=lambda:[job]),updated]
        with patch.object(source_readers,'ZipFile'), patch.object(source_readers,'json_member',return_value={
                'recipe':source_readers.WEBSITE}), \
             patch.object(source_readers,'sections',return_value=({SECTION:[SECTION],OTHER_SECTION:[OTHER_SECTION]},[],[])), \
             patch.object(source_readers,'foreground_unit'), \
             patch.object(website_map_capture,'frozen_companions',return_value={SECTION:{'linkedMap':'5'*64}}) as check, \
             patch.object(source_readers,'submit',return_value='target') as submit:
            state, result = source_readers.sector_component(db,None,UPLOAD,meta,actor)
        self.assertEqual((state,result['sectorJobId']),('completed','target'))
        self.assertEqual(check.call_args.kwargs,{'topo_supplements':{SECTION:UPLOAD}})
        submit.assert_called_once_with(db,version,'website:'+SECTION,section=SECTION,
                                       sectorPages=[SECTION],linkedMapTopoSupplement=UPLOAD,sectorOverviewSupplement='4'*64,linkedMap='5'*64)
        self.assertEqual(db.execute.call_args_list[1].args[1],(str(version)+'website:'+SECTION,))
        self.assertIn('FOR SHARE OF v,s',db.execute.call_args_list[0].args[0])

    def test_normal_sector_refresh_loads_both_components_under_the_submit_lock(self):
        from rockingest_engine import source_imports

        db = MagicMock()
        version = uuid4()
        row = {'id':version,'source_id':uuid4(),'sha256':SOURCE,'media_type':'application/zip'}
        overlays = [
            {'input':{'role':'linkedMapTopoSupplement'},'receipt':{'inputs':{'linkedMapTopoSupplement':UPLOAD,
                                                                          'linkedMap':'5'*64}}},
            {'input':{'role':'sectorOverviewSupplement'},'receipt':{'inputs':{'sectorOverviewSupplement':'4'*64}}},
        ]
        db.execute.side_effect=[MagicMock(fetchone=lambda:row),MagicMock(),MagicMock(fetchall=lambda:overlays),
                                MagicMock(fetchone=lambda:None),MagicMock(),MagicMock(),MagicMock()]
        with patch.object(source_imports,'reader_revision',return_value='pinned'):
            source_imports.submit(db,version,'website:'+SECTION,section=SECTION,linkedMapHold={'code':'before'})
        calls=db.execute.call_args_list
        self.assertIn('pg_advisory_xact_lock',calls[1].args[0])
        self.assertEqual(calls[2].args[1],(version,SECTION,SOURCE))
        bound = calls[5].args[1][3].obj
        self.assertEqual(bound['sectorOverviewSupplement'],'4'*64)
        self.assertEqual(bound['linkedMapTopoSupplement'],UPLOAD)
        self.assertNotIn('linkedMapHold',bound)
