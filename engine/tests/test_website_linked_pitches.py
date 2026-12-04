from collections import Counter
from contextlib import contextmanager
from hashlib import sha256
from io import BytesIO
import json
from os import environ
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urldefrag
from uuid import uuid4
from zipfile import ZipFile

import httpx

from read_sector_website import captured
from rockingest_engine import blobs, capture, climb_assembly, source_web_capture, website_pitch_capture
from rockingest_engine.db import stable_id
from rockingest_engine.fact_revisions import wire_digest
from rockingest_engine.web_sector_reading import read_sector
from website_entry_inventory import inventory_rows, record_traces
from website_linked_pitches import bind_document, chapters, ordinal_without_name, read_linked_pitches, source_relationships
import website_pitch_records
from website_unnamed import pitch_name_evidence


def archive_with(data):
    stream = BytesIO()
    with ZipFile(stream, 'w') as archive:
        archive.writestr('sha256/'+sha256(data).hexdigest(), data)
    return ZipFile(stream)


class BindingTests(unittest.TestCase):
    def test_explicit_relation_requires_unique_route_and_does_not_convert_advice_or_hypothesis(self):
        peer = {'label':'37','name':'Moon Wall','table':[{'citation':{'sourceUrl':'https://publisher.test/wall'}}]}
        for prose in ['Might join with Moon Wall P3.', 'Does not join with Moon Wall P3.',
                      'Joins with Moon Wall P3, if dry.', 'Same start with the unidentified route.']:
            with self.subTest(prose=prose):
                self.assertEqual(source_relationships(prose,[peer]),[])
        text = 'Climb a groove before joining P3 of Moon Wall.'
        self.assertEqual(source_relationships(text,[]),[])
        self.assertEqual(source_relationships(text,[peer,{**peer,'label':'96'}]),[])
        relation, = source_relationships(text,[peer])
        self.assertEqual((relation['kind'],relation['targets'][0]['pitchOrdinal']),('joins_pitch',3))
        advice, = source_relationships('Set a belay making use of the first bolt of the second pitch of Moon Wall.',[peer])
        self.assertEqual((advice['kind'],advice['sourcePosition'],advice['targets'][0]['boltOrdinal']),('uses_bolt','belay',1))

    def test_numbered_pdf_page_cannot_be_substituted_in_name_question(self):
        source = {'id':'printed-pdf','sha256':'exact-pdf','textSha256':wire_digest('P4. 6a - Climb the crack.')}
        photo = {'id':'photo','sha256':'one-photo'}
        proof = {'tableCitations':[{'language':'pt'},{'language':'en'}],
                 'originals':['one-photo','exact-pdf'],'linkedNumberedPages':[source]}
        self.assertEqual(pitch_name_evidence(proof,[source,photo],[source,photo]),['printed-pdf','photo'])
        for scope in [[photo],[{**source,'id':'other-page'},photo],[{**source,'textSha256':'changed-text'},photo],
                      [source,{**source,'id':'unexpected-extra-page'},photo]]:
            self.assertEqual(pitch_name_evidence(proof,scope,[photo]),[])
        self.assertTrue(ordinal_without_name({'text':'Climb the crack.'}))
        self.assertFalse(ordinal_without_name({'grade':'6a','text':'The Blue Rose. Climb the crack.'}))
        self.assertFalse(ordinal_without_name({'text':'Climb the crack. This pitch is named The Blue Rose.'}))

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
                self.assertIn(kind, ('deterministic_linked_pitch_pdf', 'deterministic_sector_overview'))
                key = version, kind, url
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
                    patch.object(website_pitch_capture.capture,'fetch',side_effect=lambda url,**kwargs:stream(url,**(kwargs | {'client':client,'validate':public}))):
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

    def test_exact_publisher_relationships_and_native_compiler_payload(self):
        source = Path(environ['ROCKINGEST_LINKED_PITCH_SOURCE'])/'parent-linked-pitch-guide.s5gOyHu1'
        if not (bundle := environ.get('ROCKINGEST_ASSEMBLY_TEST_BUNDLE')):
            self.skipTest('requires the pinned climb assembler')
        with TemporaryDirectory(prefix='linked-website-pitch-details-') as scratch, patch.dict(environ, {'ENGINE_EVIDENCE_DIR': scratch}):
            with ZipFile(source/'ordinary-linked-guide.zip') as archive:
                manifest = json.loads(archive.read('manifest.json'))
                documents = [captured(archive,item) for item in manifest['documents']]
                entries = read_sector(documents)['tableClimbs']
                layouts = {}
                read_linked_pitches(archive,manifest,documents,entries,layouts=layouts)
            catalogue = {item['label']:item for item in entries if item['place']=='Espinhaço'}
            def relations(number,ordinal):
                chapter, = catalogue[number]['linkedPitchReadings']
                pitch, = [pitch for pitch in chapter['pitches'] if pitch['ordinal']==ordinal]
                return [(item['kind'],[(target['number'],target.get('pitchOrdinal'),target.get('printedGrade'))
                                      for target in item['targets']]) for item in pitch['relationships']]

            self.assertEqual(relations('1',2),[('joins_at_pitch_end',[('5',1,None)]),('shared_belay',[('5',None,None)])])
            self.assertTrue(catalogue['1']['linkedPitchReadings'][0]['pitches'][1]['relationships'][0]['sharedSection'])
            self.assertEqual(relations('2',1),[('shared_start',[('20',None,None)])])
            self.assertEqual(relations('2',2),[('joins_pitch',[('1',1,None)])])
            self.assertEqual(relations('2',3),[('joins_pitch',[('4',4,None)])])
            self.assertEqual(relations('3',1),[('shared_belay',[('4',1,None)])])
            self.assertEqual(relations('6',1),[('uses_bolt',[('3',2,None)])])
            self.assertEqual(relations('6',2),[('shared_part_with_exception',[('3',None,None)])])
            self.assertEqual(relations('6',3),[('joins_after_pitch',[('8',None,None)])])
            self.assertEqual(relations('15.a',2),[('finishes_at_belay',[('16',2,None)])])
            self.assertEqual(relations('15.a',3),[('exit_alternatives',[('16',None,'V+'),('29',None,'6b'),('28',None,'7b')])])
            group, = catalogue['5']['linkedPitchReadings'][0]['jointPitches']
            common, = group['relationships']
            self.assertEqual((common['sourcePitchOrdinals'],common['targets'][0]['number']),([1,2],'4'))
            self.assertNotIn('pitchOrdinal',common['targets'][0])
            for existing_count in (2,3):
                self.assertEqual(website_pitch_records.linked_pitch_itinerary(catalogue['5'],existing_count),(None,{}))
            entry = catalogue['12']
            itinerary, _ = website_pitch_records.linked_pitch_itinerary(entry,2)
            self.assertIsNotNone(itinerary)
            self.assertEqual(website_pitch_records.linked_pitch_itinerary({**entry,'place':'Elsewhere'},2),(None,{}))
            duplicate = {**itinerary,'printedPitchOrdinals':[1,1,2]}
            self.assertEqual(website_pitch_records.linked_pitch_itinerary({**entry,'linkedPitchReadings':[duplicate]},2),(None,{}))
            baseline, staged = self.stage_retained_pitch(source,entry,layouts)
            self.assertEqual([r for r in staged if r[2]!='source_description'],baseline)
            self.assertEqual(sum(r[2]=='source_description' for r in staged),2)
            with patch.object(climb_assembly,'BUNDLE',Path(bundle)):
                self.check_compiler_payload(baseline,staged,itinerary)

    def stage_retained_pitch(self,source,entry,layouts):
        drawings = [row for row in json.loads((source/'results-candidate/staged-geometry.json').read_bytes())
                    if row['citation']['locator'].get('printedLabel')=='12']
        wide = [row for row in drawings if row['citation']['locator'].get('pitchOrdinal') is None]
        subjects = {row['subject'] for row in wide}
        route, = subjects
        version = {'id':wide[0]['citation']['sourceDocumentId']}
        entity = {'key':route,'name':entry['name'],'kind':'route','path':['cliff','route'],
                  'citation':wide[0]['citation']}
        options = []
        for photo in wide:
            cite = photo['citation']
            slot = cite['locator']['gallerySlot']
            segments = sorted((row for row in drawings if row not in wide and row['citation']['locator']['gallerySlot']==slot),
                              key=lambda row:row['citation']['locator']['pitchOrdinal'])
            self.assertEqual(len(segments),2)
            proof = cite['locator']['repeatedPitchProof']
            line = {'label':'12','repeatedPitchProof':proof,'printedPitchGrades':proof['captionPitchGrades'],
                    'pitchSegments':[[(p['x'],p['y']) for p in row['value']['geometry']['points']] for row in segments]}
            options.append(('photo',cite,{'topo_line':photo['value'],'rock_photo':photo['value']['imageSha256']},line))

        pages = {}
        def db_execute(query, params):
            if query.startswith('INSERT INTO pages'):
                key,edition,unit,number,title,text,url,blob,sha = params
                pages.setdefault(key,{'id':key,'version_id':edition,'unit_id':unit,'number':number,
                                      'title':title,'text':text,'url':url,'blob':blob,'sha256':sha})
            if query.startswith('SELECT * FROM pages'):
                return Mock(fetchone=lambda:pages[params[0]])
        db = Mock(execute=db_execute)
        document = entry['linkedPitchReadings'][0]['document']
        outputs = []
        for layout in ({},layouts,layouts):
            writes = []
            def keep(db,version,unit,entity,subject,cite,values,counts,*,placement=None):
                writes.extend((subject,entity['kind'],field,value,cite,placement) for field,value in values.items())
            with patch.object(website_pitch_records,'register_entities',side_effect=lambda db,graph,version:
                              {item['key']:item['key'] for item in graph['entities']}):
                children,absence = website_pitch_records.stage(db,version,'web',{route:(entity,entry)},{route:options},
                    Counter(),keep,linked_layouts=layout,linked_documents=[(document['sha256'],urldefrag(document['finalUrl'])[0])])
            self.assertEqual(len(children),2)
            self.assertEqual({bool(proof.get('linkedNumberedPages')) for proof in absence.values()},{bool(layout)})
            outputs.append(writes)
        self.assertEqual(outputs[1],outputs[2])
        self.assertEqual(len(pages),1)
        for subject,kind,field,value,cite,placement in outputs[1]:
            if field=='source_description':
                locator = cite['locator']
                self.assertEqual(value,'\n'.join(line['text'] for line in locator['pdfTextLines']))
                self.assertEqual(cite['sourceText'],value)
                self.assertEqual(locator['sourceSha256'],document['sha256'])
                self.assertEqual(locator['catalogueRoute']['sourceRowId'],entry['table'][0]['publisherRecord']['sourceRowId'])
                self.assertEqual(len(locator['pdfRegionPoints']),4)
        return outputs[:2]

    def check_compiler_payload(self,baseline,staged,itinerary):
        source,rock,sector = (str(uuid4()) for _ in range(3))
        route,_,_,_,anchor,_ = baseline[-1]
        edition = anchor['sourceDocumentId']
        def compiled(writes):
            rows,photos = [],[]
            additions = [(route,'route','name',itinerary['routeIdentity']['name'],anchor,None),
                         (rock,'cliff','name','Fixture Rock',anchor,None),
                         (sector,'sector','name','Fixture Sector',anchor,None)]
            for subject,kind,parent in [(route,'route',rock),(rock,'cliff',sector)]:
                additions.append((subject,kind,'subject_relation',{'schemaVersion':1,'contract':'source.subject-relation.v1',
                                  'relation':'parent','targetSourceSubjectId':parent},anchor,None))
            for subject,kind,field,value,cite,_ in [*additions,*writes]:
                revision = stable_id(subject,field,value,cite)
                rows.append({'sequence':len(rows)+1,'receivedAt':'2026-12-01T10:00:00Z','fact':{
                    'sourceSubjectId':subject,'subjectKind':kind,'observationId':revision,'revisionId':revision,
                    'revision':1,'previousRevisionId':None,'sourceVersionId':edition,'operation':'upsert',
                    'field':field,'value':value,'retractionReason':None,'visibility':'PUBLIC','uncertain':False,
                    'verificationNote':None,'citation':cite,'approval':{'kind':'fact_decision'},
                    'derivation':{'origin':'SOURCE','recipe':'fixture','inputs':[],'scannerDerived':False}}})
                if field=='topo_line':
                    sha = value['imageSha256']
                    asset = stable_id('fixture-photo',sha)
                    photos.append({'subjectId':subject,'media':{'id':asset,'assetId':asset,'kind':'PHOTO','status':'READY',
                        'provider':'CATALOG','sha256':sha,'byteSize':100,'mimeType':'image/jpeg','revision':1,'problemIds':[]},
                        'drawing':{'photoId':asset,'photoSha256':sha,'points':value['geometry']['points']}})
            snapshot = {'sourceId':source,'aliases':[],'records':[],'heads':[],'imports':[],'boundaryRecords':[]}
            children = [row[0] for row in writes if row[2]=='pitch_order']
            data = {'sourceId':source,'rows':rows,'snapshot':snapshot,'photos':photos,
                    'settledSubjectIds':[route,rock,sector,*children],'pendingMediaSubjects':[]}
            def assemble(subject):
                output = climb_assembly.compiler('assembleClimb',{**data,'climbSubjectId':subject})
                self.assertTrue(output['records'],output['errors'])
                return output['records']
            for nest in assemble(route):
                snapshot['aliases'].extend([[alias,nest['id']] for alias in nest['aliases']])
                snapshot['records'].append({'record':{**nest['fields'],'id':nest['id'],'revision':1},
                    'independent':False,'createdByHuman':False,'contributions':[],'corrections':{}})
            return [assemble(subject)[0] for subject in children],rows
        before,_ = compiled(baseline)
        after,rows = compiled(staged)
        for ordinal,(prior,current) in enumerate(zip(before,after,strict=True),1):
            old,new = prior['fields'],current['fields']
            item, = [row['fact'] for row in rows if row['fact']['field']=='source_description' and
                     row['fact']['citation']['locator']['pitchOrdinal']==ordinal]
            self.assertEqual(old['description'],'')
            self.assertEqual(new['description'],'Description: '+item['value'])
            self.assertEqual(new['grade'],old['grade'])
            self.assertEqual(new['climb']['drawings'],old['climb']['drawings'])
            self.assertIn(item['revisionId'],current['evidenceIds'])
