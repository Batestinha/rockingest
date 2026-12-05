import hashlib
import json
import socket
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile

import httpx

from rockingest_engine import blobs, capture, source_imports, source_readers, source_web_capture, web_documents, website_map_capture
from rockingest_engine.db import canonical
from rockingest_engine.web_inventory import RECIPE
from rockingest_engine.web_sector_reading import read_sector
import foreground_website_rows
from website_linked_map import MapEvidenceError, check_map, read_map


PRIMARY = 'https://publisher.test/ravina-do-abrigo'
ENGLISH = 'https://publisher.test/en/shelter-ravine'
MAP_ID = '1Gad5YsZ39QPmJhz84o-Er7rExXS2dFg'
OTHER_ID = '1OtherPublicMapOfSomethingElse'
EARTH = '<a href="https://earth.google.com/web/@38.8,-9.5,50a">Visit in Earth</a>'
VERSION = 'v-test'
FINAL = 'https://download.example.test/sector.kml'
CENTER = '<Placemark><name>Ravina do Abrigo</name><Point><coordinates>-9.49,38.78,0</coordinates></Point></Placemark>'
PARKING = '<Placemark><name>Parking</name><Point><coordinates>-9.50,38.78,0</coordinates></Point></Placemark>'
PATH = '<Placemark><name>Acesso</name><LineString><coordinates>-9.50,38.78 -9.49,38.78</coordinates></LineString></Placemark>'


def kml(*rocks, sector_title="Ravina do Abrigo"):
    pins = ''.join(f'<Placemark><name>{rock}</name><Point><coordinates>-9.48,38.78,0</coordinates></Point></Placemark>'
                   for rock in rocks)
    center = CENTER.replace('Ravina do Abrigo',sector_title)
    return (f'<kml xmlns="http://www.opengis.net/kml/2.2"><Document><name>sector {sector_title} </name>'
            f'{center}{PARKING}{PATH}{pins}</Document></kml>').encode()


def link(mid=MAP_ID, label='Mapa do setor'):
    return f'<a href="https://www.google.com/maps/d/edit?mid={mid}&amp;usp=sharing">{label}</a>'


class FrozenWebsiteMapTests(unittest.TestCase):
    def setUp(self):
        evidence = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict('os.environ',{'ENGINE_EVIDENCE_DIR':evidence}))
        self.receipts = {}

    def documents(self, pt=None, en=None, *, title='Ravina do Abrigo', places=('Face A',)):
        pages, hashes, originals = [], set(), []
        rows = ''.join(f'<tr><td>{number}</td><td>{place}</td><td>Traverse</td><td>6a</td></tr>'
                       for number,place in enumerate(places,1))
        for url, locale, anchors in ((PRIMARY,'pt',link()+EARTH if pt is None else pt),
                                     (ENGLISH,'en',link(label='Sector map')+EARTH if en is None else en)):
            html = f"""<html lang="{locale}"><head><link rel="alternate" hreflang="x-default" href="{PRIMARY}">
                <link rel="alternate" hreflang="en" href="{ENGLISH}"></head><body><h1>{title}</h1>{anchors}
                <table><thead><tr><th>#</th><th>Sub Sector</th><th>Route Name</th><th>Grade</th></tr></thead>
                <tbody>{rows}</tbody></table></body></html>"""
            html_sha = blobs.put(html.encode())
            captured = web_documents.capture_page({'url':url,'blob':html_sha})
            inv_sha = captured['inventoryBlob']
            pages.append({'url':url,'language':locale,'inventory':inv_sha,'coverage':captured['inventory']['coverage']})
            originals.append({'url':url,'sha256':html_sha,'original':html_sha,'image':None})
            hashes.update((html_sha,inv_sha))
        return pages, hashes, originals

    def cached(self, version, kind, url, callback):
        key = version, kind, url
        if key not in self.receipts:
            self.receipts[key] = callback(url)
        return self.receipts[key]

    def source_archive(self, captured, records=()):
        pages, hashes, originals = captured
        manifest = {'recipe':RECIPE,'documents':pages,'originals':originals,'discovery':[]}
        if records:
            manifest['linkedMaps'] = records
            hashes |= {record['sha256'] for record in records if 'sha256' in record}
        return blobs.bundle(canonical(manifest),hashes), manifest

    def companions(self, archive_sha, manifest):
        with ZipFile(blobs.path(archive_sha)) as archive:
            return website_map_capture.frozen_companions(archive,manifest,archive_sha,{PRIMARY:[PRIMARY,ENGLISH]})

    def test_cold_seal_and_normal_discovery_reuse_the_capture_offline(self):
        captured = self.documents()
        pages, _, originals = captured
        for page, original in zip(pages, originals, strict=True):
            self.receipts[(VERSION,'deterministic_document',page['url'])] = {
                'document':page,'original':original,'hashes':[page['inventory'],original['sha256']],
                'links':[],'assets':[], 'pdfs':[],
            }
        root = 'https://publisher.test/'
        self.receipts[(VERSION,'deterministic_document',root)] = {'skipped':'fixture_root'}
        self.receipts[(VERSION,'deterministic_discovery',root)] = {'links':[PRIMARY,ENGLISH], 'discoveryRecords':[]}
        version = {'id':VERSION,'source_id':'source-test','kind':'web','url':root,'scope':'website','sha256':None}
        database = self.enterContext(patch.object(source_web_capture,'connect')).return_value.__enter__.return_value
        submit_current = self.enterContext(patch.object(source_web_capture,'submit_current'))
        with patch.object(source_web_capture,'captured',side_effect=self.cached), \
             patch.object(capture,'fetch',return_value={'url':FINAL,'data':kml()}) as fetch:
            state, result = source_web_capture.seal(version)
            self.assertEqual(state,'completed')
            self.assertEqual(source_web_capture.seal(version), (state,result))
        requested = website_map_capture.download_url(MAP_ID)
        fetch.assert_called_once_with(requested,kml_limit=website_map_capture.linked_maps.MOST_BYTES-1)
        self.assertEqual(submit_current.call_count,2)
        self.assertTrue(database.execute.called)
        source_sha = result['sealedOriginalSha256']
        raw_sha = hashlib.sha256(kml()).hexdigest()
        with ZipFile(blobs.path(source_sha)) as archive:
            manifest = json.loads(archive.read('manifest.json'))
            [proof] = manifest['linkedMaps']
            self.assertEqual((proof['sectorPage'],proof['capturedSourceVersionId']),(PRIMARY,VERSION))
            self.assertEqual((proof['sha256'],proof['bytes'],proof['downloadUrl'],proof['finalUrl']),
                             (raw_sha,len(kml()),requested,FINAL))
            self.assertEqual(archive.read('sha256/'+raw_sha),kml())
            self.assertEqual({page['url']:page['inventorySha256'] for page in proof['pages']},
                             {page['url']:page['inventory'] for page in pages})
            for page in proof['pages']:
                self.assertIn(b'mid='+MAP_ID.encode(),archive.read('sha256/'+page['htmlSha256']))
                self.assertEqual([item['kind'] for item in page['links']],['my_map'])
        sealed = {**version,'sha256':source_sha,'media_type':'application/zip'}
        with patch.object(source_readers,'connect') as connect, patch.object(source_readers.operation_modes,'current',return_value='automatic'), \
             patch.object(source_readers,'submit') as submit, patch.object(capture,'fetch',side_effect=AssertionError('replay fetched')):
            db = connect.return_value.__enter__.return_value
            db.execute.return_value.fetchone.return_value = sealed
            state,_ = source_readers.run({'version_id':VERSION,'basis':'basis','input':{'sha256':source_sha,'step':'discover'}})
            self.assertEqual(state,'completed')
            submit.assert_called_once()
            self.assertEqual(submit.call_args.args[2],'website:'+PRIMARY)
            handoff = submit.call_args.kwargs
            self.assertEqual(handoff['linkedMapCapture'],proof)
            self.assertEqual(self.companions(source_sha,manifest)[PRIMARY]['linkedMap'],handoff['linkedMap'])
        with ZipFile(blobs.path(handoff['linkedMap'])) as archive:
            self.assertEqual(json.loads(archive.read('manifest.json'))['sourceArchiveSha256'],source_sha)
            self.assertEqual(archive.read('sha256/'+raw_sha),kml())

    def test_replay_of_a_historical_archive_keeps_explicit_companion_contract(self):
        source_sha, manifest = self.source_archive(self.documents())
        explicit = {'role':'linkedMap','section':PRIMARY,'sha256':'external-frozen-companion'}
        with ZipFile(blobs.path(source_sha)) as archive, patch.object(capture,'fetch',side_effect=AssertionError('offline')):
            self.assertEqual(self.companions(source_sha,manifest),{})
            self.assertEqual(source_readers.section_companions(archive,manifest,[PRIMARY],[explicit]),
                             {PRIMARY:{'linkedMap':explicit['sha256']}})

    def test_camera_only_conflict_and_translation_without_map_never_fetch(self):
        cases = [(EARTH,EARTH,None), (link(),link(OTHER_ID),'linked_map_conflicting_links'),
                 (link()+link(OTHER_ID),link(),'linked_map_conflicting_links'),
                 (link(),EARTH,'linked_map_language_disagreement')]
        for pt,en,expected in cases:
            with self.subTest(expected=expected), patch.object(capture,'fetch',side_effect=AssertionError('no authority to fetch')):
                records, waiting = website_map_capture.freeze(self.documents(pt,en)[0],VERSION,self.cached)
                self.assertIsNone(waiting)
                if expected:
                    [hold] = records
                    self.assertEqual(hold['code'],expected)
                    self.assertEqual({page['url'] for page in hold['pages']},{PRIMARY,ENGLISH})
                else:
                    self.assertEqual(records,[])

    def test_replay_rejects_an_embedded_capture_that_omits_one_sector_page(self):
        captured = self.documents()
        with patch.object(capture,'fetch',return_value={'url':FINAL,'data':kml()}):
            records,_ = website_map_capture.freeze(captured[0],VERSION,self.cached)
        records[0]['pages'] = [page for page in records[0]['pages'] if page['url']==PRIMARY]
        source_sha,manifest = self.source_archive(captured,records)
        with self.assertRaisesRegex(ValueError,'invalid_linked_map_sector_pages'):
            self.companions(source_sha,manifest)

    def test_temporary_download_failure_is_cited_and_success_is_cached(self):
        pages, _, _ = self.documents()
        unavailable = capture.CaptureError('website_http_503',300)
        with patch.object(capture,'fetch',side_effect=[unavailable,{'url':FINAL,'data':kml()}]) as fetch:
            records, waiting = website_map_capture.freeze(pages,VERSION,self.cached)
            self.assertEqual(records,[])
            self.assertEqual(waiting['retryOn'],'service_recovery')
            self.assertEqual(waiting['reason'],'website_http_503')
            hold = waiting['linkedMapHold']
            self.assertEqual(hold['code'],'linked_map_acquisition_failed')
            self.assertEqual(hold['sectorPage'],PRIMARY)
            self.assertFalse(self.receipts)
            result = website_map_capture.freeze(pages,VERSION,self.cached)
            self.assertEqual(result,website_map_capture.freeze(pages,VERSION,self.cached))
            self.assertEqual(fetch.call_count,2)
        self.assertIsNone(result[1])
        self.assertEqual(result[0][0]['finalUrl'],FINAL)

    def test_kml_transport_bounds_each_hop_body_and_rejects_doctype(self):
        requested = website_map_capture.download_url(MAP_ID)
        def addresses(host, *_, **options):
            return [(0,0,0,'',('127.0.0.1' if host=='internal.test' else '8.8.8.8',443))]

        redirect = Mock(return_value=httpx.Response(302,headers={'Location':'http://internal.test/secret'}))
        with (patch.object(capture.socket,'getaddrinfo',side_effect=addresses),
              httpx.Client(transport=httpx.MockTransport(redirect)) as client,
              self.assertRaisesRegex(capture.CaptureError,'source_address_not_public')):
            capture.fetch(requested,kml_limit=16,client=client)
        redirect.assert_called_once()

        class UndeclaredBody(httpx.SyncByteStream):
            def __iter__(self):
                yield b'x' * 32

        for response in (httpx.Response(200,content=b'x'*32),httpx.Response(200,stream=UndeclaredBody())):
            with (patch.object(capture.socket,'getaddrinfo',side_effect=addresses),
                  httpx.Client(transport=httpx.MockTransport(lambda req:response)) as client,
                  self.assertRaisesRegex(capture.CaptureError,'source_response_too_large')):
                capture.fetch(requested,kml_limit=16,client=client)
        dtd = ('<!DOCTYPE kml [<!ENTITY name "name">]><kml xmlns="http://www.opengis.net/kml/2.2">&name;</kml>').encode('utf-16')
        for bad in (b'<html>log in</html>', dtd):
            with self.subTest(bad=bad[:8]), patch.object(capture,'fetch',return_value={'url':FINAL,'data':bad}):
                records, waiting = website_map_capture.freeze(self.documents()[0],VERSION,self.cached)
                self.assertIsNone(waiting)
                self.assertEqual(records[0]['reason'],'linked_map_invalid_kml')
                self.assertEqual(records[0]['finalUrl'],FINAL)
                self.assertNotIn('sha256',records[0])

    def test_temporary_dns_failure_uses_the_same_cited_retry(self):
        pages, _, _ = self.documents()
        error = socket.gaierror(socket.EAI_AGAIN,'temporary DNS failure')
        with patch.object(capture.socket,'getaddrinfo',side_effect=error):
            records,waiting = website_map_capture.freeze(pages,VERSION,self.cached)
        self.assertEqual(records,[])
        self.assertEqual(waiting['retryOn'],'service_recovery')
        self.assertEqual(waiting['linkedMapHold']['detail'],'linked_map_dns_temporary')
        self.assertEqual(waiting['linkedMapHold']['sectorPage'],PRIMARY)

    def test_sparse_map_retains_the_normal_website_inventory_with_a_cited_hold(self):
        captured = self.documents()
        with patch.object(capture,'fetch',return_value={'url':FINAL,'data':kml()}):
            records,_ = website_map_capture.freeze(captured[0],VERSION,self.cached)
        source_sha,manifest = self.source_archive(captured,records)
        handoff = self.companions(source_sha,manifest)[PRIMARY]
        receipt = blobs.path(blobs.put(b'{}'))
        args = SimpleNamespace(sha256=source_sha,source_id='source-test',version_id=VERSION,sector_url=PRIMARY,
                               copy_receipt=receipt,source_settings=None,overview_path=[],
                               linked_map=blobs.path(handoff['linkedMap']),linked_map_capture=handoff['linkedMapCapture'],
                               gallery_supplement=None,gallery_supplement_sha256=None,gallery_readings=None,photo_audit_dir=None)
        version = {'id':VERSION,'sha256':source_sha,'capture_closed':True}
        with (patch.object(foreground_website_rows,'version_record',return_value=version),
              patch.object(foreground_website_rows,'connect'),
              patch.object(foreground_website_rows,'recover_website_receipts',return_value={'receipts':[],'refusals':[]}),
              patch.object(source_imports,'reader_revision',return_value='revision'),
              patch.object(foreground_website_rows.source_appearances,'inventory') as save,
              patch.object(foreground_website_rows,'checked_plates',side_effect=RuntimeError('inventory checkpoint')),
              patch.object(capture,'fetch',side_effect=AssertionError('sealed reader went online')),
              self.assertRaisesRegex(RuntimeError,'inventory checkpoint')):
            foreground_website_rows.run(args)
        _, edition, section, [row], [hold] = save.call_args.args
        self.assertEqual((edition,section),(VERSION,PRIMARY))
        self.assertEqual((row['number'],row['name']),('1','Traverse'))
        self.assertEqual(hold['code'],'linked_map_places_uncorroborated')
        self.assertEqual(hold['sha256'],hashlib.sha256(kml()).hexdigest())
        self.assertEqual({page['url'] for page in hold['pages']},{PRIMARY,ENGLISH})
        self.assertEqual(save.call_args.kwargs['stage'],0)

    def test_publisher_subsectors_corroborate_the_map_without_locating_rocks(self):
        title = 'Espinhaço'
        places = (title,'Perdido','Baieta','Força na Verga','Boulder Moedinhas','Perdido')
        cases = (
            (('Sector Perdido','Setor Baieta','Força na Verga','Boulder Moedinhas',
              'Baieta (Sector)','Unknown 1','Unknown 2','Unknown 3'),True),
            (('Sector Perdido','Perdido (Setor)','Força na Verga'),False),
        )
        for markers, accepted in cases:
            with self.subTest(accepted=accepted):
                self.receipts.clear()
                captured = self.documents(title=title,places=places)
                payload = kml(*markers,sector_title=title)
                with patch.object(capture,'fetch',return_value={'url':FINAL,'data':payload}):
                    records,_ = website_map_capture.freeze(captured[0],VERSION,self.cached)
                source_sha,manifest = self.source_archive(captured,records)
                bundle = blobs.path(self.companions(source_sha,manifest)[PRIMARY]['linkedMap'])
                version = {'id':VERSION,'sha256':source_sha}
                with ZipFile(blobs.path(source_sha)) as archive:
                    docs = [(i,json.loads(archive.read('sha256/'+page['inventory']))) for i,page in enumerate(captured[0],1)]
                    entries = read_sector([doc for _,doc in docs])['tableClimbs']
                    if not accepted:
                        with self.assertRaises(MapEvidenceError) as error:
                            check_map(bundle,version,archive,docs,PRIMARY,title,entries)
                        self.assertEqual(error.exception.code,'linked_map_places_uncorroborated')
                        continue
                    checked = check_map(bundle,version,archive,docs,PRIMARY,title,entries)
                    self.assertEqual(checked[2],['Sector Perdido','Setor Baieta','Força na Verga','Boulder Moedinhas'])
                    sector = {'key':'sector','kind':'sector','name':title,'sourceSubjectId':'sector','parent_key':None}
                    rocks = {name:{'key':str(i),'kind':'cliff','name':name,'sourceSubjectId':str(i),'parent_key':'sector'}
                             for i,name in enumerate(places[1:5],1)}
                    context = {'sector':sector,'mainCliff':None,'rocks':rocks,'photographedFaces':{
                        'Perdido':{'mapSha256':records[0]['sha256'],'markerName':'Sector Perdido','mapPoint':[-9.48,38.78]},
                    }}
                    page = {'id':'page','number':1,'url':PRIMARY}
                    linked_maps = website_map_capture.linked_maps
                    names = {linked_maps.climb_name(place['name']):{place['kind']:{place['key']:place}}
                             for place in rocks.values()}
                    with patch.object(linked_maps,'subjects_by_name',return_value=names):
                        _,audit = read_map(bundle,version,archive,docs,page,context,entries,Mock(),checked=checked)
                    self.assertEqual({(point['place'],point['kind']):point['point'] for point in audit['positions']},
                                     {(title,'sector'):[-9.49,38.78],
                                      ('Força na Verga','cliff'):[-9.48,38.78],
                                      ('Boulder Moedinhas','cliff'):[-9.48,38.78]})

    def test_sparse_ravina_shape_holds_and_sector_center_cannot_position_a_rock(self):
        entries = [{'place':name} for name in ('Ravina do Abrigo','Face A','Face B','Face C')]
        for rocks in ((), ('Face A','Face A','Face A'), ('Face A','Face B','Face C')):
            with self.subTest(rocks=rocks), patch.object(capture,'fetch',return_value={'url':FINAL,'data':kml(*rocks)}):
                self.receipts.clear()
                captured = self.documents()
                records,_ = website_map_capture.freeze(captured[0],VERSION,self.cached)
                source_sha,manifest = self.source_archive(captured,records)
                bundle = blobs.path(self.companions(source_sha,manifest)[PRIMARY]['linkedMap'])
                version = {'id':VERSION,'sha256':source_sha}
                with ZipFile(blobs.path(source_sha)) as archive:
                    docs = [(i,json.loads(archive.read('sha256/'+page['inventory']))) for i,page in enumerate(captured[0],1)]
                    if len(set(rocks)) < 3:
                        with self.assertRaises(MapEvidenceError) as error:
                            check_map(bundle,version,archive,docs,PRIMARY,'Ravina do Abrigo',entries)
                        self.assertEqual(error.exception.code,'linked_map_places_uncorroborated')
                        continue
                    checked = check_map(bundle,version,archive,docs,PRIMARY,'Ravina do Abrigo',entries)
                    sector = {'key':'sector','kind':'sector','name':'Ravina do Abrigo','sourceSubjectId':'sector','parent_key':None}
                    rock = {'key':'rock','kind':'boulder','name':'Ravina do Abrigo','sourceSubjectId':'rock','parent_key':'sector'}
                    face = {**rock,'key':'face','name':'Face A','sourceSubjectId':'face'}
                    context = {'sector':sector,'mainCliff':None,'rocks':{'ravina':rock,'face':face}}
                    page = {'id':'page','number':1,'url':PRIMARY}
                    names = {website_map_capture.linked_maps.climb_name(place['name']):{place['kind']:{place['key']:place}}
                             for place in (rock,face)}
                    with patch.object(website_map_capture.linked_maps,'subjects_by_name',return_value=names):
                        _,audit = read_map(bundle,version,archive,docs,page,context,entries,Mock(),checked=checked)
                    self.assertEqual({point['kind']:point['point'] for point in audit['positions']},
                                     {'sector':[-9.49,38.78],'boulder':[-9.48,38.78]})
                    self.assertEqual(audit['capture']['finalUrl'],FINAL)
