"""Normal HTTP authorization and immutable scope for the guide observer."""
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import UUID

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from rockingest_engine import api, blobs, guide_observer, guide_observer_evidence as evidence, guide_review_source


def uid(n):
    return str(UUID(int=n))


SOURCE, EDITION, INVENTORY, FOREIGN, OLD, SUBMITTED, CATALOG_EDITION = (uid(i) for i in range(1,8))
ACTOR, FRESH, FRESH_EDITION, OUTSIDER, OUTSIDER_EDITION = (uid(i) for i in range(41,46))
SOURCE_SHA = 'b'*64
OBSERVER = 'observer-read-token-example-01234'
ADMIN = 'engine-write-credential-example-01'


def png():
    with BytesIO() as data:
        Image.new('RGB',(16,12),(90,110,120)).save(data,'PNG')
        return data.getvalue()


def retained(original, crop):
    return {'versionId':EDITION,'entries':[
        {'place':'Arches','number':'8','name':'Corner','subjectId':uid(10),'climbId':uid(11),
         'ownerReceipt':{'revision':3,'payloadSha256':'e'*64},'source':{'page':5,'panel':1},
         'pendingWork':[{'key':uid(20),'element':'physical_rock','reason':'Physical rock unresolved'}],
         'assemblyErrors':['pending_work:physical_rock','owner_link_held'],
         'allViewsChecked':False,'appearances':[
             {'page':5,'slot':1,'number':'8','trace':'blocked','originalSha256':original,'issues':[
                 {'code':'shared_finish_ambiguous','originalSha256':original,'crop':{
                     'sha256':crop,'sourceOriginalSha256':original,'sourcePixelBox':[10,20,26,32],'pixels':[16,12]}}]},
             {'page':5,'slot':1,'number':'8','trace':'verified','source':{'page':5},
              'originalSha256':original,'panel':{'panelId':'right'},'publicationCheck':None},
         ]},
        {'place':'Arches','number':'10','name':'Bay','source':{'page':6,'panel':1},'appearances':[]},
    ],'sections':[{'section':'Arches','unresolved':[{'code':'layout_unrecognized','page':3}]}]}


class Q:
    def __init__(self,test):
        self.test = test
        self.commands = []

    def edition(self,ids):
        owners = {(SOURCE,EDITION):None,(FOREIGN,OLD):None,(SUBMITTED,CATALOG_EDITION):None,
                  (FRESH,FRESH_EDITION):ACTOR,(OUTSIDER,OUTSIDER_EDITION):uid(71)}
        if ids not in owners:
            return None
        sha = self.test.website_sha if ids[0]==SOURCE and self.test.website_sha else (
            SOURCE_SHA if ids[0] in (SOURCE,SUBMITTED) else 'a'*64)
        return {'id':ids[1],'source_id':ids[0],'current':ids[1]!=OLD,'sha256':sha,'original_blob':sha,
                'actor_id':owners[ids],'parent_id':None,'capture_closed':self.test.capture_closed,
                'media_type':'application/zip' if ids[0]==SOURCE and self.test.website_sha else 'application/pdf',
                'retired_at':None,'inventoried':self.test.inventoried}

    def execute(self,sql,params=()):
        self.commands.append((sql,params))
        if sql.startswith('SET TRANSACTION'):
            rows = []
        elif 'current_setting(' in sql:
            rows = [{'lane':self.test.lane}]
        elif 'v.source_id=ANY' in sql:
            self.test.assertEqual(params[2],[ACTOR])
            rows = [self.edition((SUBMITTED,CATALOG_EDITION)),self.edition((FRESH,FRESH_EDITION))]
        elif 'SELECT v.id,v.source_id' in sql:
            row = self.edition(tuple(map(str,params)))
            rows = [row] if row else []
        elif 'SELECT i.section,i.inventory_id,i.updated_at' in sql:
            rows = [{'section':self.test.website_section,'inventory_id':INVENTORY,'updated_at':datetime.now(timezone.utc)}]
        elif 'AS current_metadata' in sql:
            rows=[{'section':self.test.website_section,'current_metadata':
                {'id':INVENTORY,'ordinal':2,'basis':'f'*64,'evidence':None,'stage':0 if self.test.refresh else 3,'entries':2},
                'retained_optical':{'id':OLD,'ordinal':1,'basis':'e'*64,'evidence':None,'stage':1,'entries':2} if self.test.refresh else None,
                'retained_settled':None}]
        elif 'octet_length(u.input' in sql:
            rows = [{'section':self.test.website_section,'basis':'f'*64,'stage':0 if self.test.refresh else 3,'count':2,'bytes':1000,
                     'website_scope_ready':bool(self.test.assessment)}] if str(params[1])==INVENTORY else []
        elif "AS sector_subject FROM source_import_sections" in sql and self.test.assessment:
            rows = [self.test.assessment]
        elif "input->'climb'->>'name' AS name" in sql and self.test.assessment:
            rows = self.test.assessment['jobs']
        elif sql.startswith('SELECT url,sha256,text,number FROM pages') and self.test.assessment:
            rows = [self.test.assessment['page']]
        elif 'SELECT 1 FROM units' in sql:
            rows = [{'exists':1}] if str(params[0])==OLD else []
        elif 'SELECT 1 FROM source_import_sections' in sql:
            rows = [{'exists':1}] if str(params[1])==INVENTORY else []
        elif 'FROM source_import_runs' in sql and 'input->>section' not in sql and 'LIMIT 12' in sql:
            rows=[{'id':uid(79),'state':'blocked','basis':'c'*64,'step':'numbered_pdf',
                   'reason':'reader_unresolved','phase':'read original'}]
        elif 'SELECT payload_sha256,revision FROM climb_outbox' in sql:
            ack = self.test.source['entries'][0]['ownerReceipt']
            rows = [{'payload_sha256':ack['payloadSha256'],'revision':ack['revision']}]
        elif 'SELECT DISTINCT ON (o.climb_id)' in sql:
            rows = [self.test.review_record] if self.test.review_record else []
        elif 'SELECT r.id,r.payload,r.sha256 FROM source_fact_revisions r' in sql:
            self.test.assertEqual(params[1:],(SOURCE,EDITION))
            rows = [row for row in self.test.review_fact_rows if row['id'] in params[0]]
        elif 'FROM pages p' in sql:
            rows = [{'id':uid(30),'number':5,'sha256':self.test.text_sha,'blob':self.test.text_sha,'captured_sha':self.test.text_sha}]
        elif 'source_capture_companion' in sql:
            assert str(params[1])==EDITION and params[0]==params[2]==self.test.website_sha
            rows = self.test.companions
        elif sql.startswith('SELECT input FROM units') and self.test.website_sha:
            rows = [{'input':{'entries':self.test.physical_entries}}]
        elif sql.startswith("SELECT input->'entries' AS entries"):
            rows = [{'entries':self.test.physical_entries}]
        elif "kind='source_appearance_trace'" in sql:
            rows = self.test.physical_traces
        elif 'FROM facts f JOIN' in sql and self.test.website_sha:
            rows = []
        else:
            raise AssertionError(sql)
        return SimpleNamespace(fetchone=lambda:next(iter(rows),None),fetchall=lambda:rows)


class GuideObserverAPI(unittest.TestCase):
    def setUp(self):
        self.temp = self.enterContext(TemporaryDirectory(prefix='guide-observer-'))
        path = Path(self.temp)
        grant = path/'grant.json'
        grant.write_text(json.dumps({'token':OBSERVER,'evidenceSigningKey':'59'*32,'editions':[{'sourceId':SOURCE,'editionId':EDITION},
                                                                {'sourceId':FOREIGN,'editionId':OLD}],
                                     'originals':[SOURCE_SHA],'intakeActors':[ACTOR]}))
        admin = path/'admin'
        admin.write_text(ADMIN)
        self.enterContext(patch.dict(os.environ,{'ENGINE_GUIDE_OBSERVER_GRANT_FILE':str(grant),'ENGINE_TOKEN_FILE':str(admin),
            'ENGINE_EVIDENCE_DIR':self.temp,'ROCKINGEST_DETERMINISTIC_IMPORTS':'qualification'}))
        self.lane = 'foreground'
        self.website_sha = None
        self.refresh = False
        self.website_section = 'Arches'
        self.companions = []
        self.assessment = None
        self.physical_entries = []
        self.physical_traces = []
        self.capture_closed = self.inventoried = True
        self.text_sha = blobs.put(b'Corner 6A moves right\n')
        self.original = 'd'*64
        self.raw = png()
        self.crop = blobs.put(self.raw)
        self.source = retained(self.original,self.crop)
        self.review_record = None
        self.review_fact_rows = []
        self.db = Q(self)

        @contextmanager
        def connect():
            yield self.db

        self.enterContext(patch.object(guide_observer,'connect',connect))
        self.projection = self.enterContext(patch.object(guide_observer.source_appearances,'report',side_effect=lambda *a,**k:deepcopy(self.source)))
        self.client = TestClient(api.app)
        self.headers = {'X-Guide-Observer-Token':OBSERVER}
        self.root = guide_observer.PREFIX
        self.section = f'{self.root}/editions/{SOURCE}/{EDITION}/sections'
        self.items = self.section+f'/{INVENTORY}/items'

    def get(self,path,**query):
        return self.client.get(path,headers=self.headers,params=query)

    def evidence(self,target,spec,item,snapshot,capability=None):
        return self.client.get(target,headers={**self.headers,'X-Guide-Evidence-Capability':
            spec['capability'] if capability is None else capability},params={'item':item,'snapshot':snapshot})

    def test_scoped_output_fields_follow_the_receipted_record(self):
        source = self.source['entries'][0]
        self.review_record = {'climb_id':source['climbId'],'revision':3,'payload_sha256':'e'*64,'revision_id':uid(89),
                              'operation':'UPSERT','root':{'fields':{'name':'Corner','grade':{'value':'6c'},
            'sources':[{'sourceId':SOURCE,'subjectId':source['subjectId']}],
            'information':{'classifications':[{'sourceId':SOURCE,'kind':'STYLE','text':'Adventure'}]},'media':[]}}}
        result = self.get(self.items).json()
        item = next(i for i in result['items'] if i.get('climbId')==source['climbId'])
        self.assertEqual(item['reviewOutput']['classifications'],[{'kind':'STYLE','text':'Adventure'}])
        self.assertEqual(item['reviewOutput']['documentaryOriginals'],[])
        self.assertEqual(item['reviewOutput']['grade'],'6c')
        self.assertEqual(item['reviewOutput']['revisionId'],uid(89))
        self.review_record['revision'] = 2
        changed = self.get(self.items).json()
        self.assertNotEqual(changed['snapshot'],result['snapshot'])
        self.assertFalse(any('reviewOutput' in i for i in changed['items']))

    def test_receipted_source_grade_and_effective_rating_have_separate_evidence(self):
        source = self.source['entries'][0]
        table,photo,unreferenced = (uid(i) for i in (84,85,86))
        grade = '7a+'
        source['linkedPitchReadings'] = [{'document':{'sha256':'5'*64},
            'printedPitchOrdinals':[1,2,3],'jointPitches':[{'ordinals':[1,2]}],
            'summaryGradeLines':[{'page':5,'text':'6b, 7a+, 6c'}]}]
        readings = [{'id':f'grade-{i}','kind':kind,'text':reading,'sourceId':owner,'evidenceIds':[ev]}
                    for i,(kind,reading,owner,ev) in enumerate((
                        ('TABLE',grade,SOURCE,table),('PHOTO_CAPTION',grade,SOURCE,photo),
                        ('TABLE','6a',SOURCE,unreferenced),('TABLE','7c',FOREIGN,table)))]
        findings = [{'kind':'unclear','printed':'6b, 7a+, 6c','page':5,'entryGrade':'7a+, 6c'}]
        self.review_record = {'climb_id':source['climbId'],'revision':3,'payload_sha256':'e'*64,'revision_id':uid(89),
                              'operation':'UPSERT','root':{'evidenceIds':[table,photo],'fields':{'name':'Corner','grade':None,
            'sources':[{'sourceId':SOURCE,'subjectId':source['subjectId']}],
            'information':{'gradeReadings':readings},'sourceGradeFindings':findings}}}
        item = next(i for i in self.get(self.items).json()['items'] if i.get('climbId')==source['climbId'])
        output = item['reviewOutput']
        self.assertIsNone(output['effectiveGrade'])
        self.assertEqual([(r['kind'],r['text'],r['evidenceIds']) for r in output['printedGradeReadings']],
                         [('TABLE',grade,[table]),('PHOTO_CAPTION',grade,[photo])])
        self.assertTrue(output['gradeReadingsUnverified'])
        self.assertEqual(output['gradeFindings'],findings)
        self.assertEqual(output['linkedPitchContext'],[{'originalSha256':'5'*64,'printedOrdinals':[1,2,3],
                        'quotedGradeSummaries':[{'page':5,'quote':'6b, 7a+, 6c'}],'jointlyDescribedOrdinals':[[1,2]]}])

    def test_receipted_publisher_history_and_equipment_require_exact_source_revisions(self):
        from test_guide_capture_coverage import SECTOR,original_capture
        from rockingest_engine.db import stable_id
        from rockingest_engine.fact_revisions import wire_digest

        row = self.source['entries'][0]
        self.website_section = SECTOR
        self.website_sha,_ = original_capture()
        locator = {'sourceUrl':SECTOR,'sourceSha256':'7'*64,'block':'53','domPath':'table:nth-of-type(1) > tr:nth-of-type(1)',
                   'stateSha256':'8'*64,'stateRow':2}
        row['source'] = locator
        dataset = {'collection':'publisher','sourceSectorId':'A','sourceRowId':'route-2','datasetSha256':'a'*64}
        cite = {'pageId':str(stable_id(EDITION,'published-page',SECTOR)),
                'locator':{'sourceUrl':SECTOR,'sourceSha256':locator['sourceSha256'],
                                           'sourceBlock':locator,'publisherRecord':dataset}}
        actor,date,wall,retro,independent,outside = (uid(i) for i in range(80,86))
        history = 'Ana Costa, Manuel Alves'
        for ref,field,value in ((actor,'opened_by',history),(date,'opened_at','6/24/05'),
                                (wall,'equipment_condition','Bolt Conditions: No bolts'),
                                (retro,'equipment_condition','Rebolted: Yes (titanium; 2022 MB)'),
                                (outside,'equipment_condition','Rebolted: Yes')):
            fact = {'revisionId':ref,'sourceSubjectId':row['subjectId'],'sourceVersionId':EDITION,
                    'field':field,'value':value,'operation':'upsert','uncertain':False,'citation':cite}
            self.review_fact_rows.append({'id':ref,'payload':fact,'sha256':wire_digest(fact)})
        def claim(value,ref,**fields):
            return {'text':value,'sourceId':SOURCE,'evidenceIds':[ref],**fields}
        self.review_record = {'climb_id':row['climbId'],'revision':3,'payload_sha256':'e'*64,'revision_id':uid(89),
            'operation':'UPSERT','root':{'evidenceIds':[actor,date,wall,retro],'fields':{'name':'Corner',
            'sources':[{'sourceId':SOURCE,'subjectId':row['subjectId']}], 'information':{
                'history':[claim(history,actor,kind='OPENED'),claim('6/24/05',date,kind='OPENED',dateText='6/24/05'),
                           claim('Independent owner history',independent,kind='OPENED',sourceId=FOREIGN),
                           claim('Same name, different event',actor,kind='REBOLTED')],
                'equipment':[claim('Bolt Conditions: No bolts',wall),claim('Rebolted: Yes (titanium; 2022 MB)',retro)]}}}}
        def read():
            target = next(i for i in self.get(self.items).json()['items'] if i.get('climbId')==row['climbId'])
            return target['reviewOutput']['publisherInformation']
        result = read()
        self.assertEqual({label:entries['claims'][0]['value'] for label,entries in result.items()},
                         {'Opened by':history,'Date':'6/24/05','Bolt Conditions':'No bolts','Rebolted':'Yes (titanium; 2022 MB)'})
        self.assertTrue(all(entry['complete'] for entry in result.values()))
        self.assertEqual(result['Opened by']['claims'][0]['citations'][0]['factRevisionId'],actor)
        self.assertEqual(result['Date']['claims'][0]['citations'][0]['publisherRecord'],dataset)
        self.review_record['root']['fields']['information']['equipment'][1]['evidenceIds'] = [outside]
        self.review_fact_rows[0]['sha256'] = '0'*64
        condition = self.review_fact_rows[2]
        condition['payload']['citation'] = {**cite,'pageId':uid(31)}
        condition['sha256'] = wire_digest(condition['payload'])
        result = read()
        self.assertFalse(result['Rebolted']['complete'])
        self.assertFalse(result['Opened by']['complete'])
        self.assertFalse(result['Bolt Conditions']['complete'])
        self.assertTrue(result['Date']['complete'])

    def test_documentary_witness_requires_the_original_and_unique_authored_subject(self):
        place = 'https://publisher.test/sector'
        row = {'key':'a'*64,'kind':'tableRow','name':'Far Ridge','number':'7','place':'Spur','status':'captured',
               'publisherRecord':{'collection':'routes','sourceSectorId':'sector','sourceRowId':'r7','datasetShas':['4'*64]},
               'locator':{'language':'pt','sourceUrl':place},
               'cells':[{'label':'Name','text':'Far Ridge','column':2,'status':'captured'}]}
        photo = {'key':'b'*64,'kind':'gallery','caption':'Ana Nunes a entrar no crux da Far Ridge. Foto de Paulo Matos.',
                 'title':'Ana Nunes','status':'captured','slot':3,'slug':'far-ridge','binding':['photo-scope'],
                 'originalSha256':'6'*64,'originalStatus':'bound','locator':{'language':'pt','sourceUrl':place}}
        translated = {**photo,'key':'c'*64,'caption':'Ana Nunes climbing Far Ridge. Photo by Paulo Matos.',
                      'locator':{'language':'en','sourceUrl':'https://publisher.test/en/sector'}}
        indexed = guide_review_source.index([(row,()),(photo,()),(translated,())])
        result = guide_review_source.documentary(photo,indexed)
        self.assertEqual(result['subject'],{'place':'Spur','number':'7','name':'Far Ridge'})
        self.assertEqual({check['role'] for check in result['checks']},{'caption','catalogue'})
        self.assertEqual(len(result['checks']),3)
        ambiguous = {**row,'key':'d'*64,'number':'8','publisherRecord':None}
        indexed = guide_review_source.index([(row,()),(ambiguous,()),(photo,()),(translated,())])
        self.assertIsNone(guide_review_source.documentary(photo,indexed))
        self.assertIsNone(guide_review_source.documentary({**photo,'originalSha256':None},indexed))
        for unsafe in ({**translated,'originalSha256':'7'*64},
                       {**translated,'caption':'An afternoon at the cliff. Photo by Far Ridge.'},
                       {**translated,'caption':'Ana Nunes climbing the ridge.'},
                       {**translated,'originalProvenance':{'publisherTransform':{'operation':'fit'}}}):
            indexed = guide_review_source.index([(row,()),(photo,()),(unsafe,())])
            self.assertIsNone(guide_review_source.documentary(photo,indexed))

    def test_only_dedicated_get_boundary_and_dynamic_scope(self):
        for headers in ({},{'X-Engine-Token':ADMIN,'X-Engine-Actor':SOURCE}):
            self.assertEqual(self.client.get(self.root+'/editions',headers=headers).status_code,403)
        self.assertEqual(self.client.post(self.root+'/editions',headers=self.headers).status_code,403)
        self.assertEqual(self.client.head(self.root+'/editions',headers=self.headers).status_code,403)
        self.assertEqual(self.client.get('/sources/'+SOURCE+'/import-progress',headers=self.headers).status_code,403)
        self.assertEqual(self.client.post('/uploads',headers=self.headers,json={}).status_code,403)
        self.assertEqual(self.get('/pages/'+SOURCE+'/image').status_code,403)
        editions = self.get(self.root+'/editions').json()['items']
        self.assertEqual({(row['sourceId'],row['editionId'],row['state']) for row in editions},
                         {(SOURCE,EDITION,'ready'),(FOREIGN,OLD,'edition_superseded'),
                          (SUBMITTED,CATALOG_EDITION,'ready'),(FRESH,FRESH_EDITION,'ready')})
        self.assertEqual(self.get(f'{self.root}/editions/{SUBMITTED}/{CATALOG_EDITION}/sections').status_code,200)
        self.assertEqual(self.get(f'{self.root}/editions/{FRESH}/{FRESH_EDITION}/sections').status_code,200)
        self.assertEqual(self.get(f'{self.root}/editions/{OUTSIDER}/{OUTSIDER_EDITION}/sections').status_code,404)
        self.assertEqual(self.get(f'{self.root}/editions/{FOREIGN}/{OLD}/sections').json()['error'],'edition_superseded')
        self.assertEqual(self.get(f'{self.root}/editions/{FOREIGN}/{EDITION}/sections').status_code,404)
        self.lane = 'products'
        self.assertEqual(self.get(self.root+'/editions').status_code,503)

    def test_offset_and_evidence_bind_current_section_item_and_snapshot(self):
        sections = self.get(self.section).json()
        self.assertEqual([(i['section'],i['inventoryId']) for i in sections['items']],[('Arches',INVENTORY)])
        first = self.get(self.items,limit=1).json()
        self.assertEqual(first['total'],3)
        self.assertEqual(self.get(self.items,offset=1).status_code,409)
        self.assertEqual(self.get(self.items,offset=1,snapshot=first['snapshot']).status_code,200)
        feed = self.get(self.items).json()
        corner = next(r for r in feed['items'] if r.get('number')=='8')
        self.assertEqual(corner['ownerReceipt']['revision'],3)
        self.assertEqual({h['code'] for h in corner['holds']},{'pending_work:physical_rock','owner_link_held'})
        views = corner['appearances']
        self.assertEqual(len({v['key'] for v in views}),2)
        self.assertEqual([[h['code'] for h in v['holds']] for v in views],
                         [['shared_finish_ambiguous'],['appearance_publication_unverified']])
        prepare = next(v for v in corner['evidence'] if v['kind']=='source-crop')
        target = self.section+f'/{INVENTORY}/evidence/'+prepare['id']
        calls = self.projection.call_count
        data = self.evidence(target,prepare,corner['key'],feed['snapshot'])
        self.assertEqual((data.status_code,data.content),(200,self.raw))
        self.assertEqual(data.headers['X-Evidence-Sha256'],sha256(self.raw).hexdigest())
        self.assertEqual(data.headers['X-Evidence-Source-Sha256'],self.original)
        text = next(v for v in corner['evidence'] if v['kind']=='page-text')
        self.assertEqual(self.evidence(self.section+f'/{INVENTORY}/evidence/'+text['id'],text,corner['key'],
                                      feed['snapshot']).content,b'Corner 6A moves right\n')
        self.assertEqual(self.get(target,item=corner['key'],snapshot=feed['snapshot']).status_code,403)
        self.assertEqual(self.evidence(target,prepare,corner['key'],feed['snapshot'],capability='impostor').status_code,403)
        self.assertEqual(self.evidence(target,prepare,'0'*64,feed['snapshot']).status_code,404)
        self.assertEqual(self.evidence(self.section+f'/{INVENTORY}/evidence/'+self.crop,prepare,corner['key'],
                                      feed['snapshot']).status_code,404)
        image = next(v for v in corner['evidence'] if v['kind']=='source-image')
        missing = self.evidence(self.section+f'/{INVENTORY}/evidence/'+image['id'],image,corner['key'],feed['snapshot'])
        self.assertEqual((missing.status_code,missing.json()['error']),(404,'evidence_bytes_not_retained'))
        blobs.path(self.crop).write_bytes(b'changed')
        self.assertEqual(self.evidence(target,prepare,corner['key'],feed['snapshot']).json()['error'],'evidence_digest_mismatch')
        self.source['entries'][0]['ownerReceipt']['revision'] = 4
        self.assertEqual(self.evidence(target,prepare,corner['key'],feed['snapshot']).json()['error'],'guide_observer_owner_receipt_changed')
        self.assertEqual(calls,self.projection.call_count)
        self.assertEqual(self.get(self.section+f'/{OLD}/items').json()['error'],'inventory_superseded')
        self.assertIn('READ ONLY',self.db.commands[0][0])

    def test_read_only_diagnostic_requires_exact_live_grant_and_strips_capabilities(self):
        feed=self.get(self.items).json()
        corner=next(r for r in feed['items'] if r.get('number')=='8')
        spec=next(r for r in corner['evidence'] if r['kind']=='source-crop')
        path=self.section+f'/{INVENTORY}/reader-diagnostics/'+spec['id']
        response=self.evidence(path,spec,corner['key'],feed['snapshot'])
        self.assertEqual(response.status_code,200,response.text)
        result=response.json()
        self.assertEqual(result['snapshot'],feed['snapshot'])
        self.assertEqual(result['projection']['number'],'8')
        self.assertTrue(result['logs'])
        self.assertTrue(all('capability' not in ref for ref in result['projection']['evidence']))
        self.assertEqual(self.evidence(path,spec,corner['key'],'a'*64).status_code,409)
        self.assertEqual(self.evidence(path,spec,'0'*64,feed['snapshot']).status_code,404)
        self.assertEqual(self.get(path,item=corner['key'],snapshot=feed['snapshot']).status_code,403)
        self.assertEqual(self.client.post(path,headers=self.headers).status_code,403)

    def test_capture_members_are_resolved_by_verified_dom_state(self):
        doc = b'<html><body>plain landing</body></html>'
        state = 'c'*64
        assembled = f'<html><body><table><tbody><tr data-capture-state-sha="{state}" data-capture-row="9"><td>Moon</td><td>V5</td></tr></tbody></table></body></html>'
        original = blobs.put(doc)
        row = {'blob':original,'sha256':original,'raw_sha':original,'assembled_sha':blobs.put(assembled.encode())}
        db = SimpleNamespace(execute=lambda *args:SimpleNamespace(fetchall=lambda:[row]))
        loc = { 'sourceSha256':original,'sourceUrl':'https://publisher.test/not-fetched','stateSha256':state,'stateRow':9,
            'domPath':'body:nth-of-type(1) > table:nth-of-type(1) > tbody:nth-of-type(1) > tr:nth-of-type(1)','block':'7'}
        raw,mime,checksum = evidence.captured_dom(db,{'id':EDITION},loc)
        self.assertEqual((json.loads(raw)['cells'],mime,checksum),(['Moon','V5'],'application/json',original))
        from fastapi import HTTPException
        with self.assertRaisesRegex(HTTPException,'evidence_capture_state_mismatch'):
            evidence.captured_dom(db,{'id':EDITION},{**loc,'stateRow':1})
        with self.assertRaisesRegex(HTTPException,'evidence_dom_locator_unsupported'):
            evidence.captured_dom(db,{'id':EDITION},{**loc,'domPath':'body *'})

    def test_partial_source_only_serves_an_already_bound_sector(self):
        self.capture_closed = False
        self.assertEqual(self.get(self.section).json()['error'],'edition_original_not_retained')
        original = blobs.path(SOURCE_SHA)
        original.parent.mkdir(parents=True,exist_ok=True)
        original.touch()
        edition = next(row for row in self.get(self.root+'/editions').json()['items'] if row['sourceId']==SOURCE)
        self.assertEqual((edition['state'],edition['captureClosed']),('partial',False))
        self.assertFalse(self.get(self.section).json()['captureClosed'])
        self.assertFalse(self.get(self.items).json()['captureClosed'])
        self.inventoried = False
        self.assertEqual(self.get(self.items).json()['error'],'edition_not_sealed')

    def test_composite_legend_rows_preserve_subjects_and_merge_ocr_variants(self):
        issues=[]
        for number,box,word in (('2',[5,8,19,14],'Word'),('2',[6,9,19,14],'Werd'),
                                ('7',[5,15,19,20],'Another'),('2',[5,21,19,30],'Duplicate marker')):
            issues.append({'code':'composite_legend_number_unlocated','slot':3,'legendBox':[0,0,20,40],
                           'printedLegendRow':{'number':number,'box':box,'name':word,'ocrConfidence':90}})
        self.source['sections'][0]['unresolved'] = [*issues,issues[0]]
        first = self.get(self.items).json()
        held = [item for item in first['items'] if item['kind']=='unresolved']
        self.assertEqual(sorted(item['printedLegendNumber'] for item in held),['2','2','7'])
        self.assertEqual(sorted(len(item['holds'][0].get('diagnostics',[])) for item in held),[0,0,2])
        initial = next(item['holds'][0]['key'] for item in held if item['printedLegendNumber']=='7')
        issues[2]['printedLegendRow'].update(ocrConfidence=78,name='Anew')
        changed = next(item['holds'][0]['key'] for item in self.get(self.items).json()['items']
                       if item.get('printedLegendNumber')=='7')
        self.assertEqual(changed,initial)

    def test_bounded_integrity_read_and_scoped_crop_shape(self):
        ref = blobs.put(b'X'*100)
        from fastapi import HTTPException
        with self.assertRaisesRegex(HTTPException,'evidence_byte_limit'):
            evidence.read_blob(ref,limit=20)
        self.assertIsNone(evidence.image_spec({'originalSha256':'a'*64,'crop':{
            'sha256':ref,'sourceOriginalSha256':self.original,'sourcePixelBox':[0,0,9,9],'pixels':[9,9]}},None,self.original))

    def test_large_original_has_a_verified_whole_frame_preview(self):
        with BytesIO() as raw:
            pixels = bytes((i*73 ^ i//41) % 256 for i in range(1200*900*3))
            with Image.frombytes('RGB',(1200,900),pixels) as source:
                source.save(raw,'PNG',compress_level=0)
            original = raw.getvalue()
        self.assertGreater(len(original),evidence.MAX_EVIDENCE_BYTES)
        ref = blobs.put(original)
        value,mime,checksum = evidence.evidence_bytes(self.db,{'media_type':'application/zip'},
                                                       {'kind':'source-preview','originalSha256':ref})
        self.assertEqual((mime,checksum),('image/jpeg',ref))
        with Image.open(BytesIO(value)) as shown:
            self.assertEqual(shown.size,(1200,900))
        self.assertLess(len(value),evidence.MAX_EVIDENCE_BYTES)


    def test_accounting_upgrade_refreshes_coverage_without_changing_capture_or_evidence_ids(self):
        from rockingest_engine import guide_capture_accounting, guide_capture_coverage
        from rockingest_engine.db import digest

        entry={'key':'7'*64,'kind':'gallery','locator':{},'slot':5,'originalSha256':'a'*64,
               'status':'captured','caption':'7 Cedar','title':'Example'}
        original={'kind':'source-preview','originalSha256':'a'*64,'slot':5}
        manifests=[(entry,[original])]
        reading_basis='b'*64
        path=self.section+f'/{INVENTORY}/coverage'
        older=digest([INVENTORY,guide_capture_coverage.RECIPE,manifests,reading_basis])
        with patch.object(guide_capture_coverage,'coverage',return_value=manifests), patch.object(
                guide_capture_accounting,'current_inputs',return_value=({},reading_basis,False)), patch.object(
                guide_capture_accounting,'account',return_value={**entry,'accounting':[{'field':'routeLine'}]}):
            self.assertEqual(self.get(path,snapshot=older).json()['error'],'guide_observer_snapshot_changed')
            current=self.get(path).json()
            self.assertNotEqual(current['snapshot'],older)
            self.assertEqual(current['items'][0]['key'],entry['key'])
            self.assertEqual(current['items'][0]['evidence'][0]['id'],digest([entry['key'],original]))
            self.assertEqual(current['items'][0]['accounting'],[{'field':'routeLine'}])

    def test_refresh_lists_actual_preview_but_no_stale_capture_fact_accounting_or_prior_grant(self):
        from rockingest_engine import guide_capture_accounting
        from test_guide_capture_coverage import SECTOR,original_capture
        self.website_sha,_=original_capture()
        self.website_section=SECTOR
        self.refresh=True
        feed=self.get(self.section).json()
        c=feed['items'][0]['inventoryContinuity']
        self.assertEqual((c['state'],c['current']['inventoryId'],c['retainedOptical']['inventoryId']),
                         ('refresh_pending',INVENTORY,OLD))
        self.assertEqual(self.get(self.section+f'/{OLD}/items').status_code,409)
        with patch.object(guide_capture_accounting,'current_inputs',side_effect=AssertionError('old fact index not allowed')):
            result=self.get(self.section+f'/{INVENTORY}/coverage').json()
        self.assertEqual(result['inventoryContinuity']['state'],'refresh_pending')
        self.assertTrue(result['items'])
        self.assertTrue(all(row['accounting'][0]['reason']=='website_inventory_refresh_pending' for row in result['items']))
        self.assertFalse(any('reviewRow' in row or 'reviewSource' in row for row in result['items']))

    def test_scoped_gallery_evidence_from_the_separate_registered_capture(self):
        from rockingest_engine import guide_capture_companions
        from test_guide_capture_coverage import SECTOR, original_capture, supplement

        self.website_sha, frozen = original_capture()
        self.website_section = SECTOR
        companion,original = supplement(self.website_sha)
        rival,_ = supplement(self.website_sha,color='purple')
        self.companions = [{'sha256':companion,'sections':[SECTOR]}]
        p = self.section+f'/{INVENTORY}'
        response = self.get(p+'/coverage').json()
        photos = [x for x in response['items'] if x['kind']=='gallery' and x['locator']['sourceUrl']==SECTOR]
        found,saved = photos
        def reopen(ref, *, selected=found, basis=response['snapshot'], capability=None):
            return self.evidence(p+'/evidence/'+ref['id'],ref,selected['key'],basis,capability)
        photo = next(ref for ref in found['evidence'] if ref['kind']=='source-preview')
        frozen_ref = next(ref for ref in saved['evidence'] if ref['kind']=='source-preview')
        from_companion = reopen(photo)
        self.assertEqual(from_companion.status_code,200)
        self.assertEqual(from_companion.headers['X-Evidence-Archive-Sha256'],companion)
        self.assertEqual(from_companion.headers['X-Evidence-Edition-Sha256'],self.website_sha)
        self.assertEqual(from_companion.headers['X-Evidence-Source-Sha256'],original)
        from_parent = reopen(frozen_ref,selected=saved)
        self.assertEqual((from_parent.status_code,from_parent.headers['X-Evidence-Archive-Sha256'],
                          from_parent.headers['X-Evidence-Source-Sha256']),(200,self.website_sha,frozen))
        altered = photo['capability'][:-1]+('1' if photo['capability'].endswith('0') else '0')
        self.assertEqual(reopen(photo,capability=altered).status_code,403)
        with patch.object(guide_observer.time,'time',return_value=10**11):
            self.assertEqual(reopen(photo).json()['error'],'guide_observer_evidence_capability_expired')

        # A second receipt parks this placement even before the importer can
        # admit its ambiguous association. The old grant cannot read through it.
        self.companions.append({'sha256':rival,'sections':[]})
        self.assertEqual(reopen(photo).json()['error'],'coverage_gallery_evidence_stale')
        conflict = self.get(p+'/coverage').json()
        held = next(x for x in conflict['items'] if x['key']==found['key'])
        self.assertEqual(held['originalStatus'],'capture_original_ambiguous')
        variant = next(ref for ref in held['evidence'] if ref['kind']==guide_capture_companions.VARIANT_PREVIEW)
        self.assertEqual(reopen(variant,selected=held,basis=conflict['snapshot']).status_code,200)
        self.companions = [{'sha256':companion,'sections':[SECTOR]}]
        # A loose copy with the correct digest is not the selected companion.
        raw = guide_capture_companions.reopen(photo['galleryProvenance'])
        self.assertEqual(blobs.put(raw),original)
        blobs.path(companion).unlink()
        self.assertEqual(reopen(photo).json()['error'],'coverage_gallery_evidence_stale')

    def test_exact_publisher_gif_rendition_has_separate_authenticated_preview(self):
        from test_guide_capture_coverage import SECTOR, image, original_capture

        obj = 'https://static.wixstatic.com/media/object.gif'
        acquired = obj+'/v1/fit/w_873,h_617,q_90,enc_avif,quality_auto/object.gif'
        raw = image('navy','GIF')
        self.website_sha,normalized = original_capture(object_url=obj,renditions=[(acquired,raw)])
        self.website_section = SECTOR
        url = self.section+f'/{INVENTORY}'
        response = self.get(url+'/coverage').json()
        item = next(i for i in response['items'] if i['kind']=='gallery' and i['slot']==1)
        self.assertIsNone(item['originalSha256'])
        self.assertEqual(item['originalStatus'],'capture_original_not_retained')
        self.assertEqual(item['renditionStatus'],'bound')
        self.assertFalse(any(r['kind']=='source-preview' for r in item['evidence']))
        rendition = next(r for r in item['evidence'] if r['kind']=='source-rendition-preview')
        readback = self.evidence(url+'/evidence/'+rendition['id'],rendition,item['key'],response['snapshot'])
        self.assertEqual(readback.status_code,200)
        self.assertEqual(readback.headers['X-Evidence-Archive-Sha256'],self.website_sha)
        self.assertEqual(readback.headers['X-Evidence-Source-Sha256'],sha256(raw).hexdigest())
        self.assertEqual(rendition['galleryProvenance']['normalizedArchiveSha256s'],[normalized])
        self.assertEqual(rendition['galleryProvenance']['publisherTransform']['publisherObjectUrl'],obj)
        self.assertEqual(rendition['galleryProvenance']['sourceUrl'],acquired)
        with Image.open(BytesIO(readback.content)) as shown:
            self.assertEqual((shown.format,shown.size),('JPEG',(16,12)))

    def physical_rock_archive(self):
        from test_guide_capture_coverage import PHOTO, SECTOR, archive, gallery
        from rockingest_engine import guide_physical_rock as physical
        from rockingest_engine.db import canonical, digest
        from rockingest_engine.web_sector_reading import CATALOGUE_FIELDS

        self.website_section = SECTOR
        self.capture_closed = False
        picture = Image.new('RGB',(160,120),(123,116,95))
        printed = ImageDraw.Draw(picture)
        printed.rectangle([0,0,100,39],fill='white')
        printed.text((10,2),'Split face',fill='black')
        printed.text((10,20),'8 Corner',fill='black')
        printed.text((20,50),'8',fill='green')
        printed.line([(40,100),(40,70),(50,50)],fill='green',width=3)
        with BytesIO() as data:
            picture.save(data,'PNG')
            self.raw = data.getvalue()
        original = sha256(self.raw).hexdigest()
        raw = b'<html><main>Captured publisher guide</main></html>'
        source = sha256(raw).hexdigest()
        names = {'viaNr':'8','sector2':'Arch','route':'Corner','grade':'6A','sector1':'sector','_id':'row-8'}
        dataset = canonical({'dataItems':[{'id':'row-8','dataCollectionId':'routes','data':names}]})
        dataset_sha = sha256(dataset).hexdigest()
        meta = {'browser':{'datasets':[{'blob':dataset_sha}]}}
        cite = {'stateSha256':dataset_sha,'stateRow':0,'domPath':'table > tr','sourceUrl':SECTOR,
                'sourceSha256':source,'language':'en','block':'reader-block'}
        row = {'key':'capture-block','kind':'row','headers':list(CATALOGUE_FIELDS),
               'cellValues':[names.get(key,'') for key in CATALOGUE_FIELDS.values()],
               'stateSha256':dataset_sha,'stateRow':0,'domPath':cite['domPath']}
        photo = {**gallery(0,PHOTO,'Later caption',''), 'domPath':'main > img'}
        page = {'language':'en','url':SECTOR,'coverage':meta,'alternates':[],'originalSha256':source,
                'blocks':[row,photo]}
        inventory = canonical(page)
        inventory_sha = sha256(inventory).hexdigest()
        self.website_sha = archive({'documents':[{'url':SECTOR,'language':'en','coverage':meta,'inventory':inventory_sha}],
                                    'originals':[{'url':PHOTO,'original':original,'image':original}]},
                                   {source:raw,dataset_sha:dataset,inventory_sha:inventory,original:self.raw})
        gallery_cite = {'block':photo['key'],'domPath':photo['domPath'],'language':'en','sourceUrl':SECTOR,'sourceSha256':source}
        panel_box = [0,40,100,120]
        panel_id = digest([original,panel_box])
        stroke = {'number':'8','panelId':panel_id,'originalSha256':original,'panelBox':panel_box,
                  'numeralBox':[20,50,40,70],'printedKeyBox':[10,20,70,30],
                  'points':[[40,100],[40,70],[50,50]],'pigment':'green'}
        panel = {'slot':1,'originalSha256':original,'imageUrl':PHOTO,'pixels':[160,120],
                 'panelId':panel_id,'panelBox':panel_box,'legendBox':[0,0,100,40],
                 'galleryCitations':[gallery_cite],'heading':{'text':'Split face','box':[10,0,80,20],'ocrConfidence':90},
                 'numeral':{'number':'8','box':stroke['numeralBox'],'pigment':'green'},
                 'printedLegendRow':{'number':'8','name':'Corner','box':stroke['printedKeyBox']},'solidStroke':stroke}
        view = {'originalSha256':original,'trace':'verified','traceRequirementId':uid(18),
                'slot':1,'number':'8','source':gallery_cite,'panel':panel}
        entry = {'name':'Corner','number':'8','place':'Arch','subjectId':uid(17),'source':cite,
                 'appearances':[view],'assemblyErrors':[physical.HOLD]}
        self.physical_entries = [entry]
        self.physical_traces = [{'id':uid(18),'state':'verified',
                                 'input':{**panel,'subjectId':uid(17),'number':'8','geometrySha256':'f'*64},
                                 'receipt':{'originalSha256':original,'geometrySha256':'f'*64}}]
        return original,panel,stroke,cite

    def test_anonymous_face_study_scope_uses_current_signed_originals_not_ordinary_capture(self):
        from rockingest_guide_observer import anonymous_face as face
        archive=os.environ.get('ROCKINGEST_ANONYMOUS_FACE_ARCHIVE')
        holds=os.environ.get('ROCKINGEST_ANONYMOUS_FACE_HOLDS')
        if not archive or not holds:
            self.skipTest('optional frozen retained source read-only transport')
        archive=Path(archive)
        self.website_sha=sha256(archive.read_bytes()).hexdigest()
        self.website_section='https://www.cabodaroca.pt/sectores/ravina-do-abrigo'
        self.physical_entries=json.loads(Path(holds).read_bytes())['entries']
        subject=next(r['subjectId'] for r in self.physical_entries if r['number']=='4')
        root=self.section+f'/{INVENTORY}'
        endpoint=root+'/anonymous-face-study/'+subject
        with patch('rockingest_engine.blobs.path',return_value=archive):
            self.assertEqual(self.client.get(endpoint).status_code,403)
            plan=self.get(endpoint)
            self.assertEqual(plan.status_code,200,plan.text)
            item=plan.json()['item']
            snapshot=plan.json()['snapshot']
            self.assertEqual(item['field'],face.FIELD)
            self.assertEqual(item['sourceSubjectId'],subject)
            scope=next(ref for ref in item['evidence'] if ref['role']=='inspectionScope')
            target=root+'/evidence/'+scope['id']
            reopened=self.evidence(target,scope,item['key'],snapshot)
            self.assertEqual(reopened.status_code,200,reopened.text)
            self.assertEqual(reopened.json()['sourceProof']['targetSubjectId'],subject)
            self.assertEqual(self.evidence(target,scope,item['key'],'0'*64).status_code,404)
            self.assertEqual(self.evidence(target,scope,item['key'],snapshot,scope['capability']+'0').status_code,403)
            with patch.object(guide_observer.time,'time',return_value=time()+3*guide_observer.WEBSITE_CAPABILITY_WINDOW):
                self.assertEqual(self.evidence(target,scope,item['key'],snapshot).status_code,403)
            coverage=self.get(root+'/coverage',limit=32).json()
            self.assertNotIn(face.FIELD,{i.get('field') for i in coverage['items']})
            with patch.dict(os.environ,{'ENGINE_GUIDE_OBSERVER_ANONYMOUS_FACE_QUESTIONS':'enabled'}):
                offset,basis,ordinary=0,None,[]
                while offset is not None:
                    params={'offset':offset,'limit':16}
                    if basis:params['snapshot']=basis
                    page=self.get(root+'/coverage',**params)
                    self.assertEqual(page.status_code,200,page.text)
                    page=page.json();basis=page['snapshot'];offset=page['nextOffset']
                    ordinary.extend(i for i in page['items'] if i.get('field')==face.FIELD)
                self.assertEqual(len(ordinary),len({i['sharedReviewScope']['key'] for i in ordinary}))
                self.assertTrue(ordinary)
                first=ordinary[0]
                self.assertIn(first['sourceSubjectId'],first['sharedReviewScope']['subjectIds'])
                ordinary_ref=next(e for e in first['evidence'] if e['role']=='inspectionScope')
                ordinary_target=root+'/evidence/'+ordinary_ref['id']
                signed=self.evidence(ordinary_target,ordinary_ref,first['key'],basis)
                self.assertEqual(signed.status_code,200,signed.text)
                self.assertEqual(signed.json()['sourceProof']['targetSubjectId'],first['sourceSubjectId'])
                self.assertEqual(signed.json()['scopeSha256'],first['questionKey'])
                self.assertEqual(self.evidence(ordinary_target,ordinary_ref,first['key'],'0'*64).status_code,404)
                study=self.get(root+'/anonymous-face-study/'+first['sourceSubjectId']).json()
                self.assertEqual(study['item']['key'],first['key'])
                self.assertEqual([e['id'] for e in study['item']['evidence']],[e['id'] for e in first['evidence']])
            self.assertEqual(self.evidence(ordinary_target,ordinary_ref,first['key'],basis).status_code,409)
            row=next(r for r in self.physical_entries if r['subjectId']==subject)
            row['assemblyErrors']=[]
            self.assertEqual(self.evidence(target,scope,item['key'],snapshot).status_code,409)

    def test_unnamed_pair_current_scope_and_singleton_abstention(self):
        from rockingest_guide_observer import anonymous_face as face
        archive=os.environ.get('ROCKINGEST_MOEDINHAS_FACE_SOURCE_REPLAY')
        ledger=os.environ.get('ROCKINGEST_MOEDINHAS_FACE_LEDGER')
        if not archive or not ledger:
            self.skipTest('optional exact member replay from retained source')
        archive=Path(archive)
        self.website_sha=sha256(archive.read_bytes()).hexdigest()
        self.website_section='https://www.cabodaroca.pt/sectores/espinhaco'
        self.physical_entries=json.loads(Path(ledger).read_bytes())['ledger']['entries']
        four={r['number']:r for r in self.physical_entries if r['place']=='Moedinhas' and r['number'] in ('10','11','12','13')}
        root=self.section+f'/{INVENTORY}'
        with patch('rockingest_engine.blobs.path',return_value=archive):
            endpoints={n:root+'/anonymous-face-study/'+r['subjectId'] for n,r in four.items()}
            self.assertEqual(self.client.get(endpoints['13']).status_code,403)
            for n in ('10','11'):
                denied=self.get(endpoints[n])
                self.assertEqual(denied.status_code,409)
                self.assertEqual(denied.json()['error'],'anonymous_face_single_number_existing_identity_unresolved')
            result=self.get(endpoints['13'])
            self.assertEqual(result.status_code,200,result.text)
            item=result.json()['item'];snapshot=result.json()['snapshot']
            self.assertIsNone(item['name'])
            name_row=next(ref for ref in item['evidence'] if ref['role']==face.OMISSION_ROW)
            target=root+'/evidence/'+name_row['id']
            source=self.evidence(target,name_row,item['key'],snapshot)
            self.assertEqual(source.status_code,200,source.text)
            self.assertEqual(source.json()['name'],'?')
            self.assertEqual(self.evidence(target,name_row,item['key'],'0'*64).status_code,404)
            four['13']['assemblyErrors']=[]
            self.assertEqual(self.evidence(target,name_row,item['key'],snapshot).status_code,409)

    def test_physical_rock_packet_attests_native_row_and_exact_numbered_panel(self):
        from rockingest_engine import guide_physical_rock as physical

        original,panel,stroke,cite = self.physical_rock_archive()
        endpoint = self.section+f'/{INVENTORY}'
        def packet():
            listing = self.get(endpoint+'/coverage').json()
            return next((i for i in listing['items'] if i.get('field')==physical.FIELD),None),listing['snapshot']

        def open_role(question, snapshot, role):
            ref = next(r for r in question['evidence'] if r['role']==role)
            return self.evidence(endpoint+'/evidence/'+ref['id'],ref,question['key'],snapshot)

        question,snapshot = packet()
        self.assertEqual((question['slot'],question['panelId'],question['sourceSubjectId']),(1,panel['panelId'],uid(17)))
        manifest = open_role(question,snapshot,'inspectionScope').json()
        proof = manifest['sourceProof']
        self.assertEqual(proof['publisherRows'][0]['publisherRecord']['sourceRowId'],'row-8')
        self.assertEqual(proof['panel']['trace']['state'],'confined_to_panel')
        row_bytes = open_role(question,snapshot,'physicalRockRow')
        self.assertEqual(row_bytes.json()['name'],'Corner')
        self.assertEqual(row_bytes.json()['locator']['block'],'capture-block')
        image = open_role(question,snapshot,'physicalRockSheet')
        self.assertEqual(image.headers['X-Evidence-Source-Sha256'],original)
        self.assertEqual(Image.open(BytesIO(image.content)).size,(160,120))

        self.physical_traces.clear()
        partial,partial_snapshot = packet()
        partial_proof = open_role(partial,partial_snapshot,'inspectionScope').json()['sourceProof']
        self.assertEqual(partial_proof['panel']['trace']['state'],'trace_unavailable')
        self.assertEqual(open_role(question,snapshot,'physicalRockSheet').status_code,409)

        self.physical_traces.append({'id':uid(18),'state':'verified',
                                     'input':{**panel,'subjectId':uid(17),'number':'8','geometrySha256':'f'*64},
                                     'receipt':{'originalSha256':original,'geometrySha256':'f'*64}})
        stroke['points'] = [[40,100],[110,70],[50,50]]
        crossing,crossing_snapshot = packet()
        crossing_proof = open_role(crossing,crossing_snapshot,'inspectionScope').json()['sourceProof']
        self.assertEqual(crossing_proof['panel']['trace']['state'],'leaves_panel')

        panel['printedLegendRow']['name'] = 'Another route'
        self.assertIsNone(packet()[0])
        panel['printedLegendRow']['name'] = 'Corner'
        cite['stateRow'] = 1
        self.assertIsNone(packet()[0])

    def test_signed_cliff_offer_queues_from_current_originals_and_recovers_scoped_receipt(self):
        import httpx
        from rockingest_engine import guide_cliff_admission as admission, guide_literal_offer as wire
        from rockingest_engine import guide_marked_delivery, guide_physical_rock, reader_cliff_offer, source_readers
        from rockingest_engine.db import digest

        original,_,_,_ = self.physical_rock_archive()
        endpoint = self.section+f'/{INVENTORY}'
        listing = self.get(endpoint+'/coverage').json()
        question = next(row for row in listing['items'] if row.get('field')==guide_physical_rock.FIELD)
        inspected = []
        observations = []
        for ref in question['evidence']:
            res = self.evidence(endpoint+'/evidence/'+ref['id'],ref,question['key'],listing['snapshot'])
            self.assertEqual(res.status_code,200)
            inspected.append({'evidenceId':ref['id'],'readSha256':sha256(res.content).hexdigest(),
                              'sourceSha256':res.headers['X-Evidence-Source-Sha256'],'websiteRole':ref['role'],
                              'representation':res.headers['X-Evidence-Representation']})
            if ref['role']=='inspectionScope':
                manifest = res.json()
            else:
                observations.append({'evidenceId':ref['id'],'reading':'rock_surface_along_trace'
                                     if ref['role']==guide_physical_rock.SHEET else 'context_only'})
        positive = [row['evidenceId'] for row in inspected if row['websiteRole']==guide_physical_rock.SHEET]
        provider = {'attemptId':uid(76),'canaryId':uid(77),'provider':'openai','model':'controlled','route':'native',
                    'access':'subscription','startedAt':int(time()),'nativeResponseSha256':'b'*64}
        receipt = {'key':'a'*64,'status':'website_assessment_observed','physicalStrategy':reader_cliff_offer.STRATEGY,
                   'websiteAssessment':manifest['contract'],'evidence':inspected,'provider':provider,
                   'output':{'observations':observations},'checks':{'sourceProof':manifest['sourceProof'],
                   'questionKey':manifest['questionKey'],'scopeSha256':manifest['scopeSha256'],
                   'independentReviewRequired':True,'potentialPositiveEvidenceIds':positive,
                   'photographedSurfaceReading':'rock_surface_along_trace'}}
        offer = {'contract':reader_cliff_offer.CONTRACT,**{name:manifest[name] for name in (
                 'sourceId','editionId','editionSha256','inventoryId','section')},'field':guide_physical_rock.FIELD,
                 'jobKey':receipt['key'],'native':provider,'receipt':receipt,'claim':reader_cliff_offer.claim_from_receipt(receipt)}
        signing = bytes.fromhex('e'*64)
        credential = 'qualification-fixture-cliff-token-01'
        keyfile,config = Path(self.temp)/'cliff-signing',Path(self.temp)/'cliff-grant'
        keyfile.write_text(signing.hex())
        config.write_text(json.dumps({'token':credential,'signingKeyFile':str(keyfile),'editions':[{
            'sourceId':SOURCE,'editionId':EDITION,'originalSha256':self.website_sha}],
            'routes':[{name:provider[name] for name in ('provider','model','route')}]}))
        self.enterContext(patch.dict(os.environ,{guide_marked_delivery.GRANT_FILE:str(config),
                              'ROCKINGEST_READER_DELIVERY_RULES8':'1'}))
        self.enterContext(patch.object(guide_marked_delivery.operation_modes,'approves_doubts',return_value=True))
        self.enterContext(patch.object(admission,'available',return_value={'markedCliffPlacement','markedPublicReview'}))
        recorded,queued = {},{}
        unit_id,outbox_id,revision_id,fact_id,rock_id = (uid(i) for i in range(80,85))
        db_context = {'inventory':INVENTORY,'owner':None}
        scene = {'input':{'reader':'pinned','step':'website:'+self.website_section,'sha256':self.website_sha},'basis':'8'*64}

        def capture_unit(db,version,kind,key,data):
            self.assertEqual((db,version,kind),(local,EDITION,reader_cliff_offer.UNIT))
            recorded[key] = {'id':unit_id,'input':data}
            return unit_id

        def execute(sql,params=()):
            when = ' '.join(sql.split())
            rows = []
            if when.startswith('SELECT * FROM units'):
                retained = recorded.get(params[-1])
                rows = [retained] if retained else []
            elif when.startswith('SELECT id,input FROM units WHERE id='):
                self.assertEqual(params,(unit_id,EDITION,reader_cliff_offer.UNIT))
                rows = list(recorded.values())
            elif when.startswith('SELECT 1 FROM versions v JOIN source_import_sections'):
                if params==(EDITION,SOURCE,self.website_sha,self.website_section,db_context['inventory']):
                    rows = [{'current':True}]
            elif when.startswith('SELECT v.id,v.source_id') and "u.input->'entries' AS entries" in sql:
                self.assertEqual(params,(self.website_section,EDITION,SOURCE))
                rows = [{**self.db.edition((SOURCE,EDITION)),'inventory_id':db_context['inventory'],
                         'entries':self.physical_entries}]
            elif when.startswith('SELECT input,basis FROM source_import_runs'):
                self.assertEqual(params,(EDITION,scene['input']['step'],'pinned',self.website_sha))
                rows = [scene]
            elif when.startswith('SELECT id,sha256,source_id,media_type FROM versions'):
                self.assertEqual(params,(EDITION,))
                rows = [self.db.edition((SOURCE,EDITION))]
            elif when.startswith('INSERT INTO source_import_runs'):
                job_id,version,basis,inputs,_ = params
                queued[job_id] = {'id':job_id,'version_id':version,'basis':basis,'input':inputs.obj,
                                  'state':'ready','outcome':{},'due_at':None}
            elif when.startswith('SELECT state,outcome,due_at FROM source_import_runs'):
                rows = [queued[params[0]]]
            elif when.startswith('SELECT o.*,f.delivery_revision_id'):
                self.assertEqual(params,(EDITION,unit_id))
                rows = [db_context['owner']] if db_context['owner'] else []
            elif when.startswith('UPDATE units SET receipt='):
                item, = recorded.values()
                item['receipt'] = params[0].obj
                rows = [{'id':unit_id}]
            elif when.startswith('SELECT climb_id,payload FROM climb_outbox'):
                owner = db_context['owner']
                self.assertEqual(params,(SOURCE,EDITION,outbox_id,owner['payload_sha256'],revision_id))
                rows = [owner]
            elif not when.startswith(('SELECT pg_advisory_xact_lock','SELECT pg_notify','SELECT id FROM source_import_runs',
                                      'UPDATE source_import_runs')):
                return self.db.execute(sql,params)
            return SimpleNamespace(fetchone=lambda:next(iter(rows),None),fetchall=lambda:rows)

        local = SimpleNamespace(execute=execute)

        @contextmanager
        def connect():
            yield local

        self.enterContext(patch.object(admission,'connect',connect))
        self.enterContext(patch.object(admission,'foreground_unit',side_effect=capture_unit))
        self.enterContext(patch.object(admission,'audit'))
        self.enterContext(patch.object(admission.source_imports,'reader_revision',return_value='pinned'))

        def post(data):
            return self.client.post(wire.PATH,json=wire.signed(signing,data),headers={wire.TOKEN:credential})

        db_context['inventory'] = uid(79)
        expired = {**provider,'startedAt':int(time())-wire.OFFER_SECONDS-1}
        self.assertEqual(post({**offer,'native':expired,'receipt':{**receipt,'provider':expired}}).json()['error'],
                         'guide_marked_cliff_offer_expired')
        self.assertEqual(post(offer).json()['error'],'guide_marked_cliff_inventory_replaced')
        db_context['inventory'] = INVENTORY
        trace = self.physical_traces.pop()
        self.assertEqual(post(offer).json()['error'],'guide_marked_cliff_evidence_changed')
        self.assertEqual((recorded,queued),({},{}))
        self.physical_traces.append(trace)
        response = post(offer)
        self.assertEqual(response.status_code,202,response.text)
        job = queued[response.json()['jobId']]
        key = digest(offer)
        self.assertEqual(job['input']['step'],reader_cliff_offer.STEP+key)
        proof = recorded[key]['input']['proof']
        self.assertEqual((proof['cliff']['name'],proof['sourceSubjectId'],proof['sourceEvidence']['photograph']['sourceSha256']),
                         ('Split face',uid(17),original))
        from fastapi import HTTPException
        photo = proof['sourceEvidence']['photograph']
        publisher_sector = proof['sourceEvidence']['publisherRows'][0]['publisherRecord']['sourceSectorId']
        established = {'name':'Split face','kind':'cliff','sourceSubjectId':uid(89),'parent_key':uid(88)}
        settled = [{**self.physical_entries[0],'rock':{'sourceSubjectId':established['sourceSubjectId']}}]
        context = {'sector':{'key':uid(88)},'mainCliff':established,'rocks':{},'captionedBoulders':{}}
        plates = {1:{'original':{'original':original,'url':photo['sourceUrl']}}}
        with patch('website_photo_sources.register_photo') as register:
            with self.assertRaises(HTTPException) as refusing:
                admission.stage(local,self.db.edition((SOURCE,EDITION)),{'proof':proof,'unitId':unit_id},context,
                                publisher_sector,settled,plates,{uid(17):{'kind':'route'}},lambda _:None,{})
            self.assertEqual(refusing.exception.detail,'guide_marked_cliff_already_verified')
            register.assert_not_called()
        root = {'id':uid(86),'parentId':rock_id,'fields':{'climb':{'rockId':rock_id}}}
        payload = {'revisionId':revision_id,'records':[root]}
        acknowledged = {'id':uid(87),'idempotencyKey':outbox_id,'payloadSha256':digest(payload),'revisionId':revision_id}

        def owner_ack(ordinary):
            self.assertEqual(ordinary['input'],{**scene['input'],'markedCliffPlacement':{'proof':proof,'unitId':unit_id}})
            db_context['owner'] = {'id':outbox_id,'climb_id':root['id'],'payload_sha256':digest(payload),'payload':payload,
                                  'delivery_revision_id':fact_id,'receipt':None}
            return 'completed',{'reason':'ordinary_source_completed'}

        requests = []

        def exact_lookup(request):
            requests.append(request)
            self.assertEqual((request.method,request.url.path,request.url.params['payloadSha256']),
                             ('GET',f'/v1/climbing/climb-deliveries/{outbox_id}/receipt',digest(payload)))
            self.assertEqual(request.headers['authorization'],'Bearer private-owner-reader-fixture')
            return httpx.Response(200,json=acknowledged,request=request)

        owner_token = Path(self.temp)/'owner-token'
        owner_token.write_text('private-owner-reader-fixture')
        client = httpx.Client(transport=httpx.MockTransport(exact_lookup),follow_redirects=False)
        with (patch.object(source_readers,'run',side_effect=owner_ack) as ordinary,
              patch.object(admission.climb_assembly,'accepted') as store_receipt,
              patch.object(admission.httpx,'Client',return_value=client),
              patch.dict(os.environ,{'ROCKDB_APPROVED_DELIVERY_ORIGIN':'https://owner.example',
                                     'ROCKDB_APPROVED_DELIVERY_TOKEN_FILE':str(owner_token)})):
            self.assertEqual(admission.process(job),('completed',{'reason':'guide_marked_cliff_owner_acknowledged',
                             'deliveryId':outbox_id,'payloadSha256':digest(payload),'revisionId':revision_id,
                             'factRevisionId':fact_id,'receiptId':uid(87)}))
            self.assertEqual(admission.process(job)[1]['deliveryId'],outbox_id)
            self.assertEqual(ordinary.call_count,1)
            self.assertEqual(len(requests),1)
            store_receipt.assert_called_once_with(local,db_context['owner'],acknowledged)
        queued[job['id']]['state'] = 'completed'
        db_context['inventory'] = uid(79)
        heads = {'heads':[{'climb_id':root['id'],'revision_id':revision_id,'operation':'UPSERT'}],
                 'records':[{'record':{'id':root['id'],'parentId':rock_id,'climb':{'rockId':rock_id},'verification':{
                     'unverified':[{'field':'climb','key':'rockId','sourceIds':[SOURCE]}]}}}]}
        with patch('rockingest_engine.guide_marked_publication.snapshot',return_value=heads) as observed:
            replay = post(offer).json()
            self.assertEqual((replay['replay'],replay['jobState'],replay['receipt']['deliveryId']),
                             (True,'completed',outbox_id))
            self.assertEqual(replay['ownerCliffPlacement']['state'],'displayed_marked')
            observed.assert_called_once_with(SOURCE)
        self.assertEqual((len(recorded),len(queued)),(1,1))

    def test_related_surface_ordinary_scope_uses_expiring_signed_current_grant(self):
        # This isolates HTTP routing and authorization; the genuine source
        # packet itself is exercised through its retained-original regression.
        from test_guide_capture_coverage import SECTOR,original_capture
        from rockingest_engine import guide_related_surface as related,guide_capture_accounting as accounting
        from rockingest_guide_observer import related_surface as profile,website_assessment as web
        self.website_sha,_=original_capture();self.website_section=SECTOR
        key,question='a'*64,'b'*64
        item={'kind':web.KIND,'key':key,'field':profile.FIELD,'targeted':True,'questionKey':question,
              'scopeSha256':question,'number':'11','name':None,'place':'Local','slot':4}
        selector={'kind':web.MANIFEST,'role':'inspectionScope','page':None,'sha256':question,
                  'relatedSurfaceItem':key,'targetSubjectId':uid(91),'questionKey':question}
        native={'contract':web.CONTRACT,'field':profile.FIELD,'scopeSha256':question}
        from rockingest_engine.db import canonical
        root=self.section+f'/{INVENTORY}'
        with patch.object(accounting,'current_inputs',return_value=({},'c'*64,False)), \
             patch.object(accounting,'account',side_effect=lambda item,*_:dict(item,accounting=[])), \
             patch.object(related,'packets',return_value=[(item,[selector],native)]), \
             patch.object(related,'read',return_value=(canonical(native),'application/json',question)) as reader:
            listing=self.get(root+'/coverage',limit=32)
            self.assertEqual(listing.status_code,200,listing.text)
            page=listing.json();selected=[i for i in page['items'] if i.get('field')==profile.FIELD]
            self.assertEqual(len(selected),1)
            selected=selected[0];ref=selected['evidence'][0];target=root+'/evidence/'+ref['id']
            self.assertEqual(self.client.get(target).status_code,403)
            self.assertEqual(self.evidence(target,ref,key,page['snapshot']).json(),native)
            self.assertEqual(self.evidence(target,ref,key,'0'*64).status_code,404)
            self.assertEqual(self.evidence(target,ref,key,page['snapshot'],ref['capability']+'0').status_code,403)
            with patch.object(guide_observer.time,'time',return_value=time()+3*guide_observer.WEBSITE_CAPABILITY_WINDOW):
                self.assertEqual(self.evidence(target,ref,key,page['snapshot']).status_code,403)
            reader.assert_called_once()

    def test_scoped_website_assessment_signs_exact_page_map_and_image_roles(self):
        from test_guide_capture_coverage import SECTOR, original_capture
        from rockingest_engine import guide_website_assessment as assessment, website_sector_capture
        from rockingest_engine.db import digest
        from rockingest_guide_observer import website_assessment

        self.website_section = SECTOR
        self.website_sha,_ = original_capture()
        self.capture_closed = False
        self.assertEqual(assessment.CONTRACT,website_assessment.CONTRACT)
        text = 'Author’s sector description.'
        html = blobs.put(b'<p>Author s sector description.</p>')
        kml = blobs.put(b'<kml xmlns="http://www.opengis.net/kml/2.2"><Document><name>Guide access</name>'
                        b'<Placemark><name>Guide cliff</name><Point><coordinates>-8,40</coordinates></Point></Placemark>'
                        b'</Document></kml>')
        page = {'page':9,'url':SECTOR,'textSha256':sha256(text.encode()).hexdigest(),'sha256':html,'language':'pt',
                'inventorySha256':'a'*64,'links':[{'kind':'view','point':[-8,40],'text':'Independent view'}]}
        scope = {'schema':website_sector_capture.SCHEMA,'section':SECTOR,'complete':True,'holds':[],
                 'originalSha256':self.website_sha,'pages':[page],'images':[{'sha256':self.crop,'url':SECTOR+'/original.png'}],
                 'mapSha256':kml}
        scope['evidenceSha256']=digest(scope)
        self.assessment={'section':SECTOR,'capture':scope,'entries':[],'sector_subject':uid(20),
                         'page':{'number':9,'url':SECTOR,'sha256':html,'text':text},
                         'jobs':[{'element':'guidebook_map','name':'Arches','subjects':[uid(20)],'dependency':'d'*64,'pending':True}]}
        url = self.section+f'/{INVENTORY}'
        listing = self.get(url+'/coverage').json()
        item = next(item for item in listing['items'] if item['kind']==assessment.KIND)
        roles = {ref['role']:ref for ref in item['evidence']}
        self.assertEqual(set(roles),{'publisherPage','linkedMap','publisherImage','inspectionScope'})
        def reopen(role):
            ref=roles[role]
            return self.evidence(url+'/evidence/'+ref['id'],ref,item['key'],listing['snapshot'])
        manifest=reopen('inspectionScope').json()
        self.assertEqual(manifest['scopeSha256'],scope['evidenceSha256'])
        replay=reopen('publisherPage')
        self.assertEqual((replay.headers['X-Evidence-Role'],replay.headers['X-Evidence-Page']),('publisherPage','9'))
        self.assertEqual(replay.json()['originalLinks'],page['links'])
        self.assertEqual(reopen('linkedMap').json()['markers'][0]['name'],'Guide cliff')
        self.assertEqual(reopen('publisherImage').headers['X-Evidence-Source-Sha256'],self.crop)
        self.assessment['page']['text']='altered page text'
        self.assertEqual(reopen('publisherPage').json()['error'],'website_assessment_page_stale')
        self.assessment['jobs']=[]
        self.assertEqual(reopen('publisherImage').json()['error'],'website_assessment_scope_stale')


    def test_importer_capture_modules_load_without_the_sidecar_package(self):
        top=Path(__file__).resolve().parents[2]
        paths=('engine','workers/ingestion/src','workers/web_capture/src')
        env={**os.environ,'PYTHONPATH':os.pathsep.join(str(top/p) for p in paths)}
        code="""
import sys
class NoObserverInImage:
    def find_spec(self,name,*other):
        if name.partition('.')[0]=='rockingest_guide_observer':
            raise ModuleNotFoundError(name)
sys.meta_path.insert(0,NoObserverInImage())
from rockingest_engine import guide_capture_accounting, guide_capture_coverage, guide_historical_questions
assert guide_capture_accounting.LINE_FIELD=='routeLine'
assert guide_historical_questions.KIND=='numbered-visual-scope'
"""
        result=subprocess.run([sys.executable,'-B','-c',code],cwd=top,env=env,text=True,capture_output=True,timeout=10)
        self.assertEqual(result.returncode,0,result.stderr)


    def test_signed_visual_number_scope_contains_only_the_question_and_binds_the_original(self):
        from rockingest_engine import guide_capture_accounting, guide_capture_coverage, guide_historical_questions
        from test_guide_capture_accounting import scoped

        original=blobs.put(png())
        origin={'sourceUrl':'https://publisher.test/sector','sourceSha256':'f'*64,'block':'3','domPath':'img'}
        photo={'key':'7'*64,'kind':'gallery','locator':origin,'slot':2,'originalSha256':original,'originalStatus':'bound',
               'status':'captured','caption':'','title':''}
        spec={'kind':'source-preview','originalSha256':original,'slot':2}
        issue={'source':origin,'slot':2,'originalSha256':original,'pixels':[16,12],
               'legendBox':[9,2,16,10],'printedLegendRow':{'box':[9,3,16,5],'number':'12','text':'Untrusted OCR word'},
               'panelId':'left','panelBox':[0,0,9,12],'code':'printed_key_row_unverified'}
        projection=scoped([photo],{'unresolved':[issue]})
        path=self.section+f'/{INVENTORY}'
        with patch.object(guide_capture_coverage,'coverage',return_value=[(photo,[spec])]), patch.object(
                guide_capture_accounting,'current_inputs',return_value=(projection,'b'*64,False)):
            response=self.get(path+'/coverage').json()
        item=response['items'][0]
        refs={r['kind']:r for r in item['evidence'] if r['kind']=='source-preview' or
              (r['kind']==guide_historical_questions.KIND and r['field']=='legendRowForNumber')}
        question=refs[guide_historical_questions.KIND]
        sought=next(r for r in item['accounting'] if r['field']=='legendRowForNumber')
        self.assertEqual(question['accountingKey'],sought['key'])
        def reopen(ref):
            return self.evidence(path+'/evidence/'+ref['id'],ref,item['key'],response['snapshot'])
        signed=reopen(question)
        self.assertEqual(signed.json()['number'],'12')
        self.assertEqual(signed.headers['X-Evidence-Source-Sha256'],original)
        self.assertNotIn('Untrusted OCR word',signed.text)
        self.assertEqual(reopen(refs['source-preview']).headers['X-Evidence-Source-Sha256'],original)
        self.assertEqual(self.evidence(path+'/evidence/'+refs['source-preview']['id'],question,item['key'],
                                       response['snapshot']).status_code,404)


class ReadbackFixtures(unittest.TestCase):
    @unittest.skipUnless(os.environ.get('ROCKINGEST_GUIDE_OBSERVER_LEDGERS'),'requires retained ordinary ledgers')
    def test_ordinary_ledger_shapes(self):
        for file in os.environ['ROCKINGEST_GUIDE_OBSERVER_LEDGERS'].split(os.pathsep):
            data = json.loads(Path(file).read_text())
            with self.subTest(file=Path(file).parent.name):
                rows = [guide_observer.entry_item(item,[data['versionId'],item['section']]) for item in data['entries']]
                self.assertEqual(len(rows),len(data['entries']))
                self.assertTrue(any(spec for record,spec in rows))
                self.assertTrue(all(record['ownerReceipt']==raw.get('ownerReceipt') for (record,_),raw in zip(rows,data['entries'])))
                for section in data['sections']:
                    for issue in section['unresolved']:
                        item,_ = guide_observer.section_issue(issue,[data['versionId'],section['section']],'unresolved')
                        self.assertEqual(item['holds'][0]['code'],issue['code'])
                if data['sections']:
                    section = data['sections'][0]['section']
                    # The retained ledger has receipt pointers but no sealed
                    # outbox envelopes. The HTTP fixture above exercises a
                    # positive projection from a matching envelope.
                    db = Q(SimpleNamespace(review_record=None))
                    with patch.object(guide_observer.source_appearances,'report',return_value=data):
                        issued = guide_observer.ledger(db,{'source_id':SOURCE,'id':data['versionId'],'sha256':SOURCE_SHA},
                                                       {'section':section})
                    self.assertGreaterEqual(len(issued),len(data['entries']))
                    self.assertTrue(all('reviewOutput' not in item for item,_ in issued.values()))
                    delivered = {row['climbId'] for row in data['entries'] if row.get('climbId') and row.get('ownerReceipt')}
                    self.assertEqual([params[1] for _,params in db.commands],[sorted(delivered)] if delivered else [])


@unittest.skipUnless(os.environ.get('ROCKINGEST_DIAGNOSTIC_PG_DSN_FILE'),'requires explicitly isolated disposable PostgreSQL')
class GuideObserverDiagnosticPostgres(unittest.TestCase):
    """Execute the normal scoped diagnostic SQL under real PostgreSQL read-only semantics."""
    def test_real_read_only_transaction_filters_current_edition_and_section(self):
        import psycopg
        from psycopg.rows import dict_row
        from psycopg.types.json import Jsonb
        from contextlib import closing
        dsn=Path(os.environ['ROCKINGEST_DIAGNOSTIC_PG_DSN_FILE']).read_text().strip()
        with closing(psycopg.connect(dsn,autocommit=True,row_factory=dict_row)) as db:
            # Private test-only temp tables, same actual ordinary source run
            # column names/types; no live importer/owner state is opened.
            db.execute('''CREATE TEMP TABLE source_import_runs (
                id uuid PRIMARY KEY,version_id uuid NOT NULL,basis text NOT NULL,state text NOT NULL,
                input jsonb NOT NULL,outcome jsonb)''')
            db.execute("SELECT set_config('rockingest.qualification','foreground',false)")
            def record(n,edition,section,reason,step='website:fixture',state='blocked'):
                db.execute('INSERT INTO source_import_runs VALUES(%s,%s,%s,%s,%s,%s)',
                    (uid(n),edition,'c'*64,state,Jsonb({'step':step,'section':section}),
                     Jsonb({'reason':reason,'errors':{'phase':'read original'}})))
            record(100,EDITION,'Arches','reader_unresolved')
            record(101,EDITION,'Arches','PRIVATE_RAW_EXCEPTION_FIXTURE_SHOULD_NOT_ESCAPE')
            record(102,EDITION,'Other section','reader_unresolved')
            record(103,OLD,'Arches','reader_unresolved')
            record(104,EDITION,'Arches','reader_unresolved',state='superseded')
            @contextmanager
            def real_read():
                with db.transaction():
                    yield db
            with patch.object(guide_observer,'connect',real_read):
                with guide_observer.reading() as scoped:
                    self.assertEqual(scoped.execute('SHOW transaction_read_only').fetchone()['transaction_read_only'],'on')
                    self.assertEqual(scoped.execute('SHOW transaction_isolation').fetchone()['transaction_isolation'],'repeatable read')
                    result=guide_observer.reader_diagnostic_result(scoped,
                        {'id':EDITION,'source_id':SOURCE,'sha256':SOURCE_SHA},{'section':'Arches'},
                        {'number':'8','evidence':[{'id':'safe','capability':'not-for-provider'}]},
                        'a'*64,'b'*64,INVENTORY)
            self.assertEqual([entry['id'] for entry in result['logs']],[uid(100),uid(101)])
            self.assertEqual(result['logs'][0]['reason'],'reader_unresolved')
            self.assertIsNone(result['logs'][1]['reason'])
            self.assertEqual(result['logs'][1]['reasonSha256'],sha256(b'PRIVATE_RAW_EXCEPTION_FIXTURE_SHOULD_NOT_ESCAPE').hexdigest())
            self.assertNotIn('PRIVATE_RAW_EXCEPTION_FIXTURE',json.dumps(result))
            self.assertNotIn('capability',result['projection']['evidence'][0])
