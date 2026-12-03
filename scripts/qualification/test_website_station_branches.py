import hashlib
import io
import unittest

import cv2
import numpy as np
from PIL import Image

from website_station_branches import numbered_segments, ring_centres, shared_grade_owner


class StationBranches(unittest.TestCase):
    def test_native_ink_requires_the_exact_owner_rendition_and_location(self):
        from website_clean_photo import registered_original
        image = np.full((300,3000,3),139,np.uint8)
        pigment = [20,185,65]
        cv2.line(image,(1100,150),(1350,150),pigment,2)
        original = Image.fromarray(image)
        encoded = io.BytesIO()
        original.save(encoded,"PNG")
        raw = encoded.getvalue()
        sha = hashlib.sha256(raw).hexdigest()
        original.thumbnail((2400,2400))
        jpeg = io.BytesIO()
        original.save(jpeg,"JPEG",quality=92)
        owner_sha = hashlib.sha256(jpeg.getvalue()).hexdigest()
        reading = dict(pixels=[3000,300],originalSha256=sha,marks=[dict(label="3",colour="green",radiusPixels=6)])
        line = dict(label="3",colour="green",stationBranch={"start":[1100/3000,.5],"end":[.45,.5]},
                    originalSha256=sha,points=[[1100/3000,.5],[.45,.5]])
        supports = registered_original(reading,owner_sha,lambda _:raw)
        self.assertTrue(supports(line,pigment))
        self.assertFalse(supports({**line,"points":[[1100/3000,.6],[.45,.6]]},pigment))
        self.assertFalse(supports(line,[190,28,40]))
        self.assertFalse(registered_original(reading,"another JPEG",lambda _:raw)(line,pigment))
        self.assertFalse(registered_original(reading,owner_sha,lambda _:b"another original")(line,pigment))

    def scene(self, *, extra=False):
        image=np.zeros((135,160,3),np.uint8)
        lower,left,right=(75,97),(31,25),(121,35)
        green=(10,135,58)
        # A third green approach joins below, and a different pigment reaches the right station.
        for tip in (left,right,(51,128)):
            cv2.line(image,lower,tip,green,3)
        cv2.line(image,right,(150,80),(223,30,40),3)
        markers=[(53,61,"11"),(98,66,"13")]
        for x,y,_ in markers:
            cv2.circle(image,(x,y),7,green,-1)
        if extra:
            cv2.line(image,(42,44),(15,47),green,3)
        for i,p in enumerate((lower,left,right)):
            cv2.circle(image,p,5+i,green,-1)
            cv2.circle(image,p,3+i,(245,245,245),-1)
        ink=(image[:,:,1]==135).astype(np.uint8)
        discs=[(x,y,7,dict(label=n,glyph=n,ocr=n,glyphScore=.9,ocrConfidence=95)) for x,y,n in markers]
        rings=ring_centres(image,ink,7,discs)
        self.assertEqual(len(rings),3)
        return numbered_segments(ink,rings,discs,{"11","13"})

    def test_station_split_with_third_approach_and_different_colour_at_finish(self):
        segments,issues=self.scene()
        self.assertEqual(issues,[])
        self.assertEqual([(m["label"],lo,hi) for m,_,lo,hi in segments],
                         [("11",(75,97),(31,25)),("13",(75,97),(121,35))])

    def test_unexplained_arm_only_holds_affected_branch(self):
        segments,issues=self.scene(extra=True)
        self.assertEqual([m["label"] for m,_,_,_ in segments],["13"])
        self.assertEqual([(i["label"],i["reason"]) for i in issues],[("11","unexplained_station_arm")])

    def test_two_possible_finishes_remain_an_explicit_hold(self):
        ink=np.zeros((100,100),np.uint8)
        lower,junction=(50,90),(50,39)
        for upper in ((15,8),(85,8)):
            cv2.polylines(ink,[np.array([lower,junction,upper])],False,1,3)
        mark=dict(label="2",glyph="2",ocr="2",glyphScore=.92,ocrConfidence=90)
        rings=[(*p,4) for p in (lower,(15,8),(85,8))]
        lines,holds=numbered_segments(ink,rings,[(50,58,5,mark)],{"2"})
        self.assertEqual(lines,[])
        self.assertEqual(holds[0]["reason"],"number_or_station_contacts_ambiguous")
        self.assertCountEqual(holds[0]["contacts"],[list(p[:2]) for p in rings])

    def test_word_on_shared_pigment_needs_a_matching_pitch_and_local_overlap(self):
        own=dict(label="2",colour="green",points=[[.5,.9],[.5,.1]])
        pitch=dict(label="8",colour="green",pitchSegments=[own["points"]],gradeWitnesses=["6a"])
        word=dict(text="6a",box=[.5,.46,.55,.49])
        def owner(other):
            return shared_grade_owner(word,[own,other],{"2"},np.array([500,500]),12)
        self.assertEqual(owner(pitch),"2")
        self.assertIsNone(owner({**pitch,"gradeWitnesses":["6b"]}))
        self.assertIsNone(owner({**pitch,"colour":"red"}))
        self.assertIsNone(owner({**pitch,"pitchSegments":[[[.1,.48],[.9,.48]]]}))
