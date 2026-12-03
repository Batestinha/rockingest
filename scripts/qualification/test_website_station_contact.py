import unittest

import cv2
import numpy as np

from website_clean_photo import specimen_residual
from website_station_contact import pigment_contact, station_tree
from verify_website_receipt_recovery import complete_station_publication, controls


class StationContactTests(unittest.TestCase):
    def test_partial_or_mixed_native_publication_cannot_refresh_the_views(self):
        rows=[dict(passed=True,publication=dict(sha256="image",revisionId="revision",ownerDisplayNumber=i),
                   nativeRecording=dict(nativeLineId=str(i))) for i in range(1,7)]
        self.assertFalse(complete_station_publication(rows[:3]))
        self.assertTrue(complete_station_publication(rows))
        rows[-1]["publication"]["revisionId"]="previous"
        self.assertFalse(complete_station_publication(rows))

    def test_reference_covers_all_six_and_keeps_both_source_grade_disagreements(self):
        _,specs=controls("station-contact")
        self.assertEqual({s["number"] for s in specs},set("123456"))
        self.assertEqual({s["number"]:(s["catalogueGrade"],s["photoGrade"]) for s in specs if "photoGrade" in s},
                         {"1":("6a+","6a"),"6":("6c+","6c")})
        self.assertEqual(len({s["originalSha256"] for s in specs}),1)

    def tree(self, *, extra=False, duplicate_station=False):
        frame=np.array([140,140])
        mask=np.zeros(tuple(frame),np.uint8)
        hub=(65,23)
        joint=(65,64)
        feet=[(35,119),(99,111)]
        for foot in feet:
            cv2.line(mask,foot,joint,1,3)
            cv2.circle(mask,foot,6,1,-1)
        cv2.line(mask,joint,hub,1,3)
        if extra:
            cv2.line(mask,joint,(119,37),1,3)
        cv2.circle(mask,hub,6,0,-1)
        discs=[(p,6,dict(index=i,label=str(i))) for i,p in enumerate(feet)]
        ends=[(np.array(hub),6,"printed station disc","green")]
        if duplicate_station:
            ends.append((np.array([65,24]),6,"printed station ring","red"))
        _,ids,stats,_=cv2.connectedComponentsWithStats(mask)
        return station_tree(mask,ids,stats,discs,{"0","1"},ends,(np.array(joint)/frame).tolist(),frame)

    def test_complete_stem_belongs_to_both_ink_paths(self):
        (paths,_),evidence=self.tree()
        self.assertEqual(evidence["junctionArms"],3)
        self.assertGreater(np.linalg.norm(paths["0"][0]-paths["1"][0]),40)
        np.testing.assert_array_equal(paths["0"][-25:],paths["1"][-25:])

    def test_crossing_and_two_possible_stations_remain_held(self):
        result,evidence=self.tree(extra=True)
        self.assertIsNone(result)
        self.assertEqual(evidence["junctionArms"],4)
        result,evidence=self.tree(duplicate_station=True)
        self.assertIsNone(result)
        self.assertEqual(evidence["nearbyStations"],2)

    def test_touching_ink_and_gap_are_distinguishable_in_the_original(self):
        center=np.array([55,40])
        path=np.array([[55,y] for y in range(83,49,-1)])
        for name,colour in [("green",(0,145,54)),("red",(210,0,0))]:
            with self.subTest(colour=name):
                image=np.full((100,110,3),75,np.uint8)
                cv2.circle(image,tuple(center),11,(0,145,54),-1)
                cv2.line(image,(55,80),(55,51),colour,2)
                self.assertIsNotNone(pigment_contact(image,name,"green",center,11,path))
                image[51:54]=75
                self.assertIsNone(pigment_contact(image,name,"green",center,11,path))

    def test_repair_distinguishes_red_ink_from_warm_rock(self):
        rock=np.full((100,100,3),[161,107,65],np.uint8)
        original=rock.copy()
        cv2.line(original,(25,80),(70,20),(218,4,0),3)
        cv2.circle(original,(25,80),6,(218,4,0),-1)
        mark=dict(label="1",colour="red",x=.25,y=.80,radiusPixels=6,ocr="1",ocrConfidence=97,
                  glyph="1",glyphScore=.98)
        reading=dict(pixels=[100,100],marks=[mark])
        line=dict(label="1",colour="red",points=[[.25,.80],[.70,.20]])
        self.assertEqual(specimen_residual(original,rock,reading,line),0)
        self.assertEqual(specimen_residual(original,original,reading,line),1)
        half=rock.copy()
        cv2.line(half,(25,80),(48,50),(218,4,0),3)
        self.assertGreater(specimen_residual(original,half,reading,line),.4)
