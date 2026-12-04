from copy import deepcopy
from hashlib import sha256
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
from website_cross_view_wall import (cleaning_input, foreign_wall_mark, pair_paths, recover_cross_view_walls,
                                     register_wall, visual_fields)
from website_entry_inventory import inventory_cross_view_walls, inventory_rows, record_traces
from website_photo_sources import reliable_marks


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
