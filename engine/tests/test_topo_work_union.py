"""Repeated work bounds cannot strand a completed native localization."""
import copy
import unittest
import numpy as np
from rockingest_engine import topo_ink_regions as regions


class WorkUnionTests(unittest.TestCase):
    def boxes(self):
        return [{'left':.2+n*.004,'right':.6+n*.004,'top':.1+n*.004,'bottom':.5+n*.004,
                 'reason':'Synthetic overlapping route corridor '+str(n)} for n in range(12)]

    def pixels(self, boxes, width=100, height=100):
        return {(x,y) for b in boxes
                for x in range(round(b['left']*width),round(b['right']*width))
                for y in range(round(b['top']*height),round(b['bottom']*height))}

    def test_overlapping_corridors_fit_bound_without_omitting_or_adding_pixels(self):
        original=self.boxes();before=copy.deepcopy(original)
        try: parts=regions.parts(original,100,100)
        except ValueError as error:self.fail('Repeated overlapping work exceeds the cap: '+str(error))
        self.assertLessEqual(len(parts),regions.MAX_PARTS)
        self.assertEqual(self.pixels(parts),self.pixels(original))
        self.assertEqual(sum(len(self.pixels([part])) for part in parts),len(self.pixels(parts)))
        self.assertTrue(all(len(self.pixels([p]))<=10000*regions.PART_SHARE for p in parts))
        self.assertEqual(original,before)
        self.assertTrue(all(any(b['reason'] in p['reason'] for p in parts) for b in original))

    def test_existing_small_work_keeps_its_exact_regions_and_full_image_stays_bounded(self):
        original=[{'left':.1,'right':.2,'top':.2,'bottom':.3,'reason':'Small isolated label'}]
        self.assertEqual(regions.parts(original,100,100),original)
        with self.assertRaisesRegex(ValueError,'topo_ink_work_bound'):
            regions.parts([{'left':0,'right':1,'top':0,'bottom':1,'reason':'Whole frame'}],100,100)

    def test_overlapping_work_preserves_holes_and_distant_marks(self):
        ring=[{'left':.1,'right':.5,'top':.1,'bottom':.2,'reason':'Top'},
              {'left':.1,'right':.5,'top':.4,'bottom':.5,'reason':'Bottom'},
              {'left':.1,'right':.2,'top':.2,'bottom':.4,'reason':'Left'},
              {'left':.4,'right':.5,'top':.2,'bottom':.4,'reason':'Right'},
              {'left':.8,'right':.9,'top':.8,'bottom':.9,'reason':'Distant'}]*15
        # The public schema bounds native proposals to 32 regions. Thirty
        # repeated strips alone exceed the old subdivision cap.
        ring=ring[:30]
        parts=regions.parts(ring,100,100)
        self.assertEqual(self.pixels(parts),self.pixels(ring))
        self.assertNotIn((30,30),self.pixels(parts))
        self.assertNotIn((70,70),self.pixels(parts))

    def test_irregular_native_work_union_fits_without_power_of_two_overhead(self):
        # Retained work-plan geometry that required 79 binary subdivisions.
        # No photograph, mask, interpretation or acceptance is supplied here.
        coordinates=[(.313,.97,.364,1),(.382,.92,.442,.976),(.444,.887,.503,.95),
            (.502,.887,.561,.95),(.56,.87,.622,.93),(.591,.795,.649,.855),
            (.666,.762,.727,.821),(.427,.65,.487,.713),(.814,.637,.873,.696),
            (.858,.587,.92,.65),(.947,.495,1,.554),(.305,.262,.368,.33),
            (.44,.262,.503,.313),(.575,.104,.607,.155),(.618,.117,.65,.171),
            (.663,.133,.725,.2),(.722,.037,.754,.1),(.803,.027,.818,.044),
            (.191,.074,.209,.093),(.425,.715,.456,.763),(.367,.808,.398,.842),
            (.307,.842,.339,.875),(.171,.84,.188,1),(.073,.074,.283,1),
            (.243,.315,.364,1),(.328,.14,.626,.925),(.598,.155,.715,.795),
            (.684,.08,.885,.642),(.803,.028,.966,.483)]
        original=[dict(zip(('left','top','right','bottom'),box),reason='Fixture region '+str(i))
                  for i,box in enumerate(coordinates)]
        before=copy.deepcopy(original);width,height=1294,1196
        from rockingest_engine.topo_work_union import disjoint
        union=disjoint(original,width,height)
        with self.assertRaisesRegex(ValueError,'topo_ink_work_bound'):
            regions.split_parts(union,width,height)
        parts=regions.parts(original,width,height)
        self.assertEqual(len(parts),64)
        def coverage(boxes):
            counts=np.zeros((height,width),dtype=np.uint8)
            for b in boxes:
                x0,x1=round(b['left']*width),round(b['right']*width)
                y0,y1=round(b['top']*height),round(b['bottom']*height)
                counts[y0:y1,x0:x1]+=1
            return counts
        expected,actual=coverage(original),coverage(parts)
        self.assertTrue(np.array_equal(expected>0,actual>0),'Every proposed pixel and every hole is retained')
        self.assertEqual(int(actual.max()),1,'No duplicated native localization work')
        for p in parts:
            area=(round(p['right']*width)-round(p['left']*width))*(round(p['bottom']*height)-round(p['top']*height))
            self.assertGreater(area,0)
            self.assertLessEqual(area,width*height*regions.PART_SHARE)
        self.assertEqual(original,before)
        self.assertTrue(all(any(b['reason'] in p['reason'] for p in parts) for b in original))
        self.assertEqual(parts,regions.parts(original,width,height))

    def test_compact_grid_keeps_pixel_and_work_limits_for_small_frames(self):
        from rockingest_engine.topo_work_union import compact
        box={'left':0,'top':0,'right':1,'bottom':1,'reason':'Synthetic frame'}
        with self.assertRaisesRegex(ValueError,'topo_ink_work_bound'):
            compact([box],8,8,max_parts=64,part_share=regions.PART_SHARE)
        parts=compact([box],13,11,max_parts=64,part_share=.1)
        self.assertEqual(self.pixels(parts,13,11),self.pixels([box],13,11))
        self.assertTrue(all(0<len(self.pixels([p],13,11))<=14 for p in parts))
