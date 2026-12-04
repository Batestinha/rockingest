from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
from os import environ
from pathlib import Path
from time import monotonic
import unittest
from unittest.mock import patch
from uuid import uuid4
from zipfile import ZipFile

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

import numbered_photo_lines
from numbered_web_photo import shape_templates
from rockingest_engine.climb_assets import source_photo_jpeg
from website_clean_photo import clean
from website_disc_occlusion import confirm_foreign_label, matching_rims, photographed_free_grade
from website_entry_inventory import inventory_rows, record_traces
from website_named_exit import cited_family, refine_named_exits
from website_photo_sources import matched_views, visual_fields
from website_pitch_records import stage
from website_swatch_numbers import glyph_atlas


class DiscOcclusionTests(unittest.TestCase):
    def setUp(self):
        cv2.setNumThreads(1)

    def test_native_rims_must_be_continuous_aligned_and_unique(self):
        own=(130,22,157)
        other=(28,126,150)
        for offset in ((0,0),(121,-43)):
            x,y=np.array([136,160])+offset
            radius=17
            for case in ('match','missing','approaching foreign stroke','third rim','opposed tangent'):
                with self.subTest(case=case,offset=offset):
                    photo=np.full((270,350,3),87,np.uint8)
                    cv2.circle(photo,(x,y),radius,other,-1)
                    cv2.line(photo,(x+4,y+radius),(x+8,y+40),own,3)
                    if case!='missing':
                        colour=other if case=='approaching foreign stroke' else own
                        at=x-27 if case=='opposed tangent' else x-1
                        cv2.line(photo,(x-1,y-radius),(at,y-41),colour,3)
                    if case=='third rim':
                        cv2.line(photo,(x-radius,y),(x-40,y),own,3)
                    result=matching_rims(photo,own,[x,y],radius)
                    if case=='match':
                        self.assertEqual(len(result),2)
                        self.assertGreater(result[0]['rim'][1],result[1]['rim'][1])
                    else:
                        self.assertIsNone(result)

    def test_printed_core_and_closing_parenthesis_must_be_independently_read(self):
        rgb=np.full((240,280,3),70,np.uint8)
        route=np.column_stack((np.full(140,106),np.arange(180,40,-1)))
        heading={'text':'A2','recognized':True,'box':[88/280,70/240,118/280,92/240]}
        free={'text':'','recognized':False,'box':[84/280,105/240,122/280,130/240]}
        printing=[(w,np.asarray(w['box']).reshape(2,2)*[280,240]) for w in (heading,free)]
        box=np.array([7,4,36,23])
        for readings,expected in ((['(6b)','(6b}','(6b)','(6b)'],'6b'),
                                  (['(6b)','(6b}','(6a)','(6b)'],None),
                                  (['(6b}','(6b}','(6b}','(6b}'],None),
                                  (['(6)','(6b)','(6)','6b'],None)):
            with self.subTest(readings=readings),patch('website_disc_occlusion.type_read',
                    side_effect=[(v,box) for v in readings]):
                result=photographed_free_grade(rgb,route,printing,21,'A2')
                self.assertEqual((result or {}).get('grade'),expected)

    def test_medium_ocr_needs_a_separately_measured_numeric_word(self):
        # Use the same portable font specimens as the installed reader, including
        # on Fedora where DejaVu lives outside the packaged path.
        options=[Path('/usr/share/fonts/truetype/dejavu'),Path('/usr/share/fonts/dejavu-sans-fonts')]
        if ORIGINALS:
            options.append(Path(ORIGINALS)/'receiver-fonts')
        fonts=next((path for path in options if (path/'DejaVuSans-Bold.ttf').exists()),None)
        if fonts is None:
            self.skipTest('requires DejaVu numeral templates')
        font=ImageFont.truetype(str(fonts/'DejaVuSans-Bold.ttf'),32)
        sheet=Image.new('RGB',(480,128),(100,102,105))
        draw=ImageDraw.Draw(sheet)
        marks=[]
        for (x,y),label in zip(((68,64),(159,62),(267,64),(377,66)),('62','26','43','79'),strict=True):
            draw.ellipse((x-30,y-30,x+30,y+30),fill=(156,51,17))
            draw.text((x,y),label,font=font,anchor='mm',fill=(245,244,243))
            marks.append(dict(x=x/480,y=y/128,label=label,radiusPixels=30,
                              ocr=label,glyph=label,ocrConfidence=96,glyphScore=.99))
        rgb=np.asarray(sheet)
        atlas=glyph_atlas(rgb,marks[1:])
        self.addCleanup(shape_templates.cache_clear)
        shape_templates.cache_clear()
        with patch.object(numbered_photo_lines,'Path',return_value=fonts):
            for expected,reading,confidence,specimens,accepted in (
                ('62','62',63,atlas,True),
                ('62','62',63,{},False),
                ('62','62',54,atlas,False),
                ('62','6Z',71,atlas,False),
                ('26','26',67,atlas,False),
            ):
                with self.subTest(expected=expected,reading=reading,confidence=confidence,atlas=bool(specimens)), \
                        patch('website_disc_occlusion.words',return_value=[{'text':reading,'confidence':confidence}]):
                    result=confirm_foreign_label(rgb,[68,64],30,specimens,expected,monotonic()+8)
                    self.assertEqual(bool(result),accepted)
                    if accepted:
                        self.assertEqual(result[-1]['method'],'constrained_native_digits')
                        self.assertEqual({vote['label'] for vote in result[-1]['measurements']},{'62'})


ORIGINALS=environ.get('ROCKINGEST_NAMED_EXIT_ORIGINALS')
ARCHIVE=environ.get('ROCKINGEST_NAMED_EXIT_ARCHIVE')
INSTALLED_OCR=environ.get('ROCKINGEST_COMPANION_RUNTIME_OBSERVATIONS')


@unittest.skipUnless(ORIGINALS and ARCHIVE,'requires two publisher photographs and the registered archive')
class ArchivedDiscOcclusionTests(unittest.TestCase):
    @unittest.skipUnless(INSTALLED_OCR,'requires signed-source OCR observations from the installed worker')
    def test_installed_ocr_disagreement_and_definitive_conflict_through_registered_plates(self):
        cv2.setNumThreads(1)
        root,observations=Path(ORIGINALS),Path(INSTALLED_OCR)
        entries=json.loads((root/'sector-rows.json').read_bytes())['tableClimbs']
        readings={slot:json.loads((observations/f'refined-url-{slot}.json').read_bytes()) for slot in (6,7)}
        images={}
        for slot,reading in readings.items():
            raw=(root/f'main-{slot}.jpg').read_bytes()
            self.assertEqual(sha256(raw).hexdigest(),reading['originalSha256'])
            with Image.open(BytesIO(raw)) as original:
                images[slot]=np.asarray(original.convert('RGB'))
        recorded=json.loads((observations/'installed-disc-predictions.json').read_bytes())['comparison']['tiles']
        # The installed comparison covers nine rasters. Treat the unmeasured
        # tenth raster as absent evidence in this controlled replay.
        unreported='3a8689150ba3d467083479be1ff68070077dbc40c3dc4e85c362dad69a5d321b'
        installed={item['inputSha256']:item['installed'] for item in recorded}
        first=next(item['inputSha256'] for item in recorded if (item['slot'],item['sequence'])==(6,0))
        variant=next(row for row in entries if (row['place'],row['label'])==('Espinhaço','15.a'))
        primary=variant['table'][0]['citation']['sourceUrl']
        self.addCleanup(shape_templates.cache_clear)
        shape_templates.cache_clear()
        for contradictory in (False,True):
            with self.subTest(contradictory=contradictory):
                def words(tile,psm,lang,*,timeout):
                    self.assertEqual((psm,lang),(7,'eng'))
                    key=sha256(cv2.imencode('.png',tile)[1].tobytes()).hexdigest()
                    source=([('18',90)] if contradictory and key==first else [] if key==unreported else installed[key])
                    return [{'text':text,'confidence':confidence} for text,confidence in source]

                plates={slot:{'reading':deepcopy(reading),'gallery':{'caption':reading['caption'],'slug':reading['slug']}}
                        for slot,reading in readings.items()}
                with patch.object(numbered_photo_lines,'Path',return_value=root/'receiver-fonts'), \
                        patch('website_disc_occlusion.words',side_effect=words):
                    self.assertEqual(refine_named_exits(entries,plates,images.__getitem__),[6,7])
                views=matched_views(variant,plates,primary,{'pt','en'})
                self.assertEqual([slot for slot,_,_ in views],[] if contradictory else [6,7])
                for slot,plate in plates.items():
                    source=plate['reading']
                    self.assertEqual([line for line in source['lines'] if line['label']!='15.a'],readings[slot]['lines'])
                    if not contradictory:
                        route,=[line for line in source['lines'] if line['label']=='15.a']
                        proof=route['namedExitProof']
                        self.assertEqual(len(proof['pitchObservations']),3)
                        words=proof['middlePitchOcclusion']['opticalObservations']
                        self.assertEqual(any(word.get('method')=='constrained_native_digits' for word in words),slot==6)
                if contradictory:
                    rows=inventory_rows({'tableClimbs':[variant],'legendOnlyReadings':[]},primary)
                    with patch('website_entry_inventory.source_appearances.trace',return_value='trace') as recorded_trace:
                        record_traces(None,'edition',rows,plates,{}, {(variant['place'],variant['label'],variant['name']):'subject'})
                    view=next(view for view in rows[0]['appearances'] if view['slot']==6)
                    trace,=[call.args for call in recorded_trace.call_args_list if call.args[3]['slot']==6]
                    self.assertIsNone(trace[4])
                    self.assertEqual(trace[5],view['issues'])
                    issue=next(issue for issue in view['issues'] if issue['code']=='named_exit_foreign_disc_number_unverified')
                    self.assertEqual(issue['originalSha256'],readings[6]['originalSha256'])
                    self.assertEqual(issue['foreignDiscCompanion']['label'],'15')
                    failure,=issue['foreignDiscOpticalHolds']
                    self.assertEqual(failure['reason'],'conflicting_numeric_reading')
                    self.assertIn('18',{word['ocr'] for word in failure['opticalObservations']})

    @unittest.skipUnless(INSTALLED_OCR,'requires the retained native companion crop')
    def test_real_alternate_numbers_and_native_damage(self):
        cv2.setNumThreads(1)
        root,observations=Path(ORIGINALS),Path(INSTALLED_OCR)
        reading=json.loads((observations/'refined-url-6.json').read_bytes())
        centre_data=json.loads((observations/'foreign-disc-refined-url.json').read_bytes())['ocr'][0]
        self.assertEqual(sha256((root/'main-6.jpg').read_bytes()).hexdigest(),reading['originalSha256'])
        with Image.open(root/'main-6.jpg') as original:
            rgb=np.asarray(original.convert('RGB'))
        self.addCleanup(shape_templates.cache_clear)
        shape_templates.cache_clear()
        with patch.object(numbered_photo_lines,'Path',return_value=root/'receiver-fonts'):
            for label in ('18','28'):
                mark=next(mark for mark in reading['marks'] if mark['label']==label)
                atlas=glyph_atlas(rgb,[item for item in reading['marks'] if item is not mark])
                centre=np.rint(np.array([mark['x'],mark['y']])*reading['pixels']).astype(int).tolist()
                for expected,reading_word in ((label,label),('15',label),('15','15')):
                    with self.subTest(label=label,expected=expected,reading=reading_word), \
                            patch('website_disc_occlusion.words',return_value=[{'text':reading_word,'confidence':63}]):
                        result=confirm_foreign_label(rgb,centre,mark['radiusPixels'],atlas,expected,monotonic()+8)
                        self.assertEqual(bool(result),expected==label)
                        if result:
                            self.assertEqual(result[-1]['label'],label)
            atlas=glyph_atlas(rgb,reading['marks'])
            x,y=centre_data['centre']
            radius=centre_data['radius']
            crop=rgb[y-radius:y+radius+1,x-radius:x+radius+1].copy()
            for damaged in (np.rot90(crop),np.full_like(crop,crop[radius//2,radius])):
                with patch('website_disc_occlusion.words',return_value=[{'text':'15','confidence':63}]):
                    self.assertIsNone(confirm_foreign_label(damaged,[radius,radius],radius,atlas,'15',monotonic()+8))

    def test_three_pitches_through_the_real_printed_companion_disc(self):
        cv2.setNumThreads(1)
        root=Path(ORIGINALS)
        entries=json.loads((root/'sector-rows.json').read_bytes())['tableClimbs']
        plates={}
        for slot in (6,7):
            reading=json.loads((root/f'reading-{slot}.json').read_bytes())
            plates[slot]={'reading':reading,'gallery':{'caption':reading['caption'],'slug':reading['slug']}}
        incumbent={slot:deepcopy(plate['reading']['lines']) for slot,plate in plates.items()}

        def original_bytes(slot):
            raw=(root/f'main-{slot}.jpg').read_bytes()
            self.assertEqual(sha256(raw).hexdigest(),plates[slot]['reading']['originalSha256'])
            return raw

        def read_rgb(slot):
            with Image.open(BytesIO(original_bytes(slot))) as image:
                return np.asarray(image.convert('RGB'))

        variant=next(e for e in entries if (e['place'],e['label'])==('Espinhaço','15.a'))
        family=next(e for e in entries if (e['place'],e['label'])==('Espinhaço','15'))
        from website_grade_intervals import published_views
        from website_named_exit import named_exit
        scope=published_views(variant,plates,grammar=named_exit)
        self.assertIsNone(cited_family([variant,{**family,'name':'Another route'}],variant,plates,6,scope[6]))
        self.assertEqual(refine_named_exits(entries,plates,read_rgb),[6,7])
        primary=variant['table'][0]['citation']['sourceUrl']
        views=matched_views(variant,plates,primary,{'pt','en'})
        self.assertEqual([slot for slot,_,_ in views],[6,7])
        public=Path(__file__).resolve().parents[2]/'scripts/qualification/gold/cabo-espinhaco-cuba-variant-stations-v2.json'
        reference=json.loads(public.read_bytes())['photos']
        placed={}
        proofs=[]
        with ZipFile(ARCHIVE) as locked:
            manifest=json.loads(locked.read('manifest.json'))
            for slot,caption,marks in views:
                with self.subTest(slot=slot):
                    plate=plates[slot]
                    reading=plate['reading']
                    self.assertEqual([v for v in reading['lines'] if v['label']!='15.a'],incumbent[slot])
                    line,=[v for v in reading['lines'] if v['label']=='15.a']
                    proof=line['namedExitProof']
                    bridge=proof['middlePitchOcclusion']
                    self.assertEqual(bridge['label'],'15')
                    self.assertNotEqual(bridge['pigment'],line['colour'])
                    self.assertEqual([p['photographedGrade']['grade'] for p in proof['pitchObservations']],['7a+','7c','7b'])
                    self.assertEqual(proof['pitchObservations'][1]['photographedGrade']['printedGroup'],'A3 (7c)')
                    self.assertTrue(proof['namedExitObservation']['joinVerified'])
                    station=reference[str(slot)]['stations']
                    keys=['greenGroundNumber','firstStation','secondStation','greenExitVia28']
                    for ordinal,pitch in enumerate(proof['pitchObservations']):
                        np.testing.assert_allclose(pitch['from']['centre'],station[keys[ordinal]]['nativeCentre'],atol=8)
                        np.testing.assert_allclose(pitch['to']['centre'],station[keys[ordinal+1]]['nativeCentre'],atol=8)
                        samples=[q['centre'] for q in reference[str(slot)]['sampledGreenStroke'][str(ordinal+1)]]
                        path=np.asarray(pitch['nativePoints'])
                        origin=path[:-1]
                        moves=np.diff(path,axis=0)
                        offsets=np.asarray(samples)[:,None,:]-origin
                        weights=np.clip((offsets*moves).sum(axis=2)/np.maximum(1e-8,(moves*moves).sum(axis=1)),0,1)
                        errors=np.linalg.norm(offsets-weights[:,:,None]*moves,axis=2).min(axis=1)
                        self.assertLess(float(errors.max())*1000/reading['pixels'][0],2.5)
                    self.assertGreater(np.linalg.norm(np.asarray(proof['pitchObservations'][-1]['to']['centre'])-
                                                      station['redExitOf27']['nativeCentre']),35)
                    raw_sha=proof['originalSha256']
                    item,=[obj for obj in manifest['originals'] if obj['original']==raw_sha]
                    frame=locked.read('sha256/'+item['image'])
                    self.assertEqual(sha256(frame).hexdigest(),item['image'])
                    with Image.open(BytesIO(frame)) as image:
                        rgb=np.asarray(image.convert('RGB'))
                    photo={'id':str(slot),'version_id':'edition','sha256':raw_sha,'image_blob':item['image'],'number':slot}
                    cite,fields=visual_fields(photo,plate,caption,marks,rgb)
                    self.assertEqual(cite['locator']['namedExitProof']['middlePitchOcclusion'],bridge)
                    self.assertGreaterEqual(cite['locator']['originalInkCoverage'],.98)
                    geometry=fields['topo_line']['geometry']
                    placed['subject',slot,'15.a']=geometry
                    proofs.append(('photo',cite,fields,line))
                    source,_,_,_=source_photo_jpeg(frame,(0,0,1,1))
                    asset_sha=sha256(source).hexdigest()
                    images={raw_sha:original_bytes(slot),asset_sha:source}
                    group={'lines':[{'subjectId':'subject','label':'15.a','points':geometry['points']}],'pages':[slot]}
                    with patch('website_clean_photo.blobs.read',side_effect=images.__getitem__), \
                            patch('website_clean_photo.blobs.put',side_effect=lambda b:sha256(b).hexdigest()):
                        asset={'sha256':asset_sha,'image_blob':asset_sha}
                        _,verdict,residual=clean(asset,group,plate,{})
                        self.assertEqual(verdict['outcome'],'CLEANED')
                        self.assertLess(max(residual.values()),.03)
                        wrong_asset={**asset,'sha256':'0'*64}
                        with self.assertRaisesRegex(ValueError,'exact publisher original'):
                            clean(wrong_asset,group,plate,{})
        rows=inventory_rows({'tableClimbs':[variant],'legendOnlyReadings':[]},primary)
        with patch('website_entry_inventory.source_appearances.trace',return_value='trace') as recorded:
            record_traces(None,'edition',rows,plates,placed,{(variant['place'],variant['label'],variant['name']):'subject'})
        self.assertEqual([view['trace'] for view in rows[0]['appearances']],['verified','verified'])
        self.assertEqual(recorded.call_count,2)
        entity={'key':str(uuid4()),'name':variant['name'],'path':[variant['name']],'citation':proofs[0][1]}
        facts=[]

        def capture(_,version,unit,entity,subject,citation,values,counts,**kwargs):
            facts.append((subject,citation,values))

        with patch('website_pitch_records.register_entities',side_effect=lambda _,scope,version:{
                entity['key']:entity['key'] for entity in scope['entities']}):
            children,_=stage(None,'edition','source',{'subject':(entity,variant)},{'subject':proofs},{},capture)
        self.assertEqual(len(children),3)
        self.assertEqual(sum('topo_line' in v for _,_,v in facts),6)
        middle=[(subject,cite,values) for subject,cite,values in facts if values.get('source_photo_grade')=='7c']
        self.assertEqual(len(middle),2)
        self.assertEqual(len({cite['locator']['sourceOriginalSha256'] for _,cite,_ in middle}),2)
        for subject,citation,grade in middle:
            self.assertEqual(citation['locator']['pitchOrdinal'],2)
            self.assertEqual(citation['sourceText'],'A3 (7c)')
            self.assertEqual(grade['record_information']['gradeReadings'][0]['text'],'A3 (7c)')
            self.assertFalse(any('aid_grade' in values for item,_,values in facts if item==subject))
