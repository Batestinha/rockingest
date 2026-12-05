"""A named local legend can cite a route while its drawing remains held."""
from contextlib import closing
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi import HTTPException
import numpy as np

from rockingest_engine import guide_legend_cliff as guide,guide_observer,reader_delivery
from rockingest_engine.db import digest
from rockingest_engine.web_sector_reading import cited
from rockingest_guide_observer import __main__ as observer_worker,engineering
from website_authored_cliff import authored_cliffs
from website_composite_strokes import RECIPE as STROKE_RECIPE
from website_legend_association import association,printed_grade_discrepancy


SOURCE = '51700000-0000-4000-8000-000000000001'
EDITION = '51700000-0000-4000-8000-000000000002'
SUBJECT = '51700000-0000-4000-8000-000000000003'
CLIFF = '51700000-0000-4000-8000-000000000004'
SECTOR = '51700000-0000-4000-8000-000000000005'
SECTION = 'https://guide.example/en/ledge'
PICTURE = sha256(b'invented retained sheet').hexdigest()
VERSION = {'id':EDITION,'source_id':SOURCE,'sha256':'a'*64}


def layout():
    gallery = {'index':0,'slug':'sheet.jpeg','assetUrl':'https://guide.example/images/sheet.jpeg'}
    photos = [{'key':'gallery','galleryItem':gallery,'domPath':'main > picture','sourceSha256':letter*64,
               'sourceUrl':url} for url,letter in ((SECTION,'b'),(SECTION.replace('/en/','/pt/'),'c'))]
    docs = [{'language':lang,'url':photo['sourceUrl'],'blocks':[photo]} for lang,photo in zip(('en','pt'),photos,strict=True)]
    citations = [cited(block,doc) for block,doc in zip(photos,docs,strict=True)]
    face = [110,59,240,200]
    panel_id = digest([PICTURE,face])
    numeral = {'number':'19','box':[144,100,164,116],'nearbyPigmentBox':[165,92,171,101]}
    heading = {'text':'The Blue Face','box':[115,3,200,17],'ocrConfidence':90}
    printed = {'number':'19','name':'Pedra Alta','text':'19 - Pedra Alta, 30m, 6a?','box':[116,26,226,40],'ocrConfidence':91}
    panel = {'slot':1,'originalSha256':PICTURE,'imageUrl':gallery['assetUrl'],'panelId':panel_id,'pixels':[240,200],
             'panelBox':face,'legendBox':[110,0,240,58],'heading':heading,'numeral':numeral,
             'printedLegendRow':printed,'galleryCitations':citations}
    view = {'panel':panel,'number':'19','slot':1,'trace':'blocked','visibility':'visible','source':citations[0],
            'traceRequirementId':'existing-trace-hold','originalSha256':PICTURE,
            'issues':[{'code':'composite_panel_trace_unverified','panelId':panel_id}]}
    row = {'subjectId':SUBJECT,'place':'Coastal Ledge','number':'19','name':'Pedra alta','appearances':[view]}
    slate = {'reading':{'compositePanels':{'pixels':panel['pixels'],'originalSha256':PICTURE,'panels':[
        {'id':panel_id,'box':face,'legend':{'heading':heading,'box':panel['legendBox'],'rows':[printed]},
         'numerals':[numeral]}]}},'gallery':gallery,
        'original':{'original':PICTURE,'url':gallery['assetUrl']}}
    record = {'collection':'listed','sourceSectorId':'publisher-place','sourceRowId':'route-record','datasetSha256':'f'*64}
    table = [{'fields':{'Type':'Multipitch','Route Name':'Pedra alta','#':'19'},'publisherRecord':record,
              'citation':{'sourceUrl':doc['url'],'domPath':'main > table > tr'}} for doc in docs]
    entry = {'place':row['place'],'label':row['number'],'name':row['name'],'table':table,'legends':[]}
    rock = {'sourceSubjectId':CLIFF,'kind':'cliff','name':heading['text'],'parent_key':SECTOR,'citation':{'locator':{
        'photographedCliff':{'panel':{'slot':1,'originalSha256':PICTURE,'panelId':panel_id,'pixelBox':face,'sources':citations}}}}}
    context = {'sector':{'name':row['place'],'key':SECTOR,'sourceSubjectId':SECTOR},'mainCliff':None,'rocks':{},
               'captionedBoulders':{('Coastal Ledge','20'):rock}}
    return row,entry,{1:slate},docs,context,rock


class LocalLegend(unittest.TestCase):
    def test_exact_local_name_binds_without_finished_line(self):
        row,entry,plates,docs,context,rock = layout()
        result,bound = association(row,entry,plates,docs,context,'publisher-place')
        self.assertIs(bound,rock)
        self.assertEqual((result['cliffSourceSubjectId'],result['original']['originalSha256'],result['original']['trace']),
                         (CLIFF,PICTURE,'blocked'))
        self.assertNotIn('solidStroke',result['original'])
        self.assertNotIn('point',result)
        self.assertEqual(result['original']['routeRowBox'],[116,26,226,40])
        self.assertEqual(len(result['publisherRows']),2)

    def test_wrong_local_name_number_photo_and_sector_title_hold(self):
        for reason in ('number','name','nearby_only','sector_title','shared_legend','another_photo','duplicate_name','settled'):
            with self.subTest(reason=reason):
                row,entry,plates,docs,context,rock = layout()
                panel = row['appearances'][0]['panel']
                if reason=='number':
                    panel['printedLegendRow']['text'] = '190 - Pedra Alta, 30m, 6a?'
                if reason=='name':
                    panel['printedLegendRow']['text'] = '19 - Pedra Árida, 30m, 6a?'
                if reason=='nearby_only':
                    panel['printedLegendRow'] = None
                if reason=='sector_title':
                    panel['heading']['text'] = row['place']
                    rock['name'] = row['place']
                if reason=='shared_legend':
                    plates[1]['reading']['compositePanels']['sharedLegend'] = True
                if reason=='another_photo':
                    rock['citation']['locator']['photographedCliff']['panel']['originalSha256'] = 'd'*64
                if reason=='duplicate_name':
                    context['rocks']['separate photograph'] = {**rock,'sourceSubjectId':SECTOR}
                if reason=='settled':
                    row['rock'] = rock
                self.assertIsNone(association(row,entry,plates,docs,context,'publisher-place'))

    def test_missing_or_drifted_capture_holds_only_that_observation(self):
        controls = ('slot','gallery member','reading','original','panel','name evidence','coordinates','route type')
        for control in controls:
            with self.subTest(control=control):
                row,entry,plates,docs,context,_ = layout()
                view = row['appearances'][0]
                if control == 'slot':
                    del view['slot']
                if control == 'gallery member':
                    del plates[1]
                if control == 'reading':
                    del plates[1]['reading']
                if control == 'original':
                    plates[1]['original']['original'] = 'f'*64
                if control == 'panel':
                    plates[1]['reading']['compositePanels']['panels'].clear()
                if control == 'name evidence':
                    plates[1]['reading']['compositePanels']['panels'][0]['legend']['rows'].clear()
                if control == 'coordinates':
                    del view['panel']['pixels']
                if control == 'route type':
                    for source in entry['table']:
                        del source['fields']['Type']
                self.assertIsNone(association(row,entry,plates,docs,context,'publisher-place'))
                other_row,other_entry,other_plates,other_docs,other_context,_ = layout()
                self.assertIsNotNone(association(other_row,other_entry,other_plates,other_docs,other_context,'publisher-place'))

    def test_two_independent_local_strokes_establish_one_word_named_face(self):
        first,first_entry,plates,docs,_,_ = layout()
        plate = plates[1]
        sheet = plate['reading']['compositePanels']
        frame, = sheet['panels']
        sheet['analysisPixels'] = sheet['pixels']
        frame['legend']['heading']['text'] = 'Farol'
        plate['gallery']['title'] = first['place']
        second,second_entry = deepcopy((first,first_entry))
        second.update(number='20',name='Outra via')
        second_entry.update(label='20',name=second['name'])
        for source in second_entry['table']:
            source['fields'].update({'#':'20','Route Name':second['name']})
            source['publisherRecord']['sourceRowId'] = 'another-route-record'
        second['appearances'][0]['number'] = '20'
        frame['numerals'].clear()
        frame['legend']['rows'].clear()
        frame['solidStrokes'] = []
        for index,row in enumerate((first,second)):
            panel = row['appearances'][0]['panel']
            key = panel['printedLegendRow']
            key.update(number=row['number'],name=row['name'],text=f"{row['number']} - {row['name']}, 30m, 6a")
            panel['numeral'].update(number=row['number'],box=[140+40*index,172,154+40*index,186],pigment='cyan')
            points = [[147+40*index,174],[146+40*index,150],[152+40*index,122],[149+40*index,90]]
            panel['solidStroke'] = {'recipe':STROKE_RECIPE,'originalSha256':PICTURE,'panelId':panel['panelId'],
                                    'panelBox':panel['panelBox'],'number':row['number'],'numeralBox':panel['numeral']['box'],
                                    'printedKeyBox':key['box'],'pigment':'cyan','points':points,
                                    'stationStart':{'centre':points[0]},'stationFinish':{'centre':points[-1]}}
            frame['numerals'].append(panel['numeral'])
            frame['legend']['rows'].append(key)
            frame['solidStrokes'].append(panel['solidStroke'])
        gray = np.random.default_rng(42).integers(30,200,(200,240),dtype=np.uint8)
        original = np.repeat(gray[:,:,None],3,axis=2)
        readings = {doc['url']:{'sector':first['place'],'citation':{}} for doc in docs}
        with patch('website_authored_cliff.wall_descriptions',return_value=readings):
            entries = [first_entry,second_entry]
            def resolve(rows,pixels):
                return authored_cliffs(docs,entries,deepcopy(rows),{},plates,SECTION,lambda _:pixels)
            resolved, = resolve([first,second],original)
            self.assertEqual((resolved['name'],resolved['kind'],resolved['routes']),('Farol','cliff',['19','20']))
            self.assertEqual(resolved['panel']['originalSha256'],PICTURE)
            self.assertEqual(resolve([first],original),[])
            split = original.copy()
            split[:,153:185] = [44,137,231]
            self.assertEqual(resolve([first,second],split),[])

    def test_retains_disputed_printed_pitches_and_cites_the_exact_view(self):
        row,entry,plates,docs,context,_ = layout()
        panel = row['appearances'][0]['panel']
        printed = '19 - Pedra Alta, 20m+40m, L1: 6b?, L2: 6a?;'
        panel['printedLegendRow']['text'] = printed
        catalogue = '6b+?, [pendulum 15m], 6a+'
        for source in entry['table']:
            source['fields']['Grade'] = catalogue
        row['source'] = entry['table'][0]['citation']
        row['appearances'][0]['originalSha256'] = PICTURE
        caption = {'label':'19','name':'Pedra Alta','printedGrade':catalogue,'slot':1,'citation':panel['galleryCitations'][0]}
        entry['legends'] = [caption,{**caption,'embeddedKey':True}]
        proof,_ = association(row,entry,plates,docs,context,'publisher-place')
        hold = printed_grade_discrepancy(proof,entry)
        self.assertEqual(hold['printedPhotoLegend'],{'text':printed,'length':'20m+40m','grade':'L1: 6b?, L2: 6a?'})
        self.assertEqual(hold['websiteTable']['reading'],catalogue)
        self.assertEqual(hold['websiteCaptions'],[{'reading':catalogue,'slot':1,'source':caption['citation']}])
        row['sourceHolds'] = [hold]
        item,evidence = guide_observer.entry_item(row,[EDITION,SECTION])
        observed, = [value for value in item['holds'] if value['code']=='printed_panel_grade_discrepancy']
        self.assertEqual((observed['kind'],observed['locator']['sourcePixelBox']),('sourceHolds',panel['printedLegendRow']['box']))
        self.assertEqual(observed['detail']['printedPhotoLegend']['text'],printed)
        self.assertTrue(any(ref['kind']=='source-image' and ref['originalSha256']==PICTURE for ref in evidence))
        request = SimpleNamespace(state=SimpleNamespace(guide_observer_grant={'signingKey':b'c'*32}))
        scopes = {'sourceId':SOURCE,'editionId':EDITION}
        snapshot = 'e'*64
        item['evidence'] = [{'id':digest([item['key'],spec]),**spec} for spec in evidence]
        signed = guide_observer.signed_item(request,VERSION,SECTOR,snapshot,item)
        with TemporaryDirectory(prefix='printed-panel-grade-hold-') as name,(
                closing(observer_worker.database(Path(name)/'observer.sqlite'))) as ledger,(
                closing(engineering.writable(Path(name)/'engineering.sqlite'))) as work:
            observer_worker.discover_editions(ledger,{'items':[{**scopes,'state':'ready','mediaType':'application/zip',
              'originalSha256':VERSION['sha256']}],'nextOffset':None,'snapshot':snapshot},90)
            discovery = ledger.execute('SELECT * FROM discovery WHERE source=?',(SOURCE,)).fetchone()
            observer_worker.discover_sections(ledger,discovery,{**scopes,'nextOffset':None,'snapshot':snapshot,
              'items':[{'section':SECTION,'inventoryId':SECTOR}]})
            scope = ledger.execute('SELECT * FROM sections WHERE source=?',(SOURCE,)).fetchone()
            for now in (100,110):
                with ledger:
                    observer_worker.section_updates(ledger,scope,{**scopes,'section':SECTION,'inventoryId':SECTOR,
                         'originalSha256':VERSION['sha256'],'readerBasis':'b'*64,'snapshot':snapshot,'nextOffset':None,
                         'total':1,'stage':3,'items':[signed]},now)
                self.assertEqual(engineering.intake(work,ledger,now,64),len(item['holds'])+1 if now==100 else 0)
            current = engineering.current(ledger,observed['key'])
            self.assertEqual(current['issue']['detail']['printedPhotoLegend']['length'],'20m+40m')
            self.assertEqual(current['firstSeen'],100)
            self.assertEqual(current['triage']['status'],'independent_triage_required')
            self.assertFalse(engineering.claimable(current))
        for honest_table in ('6b, 6a','6b+?, [variation grade 6a], 6a+, 6c','8a+, 6b and 6a'):
            with self.subTest(honest_table=honest_table):
                entry['table'][0]['fields']['Grade'] = honest_table
                self.assertIsNone(printed_grade_discrepancy(proof,entry))

    def test_normal_approval_routes_the_association_as_uncertain_and_requires_current_scope(self):
        row,entry,plates,docs,context,rock = layout()
        placed,_ = association(row,entry,plates,docs,context,'publisher-place')
        proof = guide.bound_proof(VERSION,SECTION,placed)
        row['websiteCliffAssociation'] = proof
        view = row['appearances'][0]
        view['galleryFrame'] = {'pageId':'trusted-page','page':1,'sourceUrl':placed['original']['imageUrl'],
                                'stagedFrameSha256':'a'*64}
        page = {'id':'trusted-page','version_id':EDITION,'number':1,'sha256':PICTURE,'url':placed['original']['imageUrl']}
        expected = {**view['panel'],'source':view['source'],'subjectId':SUBJECT,'number':view['number'],
                    'issues':view['issues'],'geometrySha256':None}
        drift = False

        def db_result(sql,params):
            if 'FROM climb_outbox' in sql:
                return SimpleNamespace(fetchone=lambda:None)
            if 'FROM versions v' in sql:
                self.assertEqual(params,(SECTION,EDITION,SOURCE,VERSION['sha256']))
                return SimpleNamespace(fetchone=lambda:{'entries':[] if drift else [row]})
            if 'FROM units' in sql:
                return SimpleNamespace(fetchone=lambda:{'input':proof})
            if 'FROM source_entity_bindings' in sql:
                return SimpleNamespace(fetchall=lambda:[{'name':rock['name'],'kind':'cliff'}])
            if 'FROM climb_requirements' in sql:
                return SimpleNamespace(fetchone=lambda:{'input':expected,'receipt':None,'state':'blocked'})
            raise AssertionError(sql)

        db = SimpleNamespace(execute=db_result)
        quote = {'locator':{}}
        with (patch.object(guide.source_imports,'check_lane'),patch.object(guide.operation_modes,'approves_doubts',return_value=True),
              patch.object(guide.semantics,'citation',return_value=quote),patch.object(guide,'foreground_unit',return_value='proof-unit'),
              patch.object(guide.guide_cliff_admission,'record_relation') as recorder,
              patch.object(guide.blobs,'read',return_value=b'invented retained sheet'),
              patch('rockingest_engine.website_catalog_frames.registered_frame',
                    return_value={'originalPhotoSha256':PICTURE}) as frame):
            self.assertTrue(guide.stage(db,VERSION,proof,rock,page,{'kind':'route'}))
            self.assertEqual(recorder.call_args.kwargs,{'recipe':guide.RECIPE,'note':guide.NOTE,'expected_original':PICTURE})
            cite = {**quote,'sourceText':rock['name']}
            fact = {'citation':cite,'field':'subject_relation','uncertain':True,'verificationNote':guide.NOTE,
                    'sourceSubjectId':SUBJECT,'value':{'targetSourceSubjectId':CLIFF}}
            guide.check_approval(db,VERSION,fact)
            self.assertEqual(len(reader_delivery.blocked_appearances(db,VERSION,row,SECTION)),1)
            self.assertEqual(frame.call_args.args[-1],reader_delivery.gallery_projection(view))
            self.assertIn('panel',view)
            self.assertEqual(reader_delivery.blocked_appearances(db,VERSION,row,SECTION+'/other'),[])
            with self.assertRaises(HTTPException):
                guide.check_approval(db,{**VERSION,'id':SECTOR},fact)
            drift = True
            self.assertEqual(reader_delivery.blocked_appearances(db,VERSION,row,SECTION),[])
            with self.assertRaises(HTTPException):
                guide.check_approval(db,VERSION,fact)


if __name__=='__main__':
    unittest.main()
