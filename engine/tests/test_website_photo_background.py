import unittest

import cv2
import numpy as np
from PIL import Image

from verify_website_background import compare_rock, measured_source_paint, observed_swatches, preview, rendered_foreground


class BackgroundTests(unittest.TestCase):
    def terrain(self):
        y,x = np.indices((420,640))
        gray = np.rint(119+22*np.sin(x*.038)+31*np.cos(y*.11+x*.053)).astype(np.uint8)
        return np.stack((gray+12,gray,gray-11),axis=2)

    def test_dense_drawings_persist_exact_rock_and_require_authorized_geometry(self):
        clean = self.terrain()
        rendered = clean.copy()
        paths = []
        h,w = clean.shape[:2]
        for x in range(108,532,48):
            a,b = (x,h-46),(x+18,51)
            paths.append([{'x':u/w,'y':v/h} for u,v in (a,b)])
            cv2.line(rendered,a,b,(255,255,255),11)
            cv2.line(rendered,a,b,(255,0,227),7)
        self.assertGreater(np.abs(preview(Image.fromarray(clean))-preview(Image.fromarray(rendered))).mean(),5)
        bound = rendered_foreground(clean,rendered,{'#ff00e3':paths},10)
        result = compare_rock(clean,rendered,bound)
        self.assertTrue(result['passed'],result)
        self.assertGreater(result['rockCoverage'],.80)
        wrong = rendered_foreground(clean,rendered,{'#ff00e3':[[{'x':.02,'y':.01},{'x':.04,'y':.98}]]},10)
        self.assertFalse(compare_rock(clean,rendered,wrong)['passed'])
        for case in ('unadvertised paint','wash-out','translated underlay','cropped underlay'):
            with self.subTest(case=case):
                altered = rendered.copy()
                if case=='unadvertised paint':
                    cv2.rectangle(altered,(68,12),(230,153),(255,0,227),-1)
                elif case=='wash-out':
                    altered[37:147,65:235] = (154,150,145)
                elif case=='translated underlay':
                    altered = np.roll(rendered,37,axis=1)
                else:
                    altered = cv2.resize(rendered[18:-18,24:-24],(w,h))
                mask = rendered_foreground(clean,altered,{'#ff00e3':paths},10)
                result = compare_rock(clean,altered,mask)
                self.assertFalse(result.get('passed'),result)

    def test_source_pigments_must_match_frozen_ink_and_cannot_explain_rock_edits(self):
        clean = self.terrain()
        source = clean.copy()
        color = (15,184,30)
        for x in range(70,570,60):
            cv2.line(source,(x,30),(x,390),color,7)
        lab = cv2.cvtColor(np.uint8([[color]]),cv2.COLOR_RGB2LAB)[0,0].tolist()
        visible = np.array([[70,32],[70,380]],dtype=float)
        hidden = visible+[17,0]
        ref = {'sourceInkLab':lab,'path':visible,'frame':(640,420)}
        swatches = observed_swatches(ref,source)
        self.assertEqual(len(swatches),1)
        self.assertFalse(observed_swatches({**ref,'path':hidden},source))
        mask = measured_source_paint(source,swatches)
        self.assertTrue(compare_rock(source,clean,mask)['passed'])
        self.assertFalse(compare_rock(source,clean,measured_source_paint(source,[]))['passed'])
        edited = clean.copy()
        edited[31:138,82:193] = 217
        self.assertFalse(compare_rock(source,edited,mask)['passed'])
        covered = np.zeros(clean.shape[:2],dtype=bool)
        covered[:100,:150] = True
        self.assertFalse(compare_rock(source,clean,covered)['supported'])


if __name__=='__main__':
    unittest.main()
