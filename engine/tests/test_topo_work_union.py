"""Repeated work bounds cannot strand a completed native localization."""
import copy
import unittest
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
