from io import BytesIO
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
from zipfile import ZipFile

from PIL import Image
from fastapi import HTTPException

from read_sector_website import captured, with_trusted_catalogue
from rockingest_engine import blobs, climb_assessment, original_signals, source_readers, web_documents, web_inventory
from rockingest_engine import website_sector_capture as sector
from rockingest_engine import guide_website_assessment as signed
from rockingest_engine.db import canonical, digest, stable_id
from rockingest_engine.web_sector_reading import CATALOGUE_FIELDS, read_sector
from rockingest_guide_observer import website_assessment as consumer


PRIMARY = 'https://guide.test/sector'
OTHER = 'https://guide.test/another-sector'
IMAGE = 'https://guide.test/overview.jpg'
SHORT = 'https://maps.app.goo.gl/example'
VERSION = {'id':'edition','source_id':'source','capture_closed':False,'media_type':'application/zip'}


class FrozenSectorCaptureTests(TestCase):
    def setUp(self):
        evidence = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict('os.environ',{'ENGINE_EVIDENCE_DIR':evidence}))

    def archive(self, sections, originals=()):
        hashes, records = set(), []
        for url, assets in sections.items():
            data = f'''<html lang="pt"><head><link rel="alternate" hreflang="x-default" href="{url}"></head>
                <body><main><h1>Sector</h1>{assets}
                <table><thead><tr><th>#</th><th>Sub Sector</th><th>Route Name</th><th>Grade</th></tr></thead>
                <tbody><tr><td>1</td><td>Face</td><td>Traverse</td><td>6a</td></tr></tbody></table></main></body></html>'''
            ref = blobs.put(data.encode())
            inv = web_documents.capture_page({'url':url,'blob':ref})['inventoryBlob']
            hashes.update((ref,inv))
            records.append({'url':url,'language':'pt','inventory':inv})
        manifest = {'recipe':'website-guidebook-v4','documents':records,'originals':list(originals)}
        sha = blobs.bundle(canonical(manifest),hashes | {x['original'] for x in originals})
        return {**VERSION,'sha256':sha,'original_blob':sha}, manifest

    def test_scoped_missing_resources_do_not_hide_a_complete_sibling(self):
        version, manifest = self.archive({PRIMARY:f'<img src="{IMAGE}"><a href="{SHORT}">Map</a>',OTHER:''})
        with ZipFile(blobs.path(version['sha256'])) as archive:
            with patch.object(web_documents, 'needs_browser', side_effect=AssertionError('live capture')):
                primary, other = [(i,captured(archive,record,frozen_only=True)) for i,record in enumerate(manifest['documents'])]
            first = sector.build(archive,manifest,version,PRIMARY,[primary],None)
            second = sector.build(archive,manifest,version,OTHER,[other],None)
        self.assertFalse(first['complete'])
        self.assertEqual({(hold['code'], hold['url']) for hold in first['holds']},
                         {('sector_capture_unread_link',SHORT),('sector_capture_missing_image',IMAGE)})
        self.assertTrue(second['complete'])
        self.assertFalse(version['capture_closed'])

    def test_unreadable_sibling_inventory_is_reported_without_hiding_other_sectors(self):
        version, manifest = self.archive({PRIMARY:'',OTHER:''})
        manifest['documents'][1]['inventory'] = 'f'*64
        unread = []
        with ZipFile(blobs.path(version['sha256'])) as archive:
            sectors, _, _ = source_readers.sections(archive,manifest,unread=unread)
            with self.assertRaises(KeyError):
                source_readers.sections(archive,manifest)
        self.assertEqual(sectors,{PRIMARY:[PRIMARY]})
        self.assertEqual([(item['code'],item['url']) for item in unread], [('frozen_website_inventory_unread',OTHER)])

    def paginated(self, *, missing_state=False, damaged_state=False, damaged_original=False, orphan=False,
                  duplicate_state=False, first_offset=0, repeated_row=False, foreign_scope=False, changed_row=False):
        bodies = {}

        def retain(raw):
            ref = blobs.put(raw)
            bodies['sha256/'+ref] = raw
            return ref

        def table(body):
            return ('<table><thead><tr>'+''.join(f'<th>{name}</th>' for name in CATALOGUE_FIELDS)+
                    '</tr></thead><tbody>'+body+'</tbody></table>')

        fields = [('1','Face','Traverse','6a'),('2','Face','Second','6b')]
        rows = [''.join(f'<td>{value}</td>' for value in [*values,*['']*8]) for values in fields]
        states = [retain(table(f'<tr>{row}</tr>').encode()) for row in rows]
        target = PRIMARY+('?comp-absent_page=2' if orphan else '?comp-pager_page=2')

        def page(body):
            return (f'<html lang="pt"><head><link rel="next" href="{target}"></head>'
                    f'<body><main><h1>Sector</h1>{table(body)}<div id="comp-pager"></div></main></body></html>').encode()

        original = retain(page(f'<tr>{rows[0]}</tr>'))
        assembled = page(''.join(f'<tr data-capture-state-sha="{ref}" data-capture-row="0">{row}</tr>'
                                 for ref,row in zip(states,rows,strict=True)))
        dataset = []
        for offset,values in enumerate(fields):
            identity = str(0 if repeated_row else offset)
            values = [*values,*['']*8]
            data = dict(zip(CATALOGUE_FIELDS.values(),values,strict=True))
            if changed_row and offset==1:
                data['grade']='7a'
            body = {'dataItems':[{'id':identity,'dataCollectionId':'testCatalogue',
                                 'data':{**data,'_id':identity,'sector1':'foreign' if foreign_scope and offset else 'scope'}}],
                    'pagingMetadata':{'count':1,'total':2,'offset':first_offset if offset==0 else offset,
                                      'hasNext':offset==0,'tooManyToCount':False}}
            dataset.append({'blob':retain(canonical(body)),'url':'https://guide.test/_api/cloud-data/v2/items/query',
                            'count':1,'total':2})
        browser = {'required':True,'complete':True,'datasets':dataset,
                   'tables':[{'index':0,'pages':2,'declaredPages':2,'rows':2,'declaredRows':2}],
                   'states':[{'table':0,'page':i+1,'rows':1,'blob':sha} for i,sha in enumerate(states)]}
        if duplicate_state:
            browser['states'][1]['page'] = 1
        inventory = web_inventory.inventory(assembled,PRIMARY,original_sha=original,browser=browser)
        inventory.update(originalSha256=original,assembledHtmlSha256=retain(assembled))
        record = {'url':PRIMARY,'language':'pt','inventory':retain(canonical(inventory)),
                  'coverage':inventory['coverage']}
        if missing_state:
            del bodies['sha256/'+states[1]]
        if damaged_state:
            bodies['sha256/'+states[1]] = b'changed state member'
        if damaged_original:
            bodies['sha256/'+original] = b'changed primary HTML'
        manifest = {'recipe':'website-guidebook-v4','documents':[record],'originals':[]}
        packet = BytesIO()
        with ZipFile(packet,'w') as archive:
            archive.writestr('manifest.json',canonical(manifest))
            for name,raw in bodies.items():
                archive.writestr(name,raw)
        return packet, manifest, record

    def test_paginated_catalogue_and_capture_completeness_are_separate(self):
        cases = (({},None),({'missing_state':True},'sector_capture_missing_browser_state'),
                 ({'damaged_state':True},'sector_capture_invalid_browser_state'))
        for options,issue in cases:
            with self.subTest(issue=issue):
                packet, manifest, record = self.paginated(**options)
                with ZipFile(packet) as archive, patch.object(web_documents,'capture_page',side_effect=AssertionError('live capture')):
                    page = captured(archive,record,frozen_only=True)
                    version = {**VERSION,'sha256':'a'*64,'original_blob':'a'*64}
                    scope = sector.build(archive,manifest,version,PRIMARY,[(1,page)],None)
                catalogue = read_sector([with_trusted_catalogue(page)])['tableClimbs']
                self.assertEqual([e['table'][0]['publisherRecord']['sourceRowId'] for e in catalogue],['0','1'])
                self.assertEqual([hold['code'] for hold in scope['holds']],[issue] if issue else [])
                self.assertEqual(scope['complete'],issue is None)
                if issue:
                    self.assertEqual(scope['holds'][0]['page'],2)

    def test_orphan_and_untrustworthy_pagination_cannot_supply_rows(self):
        cases = (({'orphan':True},'sector_capture_unresolved_pagination_link'),
                 ({'duplicate_state':True},'sector_capture_repeated_browser_state'),
                 ({'first_offset':1},'sector_capture_invalid_dataset_range'),
                 ({'repeated_row':True},'sector_capture_repeated_dataset_row'),
                 ({'foreign_scope':True},'sector_capture_mixed_dataset_scope'),
                 ({'changed_row':True},'sector_capture_dataset_rows_mismatch'))
        for options,issue in cases:
            with self.subTest(issue=issue):
                packet, _, record = self.paginated(**options)
                with ZipFile(packet) as archive:
                    page = captured(archive,record,frozen_only=True)
                self.assertEqual(set(page['datasetRows']),set())
                self.assertEqual(read_sector([with_trusted_catalogue(page)])['tableClimbs'],[])
                hold, = page['frozenCaptureHolds']
                self.assertEqual((hold['code'],hold['pageUrl']),(issue,PRIMARY))

    def test_corrupted_primary_bytes_raise_typed_capture_hold(self):
        packet, _, record = self.paginated(damaged_original=True)
        with ZipFile(packet) as archive, self.assertRaises(sector.FrozenPageError) as raised:
            captured(archive,record,frozen_only=True)
        self.assertEqual(raised.exception.details['code'],'sector_capture_invalid_page_evidence')
        self.assertEqual(raised.exception.details['component'],'originalHtml')

    def test_partial_catalogue_uses_only_readable_languages_and_keeps_canonical_scope(self):
        from foreground_website_rows import run

        translated = 'https://guide.test/en/sector'
        locales = {'pt':PRIMARY,'en':translated}
        cases = ({'pt':'missing'},{'pt':'invalid'},{'en':'missing'},{'en':'invalid'},
                 {'pt':'missing','en':'invalid'})
        for failures in cases:
            with self.subTest(failures=failures), TemporaryDirectory() as directory:
                path = Path(directory)
                archive_path = path/'capture.zip'
                records, originals = [], {}
                with ZipFile(archive_path,'w') as archive:
                    for language,url in locales.items():
                        html = f'''<html lang="{language}"><head>
                            <link rel="alternate" hreflang="x-default" href="{PRIMARY}">
                            <link rel="alternate" hreflang="pt" href="{PRIMARY}">
                            <link rel="alternate" hreflang="en" href="{translated}"></head>
                            <body><main><h1>Sector</h1><table><thead><tr><th>#</th><th>Sub Sector</th>
                            <th>Route Name</th><th>Grade</th></tr></thead><tbody>
                            <tr><td>1</td><td>Face</td><td>Traverse</td><td>6a</td></tr>
                            </tbody></table></main></body></html>'''.encode()
                        raw = blobs.put(html)
                        originals[url] = raw
                        if failures.get(language)!='missing':
                            archive.writestr('sha256/'+raw,b'invalid original' if language in failures else html)
                        page = web_inventory.inventory(html,url,original_sha=raw)
                        page['originalSha256'] = raw
                        inventory = blobs.put(canonical(page))
                        archive.writestr('sha256/'+inventory,canonical(page))
                        records.append({'url':url,'language':language,'inventory':inventory})
                    archive.writestr('manifest.json',canonical({'recipe':'website-guidebook-v4','documents':records,'originals':[]}))
                sha = blobs.put(archive_path.read_bytes())
                version = {**VERSION,'sha256':sha,'original_blob':sha}
                args = SimpleNamespace(sha256=sha,source_id='source',version_id='edition',sector_url=PRIMARY,
                                       sector_page_urls=list(locales.values()),overview_path=[],source_settings=None,
                                       load_sector_overview=Mock(side_effect=AssertionError('cross-language overview acquisition')),
                                       copy_receipt=path/'receipt.json',output=path/'out.json')
                args.copy_receipt.write_text('{}')
                with (patch('foreground_website_rows.version_record',return_value=version),
                      patch('rockingest_engine.source_imports.reader_revision',return_value='offline-reader'),
                      patch('foreground_website_rows.connect'), patch('foreground_website_rows.register_page') as stage_page,
                      patch('foreground_website_rows.recover_website_receipts',return_value={'receipts':[],'refusals':[]}),
                      patch('foreground_website_rows.source_appearances.inventory') as stage_inventory,
                      patch('foreground_website_rows.checked_plates',side_effect=AssertionError('photo/geometry pipeline')),
                      patch('foreground_website_rows.deliver',side_effect=AssertionError('owner delivery'))):
                    result = run(args)
                scope = result['sectorCapture']
                readable = [lang for lang in locales if lang not in failures]
                self.assertEqual((scope['section'],scope['complete']),(PRIMARY,False))
                self.assertEqual(scope['unreadablePages'],sorted(locales[lang] for lang in failures))
                self.assertEqual([page['language'] for page in scope['pages']],readable)
                self.assertEqual([call.args[2]['language'] for call in stage_page.call_args_list],readable)
                self.assertEqual({(hold['pageUrl'],hold['language'],hold['component'],hold['sha256'],hold['code'])
                                  for hold in scope['holds']},
                                 {(locales[lang],lang,'originalHtml',originals[locales[lang]],
                                   f'sector_capture_{kind}_page_evidence') for lang,kind in failures.items()})
                args_saved, kwargs_saved = stage_inventory.call_args
                self.assertEqual((args_saved[2],kwargs_saved['stage'],kwargs_saved['capture_scope']),(PRIMARY,0,scope))
                self.assertEqual(len(args_saved[3]),len(readable))
                if readable:
                    row, = args_saved[3]
                    self.assertEqual(row['table'][0]['fields']['Grade'],'6a')
                    self.assertEqual(row['source']['sourceUrl'],locales[readable[0]])
                    self.assertIn('sector_capture_page_evidence_incomplete',row['assemblyErrors'])
                self.assertEqual(result['nativeAssemblies'],[])

    def test_exact_late_image_changes_scope_without_rebinding_original(self):
        version, manifest = self.archive({PRIMARY:f'<img src="{IMAGE}"><a href="{IMAGE}">Overview</a>'})
        image = BytesIO()
        Image.new('RGB',(16,16)).save(image,'JPEG')
        ref = blobs.put(image.getvalue())
        overview = {'url':IMAGE,'sha256':ref,'section':PRIMARY,'sourceArchiveSha256':version['sha256'],
                    'pageUrls':[PRIMARY],'supplementSha256':'b'*64, 'requestedUrl':IMAGE, 'finalUrl':IMAGE,
                    'redirectUrls':[IMAGE]}
        with ZipFile(blobs.path(version['sha256'])) as archive:
            docs = [(1,captured(archive,manifest['documents'][0],frozen_only=True))]
            old = sector.build(archive,manifest,version,PRIMARY,docs,None)
            wrong = sector.build(archive,manifest,version,PRIMARY,docs,None,overview_images=[{**overview,'pageUrls':[OTHER]}])
            new = sector.build(archive,manifest,version,PRIMARY,docs,None,overview_images=[overview])
            self.assertEqual(new,sector.build(archive,manifest,version,PRIMARY,docs,None,overview_images=[overview]))
        self.assertEqual(old,wrong)
        self.assertFalse(old['complete'])
        self.assertTrue(new['complete'])
        self.assertNotEqual(old['evidenceSha256'],new['evidenceSha256'])
        self.assertEqual(new['originalSha256'],old['originalSha256'])
        self.assertEqual(new['images'][0]['acquisition']['supplementSha256'],'b'*64)

    def test_acquisition_roundtrips_from_ordinary_scope_through_signed_roles_and_consumer(self):
        original = 'https://static.wixstatic.com/media/object.jpg'
        rendition = original+'/v1/fit/w_800,h_600/object.jpg'
        version, source_manifest = self.archive({PRIMARY:f'<img src="{original}"><a href="{rendition}">Overview</a>'})
        bodies = []
        for colour in ('red','blue'):
            raw=BytesIO()
            Image.new('RGB',(16,16),colour).save(raw,'JPEG')
            bodies.append(blobs.put(raw.getvalue()))
        supplement = 'b'*64
        proof = {'requestedUrl':original,'finalUrl':rendition,'redirectUrls':[original,rendition]}
        overview = {'url':original,'sha256':bodies[0],'section':PRIMARY,'sourceArchiveSha256':version['sha256'],
                    'pageUrls':[PRIMARY],'supplementSha256':supplement,**proof,
                    'renditions':[{'url':rendition,'sha256':bodies[1],'requestedUrl':rendition,
                                   'finalUrl':rendition,'redirectUrls':[rendition]}]}
        with ZipFile(blobs.path(version['sha256'])) as archive:
            doc=captured(archive,source_manifest['documents'][0],frozen_only=True)
            scope=sector.build(archive,source_manifest,version,PRIMARY,[(1,doc)],None,overview_images=[overview])
        self.assertTrue(scope['complete'])
        bound={'section':PRIMARY,'capture':scope,'entries':[],'sector_subject':'sector'}
        page={'url':PRIMARY,'number':1,'sha256':doc['originalSha256'],'text':'\n'.join(block['text'] for block in doc['blocks'])}
        db=Mock()
        db.execute.side_effect=lambda sql,args: Mock(fetchone=lambda: page if sql.startswith('SELECT url,') else bound,
            fetchall=lambda:[{'element':'guidebook_map','name':'Sector','subjects':['sector'],
                              'dependency':'a'*64,'pending':True}])
        edition={**version,'media_type':'application/zip','source_id':'source'}
        item,specs,manifest = signed.packets(db,edition,'inventory')[0]
        transaction=[]
        for spec in specs:
            ref=digest([item['key'],spec])
            raw,mime,source_sha=signed.read(db,edition,'inventory',item['key'],{'id':ref,**spec})
            transaction.append({'evidenceId':ref,'itemKey':item['key'],'kind':'image' if mime=='image/jpeg' else 'websiteData',
                                'sourceSha256':source_sha,'representation':spec['kind'],
                                'websiteRole':spec['role'],'websitePage':spec['page'],
                                **({'websiteData':json.loads(raw)} if mime=='application/json' else {})})
        case={k:manifest[k] for k in ('sourceId','editionId','editionSha256','inventoryId','section','field','name','number','place')}
        case['sourceLocation']={'captureItemKey':item['key'],'accountingKey':item['questionKey']}
        observed=consumer.binding(case,transaction)
        self.assertEqual(observed,manifest)
        self.assertEqual({row['sha256']:row['supplementSha256'] for row in observed['originals'] if 'acquisition' in row},
                         dict.fromkeys(bodies,supplement))
        lead=next(row for row in observed['originals'] if row['url']==original)
        self.assertEqual(lead['acquisition'],{**proof,'supplementSha256':supplement})

        def rekey(changes):
            changed=deepcopy(transaction)
            new=changed[-1]['websiteData']
            image=next(row for row in new['originals'] if row['id']==lead['id'])
            previous=image.pop('id')
            changes(image)
            image['id']=digest([item['key'],image])
            next(row for row in changed if row['evidenceId']==previous)['evidenceId']=image['id']
            new['originalsSha256']=digest([{key:value for key,value in row.items() if key!='id'} for row in new['originals']])
            return changed

        self.assertIsNotNone(consumer.binding(case,rekey(lambda image:image.pop('acquisition'))))
        self.assertIsNone(consumer.binding(case,rekey(lambda image:image.update(supplementSha256='f'*64))))
        self.assertIsNone(consumer.binding(case,rekey(lambda image:image['acquisition'].update(
            redirectUrls=[original,'https://static.wixstatic.com/media/foreign.jpg',rendition]))))
        stale={key:value for key,value in specs[-1].items() if key!='originalsSha256'}
        with self.assertRaises(HTTPException) as error:
            signed.read(db,edition,'inventory',item['key'],{'id':digest([item['key'],stale]),**stale})
        self.assertEqual(error.exception.detail,'website_assessment_scope_stale')
        answer={'observations':[{'evidenceId':row['id'],'reading':'other_source_image' if row['kind']==consumer.IMAGE
                                  else 'context_only','detail':'Source inspected.'} for row in manifest['originals']]}
        _,checks=consumer.audit(case,answer,manifest)
        self.assertEqual(next(row['acquisition'] for row in checks['originalsOpened'] if row['id']==lead['id']),lead['acquisition'])

    def test_existing_planner_records_both_ordinary_questions_for_an_open_zip(self):
        version = {**VERSION,'sha256':'a'*64,'original_blob':'a'*64}
        page = {'id':stable_id(VERSION['id'],'published-page',PRIMARY),'number':1,'sha256':'a'*64,'url':PRIMARY,
                'image_blob':None,'text':'Sector','title':'Sector'}
        account = {'schema':sector.SCHEMA,'section':PRIMARY,'evidenceSha256':'c'*64,'originalSha256':version['sha256'],
                   'complete':False,'holds':[{'code':'sector_capture_missing_image','url':IMAGE}],
                   'images':[],'pages':[{'url':PRIMARY,'sha256':page['sha256'],'links':[]}]}
        db = Mock()
        db.execute.return_value.fetchall.return_value = [page]
        db.execute.return_value.fetchone.return_value = None
        for kind, element in (('SECTOR','guidebook_map'),('ROUTE','location')):
            candidate = {'id':'place','subjectId':'subject','records':[{'fields':{'kind':kind}}],
                         'missing':[element],'dependencies':['subject'],'_foreground':True}
            with (patch.object(sector,'current',return_value=account),
                  patch('rockingest_engine.climb_omission_evidence.questions',return_value=[]),
                  patch.object(original_signals, 'absence_blockers', return_value=['original_links_pending']) as existing,
                  patch.object(climb_assessment,'foreground_unit',return_value='work-id') as create,
                  patch('rockingest_engine.climb_requirements.require', return_value={'state':'pending','reason':None}),
                  patch('rockingest_engine.climb_preparation.reopen_superseded')):
                self.assertIsNone(climb_assessment.omissions(db,version,candidate))
            existing.assert_called_once()
            self.assertIn('original_links_pending', candidate['errors'])
            data = create.call_args.args[4]
            self.assertEqual((create.call_args.args[2],data['elements']),('climb_assess',[element]))
            self.assertFalse(data['sourceCaptureClosed'])
            self.assertEqual(data['sectorCapture']['holds'],account['holds'])
            assessment = {'element':element,'status':'ABSENT','reason':'Single available page','pageIds':[page['id']]}
            with patch.object(climb_assessment,'foreground_unit') as verify, patch.object(climb_assessment,'audit') as audit:
                climb_assessment.commit(db,{'id':'work','kind':'climb_assess','input':data},
                                        {'assessments':[assessment]},dispatch=False)
            verify.assert_not_called()
            self.assertEqual(audit.call_args.args[-1]['absenceRefused'],['sector_capture_evidence_incomplete'])

    def test_sector_access_map_preserves_any_marker_naming_the_climb_or_rock(self):
        marker = {'name':'Ravina', 'kind':'place'}
        relevant = {'name':'Placa do ricochete', 'kind':'place'}
        identity = original_signals.location_identity({'name':'Linha de tiro'}, ['Placa do ricochete'])
        for markers, expected in (([marker], []), ([marker, relevant], ['original_location_signal:1'])):
            link = {'kind':'my_map', 'targetScope':'sector', 'map':{'markers':markers}}
            evidence = [{'id':'page', 'originalLinks':[link]}]
            self.assertEqual(original_signals.refused('location', evidence, identity), expected)
