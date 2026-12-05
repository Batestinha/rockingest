"""A named local legend can cite a route while its drawing remains held."""
from copy import deepcopy
from hashlib import sha256
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi import HTTPException

from rockingest_engine import guide_legend_cliff as guide,reader_delivery
from rockingest_engine.db import digest
from rockingest_engine.web_sector_reading import cited
from website_legend_association import association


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
        {'id':panel_id,'box':face,'legend':{'heading':heading},'numerals':[numeral]}]}},'gallery':gallery,
        'original':{'original':PICTURE,'url':gallery['assetUrl']}}
    record = {'collection':'listed','sourceSectorId':'publisher-place','sourceRowId':'route-record','datasetSha256':'f'*64}
    table = [{'fields':{'Type':'Multipitch','Route Name':'Pedra alta','#':'19'},'publisherRecord':record,
              'citation':{'sourceUrl':doc['url'],'domPath':'main > table > tr'}} for doc in docs]
    entry = {'place':row['place'],'label':row['number'],'name':row['name'],'table':table}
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

    def test_normal_approval_routes_the_association_as_uncertain_and_requires_current_scope(self):
        row,entry,plates,docs,context,rock = layout()
        placed,_ = association(row,entry,plates,docs,context,'publisher-place')
        proof = guide.bound_proof(VERSION,SECTION,placed)
        row['websiteCliffAssociation'] = proof
        view = row['appearances'][0]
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
              patch.object(reader_delivery,'registered_frame',return_value={'originalPhotoSha256':PICTURE})):
            self.assertTrue(guide.stage(db,VERSION,proof,rock,page,{'kind':'route'}))
            self.assertEqual(recorder.call_args.kwargs,{'recipe':guide.RECIPE,'note':guide.NOTE,'expected_original':PICTURE})
            cite = {**quote,'sourceText':rock['name']}
            fact = {'citation':cite,'field':'subject_relation','uncertain':True,'verificationNote':guide.NOTE,
                    'sourceSubjectId':SUBJECT,'value':{'targetSourceSubjectId':CLIFF}}
            guide.check_approval(db,VERSION,fact)
            self.assertEqual(len(reader_delivery.blocked_appearances(db,VERSION,row)),1)
            with self.assertRaises(HTTPException):
                guide.check_approval(db,{**VERSION,'id':SECTOR},fact)
            drift = True
            self.assertEqual(reader_delivery.blocked_appearances(db,VERSION,row),[])
            with self.assertRaises(HTTPException):
                guide.check_approval(db,VERSION,fact)


if __name__=='__main__':
    unittest.main()
