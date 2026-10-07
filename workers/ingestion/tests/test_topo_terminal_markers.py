import math
import unittest
from PIL import Image,ImageDraw
from climbing_ingest_worker.topo_extraction import detect_topo

class TerminalMarkerTest(unittest.TestCase):
    def picture(self,kind='terminal'):
        image=Image.new('RGB',(400,400),'white');draw=ImageDraw.Draw(image)
        if kind=='isolated':draw.ellipse((170,170,190,190),fill='red');return image
        if kind=='logo':draw.ellipse((170,170,190,190),fill='red');draw.line([(180,180),(180,205)],fill='red',width=3);return image
        width=16 if kind=='broad' else 3
        draw.line([(180,70),(180,330)],fill='red',width=width)
        if kind=='square':draw.rectangle((170,60,190,80),fill='red')
        elif kind=='huge':draw.ellipse((150,40,210,100),fill='red')
        elif kind=='internal':draw.ellipse((170,170,190,190),fill='red')
        else:draw.ellipse((170,60,190,80),fill='red')
        if kind=='fork':draw.line([(180,180),(235,250)],fill='red',width=3)
        if kind=='two':draw.ellipse((170,320,190,340),fill='red')
        return image

    def test_compact_terminal_marker_and_thin_stroke_remain_separate_observations(self):
        result=detect_topo(self.picture(),asset_sha256='a'*64,include_broken=False)
        self.assertEqual(len(result['features']),1,result)
        feature=result['features'][0];self.assertEqual(len(feature['polylines']),1)
        marker=feature['sourceTerminalMarker'];self.assertEqual(marker['disposition'],'unresolved')
        self.assertLess(math.dist([p*400 for p in marker['center']],[180,70]),2)
        self.assertLessEqual(marker['strokeThicknessPixels'],12)
        self.assertGreater(marker['markerDiameterPixels'],12)
        endpoints=[[x*400,y*400] for x,y in (feature['polylines'][0][0],feature['polylines'][0][-1])]
        self.assertLess(min(math.dist(p,[180,70]) for p in endpoints),3)
        self.assertLess(min(math.dist(p,[180,330]) for p in endpoints),3)
        self.assertTrue(any(i['code']=='terminal_source_marker_requires_visual_review' for i in result['issues']))

    def test_isolated_logos_broad_paint_junctions_and_noncompact_markers_are_not_exempt(self):
        for kind in ('isolated','logo','broad','fork','square','huge','internal','two'):
            with self.subTest(kind=kind):
                result=detect_topo(self.picture(kind),asset_sha256='b'*64,include_broken=False)
                self.assertEqual(result['features'],[],result)
