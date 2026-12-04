from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
from os import environ
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import cv2
import numpy as np
from PIL import Image

from read_sector_website import captured
from rockingest_engine.climb_assets import source_photo_jpeg
from rockingest_engine.web_sector_reading import read_sector
from solid_web_lines import dense_path
from website_clean_photo import clean
from website_cross_view_wall import (cleaning_input, foreign_wall_mark, pair_paths, photographed_disc_centre,
                                     recover_cross_view_walls, register_wall, terrain_consensus, visual_fields)
from website_entry_inventory import inventory_cross_view_walls, inventory_rows, inventory_side_legends, record_traces
from website_photo_sources import checked_plates, reliable_marks


class WallRegistrationTests(unittest.TestCase):
    def test_texture_can_establish_a_crop_and_another_wall_cannot(self):
        cv2.setNumThreads(1)
        rng=np.random.default_rng(31253)
        texture=rng.integers(10,250,(570,710),dtype=np.uint8)
        texture=cv2.GaussianBlur(texture,(5,5),.85)
        close=cv2.cvtColor(texture,cv2.COLOR_GRAY2RGB)
        wide=cv2.cvtColor(rng.integers(10,250,(1000,1500),dtype=np.uint8),cv2.COLOR_GRAY2RGB)
        wide[200:770,340:1050]=close
        hull=np.float32([[65,70],[650,70],[650,490],[65,490]])
        blank={'marks':[],'printing':[]}
        result=register_wall(close,wide,blank,blank,hull)
        self.assertIsNotNone(result)
        estimate,box,support=result
        predicted,d=estimate([[275,260],[544,455]])
        np.testing.assert_allclose(predicted,[[615,460],[884,655]],atol=3)
        self.assertLess(float(d.max()),.09)
        wide[200:770,340:1050]=rng.integers(0,255,close.shape,dtype=np.uint8)
        self.assertIsNone(register_wall(close,wide,blank,blank,hull))

    def test_small_footprint_can_seed_localization_but_requires_an_independent_fit(self):
        cv2.setNumThreads(1)
        close=np.zeros((880,880,3),np.uint8)
        wide=np.zeros((1080,4800,3),np.uint8)
        blank={'marks':[],'printing':[]}
        hull=np.float32([[65,65],[815,65],[815,815],[65,815]])
        dx=np.array([2290,120],np.float32)
        grid=np.float32([(x,y) for x in range(120,755,100) for y in range(140,785,100)])
        initial=list(zip(grid,grid+dx,strict=True))
        local_grid=np.float32([(x,y) for x in range(120,755,60) for y in range(120,755,60)])
        origin=np.array([2124,133])
        local=list(zip(local_grid,local_grid+dx-origin,strict=True))
        with patch('website_cross_view_wall.texture',return_value=None), \
                patch('website_cross_view_wall.reciprocal',side_effect=[initial,local,[],[]]):
            estimate,_,proof=register_wall(close,wide,blank,blank,hull)
        at=np.float32([[311,448],[535,773]])
        np.testing.assert_allclose(estimate(at)[0],at+dx,atol=.01)
        self.assertEqual(proof['bootstrap']['inliers'],49)
        self.assertGreater(proof['bootstrap']['wallHullCoverage'],.60)
        self.assertGreaterEqual(proof['coreMatches'],100)
        with patch('website_cross_view_wall.texture',return_value=None), \
                patch('website_cross_view_wall.reciprocal',side_effect=[initial,[],[],[]]):
            self.assertIsNone(register_wall(close,wide,blank,blank,hull))
        narrow=np.float32([(x,x+offset) for x in range(100,820,38) for offset in (-4,0,4)])
        strip=list(zip(narrow,narrow+dx,strict=True))
        self.assertIsNotNone(terrain_consensus(strip,880,4800,18))
        with patch('website_cross_view_wall.texture',return_value=None), \
                patch('website_cross_view_wall.reciprocal',return_value=strip) as matched:
            self.assertIsNone(register_wall(close,wide,blank,blank,hull))
        matched.assert_called_once()

    def test_low_confidence_disc_gives_position_only_when_the_original_supports_it(self):
        frame=np.array([1200,680]); x,y,r=589,420,32
        rgb=np.full((frame[1],frame[0],3),102,np.uint8)
        pigment=(4,139,49)
        cv2.circle(rgb,(x,y),r,pigment,-1)
        cv2.line(rgb,(x,y-r+3),(x+8,y-r*2),pigment,5)
        cv2.putText(rgb,'27',(x-16,y+11),cv2.FONT_HERSHEY_SIMPLEX,.92,(238,238,238),3,cv2.LINE_AA)
        mark={'x':x/frame[0],'y':y/frame[1],'radiusPixels':r,'colour':'green','label':'27',
              'glyph':'27','ocr':'27','singleOcr':'27','contourGlyph':'27'}
        hull=np.float32([[300,100],[500,100],[500,510],[300,510]])
        self.assertIsNotNone(photographed_disc_centre(rgb,mark,frame,hull))
        self.assertIsNone(photographed_disc_centre(rgb,{**mark,'singleOcr':'21'},frame,hull))
        self.assertIsNone(photographed_disc_centre(rgb,mark,frame,hull-np.float32([190,0])))
        rotated=np.flip(rgb,axis=(0,1)).copy()
        self.assertIsNone(photographed_disc_centre(rotated,{**mark,'x':1-mark['x'],'y':1-mark['y']},frame,
                                                   (frame-hull).astype(np.float32)))
        cv2.circle(rgb,(x,y),r,pigment,-1)
        self.assertIsNone(photographed_disc_centre(rgb,mark,frame,hull))

    def test_two_matching_strokes_are_not_resolved_by_the_printed_number_order(self):
        frame=np.asarray([600,480]); path=np.asarray([[300,430],[314,314],[310,140]])
        anchors={'17':{'grade':'7a','line':{'points':(path/frame).tolist(),'colour':'green'}}}
        result=lambda p:(p,np.zeros(len(p)))
        native={'31':{'mark':{'colour':'green','radiusPixels':23},'dense':dense_path(path)}}
        grades={'31':{'grade':'7a'}}
        pairs,holds=pair_paths(anchors,native,grades,result,frame)
        self.assertEqual(pairs['17'][0],'31')
        self.assertEqual(holds,{})
        displaced=path+np.asarray([140,-25])
        self.assertFalse(pair_paths(anchors,{'31':{**native['31'],'dense':dense_path(displaced)}},grades,result,frame)[0])
        self.assertFalse(pair_paths(anchors,native,{'31':{'grade':'7a+'}},result,frame)[0])
        native['30']={**native['31'],'dense':dense_path(path+np.array([6,0]))}
        grades['30']={'grade':'7a'}
        pairs,holds=pair_paths(anchors,native,grades,result,frame)
        self.assertEqual(pairs,{})
        self.assertEqual(holds['17']['code'],'wide_wall_route_identity_ambiguous')
        roi={'pixels':frame.tolist(),'foreignWallMarks':[{'label':'31','colour':'green','centre':[300,430],'radiusPixels':23}]}
        self.assertTrue(foreign_wall_mark(roi,{'label':'31','colour':'green','x':.5,'y':430/480}))
        self.assertFalse(foreign_wall_mark(roi,{'label':'31','colour':'green','x':.71,'y':430/480}))


@unittest.skipUnless(environ.get('ROCKINGEST_CROSS_VIEW_WALL_SOURCE'),'requires archived distinct views and source pages')
class OriginalWallRegistrationTests(unittest.TestCase):
    def test_archived_scope_stage_pixels_and_the_foreign_same_number(self):
        cv2.setNumThreads(1)
        root=Path(environ['ROCKINGEST_CROSS_VIEW_WALL_SOURCE'])
        archive=root/'parent-modern-route.orttf_7z/modern-panoramas.zip'
        raws=root/'parent-perdido-panorama.fuLnFhHf'
        meta=json.loads((root/'rock-audit/base-readings.json').read_bytes())
        with TemporaryDirectory(prefix='rockingest-cross-view-') as scratch, patch.dict(environ,{'ENGINE_EVIDENCE_DIR':scratch}):
            with ZipFile(archive) as source:
                manifest=json.loads(source.read('manifest.json'))
                docs=[captured(source,record) for record in manifest['documents']]
                wide_sha=sha256((raws/'original-6').read_bytes()).hexdigest()
                member,=[x for x in manifest['originals'] if x['original']==wide_sha]
                frame=source.read('sha256/'+member['image'])
                self.assertEqual(sha256(frame).hexdigest(),member['image'])
        primary=next(d for d in docs if d['language']=='pt')
        gallery={item['index']+1:item for b in primary['blocks'] if (item:=b.get('galleryItem'))}
        publication=read_sector(docs,[])
        entries=publication['tableClimbs']
        plates,originals,images={},{},{}
        for slot in (3,6):
            raw=originals[slot]=(raws/f'original-{slot}').read_bytes()
            reading=deepcopy(meta[str(slot)]) if slot==3 else json.loads((root/'current-url-readback/post-replay-audit/actual-gallery-6.json').read_bytes())
            sha=sha256(raw).hexdigest()
            self.assertEqual(sha,reading['originalSha256'])
            plates[slot]={'reading':reading,'gallery':gallery[slot],
                          'original':{'original':sha,'url':gallery[slot]['assetUrl']}}
            with Image.open(raws/f'original-{slot}') as image:
                images[slot]=np.asarray(image.convert('RGB'))
        close,wide=(plates[s]['reading'] for s in (3,6))
        unchanged=deepcopy(wide['lines'])
        before=[m for m in wide['swatchNumerals'] if m.get('label')=='34']
        self.assertTrue(before)
        import numbered_photo_lines
        with patch.object(numbered_photo_lines,'Path',lambda _:root/'rock-audit/receiver-fonts'):
            self.assertEqual(recover_cross_view_walls(entries,plates,docs,images.__getitem__),[6])
        self.assertEqual(wide['lines'],unchanged)
        selected={v['catalogueNumber']:v for v in wide['crossViewRoutes'] if v.get('stroke')}
        self.assertEqual({n:p['stroke']['mark']['label'] for n,p in selected.items()}, {'2':'35','3':'36','4':'37','6':'39'})
        self.assertGreaterEqual(wide['crossViewRoutes'][0]['terrain']['coreMatches'],100)
        holds={v['catalogueNumber']:v['hold'] for v in wide['crossViewRoutes'] if v.get('hold')}
        self.assertEqual(len(holds),9)
        self.assertTrue(all(foreign_wall_mark(wide,m) for m in before))
        phantom={**before[0],'x':.79,'y':.42}
        self.assertFalse(foreign_wall_mark(wide,phantom))
        self.assertFalse(reliable_marks(plates[6],'34'))
        rows=inventory_rows(publication,primary['url'])
        incumbent=next(row for row in rows if row['number']=='2' and row['place']=='Sector Perdido')
        incumbent['appearances'].extend([
            {'slot':5,'number':'1','trace':'blocked','sideLegend':{'originalSha256':'f'*64}},
            {'slot':6,'number':None,'trace':'blocked','unregisteredPanorama':{'former':True}},
        ])
        inventory_cross_view_walls(rows,plates,primary['url'])
        inventory_cross_view_walls(rows,plates,primary['url'])
        self.assertEqual(len([v for v in incumbent['appearances'] if v['slot']==6]),1)
        self.assertTrue(any(v.get('sideLegend') for v in incumbent['appearances']))
        # This test exercises the wide and close branches; the historical
        # source has its own real original coverage test.
        incumbent['appearances']=[v for v in incumbent['appearances'] if v['slot']!=5]
        candidate=[row for row in rows if any(v.get('crossViewWall') for v in row['appearances'])]
        self.assertEqual(len(candidate),13)
        neighbor=next(row for row in rows if row['number']=='34' and row['place']!='Sector Perdido')
        bindings,subjects,drawings={}, {}, []
        photo={'id':'photo','number':30,'version_id':'edition','sha256':wide_sha,'image_blob':member['image']}
        for row in [*candidate,neighbor]:
            subjects[(row['place'],row['number'],row['name'])]=row['place']+row['number']
            if row not in candidate:
                continue
            view,=[v for v in row['appearances'] if v.get('crossViewWall')]
            self.assertEqual(len([v for v in row['appearances'] if v.get('crossViewWall')]),1)
            if not view['crossViewWall'].get('stroke'):
                continue
            ref={**view,'label':view['number'],'citation':view['source']}
            cite,values=visual_fields(photo,ref,plates[6])
            self.assertEqual(cite['locator']['sourceOriginalSha256'],wide_sha)
            self.assertEqual(cite['locator']['crossViewWall']['closeOriginalSha256'],close['originalSha256'])
            shape=values['topo_line']['geometry']
            subject=subjects[(row['place'],row['number'],row['name'])]
            bindings[(subject,6,view['number'])]=shape
            drawings.append({'label':view['number'],'subjectId':subject,'points':shape['points']})
        with patch('website_entry_inventory.source_appearances.trace',return_value='trace') as persist:
            record_traces(None,'edition',[*candidate,neighbor],plates,bindings,subjects)
        self.assertEqual(sum(call.args[4] is not None for call in persist.call_args_list),4)
        wrong,=[v for v in neighbor['appearances'] if v['slot']==6]
        self.assertEqual(wrong['visibility'],'unresolved')
        self.assertEqual(wrong['issues'][0]['code'],'same_visible_number_belongs_to_another_wall')
        catalogue,_,_,_=source_photo_jpeg(frame,(0,0,1,1))
        asset=sha256(catalogue).hexdigest()
        image_bytes={wide_sha:originals[6],asset:catalogue}
        with patch('website_clean_photo.blobs.read',side_effect=image_bytes.__getitem__), \
                patch('website_clean_photo.blobs.put',side_effect=lambda b:sha256(b).hexdigest()):
            _,verdict,_=clean({'sha256':asset,'image_blob':asset},{'pages':[6],'lines':drawings},cleaning_input(plates[6]),{})
        self.assertEqual(verdict['outcome'],'CLEANED')


@unittest.skipUnless(environ.get('ROCKINGEST_CROSS_VIEW_ORDINARY_INPUTS'),'requires fresh ordinary reads from the registered archive')
class OrdinaryWallInputTests(unittest.TestCase):
    def test_uncached_input_recovers_four_independent_strokes_and_preserves_history(self):
        cv2.setNumThreads(1)
        root=Path(environ['ROCKINGEST_CROSS_VIEW_ORDINARY_INPUTS'])
        expected={'2':'35','3':'36','4':'37','6':'39'}
        plates,images={},{}
        with TemporaryDirectory(prefix='rockingest-ordinary-wall-') as scratch, patch.dict(environ,{'ENGINE_EVIDENCE_DIR':scratch}):
            with ZipFile(root/'five-original-wall-views.zip') as archive:
                manifest_bytes=archive.read('manifest.json')
                manifest=json.loads(manifest_bytes)
                docs=[captured(archive,record) for record in manifest['documents']]
                primary=next(d for d in docs if d['language']=='pt')
                gallery={g['index']+1:g for b in primary['blocks'] if (g:=b.get('galleryItem'))}
                publication=read_sector(docs,[])
                entries=publication['tableClimbs']
                history=[member for member in manifest['originals'] if member['url']==gallery[5]['assetUrl']]
                plates.update(checked_plates(None,(sha256(manifest_bytes).hexdigest(),{**manifest,'originals':history}),
                                             primary,archive=archive,entries=entries))
                for kind in ('close','wide'):
                    file,=root.glob(f'{kind}-*.json')
                    reading=json.loads(file.read_bytes())
                    slot=reading['slot']
                    original,=[member for member in manifest['originals'] if member['url']==gallery[slot]['assetUrl']]
                    digest=reading['originalSha256']
                    raw=archive.read('sha256/'+digest)
                    self.assertEqual(digest,sha256(raw).hexdigest())
                    self.assertEqual(digest,original['original'])
                    self.assertEqual(reading['frozenManifestSha256'],sha256(manifest_bytes).hexdigest())
                    plates[slot]={'reading':reading,'gallery':gallery[slot],'original':original}
                    with Image.open(BytesIO(raw)) as photo:
                        images[slot]=np.asarray(photo.convert('RGB'))
            first,last=plates[3]['reading'],plates[6]['reading']
            before=[deepcopy(reading['lines']) for reading in (first,last)]
            old=deepcopy(plates[5]['reading']['sideLegend'])
            import numbered_photo_lines
            font_dir=Path(environ.get('ROCKINGEST_CROSS_VIEW_WALL_SOURCE',root.parent))/'rock-audit/receiver-fonts'
            with patch.object(numbered_photo_lines,'Path',return_value=font_dir):
                self.assertEqual(recover_cross_view_walls(entries,plates,docs,images.__getitem__),[6])
        self.assertEqual(before,[reading['lines'] for reading in (first,last)])
        self.assertEqual(plates[5]['reading']['sideLegend'],old)
        routes=last['crossViewRoutes']
        self.assertEqual(len(routes),13)
        self.assertEqual({route['catalogueNumber']:route['stroke']['mark']['label'] for route in routes if route.get('stroke')},expected)
        self.assertTrue(all(route['terrain']['coreMatches']>=36 for route in routes))
        blocked={route['catalogueNumber']:route['hold'] for route in routes if route.get('hold')}
        self.assertEqual(len(blocked),9)
        self.assertEqual(blocked['1'],'close_number_or_station_unverified')
        marks=[mark for mark in last['swatchNumerals'] if mark.get('label')=='34']
        self.assertTrue(marks)
        self.assertTrue(all(foreign_wall_mark(last,mark) for mark in marks))
        self.assertFalse(foreign_wall_mark(last,{**marks[0],'x':.79,'y':.42}))
        rows=inventory_rows(publication,primary['url'])
        inventory_side_legends(rows,entries,plates,docs,primary['url'])
        inventory_cross_view_walls(rows,plates,primary['url'])
        inventory_cross_view_walls(rows,plates,primary['url'])
        target=[row for row in rows if any(v.get('crossViewWall') for v in row['appearances'])]
        self.assertEqual(len(target),13)
        bindings,subjects={},{}
        photo={'id':'photo','number':6,'version_id':'edition','sha256':last['originalSha256'],
               'image_blob':plates[6]['original']['image']}
        for row in target:
            wide,=[view for view in row['appearances'] if view['slot']==6]
            historical,=[view for view in row['appearances'] if view['slot']==5]
            self.assertIn('sideLegend',historical)
            subjects[(row['place'],row['number'],row['name'])]=row['number']
            if wide['crossViewWall'].get('stroke'):
                cite,values=visual_fields(photo,{**wide,'label':wide['number'],'citation':wide['source']},plates[6])
                self.assertEqual(cite['locator']['sourceOriginalSha256'],last['originalSha256'])
                bindings[(row['number'],6,wide['number'])]=values['topo_line']['geometry']
        with patch('website_entry_inventory.source_appearances.trace',return_value='trace') as persist:
            record_traces(None,'edition',target,plates,bindings,subjects)
        self.assertEqual(sum(call.args[3]['slot']==6 and call.args[4] is not None for call in persist.call_args_list),4)
        self.assertTrue(all(next(v for v in row['appearances'] if v['slot']==5)['trace']=='blocked' for row in target))
