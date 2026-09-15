import unittest
import cv2
import numpy as np
from PIL import Image
from climbing_ingest_worker.topo_extraction import _line_masks

class SourceColourSupportTest(unittest.TestCase):
    def mask(self, gap_colour, gap_rows=1):
        hsv=np.zeros((200,200,3),dtype=np.uint8);hsv[:]=[113,180,150]
        hsv[20:180,98:101]=[126,210,180]
        hsv[90:90+gap_rows,98:101]=gap_colour
        image=Image.fromarray(cv2.cvtColor(hsv,cv2.COLOR_HSV2RGB))
        return dict(_line_masks(image,[]))['source_hue_125']

    def test_source_painted_one_pixel_hue_drift_remains_continuous(self):
        self.assertTrue(self.mask([120,200,180])[90,99])

    def test_antialiased_colour_dip_remains_source_supported(self):
        self.assertTrue(self.mask([125,95,180])[90,99])

    def test_unpainted_and_other_hue_gaps_remain_gaps(self):
        for colour in ([0,0,180],[70,200,180],[113,180,150]):
            with self.subTest(colour=colour):
                self.assertFalse(self.mask(colour)[90,99])

    def test_long_colour_change_is_not_extrapolated(self):
        self.assertFalse(self.mask([120,200,180],8)[93,99])

    def test_broad_source_marker_is_not_repainted(self):
        hsv=np.zeros((200,200,3),dtype=np.uint8);hsv[:]=[113,180,150]
        hsv[20:180,90:110]=[126,210,180]
        hsv[90,99]=[120,200,180]
        image=Image.fromarray(cv2.cvtColor(hsv,cv2.COLOR_HSV2RGB))
        self.assertFalse(dict(_line_masks(image,[]))['source_hue_125'][90,99])
