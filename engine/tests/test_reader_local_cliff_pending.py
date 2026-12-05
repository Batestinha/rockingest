"""Pending-only reading of an already named cliff; no location or clean-photo claim."""
from copy import deepcopy
import json, os, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from rockingest_engine import reader_local_cliff_pending as local, reader_pending_assessments as assessment
from rockingest_engine import reader_delivery as reader, reader_first_release as release, guide_website_assessment as api
from rockingest_engine.db import digest
from rockingest_guide_observer import website_assessment as consumer


ENV='ROCKINGEST_RAVINA_LOCAL_PANEL_REPLAY'


def replay(folder, number):
    data=json.loads((folder/'assembly-source.json').read_bytes())
    scope,=json.loads((folder/'scopes.json').read_bytes())
    subject=next(x for x in data['entities'] if x['source_label']==number)
    cliff=next(x for x in data['entities'] if x['name']=='Sultão' and x['kind']=='cliff')
    candidate=next(x['candidate'] for x in data['assemblies'] if x['subject_id']==subject['source_subject_id'])
    requirements=[r for r in data['requirements'] if r['input'].get('subjectId')==subject['source_subject_id']]
    registered=next(r for r in requirements if r['state']=='verified')
    raw=registered['input']
    panel={k:v for k,v in raw.items() if k not in ('source','subjectId','geometrySha256','issues')}
    visible={**{k:raw[k] for k in ('slot','number','source','originalSha256','issues')},
             'trace':'verified','traceRequirementId':registered['id'],'panel':panel,'visibility':'visible'}
    preparation=next(r for r in json.loads((folder/'projection.json').read_bytes())['preparations']['held']
                     if r['slot']==visible['slot'] and r['panelId']==panel['panelId'])
    visible['photoHold']={'reason':preparation['reason'],'inputSha256':preparation['basis']}
    blocked=next(r for r in requirements if r['state']=='blocked')
    raw=blocked['input']
    partial={**{k:raw[k] for k in ('slot','number','source','originalSha256','issues')},
             'trace':'blocked','traceRequirementId':blocked['id'],'extent':'partial','visibility':'visible'}
    row={'number':number,'name':subject['name'],'place':subject['citation']['locator']['sourceSubsector'],
         'source':subject['citation']['locator']['sourceBlock'],'subjectId':subject['source_subject_id'],
         'climbId':candidate['id'],'rock':{'name':cliff['name'],'kind':'cliff','sourceSubjectId':cliff['source_subject_id'],
              'citation':cliff['citation']},'appearances':[partial,visible],
         'assemblyErrors':['pending_work:location','pending_work:line']}
    version={'id':cliff['citation']['sourceDocumentId'],'source_id':candidate['records'][0]['fields']['sources'][0]['sourceId'],
             'sha256':scope['originalSha256'],'original_blob':scope['originalSha256'],'media_type':'application/zip'}
    return data,version,scope,row,candidate,requirements,subject,cliff


@unittest.skipUnless(os.environ.get(ENV),'Requires actual prior ordinary Ravina replay artifacts')
class AuthenticOptics(unittest.TestCase):
    def setUp(self):
        self.folder=Path(os.environ[ENV])
    def test_actual_two_local_routes_keep_verified_trace_and_two_pending_views(self):
        for number in ('14','15'):
            with self.subTest(number=number):
                data,version,scope,row,climb,requirements,subject,cliff=replay(self.folder,number)
                source=local.panel_source(scope,row,version['id'])
                self.assertEqual(source['cliffName'],cliff['name'])
                self.assertTrue(local.verified_trace(requirements[1] if requirements[1]['state']=='verified' else requirements[0],
                                                     row['appearances'][1],row['subjectId']))
                self.assertEqual(reader.pending_gallery_views(row),row['appearances'])
                self.assertTrue(release.held(row,scope,local_panel=True,source_id=version['source_id'],edition_id=version['id']))
                self.assertFalse(release.held(row,scope,local_panel=False,source_id=version['source_id'],edition_id=version['id']))
                questions=[v for v in json.loads((self.folder/'assessment-source.json').read_bytes())
                    if (v.get('input') or {}).get('climb',{}).get('id')==climb['id'] and
                    (v.get('input') or {}).get('elements')==['location'] and
                    (v.get('input') or {}).get('sectorCapture',{}).get('evidenceSha256')==scope['evidenceSha256']]
                class QuestionStorage:
                    def execute(self,sql,args):
                        if 'climb_verify_absence' in sql:return SimpleNamespace(fetchone=lambda:None)
                        return SimpleNamespace(fetchall=lambda:questions)
                self.assertIsNotNone(assessment.pending_question(QuestionStorage(),version,climb['id'],scope,'location'))
                # Current source requirement, not the model or a clean drawing.
                m=deepcopy(row);m['appearances'][1]['cleanPhoto']={'assetId':'already ready'}
                self.assertEqual(reader.pending_gallery_views(m),m['appearances'][:1])
                for change in ('foreign_original','other_number','other_name','crossed_panel','stale_edition','missing_sheet','sector_title'):
                    with self.subTest(change=change):
                        changed=deepcopy(row); altered=deepcopy(scope); ed=version['id']
                        if change=='foreign_original':changed['appearances'][1]['originalSha256']='0'*64
                        if change=='other_number':changed['number']='13'
                        if change=='other_name':changed['name']='Wrong route'
                        if change=='crossed_panel':changed['appearances'][1]['panel']['panelId']='0'*64
                        if change=='stale_edition':ed='00000000-0000-4000-8000-000000000010'
                        if change=='missing_sheet':altered['images']=[i for i in altered['images'] if i['sha256']!=source['photo']['originalSha256']]
                        if change=='sector_title':changed['rock']['name']=changed['place']
                        self.assertIsNone(local.panel_source(altered,changed,ed))
    def test_pending_location_requires_elected_semantic_parent_and_current_sheet(self):
        # The original optical, relation locator, scope and question payloads
        # come from the retained normal local run. The Raw Fact transport
        # below is a controlled projection because that export retained IDs
        # but not the selected fact bodies. No receiver acceptance is asserted.
        import hashlib,zipfile
        original=os.environ.get('ROCKINGEST_RAVINA_LOCAL_ORIGINAL')
        if not original:self.skipTest('Requires original archive to reopen real map and sheet')
        for number in ('14','15'):
            with self.subTest(number=number):
                data,version,scope,row,candidate,requirements,subject,wall=replay(self.folder,number)
                candidate=deepcopy(candidate)
                root=candidate['records'][0]; cliff=next(r for r in candidate['records'] if r['fields']['kind']=='CLIFF')
                sector=next(r for r in candidate['records'] if r['fields']['kind']=='SECTOR')
                target=row['subjectId'];parent=wall['source_subject_id']
                def fact(i,sub,field,value,cite):
                    ident=f'00000000-0000-4000-8000-{i:012}'
                    cite={**cite,'evidenceSha256':digest({k:v for k,v in cite.items() if k!='evidenceSha256'})}
                    p={'revisionId':ident,'sourceVersionId':version['id'],'sourceSubjectId':sub,'field':field,'value':value,
                       'operation':'upsert','citation':cite,'uncertain':False,'derivation':{'recipe':local.FACT_RECIPE+'/control'}}
                    return {'revision_id':ident,'payload':p}
                rows=[fact(101,target,'source_label',number,subject['citation']),
                      fact(102,target,'subject_relation',{'relation':'parent','targetSourceSubjectId':parent},subject['citation']),
                      fact(103,parent,'name',wall['name'],wall['citation'])]
                root['evidenceIds'] += [r['revision_id'] for r in rows[:2]]
                cliff['evidenceIds'].append(rows[2]['revision_id'])
                candidate['evidenceRevisionIds'] += [r['revision_id'] for r in rows]
                byid={r['id']:r for r in requirements}
                questions=[v for v in json.loads((self.folder/'assessment-source.json').read_bytes())
                    if (v.get('input') or {}).get('climb',{}).get('id')==candidate['id'] and
                    (v.get('input') or {}).get('elements')==['location'] and
                    (v.get('input') or {}).get('sectorCapture',{}).get('evidenceSha256')==scope['evidenceSha256']]
                class Storage:
                    def __init__(self):self.records={r['revision_id']:deepcopy(r['payload']) for r in rows}
                    def execute(self,sql,args):
                        if 'FROM versions v' in sql:return SimpleNamespace(fetchone=lambda:{'entries':[row]})
                        if 'FROM source_fact_revisions' in sql:
                            p=self.records.get(args[0]);return SimpleNamespace(fetchone=lambda:{'payload':p} if p else None)
                        if 'FROM climb_requirements' in sql:return SimpleNamespace(fetchone=lambda:byid.get(args[1]))
                        if 'climb_verify_absence' in sql:return SimpleNamespace(fetchone=lambda:None)
                        if 'climb_assess' in sql:return SimpleNamespace(fetchall=lambda:questions)
                        raise AssertionError(sql)
                db=Storage()
                with zipfile.ZipFile(original) as archive:
                    raw_map=archive.read('sha256/'+scope['mapSha256'])
                    photo=archive.read('sha256/'+row['appearances'][1]['originalSha256'])
                    self.assertEqual(hashlib.sha256(photo).hexdigest(),row['appearances'][1]['originalSha256'])
                    self.assertEqual(hashlib.sha256(raw_map).hexdigest(),scope['mapSha256'])
                def read_map(ref,limit):
                    self.assertEqual(ref,scope['mapSha256']);return raw_map
                with patch.object(assessment,'read_blob',side_effect=read_map):
                    witness=assessment.binding(db,version,candidate,rows,'location',scope=scope)
                    self.assertIsNotNone(witness)
                    self.assertEqual(witness['statement']['sourceAssessment']['evidenceIds'],[rows[1]['revision_id']])
                    self.assertNotIn('markedCliffPlacement',witness)
                    self.assertTrue(assessment.unknown_position(root['fields']))
                    for change in ('crossed_elected_parent','stale_name','wrong_publisher_row','verified_coordinate','missing_observation'):
                        with self.subTest(change=change):
                            cross=deepcopy(candidate); bad=Storage()
                            if change=='crossed_elected_parent':bad.records[rows[1]['revision_id']]['value']['targetSourceSubjectId']='foreign'
                            if change=='stale_name':bad.records.pop(rows[2]['revision_id'])
                            if change=='wrong_publisher_row':bad.records[rows[1]['revision_id']]['citation']['locator']['publisherRecord']['sourceSectorId']='foreign'
                            if change=='verified_coordinate':cross['records'][0]['fields']['spatial']['point']={'coordinates':[1,2]}
                            testrows=rows[:-1] if change=='missing_observation' else rows
                            self.assertIsNone(assessment.binding(bad,version,cross,testrows,'location',scope=scope))

    def test_two_distinct_pending_seals_through_normal_selector_with_controlled_frame_transport(self):
        data,version,scope,row,climb,requirements,subject,cliff=replay(self.folder,'14')
        byid={r['id']:r for r in requirements}
        for view in row['appearances']:
            # Only this Catalog response boundary is a synthetic control; all
            # appearance trace requirements above are actual ordinary receipts.
            view['galleryFrame']={'pageId':'a','page':view['slot'],'sourceUrl':'local-control','stagedFrameSha256':'f'*64}
        class Storage:
            def execute(self,sql,args):return SimpleNamespace(fetchone=lambda:byid.get(args[1]))
        def frame(db,v,s,view):
            return {'originalPhotoSha256':view['originalSha256'],'projectedPhotoSha256':digest(view['originalSha256']),
                    'catalogAssetId':'catalog-control','catalogReceiptSha256':'e'*64,'page':view['slot']+10}
        with patch('rockingest_engine.website_catalog_frames.registered_frame',side_effect=frame):
            observed=reader.blocked_appearances(Storage(),version,row,scope['section'])
            self.assertEqual(len(observed),2)
            self.assertFalse('photoHold' in observed[0]['view'])
            self.assertEqual(observed[1]['view']['trace'],'verified')
            changed=deepcopy(row);changed['appearances'][1]['panel']['solidStroke']['points'][0][0]+=1
            self.assertEqual(reader.blocked_appearances(Storage(),version,changed,scope['section']),[])
            with patch.object(reader,'current_inventory',return_value=row), patch.object(reader,'source_number_evidence',return_value=['test-label-citation']):
                proof=reader.missing_line(Storage(),version,climb,[],scope['section'])
            self.assertEqual([r['statement']['reason'] for r in proof['readings']],[reader.LINE_REASON,reader.LINE_CLEANUP_REASON])
            self.assertEqual(len({r['statement']['source']['originalPhotoSha256'] for r in proof['readings']}),2)
    def test_signed_packet_never_counts_one_sheet_twice(self):
        data,version,scope,row,climb,*_=replay(self.folder,'15')
        dep='9'*64
        class Storage:
            def execute(self,sql,args):
                if 'SELECT s.section' in sql:return SimpleNamespace(fetchone=lambda:{'section':scope['section'],'capture':scope,'entries':[row],'sector_subject':'sector'})
                return SimpleNamespace(fetchall=lambda:[{'dependency':dep,'element':'location','name':row['name'],'subjects':[row['subjectId']],'pending':True}])
        edition={**version,'id':version['id']}
        identity,specs,manifest=api.packets(Storage(),edition,'00000000-0000-4000-8000-000000000012')[0]
        self.assertEqual(sum(s['role']=='localNumberedCliffSheet' for s in specs),1)
        self.assertFalse(any(s['role'] in ('numberedCliffPhoto','titledCliffSheet') for s in specs))
        case={k:manifest[k] for k in ('sourceId','editionId','editionSha256','inventoryId','section','field','name','number','place')}
        case['sourceLocation']={'accountingKey':dep,'captureItemKey':identity['key']}
        records=[{'representation':consumer.MANIFEST,'sourceSha256':manifest['scopeSha256'],'itemKey':identity['key'],'websiteData':manifest}]
        for spec in manifest['originals']:
            records.append({'representation':spec['kind'],'sourceSha256':spec['sha256'],'kind':'image' if spec['kind']==consumer.IMAGE else 'text',
                            'evidenceId':spec['id'],'itemKey':identity['key'],'websiteRole':spec['role'],'websitePage':spec['page']})
        self.assertIsNotNone(consumer.binding(case,records))
        answer={'observations':[{'evidenceId':s['id'],'reading':'no_individual_position_seen','detail':'No individually identified position on this item'} for s in manifest['originals']]}
        _,audit=consumer.audit(case,answer,manifest)
        self.assertEqual(audit['ownerDisposition'],'refused');self.assertEqual(audit['ownerRefusal'],'ai_absence_cannot_authorize_owner_mark')
        crossed=deepcopy(records); sheet=next(s for s in crossed[0]['websiteData']['originals'] if s['role']=='localNumberedCliffSheet')
        sheet['role']='titledCliffSheet'
        self.assertIsNone(consumer.binding(case,crossed))


@unittest.skipUnless(os.environ.get('ROCKINGEST_CURRENT_RAVINA_14_15'),'Requires actual current G1 accepted/raw input projection')
class CurrentG1(unittest.TestCase):
    def test_current_elected_facts_and_all_originals_reopen_both_locations_without_mark(self):
        from contextlib import ExitStack
        from hashlib import sha256
        from zipfile import ZipFile
        path=Path(os.environ['ROCKINGEST_CURRENT_RAVINA_14_15'])
        given=json.loads(path.read_bytes())
        # Independent current snapshot: these are normal approved rows and
        # current raw bodies, not an engineered decision or generated fact.
        self.assertEqual(given['sourceWrites'],0)
        self.assertEqual(given['ownerPosts'],0)
        self.assertEqual(given['distinctReceived'],2)
        scope,=json.loads((Path(os.environ[ENV])/'scopes.json').read_bytes())
        version={'id':given['editionId'],'source_id':given['sourceId'],'sha256':scope['originalSha256'],
                 'original_blob':scope['originalSha256'],'media_type':'application/zip'}
        raw={r['revision_id']:r['payload'] for r in given['rawFacts']}
        traces={r['id']:r for r in given['traceRequirements']}
        paths=[Path(os.environ['ROCKINGEST_RAVINA_LOCAL_ORIGINAL']),*map(Path,
               os.environ['ROCKINGEST_RAVINA_COMPANIONS'].split(os.pathsep))]
        with ExitStack() as stack:
            archives=[stack.enter_context(ZipFile(p)) for p in paths]
            opened=set()
            def reopen(ref,limit):
                copies=[z for z in archives if 'sha256/'+ref in z.namelist()]
                self.assertEqual(len(copies),1,ref)
                b=copies[0].read('sha256/'+ref)
                self.assertLessEqual(len(b),limit);self.assertEqual(sha256(b).hexdigest(),ref)
                opened.add(ref);return b
            stack.enter_context(patch.object(assessment,'read_blob',side_effect=reopen))
            for wrapped in given['entries']:
                entry=wrapped['row']; subject=entry['subjectId']
                candidate=next(a['candidate'] for a in given['assemblies'] if a['subject_id']==subject)
                current=[r for r in given['accepted'] if r['payload']['sourceSubjectId'] in candidate['dependencies']]
                relation=next(r['revision_id'] for r in current if r['payload']['sourceSubjectId']==subject and r['payload']['field']=='subject_relation')
                class Projection:
                    def execute(self,sql,args):
                        if 'FROM versions v' in sql:return SimpleNamespace(fetchone=lambda:{'entries':[entry]})
                        if 'FROM source_fact_revisions' in sql:
                            value=raw.get(str(args[0]));return SimpleNamespace(fetchone=lambda:{'payload':value} if value else None)
                        if 'FROM climb_requirements' in sql:return SimpleNamespace(fetchone=lambda:traces.get(str(args[1])))
                        if 'climb_verify_absence' in sql:return SimpleNamespace(fetchone=lambda:None)
                        if 'climb_assess' in sql:return SimpleNamespace(fetchall=lambda:[q for q in given['questions']
                            if q['input']['climb']['id']==args[1] and q['input']['elements']==[args[2]] and
                               q['input']['sectorCapture']['evidenceSha256']==args[3]])
                        raise AssertionError(sql)
                p=Projection()
                location=assessment.binding(p,version,candidate,current,'location',scope=scope,reopen=True)
                self.assertEqual(location['statement']['sourceAssessment']['evidenceIds'],[relation])
                self.assertNotIn('markedCliffPlacement',location)
                self.assertNotIn('unverified',candidate['records'][0])
                self.assertTrue(assessment.unknown_position(candidate['records'][0]['fields']))
                # This earlier source edition has not staged the second
                # whole-sheet Catalog binding. Never claim a sealed line here.
                selected=reader.pending_gallery_views(entry)
                self.assertEqual([v['trace'] for v in selected],['blocked','verified'])
                self.assertTrue(selected[0].get('galleryFrame'))
                self.assertFalse(selected[1].get('galleryFrame'))
                with patch('rockingest_engine.website_catalog_frames.registered_frame',return_value={'fixture':'no real receipt'}):
                    self.assertEqual(reader.blocked_appearances(p,version,entry,scope['section']),[])
                # Removal of the exact approved relation is still a refusal
                # even if the source photo and its title remain available.
                self.assertIsNone(assessment.binding(p,version,candidate,[r for r in current if r['revision_id']!=relation],
                                                    'location',scope=scope,reopen=True))
            self.assertEqual(opened,{p['sha256'] for p in scope['pages']}|{i['sha256'] for i in scope['images']}|{scope['mapSha256']})

    def test_historical_grade_is_distinct_from_actual_both_website_literals(self):
        from tempfile import TemporaryDirectory
        from zipfile import ZipFile
        from foreground_website_rows import read_pages
        from read_sector_website import with_trusted_catalogue
        from rockingest_engine.web_sector_reading import read_sector
        from website_legend_association import local_named_grade_discrepancy
        given=json.loads(Path(os.environ['ROCKINGEST_CURRENT_RAVINA_14_15']).read_bytes())
        scope,=json.loads((Path(os.environ[ENV])/'scopes.json').read_bytes())
        with TemporaryDirectory(prefix='local-grade-original-control-') as tmp, patch.dict(os.environ,ENGINE_EVIDENCE_DIR=tmp),ZipFile(os.environ['ROCKINGEST_RAVINA_LOCAL_ORIGINAL']) as archive:
            manifest=json.loads(archive.read('manifest.json'))
            pages=[p for p in manifest['documents'] if not p.get('alias') and p['url'] in {s['url'] for s in scope['pages']}]
            docs,holds=read_pages(archive,list(enumerate(pages,1)),frozen_only=True)
            self.assertEqual(len(docs),2);self.assertFalse(holds)
            entries=read_sector([with_trusted_catalogue(d) for _,d in docs])['tableClimbs']
            for wrapped in given['entries']:
                row=wrapped['row'];entry=next(r for r in entries if r['label']==row['number'])
                version={'id':given['editionId']}
                proof=local_named_grade_discrepancy(scope,row,entry,version)
                literal=proof['printedPhotoLegend']
                expected={'14':('6c+?','25m','6c'),'15':('6b?','45m','6b, V+.')}[row['number']]
                self.assertEqual((literal['grade'],literal['length'],proof['websiteTable']['reading']),expected)
                self.assertEqual([c['reading'] for c in proof['websiteCaptions']],[expected[2],expected[2]])
                self.assertNotIn('effectiveGrade',proof)
                self.assertTrue(all(c['source']['sourceSha256'] in {p['sha256'] for p in scope['pages']} for c in proof['websiteCaptions']))
                for mutation in ('wrong_number','wrong_name','wrong_sheet','wrong_publisher','crossed_grade'):
                    with self.subTest(number=row['number'],mutation=mutation):
                        r=deepcopy(row);e=deepcopy(entry)
                        if mutation=='wrong_number':r['number']='7'
                        if mutation=='wrong_name':r['name']='Another climb'
                        if mutation=='wrong_sheet':r['appearances'][1]['originalSha256']='0'*64
                        if mutation=='wrong_publisher':e['table'][0]['publisherRecord']['sourceRowId']='other'
                        if mutation=='crossed_grade':
                            e['table'][0]['fields']['Grade']='different'
                        self.assertIsNone(local_named_grade_discrepancy(scope,r,e,version))
