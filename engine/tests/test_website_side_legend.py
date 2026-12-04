import cv2
from hashlib import sha256
import json
from os import environ
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile

import numpy as np
from PIL import Image

from read_sector_website import captured
from rockingest_engine import source_appearances
from rockingest_engine.web_sector_reading import read_sector
from website_description_sheets import bind_sheets
from website_entry_inventory import inventory_rows, inventory_side_legends, record_preparations, record_traces
from website_photo_sources import checked_plates
from website_sheet_annotations import apply_sheet_evidence
from website_side_legend import identity_method, read


class DescriptionPhotoAvailabilityTests(unittest.TestCase):
    def test_missing_original_is_held_and_available_photo_still_binds(self):
        source='https://guide.test/sector'
        image='https://guide.test/close.jpg'
        photo_sha, sheet_sha='a'*64,'b'*64
        entry={'place':'Ridge','label':'3','legends':[{'slot':3,'slug':'close.jpg','label':'3','grade':'6c'}]}
        docs=[{'language':'en','blocks':[{'key':'gallery','sourceUrl':source,'sourceSha256':'c'*64,
                'galleryItem':{'index':2,'slug':'close.jpg','assetUrl':image}}]}]
        rows={('Ridge','3'):[{'number':'14','grade':'6c','slot':4,'originalSha256':sheet_sha,'box':[.2,.3,.8,.4]}]}
        originals=[{'url':image,'original':photo_sha}]
        decode=Mock(side_effect=AssertionError('The declared photograph is absent'))
        hold,=apply_sheet_evidence({},[entry],rows,decode,documents=docs,originals=originals)
        self.assertEqual((hold['code'],hold['slot'],hold['imageUrl'],hold['originalSha256']),
                         ('description_sheet_photo_unavailable',3,image,photo_sha))
        self.assertEqual(hold['citedSheetRows'][0]['sheetOriginalSha256'],sheet_sha)
        decode.assert_not_called()
        reading={'originalSha256':photo_sha,'pixels':[400,500],
                 'singlePitchCheck':{'labels':['3'],'originalSha256':photo_sha},
                 'marks':[{'label':'3','ocr':'3','glyph':'3','ocrConfidence':90,'glyphScore':.9,'radiusPixels':10}],
                 'lines':[{'label':'3','points':[[.5,.9],[.5,.1]]}],'printing':[{'recognized':False}]}
        word={'grade':'6c','box':[.5,.4,.55,.44]}
        with patch('website_sheet_annotations.paired_annotations',return_value={'3':word}):
            self.assertEqual(apply_sheet_evidence({3:{'reading':reading}},[entry],rows,decode,
                                                  documents=docs,originals=originals),[])
        self.assertEqual(reading['locatedGrades']['3'],{**word,'descriptionSheet':sheet_sha,'sheetNumber':'14'})


class HistoricalSideLegendTests(unittest.TestCase):
    def setUp(self):
        cv2.setNumThreads(1)

    def test_drawn_plate_with_left_key_and_unordered_numbers(self):
        scene=np.full((640,1000,3),236,np.uint8)
        ink=(44,36,81)
        entries=(('8','Evening crack: 7a'),('3','Jade ridge: 6b'),('5','Autumn step: 6c'),('6','Distant sail: 7b'))
        for (number,title),y in zip(entries,(65,112,159,209),strict=True):
            cv2.circle(scene,(40,y),13,ink,2,lineType=cv2.LINE_AA)
            cv2.putText(scene,number,(34,y+6),cv2.FONT_HERSHEY_SIMPLEX,.61,ink,2,cv2.LINE_AA)
            cv2.putText(scene,title,(66,y+6),cv2.FONT_HERSHEY_SIMPLEX,.63,ink,1,cv2.LINE_AA)
        diagram=scene.copy()
        for x,y in ((520,495),(635,471),(784,538),(894,480)):
            cv2.circle(diagram,(x,y),13,ink,2,lineType=cv2.LINE_AA)
            cv2.line(diagram,(x,y-23),(x-34,y-124),ink,2)
        self.assertIsNone(read(scene,'text-only'))
        reading=read(diagram,'synthetic')
        self.assertIsNotNone(reading)
        self.assertEqual([r.get('name') for r in reading['rows']], [v.split(':')[0] for _,v in entries])
        self.assertEqual(reading['rows'][1]['number'],'3')
        self.assertTrue(all(row['number'] in (None,number) for row,(number,_) in zip(reading['rows'],entries,strict=True)))
        cv2.rectangle(diagram,(65,139),(320,176),(236,236,236),-1)
        damaged=read(diagram,'damaged')
        self.assertIsNotNone(damaged)
        self.assertEqual([r.get('name') for r in damaged['rows']], ['Evening crack','Jade ridge',None,'Distant sail'])
        cv2.rectangle(diagram,(65,32),(380,238),(236,236,236),-1)
        for label,y in zip(('Railway stop','Parking area','Lower trail','North gate'),(65,112,159,209),strict=True):
            cv2.putText(diagram,label,(66,y+6),cv2.FONT_HERSHEY_SIMPLEX,.63,ink,1,cv2.LINE_AA)
        self.assertIsNone(read(diagram,'access-locator'))

    def test_name_compatibility_is_not_fuzzy_or_a_number_offset(self):
        table={'fields':{'#':'81','Route Name':'As três lanternas','Grade':'7a'}}
        entry={'table':[table,table],'name':'As três lanternas','label':'81'}
        printed={'name':'A três lanternas','number':'4','grade':'7a'}
        self.assertIsNotNone(identity_method(printed,entry))
        self.assertIsNone(identity_method({**printed,'name':'A quarta lanterna'},entry))
        self.assertIsNone(identity_method({**printed,'name':'Lanternas'},entry))
        self.assertIsNone(identity_method({**printed,'grade':'7a+'},entry))
        self.assertEqual(identity_method({**printed,'name':entry['name'],'grade':'6c+'},entry),'exact_named_key_row')


@unittest.skipUnless(all(environ.get(k) for k in ('ROCKINGEST_HISTORICAL_SIDE_SOURCE','ROCKINGEST_HISTORICAL_SIDE_ARCHIVE')),
                     'requires frozen sketches and publisher archive')
class HistoricalSideLegendArchiveTests(unittest.TestCase):
    def test_frozen_two_language_gallery_maps_all_13_key_rows_and_holds_drawing_strokes(self):
        cv2.setNumThreads(1)
        source=Path(environ['ROCKINGEST_HISTORICAL_SIDE_SOURCE'])
        archive_path=Path(environ['ROCKINGEST_HISTORICAL_SIDE_ARCHIVE'])
        with TemporaryDirectory(prefix='rockingest-side-legend-') as scratch, patch.dict(environ,{'ENGINE_EVIDENCE_DIR':scratch}):
            with ZipFile(archive_path) as archive:
                manifest=json.loads(archive.read('manifest.json'))
                docs=[captured(archive,item) for item in manifest['documents']]
            primary=next(d for d in docs if d['language']=='pt')
            slots={g['index']+1:g for block in primary['blocks'] if (g:=block.get('galleryItem'))}
            # This publisher export contains the immutable pages and datasets.
            # The exact authenticated binaries for the two historical placements
            # are retained separately in the test fixture.
            media=Path(scratch)/'historical-members.zip'
            originals=[]
            with ZipFile(media,'w') as archive:
                for slot in (4,5):
                    raw=(source/f'original-{slot}').read_bytes()
                    checksum=sha256(raw).hexdigest()
                    originals.append({'url':slots[slot]['assetUrl'],'original':checksum,'image':checksum})
                    archive.writestr('sha256/'+checksum,raw)
            readings=read_sector(docs,[])
            self.assertEqual(len(readings['tableClimbs']),101)
            entries=readings['tableClimbs']
            subject_rows=inventory_rows(readings,primary['url'])
            self.assertFalse(any(v['slot']==5 for row in subject_rows for v in row['appearances']))
            with ZipFile(media) as archive:
                plates=checked_plates(None,('fixture',{**manifest,'originals':originals}),primary,archive=archive,entries=entries)
            self.assertEqual(plates[4]['reading']['reading'],'no_numbered_text_legend')
            self.assertEqual(plates[5]['reading']['reading'],'historical_side_legend')
            with Image.open(source/'original-3') as im:
                self.assertIsNone(read(np.asarray(im.convert('RGB')),'close-photograph'))
            checks=plates[5]['reading']['sideLegend']
            self.assertEqual(checks['originalSha256'],'191976938e703c32aba652ccdde11f0cadaf54d1023b116a898b3a5a7584b0c3')
            self.assertIn('6c+',[word['text'] for word in checks['unassignedDrawingGrades']])
            self.assertFalse(any(row['grade']=='6c+' for row in checks['rows']))
            self.assertFalse(plates[5]['reading'].get('lines'))
            self.assertFalse(inventory_side_legends(subject_rows,entries,plates,docs,primary['url']))
            self.assertFalse(inventory_side_legends(subject_rows,entries,plates,docs,primary['url']))
            target=[row for row in subject_rows if any(v['slot']==5 for v in row['appearances'])]
            self.assertEqual(len(target),13)
            self.assertEqual({row['number']:next(v['number'] for v in row['appearances'] if v['slot']==5) for row in target},
                             dict(zip(map(str,range(1,14)),map(str,[2,1,3,4,5,6,13,7,8,9,10,11,12]),strict=True)))
            self.assertTrue(all(any(v['slot']==3 and v['number']==row['number'] for v in row['appearances']) for row in target))
            self.assertTrue(all(set(v['sideLegend'].keys())>={'originalSha256','catalogue','printedKeyRow'}
                                for row in target for v in row['appearances'] if v['slot']==5))
            with patch('website_entry_inventory.source_appearances.trace',return_value='trace') as persist:
                ids={(r['place'],r['number'],r['name']):r['number'] for r in target}
                record_traces(None,'edition',target,plates,{},ids)
            side=[call for call in persist.call_args_list if call.args[3].get('recipe')==checks['recipe']]
            self.assertEqual(len(side),13)
            self.assertTrue(all(call.args[4] is None for call in side))
            record_preparations(target,{'prepared':[{'slot':5,'verificationId':'foreign','cleanedAsset':'foreign'}]})
            self.assertTrue(all(v['trace']=='blocked' and 'cleanPhoto' not in v and
                                v['issues'][0]['code']=='historical_side_legend_stroke_and_endpoints_unverified'
                                for row in target for v in row['appearances'] if v['slot']==5))
            example=target[0]
            historical=next(v for v in example['appearances'] if v['slot']==5)
            published={'publishedRevisionId':'drawing','publishedSha256':'png'}
            modern={'traceRequirementId':'existing-trace','cleanPhoto':{'verificationId':'preparation'}}
            row={**example,'climbId':'owner','appearances':[modern,historical]}
            section={'input':{'entries':[row],'section':primary['url'],'unresolved':[]},'updated_at':None}
            database=Mock()
            database.execute.side_effect=[
                Mock(fetchone=Mock(return_value={'id':'edition'})), Mock(fetchall=Mock(return_value=[section])),
                [{'climb_id':'owner','payload_sha256':'payload','revision':1}],
                [{'resource_key':'existing-trace','input':{'preparation':'preparation','payloadSha256':'payload'},
                  'receipt':published}],
                Mock(fetchone=Mock(return_value={'publication_observation':{'sourceVersion':'edition',
                     'publishedDrawings':{'owner':[['drawing','png']]}}})),
                Mock(fetchall=Mock(return_value=[])),
            ]
            progress=source_appearances.report(database,'source')
            self.assertEqual(progress['received'],1)
            self.assertEqual(progress['entries'][0]['appearances'][0]['publicationCheck'],published)
            self.assertEqual(progress['allViewsChecked'],0)
            fresh=inventory_rows(readings,primary['url'])
            corrupted=[{**primary,'originalSha256':'0'*64} if doc is primary else doc for doc in docs]
            failure,=inventory_side_legends(fresh,entries,plates,corrupted,primary['url'])
            self.assertEqual(failure['code'],'historical_side_legend_placement_unverified')
            self.assertFalse(any(v['slot']==5 for row in fresh for v in row['appearances']))
            example=next(entry for entry in entries if entry['place']=='Sector Perdido' and entry['label']=='5')
            tied={**example,'label':'205','table':[{**table,'fields':{**table['fields'],'#':'205'}}
                                                   for table in example['table']]}
            with_tie={**readings,'tableClimbs':[*entries,tied]}
            ambiguous=inventory_rows(with_tie,primary['url'])
            issue,=inventory_side_legends(ambiguous,with_tie['tableClimbs'],plates,docs,primary['url'])
            self.assertEqual(issue['code'],'historical_side_legend_identity_unverified')
            self.assertEqual(issue['candidateNumbers'],['5','205'])
            self.assertEqual([(row['place'],row['number']) for row in ambiguous if row.get('appearanceHolds')],
                             [('Sector Perdido','5'),('Sector Perdido','205')])
            self.assertFalse(any(v['slot']==5 for row in ambiguous if row['number'] in ('5','205')
                                 and row['place']=='Sector Perdido' for v in row['appearances']))

            def rgb(slot):
                with Image.open(source/f'original-{slot}') as im:
                    return np.asarray(im.convert('RGB'))

            description=bind_sheets(docs,entries,plates,rgb)
            self.assertEqual(plates[4]['reading']['descriptionRows'][0]['number'],'35')
            self.assertEqual(description['Sector Perdido','2'][0]['number'],'36')
            missing,=apply_sheet_evidence(plates,entries,description,rgb,documents=docs,originals=originals)
            self.assertEqual((missing['code'],missing['slot'],missing['imageUrl']),
                             ('description_sheet_photo_unavailable',3,slots[3]['assetUrl']))
            self.assertEqual({placement['language'] for placement in missing['placements']},{'pt','en'})
            self.assertNotIn('originalSha256',missing)
            self.assertEqual(sum(v['trace']=='blocked' and v['slot']==5 for row in target for v in row['appearances']),13)
