import hashlib
from io import BytesIO
import json
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile

import httpx
from PIL import Image, ImageDraw

from rockingest_engine import blobs, capture, source_readers, source_web_capture, website_map_capture, website_map_topo
from rockingest_engine.db import canonical
from rockingest_engine.web_inventory import RECIPE
from test_website_map_capture import ENGLISH, FINAL, MAP_ID, PRIMARY, VERSION, link
from website_linked_map import read_topo_attachments


URL = 'https://mymaps.usercontent.example.test/hostedimage/original?size=full'
FINAL_IMAGE = 'https://image.example.test/exact-original'
LEGEND = '1\tTraverse\t6a\n2\tCorner\tV+'
CANONICAL = 'https://publisher.test/modern.png'


def marker(*images, name='North Wall', legend=LEGEND):
    embedded = ''.join(f'<img src="{url}"><br>' for url in images)
    lines = legend.replace('\n','<br>')
    return (f'<Placemark><name>{name}</name><description><![CDATA[{embedded}{lines}]]></description>'
            '<Point><coordinates>-9.49,38.78,0</coordinates></Point></Placemark>')


def map_bytes(*markers):
    return (f'<kml xmlns="http://www.opengis.net/kml/2.2"><Document><name>sector North Wall</name>'
            f'{"".join(markers)}</Document></kml>').encode()


def png(size=(16,12), *, patch=False):
    out = BytesIO()
    image = Image.new('RGB',size,(30,70,100))
    if patch:
        ImageDraw.Draw(image).rectangle((size[0]//2,size[1]//2,size[0]//2+12,size[1]//2+12),fill='red')
    image.save(out,'PNG')
    return out.getvalue()


class MapTopoAcquisitionTests(unittest.TestCase):
    def setUp(self):
        evidence = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict('os.environ',{'ENGINE_EVIDENCE_DIR':evidence}))
        self.cache = {}

    def documents(self, *, second_caption=LEGEND, kind='Single'):
        documents = []
        for url,locale,caption in ((PRIMARY,'pt',LEGEND),(ENGLISH,'en',second_caption)):
            html_sha = blobs.put(f'<html lang="{locale}">{link()}</html>'.encode())
            blocks = [{'kind':'row','headers':['#','Sub Sector','Route Name','Grade','Type'],
                       'cellValues':[label,'North Wall',name,grade,kind]}
                      for label,name,grade in (('1','Traverse','6a'),('2','Corner','V+V+'))]
            blocks.append({'kind':'image','key':'gallery:'+locale,'sourceSha256':html_sha,'sourceUrl':url,
                           'galleryItem':{'index':0,'caption':caption,'slug':'modern','assetUrl':CANONICAL}})
            inv = {'url':url,'language':locale,'alternates':[{'language':'x-default','url':PRIMARY}],
                   'originalSha256':html_sha,'blocks':blocks}
            inv_sha = blobs.put(canonical(inv))
            doc = {'url':url,'language':locale,'inventory':inv_sha,'coverage':{'complete':True}}
            original = {'url':url,'sha256':html_sha,'original':html_sha,'image':None}
            self.cache[(VERSION,'deterministic_document',url)] = {
                'document':doc,'original':original,'hashes':[inv_sha,html_sha],'links':[],'assets':[], 'pdfs':[],
            }
            documents.append(doc)
        return documents

    def cached(self, version, kind, url, callback):
        key = version,kind,url
        if key not in self.cache:
            self.cache[key] = callback(url)
        return self.cache[key]

    def test_cold_archive_keeps_exact_bytes_marker_and_grade_disagreement_for_offline_replay(self):
        documents = self.documents()
        original = png()
        raw_map = map_bytes(marker(URL))
        request = website_map_capture.download_url(MAP_ID)
        root = 'https://publisher.test/'
        self.cache[(VERSION,'deterministic_document',root)] = {'skipped':'fixture_root'}
        self.cache[(VERSION,'deterministic_discovery',root)] = {'links':[doc['url'] for doc in documents],'discoveryRecords':[]}
        edition = {'id':VERSION,'source_id':'source-test','kind':'web','url':root,'scope':'website','sha256':None}
        requests = []
        def request_fixture(req):
            requests.append(str(req.url))
            if str(req.url)==request:
                return httpx.Response(200,content=raw_map)
            if str(req.url)==URL:
                return httpx.Response(302,headers={'Location':FINAL_IMAGE})
            return httpx.Response(200,content=original,headers={'Content-Type':'application/octet-stream'})
        fetch = capture.fetch
        with (httpx.Client(transport=httpx.MockTransport(request_fixture)) as http,
              patch.object(capture,'fetch',side_effect=lambda url,**flags:fetch(url,client=http,validate=capture.normalized_url,**flags)),
              patch.object(source_web_capture,'captured',side_effect=self.cached),
              patch.object(source_web_capture,'connect'),patch.object(source_web_capture,'submit_current')):
            state,result = source_web_capture.seal(edition)
            self.assertEqual(state,'completed')
            self.assertEqual(source_web_capture.seal(edition),(state,result))
        self.assertEqual(requests,[request,URL,FINAL_IMAGE])
        source_sha = result['sealedOriginalSha256']
        with ZipFile(blobs.path(source_sha)) as archive, patch.object(capture,'fetch',side_effect=AssertionError('went online')):
            manifest = json.loads(archive.read('manifest.json'))
            [linked] = manifest['linkedMaps']
            [source] = linked['topoImages']
            self.assertEqual(linked['sha256'],hashlib.sha256(raw_map).hexdigest())
            self.assertEqual((source['requestedUrl'],source['finalUrl'],source['media']),(URL,FINAL_IMAGE,'image/png'))
            self.assertEqual((source['slot'],source['slug'],source['pixels']),(1,'modern',[16,12]))
            self.assertEqual(source['marker'],next(website_map_topo.placemarks(website_map_capture.kml_root(raw_map)))[0])
            self.assertEqual(source['routes'][1],{'number':'2','name':'corner','printedGrade':'V+','tableGrades':['V+V+']})
            self.assertEqual({page['sourceUrl'] for page in source['galleryPages']},{PRIMARY,ENGLISH})
            self.assertEqual(archive.read('sha256/'+source['sha256']),original)
            companion = website_map_capture.frozen_companions(archive,manifest,source_sha,{PRIMARY:[PRIMARY,ENGLISH]})[PRIMARY]
        with ZipFile(blobs.path(companion['linkedMap'])) as archive:
            self.assertEqual(json.loads(archive.read('manifest.json'))['topoImages'],[source])
            self.assertEqual(archive.read('sha256/'+source['sha256']),original)

    def test_typed_late_capture_uses_the_ordinary_companion_and_frozen_map(self):
        docs = self.documents()
        raw_map = map_bytes(marker(URL))
        with patch.object(capture,'fetch',side_effect=[{'url':FINAL,'data':raw_map},
                    capture.CaptureError('linked_map_topo_invalid_image',3600)]):
            [linked],_ = website_map_capture.freeze(docs,VERSION,self.cached)
        gallery = blobs.put(png((384,288)))
        original = {'recipe':RECIPE,'documents':docs,'originals':[{'url':CANONICAL,'image':gallery,'original':gallery}],
                    'linkedMaps':[linked]}
        members={gallery,linked['sha256'],*(item['inventory'] for item in docs),*(page['htmlSha256'] for page in linked['pages'])}
        source = blobs.bundle(canonical(original),members)
        image = png((388,291))
        image_sha = blobs.put(image)
        mark = next(website_map_topo.placemarks(website_map_capture.kml_root(raw_map)))[0]
        receipt = {'marker':mark,'requestedUrl':URL,'finalUrl':FINAL_IMAGE,'capturedAt':'2026-12-04T18:52:36Z',
                   'sha256':image_sha,'bytes':len(image),'pixels':[388,291],'media':'image/png'}
        attachment = {'schema':website_map_topo.SUPPLEMENT,'sourceArchiveSha256':source,'sectorPage':PRIMARY,
                      'mapSha256':linked['sha256'],'images':[receipt]}
        supplement = blobs.bundle(canonical(attachment),[image_sha])
        db = Mock()
        active = {'id':'old-job','input':{'reader':'pinned','sha256':source,'section':PRIMARY},
                  'state':'blocked','due_at':None}
        def result(rows):
            return Mock(fetchall=Mock(return_value=rows))
        observed = [result([{'id':VERSION}]),Mock(),result([]),result([active])]
        db.execute.side_effect = [*observed,Mock(rowcount=1),*observed]
        with (patch.object(source_readers,'foreground_unit') as unit,
              patch.object(source_readers,'submit',return_value='new-job') as submit,
              patch.object(source_readers,'sections',return_value=({PRIMARY:[PRIMARY,ENGLISH]},[],[])),
              patch.object(capture,'fetch',side_effect=AssertionError('went online'))):
            with ZipFile(blobs.path(supplement)) as selected:
                state, registered = source_readers.sector_component(db,selected,supplement,attachment,'uploader-actor')
            self.assertEqual((state,registered['sectorJobId']),('completed','new-job'))
            registration = unit.call_args.args[-1]
            self.assertEqual(registration['role'],'linkedMapTopoSupplement')
            wrong = {**attachment,'images':[{**receipt,'marker':{**mark,'ordinal':2}}]}
            wrong_sha = blobs.bundle(canonical(wrong),[image_sha])
            with ZipFile(blobs.path(wrong_sha)) as selected:
                self.assertEqual(source_readers.sector_component(db,selected,wrong_sha,wrong,'uploader-actor')[1]['reason'],
                                 'linked_map_topo_supplement_placement_mismatch')
            unit.assert_called_once()
            submit.assert_called_once()
            self.assertEqual(submit.call_args.args[-1],'website:'+PRIMARY)
            self.assertEqual(submit.call_args.kwargs['linkedMapTopoSupplement'],supplement)
            handoff = submit.call_args.kwargs
            with ZipFile(blobs.path(handoff['linkedMap'])) as archive:
                result = json.loads(archive.read('manifest.json'))
                self.assertEqual(result['topoImageHolds'],[])
                self.assertEqual(archive.read('sha256/'+result['sha256']),raw_map)
                self.assertEqual(archive.read('sha256/'+result['topoImages'][0]['sha256']),image)
            reopened = [(index,json.loads(blobs.read(doc['inventory']))) for index,doc in enumerate(docs,1)]
            checked = result,{'scope':'sector_access'},[],None,raw_map
            with ZipFile(blobs.path(source)) as archive:
                [reading],holds = read_topo_attachments(blobs.path(handoff['linkedMap']),checked,archive,reopened,original['originals'])
            self.assertFalse(holds)
            self.assertEqual((reading['mapScope'],reading['galleryAgreement']['method']),
                             ('sector_access','whole-rendition-rgb-difference-v1'))
            self.assertEqual((reading['attachment']['sha256'],reading['attachment']['requestedUrl']),(image_sha,URL))
            self.assertEqual((reading['canonicalGallery']['sha256'],reading['canonicalGallery']['url']),(gallery,CANONICAL))

    def test_a_local_frame_difference_keeps_the_rendition_unverified(self):
        self.assertIsNotNone(website_map_topo.compare_renditions(png((384,288)),png((388,291))))
        self.assertIsNone(website_map_topo.compare_renditions(png((384,288)),png((388,291),patch=True)))

    def test_cluster_unmatched_caption_and_competing_placements_do_not_download(self):
        cases = [(map_bytes(marker(URL,FINAL_IMAGE)),'linked_map_topo_multiple_images',LEGEND,'Boulder'),
                 (map_bytes(marker(URL)),'linked_map_topo_gallery_unresolved',LEGEND.replace('Corner','Wrong'), 'Single'),
                 (map_bytes(marker(URL),marker(FINAL_IMAGE)),'linked_map_topo_competing_markers',LEGEND,'Single')]
        for data,reason,caption,kind in cases:
            with self.subTest(reason=reason):
                self.cache.clear()
                docs = self.documents(second_caption=caption,kind=kind)
                with patch.object(capture,'fetch',return_value={'url':FINAL,'data':data}) as fetch:
                    records,waiting = website_map_capture.freeze(docs,VERSION,self.cached)
                self.assertIsNone(waiting)
                self.assertNotIn('topoImages',records[0])
                self.assertEqual(records[0]['topoImageHolds'][0]['code'],reason)
                fetch.assert_called_once_with(website_map_capture.download_url(MAP_ID),kml_limit=website_map_capture.linked_maps.MOST_BYTES-1)

    def test_bad_image_or_oversized_dimensions_stay_a_cited_acquisition_hold(self):
        for data,error in ((b'<html>not an original</html>','linked_map_topo_invalid_image'),
                           (png(),'linked_map_topo_pixel_limit')):
            with self.subTest(error=error):
                self.cache.clear()
                docs = self.documents()
                raw_map = map_bytes(marker(URL))
                with (patch.object(capture,'fetch',side_effect=[{'url':FINAL,'data':raw_map},{'url':URL,'data':data}]),
                      patch.object(website_map_topo,'MAX_PIXELS',10)):
                    records,waiting = website_map_capture.freeze(docs,VERSION,self.cached)
                self.assertIsNone(waiting)
                [held] = records[0]['topoImageHolds']
                self.assertEqual((held['reason'],held['requestedUrl'],held['marker']['ordinal']),(error,URL,1))

    def test_download_limit_keeps_a_located_outstanding_candidate(self):
        docs = self.documents()
        with (patch.object(capture,'fetch',return_value={'url':FINAL,'data':map_bytes(marker(URL))}) as fetch,
              patch.object(website_map_topo,'MAX_SOURCE_IMAGES',0)):
            records,waiting = website_map_capture.freeze(docs,VERSION,self.cached)
        self.assertIsNone(waiting)
        [held] = records[0]['topoImageHolds']
        self.assertEqual((held['code'],held['sourceLimit'],held['outstanding'],held['slot']),
                         ('linked_map_topo_capture_limit',0,1,1))
        self.assertEqual(held['marker']['name'],'North Wall')
        fetch.assert_called_once()
