from contextlib import contextmanager
from hashlib import sha256
from io import BytesIO
import json
from os import environ
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile

import httpx

from read_sector_website import captured
from rockingest_engine import blobs, capture, source_web_capture, website_pitch_capture
from rockingest_engine.web_sector_reading import read_sector
from website_entry_inventory import inventory_rows, record_traces
from website_linked_pitches import bind_document, chapters, read_linked_pitches


def archive_with(data):
    stream = BytesIO()
    with ZipFile(stream, 'w') as archive:
        archive.writestr('sha256/'+sha256(data).hexdigest(), data)
    return ZipFile(stream)


class BindingTests(unittest.TestCase):
    def test_publisher_file_limit_and_transient_response_use_the_existing_capture_contract(self):
        url = 'https://publisher.test/listed.pdf'
        class NoRead(httpx.SyncByteStream):
            def __iter__(self):
                raise AssertionError('oversized response consumed')

        stream = capture.fetch
        oversized = httpx.MockTransport(lambda request: httpx.Response(200, stream=NoRead(), headers={
            'content-type':'application/pdf', 'content-length':str(website_pitch_capture.MAX_BYTES+1)}))
        for transport, reason in [(oversized, 'source_response_too_large'),
                                  (httpx.MockTransport(lambda request:httpx.Response(503)), 'website_http_503')]:
            with self.subTest(reason=reason), httpx.Client(transport=transport) as client, \
                    patch.object(website_pitch_capture,'candidates',return_value=[url]), \
                    patch.object(website_pitch_capture.capture,'fetch',side_effect=lambda address,**options:
                                 stream(address,client=client,validate=lambda target: target,**options)):
                receipts, wait = website_pitch_capture.freeze([], 'edition', lambda version,kind,address,read: read(address))
            if reason == 'website_http_503':
                self.assertEqual(receipts,[])
                self.assertEqual(wait['linkedPitchHold']['requestedUrl'],url)
                self.assertEqual(wait['reason'],reason)
            else:
                self.assertIsNone(wait)
                self.assertEqual(receipts,[{'requestedUrl':url,'code':'linked_pitch_document_capture_failed','reason':reason}])

    def test_title_and_positive_chapter_anchors_are_required_for_indirect_identity(self):
        def entry(number, name, place='Wire Quarry'):
            return {'label': number, 'name': name, 'place': place, 'table': [
                {'publisherRecord': {'collection': 'table', 'sourceSectorId': 'district', 'sourceRowId': 'row-'+number},
                 'citation': {'sourceUrl': 'https://guide.test/sector'}}]}

        def bind(title, sections, routes, direct):
            return bind_document(title,sections,routes,direct,{'https://guide.test/sector'})

        routes = [entry('7','Diamond Slip'), entry('12','Moon Wall'), entry('22','Wild Runner')]
        direct = [{'number': route['label'], 'name': route['name'], 'place': route['place'], 'collection': 'table',
                   'sourceSectorId': 'district', 'sourceRowId': 'row-'+route['label'], 'links': []} for route in routes[1:]]
        lines = [{'text': text, 'page': 1, 'boxPoints': [0, i, 50, i+1]} for i, text in enumerate(
            ['7 / DIAMOND SLIP', '6a; V', 'P1. 6a - Traverse left (8 m).', 'P2. V - Straight up, then move left.',
             '12 / MOON WALL', 'P1. 6b - Climb the crack.', '22 / WILD RUNNER', 'P1. 6c - Climb the ramp.'])]
        reading = list(chapters(lines))
        valid = bind('Guide to Wire Quarry', reading, routes, direct)
        self.assertEqual([(row['label'], proof['binding']) for row, proof in valid], [
            ('7','same_named_sector_and_unique_chapter'), ('12','direct_publisher_row_link'), ('22','direct_publisher_row_link')])
        for title, sections, record_links in [('A different wall', reading, direct), ('Wire Quarry', reading, direct[:1]),
                ('Wire Quarry', [*reading,reading[0]], direct), ('Wire Quarry', [{**reading[0],'name':'Other route'},*reading[1:]], direct)]:
            self.assertNotIn('7',{row['label'] for row, proof in bind(title,sections,routes,record_links)})
        self.assertEqual(bind('Wire Quarry', reading, routes, []), [])
        duplicate = [*routes, {**routes[0], 'table': [
            {**routes[0]['table'][0], 'publisherRecord': {**routes[0]['table'][0]['publisherRecord'], 'sourceRowId':'other'}}]}]
        self.assertNotIn('7', {row['label'] for row, proof in bind('Wire Quarry',reading,duplicate,direct)})


@unittest.skipUnless(environ.get('ROCKINGEST_LINKED_PITCH_SOURCE'), 'requires the sealed bilingual source and linked PDFs')
class ArchivedPitchTests(unittest.TestCase):
    def test_ordinary_capture_replay_and_exact_linked_prose_without_geometry_promotion(self):
        source = Path(environ['ROCKINGEST_LINKED_PITCH_SOURCE'])
        fixture = source/'esp-publisher-linked-references.QwNrnGTy'
        reference = json.loads((fixture/'retrieval.json').read_bytes())
        text_pdf = reference['espinhaco.pdf']
        scan_pdf = reference['cabreira.pdf']
        requested = {item['url']: item for item in (text_pdf, scan_pdf)}
        binary = {text_pdf['url']: (fixture/'espinhaco.pdf').read_bytes(), scan_pdf['url']: (fixture/'cabreira.pdf').read_bytes()}
        with TemporaryDirectory(prefix='linked-website-pitches-') as scratch, patch.dict(environ, {'ENGINE_EVIDENCE_DIR': scratch}):
            documents, bodies = {}, {}
            with ZipFile(source/'parent-modern-route.orttf_7z/modern-panoramas.zip') as archive:
                for item in json.loads(archive.read('manifest.json'))['documents']:
                    if not item['url'].endswith('/espinhaco'):
                        continue
                    inventory = captured(archive, item)
                    documents[item['url']] = inventory
                    frozen_inventory = json.loads(archive.read('sha256/'+item['inventory']))
                    shas = {item['inventory'], frozen_inventory['originalSha256'], frozen_inventory.get('assembledHtmlSha256'),
                            *(i['blob'] for i in item['coverage']['browser'].get('datasets', []))} - {None}
                    for sha in shas:
                        self.assertEqual(blobs.put(archive.read('sha256/'+sha)), sha)
                    bodies[item['url']] = {'document': item, 'hashes': sorted(shas), 'pdfs': [], 'links': [], 'assets': [],
                                            'original': {'url': item['url'], 'sha256': inventory['originalSha256'],
                                                         'original': inventory['originalSha256'], 'image': None}}
            lookups, saved = [], {}

            def response(request):
                url = str(request.url)
                lookups.append(url)
                if url not in requested:
                    return httpx.Response(404)
                if url == text_pdf['url']:
                    return httpx.Response(302, headers={'location':'https://archive.example/publisher-pitches.pdf'})
                return httpx.Response(200, content=binary[url], headers={'Content-Type':'application/pdf'})

            def serve(request):
                if str(request.url) == 'https://archive.example/publisher-pitches.pdf':
                    lookups.append(str(request.url))
                    return httpx.Response(200, content=binary[text_pdf['url']], headers={'Content-Type':'application/pdf'})
                return response(request)

            @contextmanager
            def connect():
                db = Mock()
                db.execute.return_value = []
                yield db

            def retained(version, kind, url, read):
                if kind == 'deterministic_discovery':
                    return {'links': list(documents), 'discoveryRecords': []}
                if kind == 'deterministic_document':
                    return bodies.get(url, {})
                self.assertEqual(kind, 'deterministic_linked_pitch_pdf')
                key = version, url
                if key not in saved:
                    saved[key] = read(url)
                return saved[key]

            stream = capture.fetch
            checked = []
            def public(url):
                checked.append(url)
                return url

            version = {'id': 'edition', 'source_id': 'source', 'kind': 'web', 'scope': 'website', 'url': 'https://www.cabodaroca.pt/'}
            with httpx.Client(transport=httpx.MockTransport(serve)) as client, \
                    patch.object(source_web_capture,'connect',connect), patch.object(source_web_capture,'captured',retained), \
                    patch.object(source_web_capture,'submit_current'), patch.object(source_web_capture.website_map_capture,'freeze',return_value=([],None)), \
                    patch.object(website_pitch_capture.capture,'fetch',side_effect=lambda url,**kwargs:stream(url,client=client,validate=public,**kwargs)):
                state, outcome = source_web_capture.seal(version)
            self.assertEqual(state,'completed')
            self.assertEqual(lookups,checked)
            self.assertIn('https://archive.example/publisher-pitches.pdf',checked)
            self.assertEqual(len(set(lookups)),len(lookups))
            with patch.object(website_pitch_capture.capture,'fetch',side_effect=AssertionError('offline replay')):
                with ZipFile(blobs.path(outcome['sealedOriginalSha256'])) as archive:
                    frozen = json.loads(archive.read('manifest.json'))
                    manifest_pdf = next(item for item in frozen['linkedPitchDocuments'] if item['requestedUrl']==text_pdf['url'])
                    self.assertEqual(manifest_pdf['sha256'],text_pdf['sha256'])
                    self.assertEqual(manifest_pdf['pages'],6)
                    self.assertEqual(archive.read('sha256/'+text_pdf['sha256']),binary[text_pdf['url']])
                    entries = self.assert_prose(archive,frozen,documents)
            corrupted = binary[text_pdf['url']][:-42]
            bad = {**manifest_pdf,'sha256':sha256(corrupted).hexdigest(),'sizeBytes':len(corrupted)}
            with archive_with(corrupted) as truncated:
                result = read_sector(documents.values())
                holds = read_linked_pitches(truncated,{'linkedPitchDocuments':[bad]},list(documents.values()),result['tableClimbs'])
                self.assertIn('linked_pitch_document_incomplete_pdf',{hold['code'] for hold in holds})
                self.assertFalse(any(row.get('linkedPitchReadings') for row in result['tableClimbs']))
            with archive_with(binary[text_pdf['url']]) as unrelated:
                result = read_sector(documents.values())
                read_linked_pitches(unrelated,{'linkedPitchDocuments':[{**manifest_pdf,'requestedUrl':'https://unrelated.test/guide.pdf'}]},
                                    list(documents.values()),result['tableClimbs'])
                self.assertFalse(any(row.get('linkedPitchReadings') for row in result['tableClimbs']))
            ledger = json.loads((source/'current-url-readback/final-ledger.json').read_bytes())
            older = next(row for row in ledger['entries'] if row['number']=='1' and row['place']=='Espinhaço')
            row = entries['1']
            old = next(view for view in older['appearances'] if view['slot']==6)
            photo = {'originalSha256':old['originalSha256'],'pixels':[6587,4392],'sourceHolds':old['issues']}
            with patch('website_entry_inventory.source_appearances.trace',return_value='proof') as staged:
                record_traces(None,'edition',[row],{6:{'reading':photo}}, {}, {(row['place'],row['number'],row['name']):'route'})
            stage, = [call.args for call in staged.call_args_list if call.args[3]['slot']==6]
            self.assertIsNone(stage[4])
            continuation, = [issue for issue in stage[5] if issue['code']=='linked_pitch_final_turn_and_finish_unverified']
            self.assertEqual(continuation['initialAscentCandidateIndices'],[0])
            self.assertEqual(continuation['afterPhotographedPitch'],4)

    def assert_prose(self, archive, manifest, documents):
        published = read_sector(documents.values())
        holds = read_linked_pitches(archive,manifest,list(documents.values()),published['tableClimbs'])
        self.assertIn('linked_pitch_document_no_text_layer',{hold['code'] for hold in holds})
        primary = next(doc['url'] for doc in documents.values() if doc['language']=='pt')
        rows = {r['number']:r for r in inventory_rows(published,primary) if r['place']=='Espinhaço'}
        self.assertEqual(read_linked_pitches(archive,manifest,list(documents.values()),published['tableClimbs']),holds)
        self.assertEqual({r['number']:r for r in inventory_rows(published,primary) if r['place']=='Espinhaço'},rows)
        self.assertEqual(sum(bool(r.get('linkedPitchReadings')) for r in rows.values()),21)
        main, = rows['1']['linkedPitchReadings']
        self.assertEqual(main['binding'],'same_named_sector_and_unique_chapter')
        self.assertEqual([pitch['grade'] for pitch in main['pitches']],['6c','6b','7c','III','V'])
        self.assertEqual([p['movementQuotes'] for p in main['pitches'][-2:]],
                         [['traverse left (8 m)'],['Straight up','move left','finishing on a slab to the top']])
        self.assertTrue(all(line['page']==1 and len(line['boxPoints'])==4 for p in main['pitches'] for line in p['lines']))
        self.assertTrue(all(len(item['links'])==2 for item in main['publisherLinks']))
        third, = rows['3']['linkedPitchReadings'][0]['pitches'][3]['relationships']
        sixth, = rows['6']['linkedPitchReadings'][0]['pitches'][1]['relationships']
        self.assertEqual(third['kind'],'shared_final_pitch')
        self.assertEqual(third['targets'][0]['number'],'8')
        self.assertEqual(sixth['kind'],'shared_part_with_exception')
        self.assertIn('except in the dike',sixth['exceptionQuote'])
        variant, = rows['15.a']['linkedPitchReadings']
        self.assertEqual(variant['binding'],'direct_publisher_row_link')
        self.assertIn('7a+',variant['summaryGradeLines'][0]['text'])
        self.assertEqual(variant['pitches'][0]['grade'],'7b+')
        exits, = variant['pitches'][2]['relationships']
        self.assertEqual({row['number'] for row in exits['targets']},{'16','28','29'})
        return rows
