from copy import deepcopy
from hashlib import sha256
import os
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from website_clean_photo import clean
from website_entry_inventory import record_traces
from website_photo_sources import matched_views, visual_fields
from website_project_exits import recover_project_exits


PRIMARY = "https://publisher.test/en/quarry"
BLUE = (17,35,245)


def fixture(mode=None):
    gallery = {"caption":"81\t?\tProj.\n43\tCorner\t6B", "slug":"wall.jpg"}
    sources=[{"language":lang,"sourceUrl":f"https://publisher.test/{lang}/quarry","sourceSha256":ch*64}
             for lang,ch in (("en","a"),("pt","b"))]
    definitions=(("81",None,"Proj."),("43","Corner","6B"))
    entries=[]
    plates={}
    images={}
    for label,name,grade in definitions:
        fields={"#":label,"Type":"Boulder","Grade":grade,"Sub Sector":"Quarry","Route Name":name or "?"}
        entries.append({"place":"Quarry","name":name,"label":label,"table":[{"fields":dict(fields),
            "citation":cite,"publisherRecord":{"sourceRowId":"row-"+label}} for cite in sources],"legends":[]})
    for slot,flip in ((2,False),(8,True)):
        w,h=560,610
        image=np.full((h,w,3),87 if flip else 102,np.uint8)
        transform=lambda points: [(w-x if flip else x,y) for x,y in points]
        normalized=lambda points: (np.array(transform(points))/[w,h]).tolist()
        own=[(149,466),(168,408),(207,335),(257,240)]
        if flip and mode!="same_framing":
            own=[(207,392),(218,346),(239,297),(257,240)]
        peer=[(401,476),(376,415),(319,338),(257,240)]
        tail=[(257,240),(253,183),(245,138),(264,73)]
        paths=[own,peer,tail]
        if mode=="fork":
            paths.append([(257,240),(335,210),(366,115),(380,50)])
        if mode=="not_terminal":
            paths.append([(149,466),(181,504),(212,553)])
        for path in paths:
            cv2.polylines(image,[np.asarray(transform(path))],False,BLUE,7)
        marks=[]
        for definition,tip in zip(definitions,(own[0],peer[0]),strict=True):
            number,name,grade=definition
            x,y=transform([tip])[0]
            cv2.circle(image,(x,y),16,BLUE,-1)
            cv2.putText(image,number,(x-11,y+5),cv2.FONT_HERSHEY_DUPLEX,.55,(255,255,255),1)
            marks.append(dict(x=x/w,y=y/h,label=number,colour="blue",radiusPixels=16,
                              ocr=number,glyph=number,ocrConfidence=98,glyphScore=.95))
            entry=next(e for e in entries if e["label"]==number)
            for citation in sources:
                entry["legends"].append({"slot":slot,"name":name,"grade":grade,"label":number,"slug":"wall.jpg",
                    "citation":citation,"quote":f"{number}\t{name or '?'}\t{grade}"})
        gx,gy=transform([(218,349) if flip and mode!="same_framing" else (170,409)])[0]
        word="6B" if mode=="other_word" else "Proj."
        cv2.putText(image,word,(gx-18,gy+5),cv2.FONT_HERSHEY_DUPLEX,.53,(255,255,255),1)
        if mode=="broken":
            x,y=transform([(207,335)])[0]
            cv2.rectangle(image,(x-25,y-18),(x+25,y+18),(100,100,100),-1)
        if mode=="wrong_disc":
            marks[0]["glyph"]="18"
        image_hash=sha256(image.tobytes()).hexdigest()
        incumbent=peer+tail[1:] if mode!="wrong_peer" else [(80,460),(170,305),*tail]
        reading={"caption":gallery["caption"],"originalSha256":image_hash,"pixels":[w,h],
                 "title":"Wall","marks":marks,"printing":[{"text":word,"recognized":True,
                    "box":[(gx-18)/w,(gy-8)/h,(gx+21)/w,(gy+5)/h]}],
                 "lines":[{"label":"43","colour":"blue","points":normalized(incumbent),
                           "originalSha256":image_hash,"recipe":"independently-read"}]}
        plates[slot]={"gallery":gallery,"reading":reading}
        images[slot]=image
    return plates,entries,images


class SharedProjectExitTest(unittest.TestCase):
    def setUp(self):
        cv2.setNumThreads(1)

    def test_two_independent_project_feet_share_the_incumbent_exit_in_ordinary_staging(self):
        plates,entries,images=fixture()
        incumbents={slot:deepcopy(plate["reading"]["lines"][0]) for slot,plate in plates.items()}
        self.assertEqual(recover_project_exits(entries,plates,images.__getitem__),[2,8])
        bindings,views={},[]
        for slot,ref,marks in matched_views(entries[0],plates,PRIMARY,{"pt","en"}):
            plate=plates[slot]
            number,project=plate["reading"]["lines"]
            self.assertEqual(number,incumbents[slot])
            proof=project["projectExitProof"]
            photo=dict(id="photo",version_id="edition",number=slot,sha256=proof["originalSha256"],image_blob=proof["originalSha256"])
            cite,fields=visual_fields(photo,plate,ref,marks,images[slot])
            self.assertIn("topo_line",fields)
            self.assertEqual(cite["locator"]["projectExitProof"],proof)
            self.assertEqual(proof["peerSourceRowId"],"row-43")
            self.assertEqual(proof["photographedGrade"]["grade"],"Proj.")
            self.assertEqual(len(proof["pairedOriginals"]),2)
            bindings["subject",slot,"81"]=fields["topo_line"]["geometry"]
            views.append({"slot":slot,"number":"81","source":ref["citation"]})
            altered={"lines":[{"label":"81","points":fields["topo_line"]["geometry"]["points"][1:]}]}
            with self.assertRaisesRegex(ValueError,"checked project exit"):
                clean(None,altered,plate,{})
            copied=deepcopy(plate)
            copied["reading"]["lines"][0]["points"][0]=[0.,0.]
            self.assertNotIn("topo_line",visual_fields(photo,copied,ref,marks,images[slot])[1])
        self.assertEqual(len(views),2)
        inventory=[{"place":"Quarry","name":None,"number":"81","appearances":views}]
        with patch("website_entry_inventory.source_appearances.trace",return_value="trace") as trace:
            record_traces(None,"edition",inventory,plates,bindings,{("Quarry","81",None):"subject"})
        self.assertEqual([v["trace"] for v in views],["verified","verified"])
        self.assertTrue(all(call.args[3]["projectExitProof"] for call in trace.call_args_list))
        before=deepcopy(plates)
        recover_project_exits(entries,plates,images.__getitem__)
        self.assertEqual(plates,before)

    def test_wrong_arms_discs_grades_and_one_original_hold(self):
        for mode in ("fork","broken","other_word","wrong_peer","not_terminal","wrong_disc","single_original","same_framing"):
            with self.subTest(mode=mode):
                plates,entries,images=fixture(mode)
                if mode=="single_original":
                    plates.pop(8)
                recover_project_exits(entries,plates,images.__getitem__)
                for plate in plates.values():
                    reading=plate["reading"]
                    self.assertEqual([line["label"] for line in reading["lines"]],["43"])
                    if mode not in ("wrong_disc",):
                        self.assertTrue(any(h["code"].startswith("project_boulder_") for h in reading["sourceHolds"]))
                if mode=="not_terminal":
                    hold=plates[2]["reading"]["sourceHolds"][0]
                    self.assertIn("terminal_foot_unverified",hold["code"])
                    self.assertTrue(hold["projectInterval"]["intervals"])
                    citation=entries[0]["legends"][0]["citation"]
                    view={"slot":2,"number":"81","source":citation}
                    rows=[{"place":"Quarry","name":None,"number":"81","appearances":[view]}]
                    with patch("website_entry_inventory.source_appearances.trace",return_value="trace") as trace:
                        record_traces(None,"edition",rows,plates,{}, {("Quarry","81",None):"subject"})
                    self.assertEqual((view["trace"],view["extent"]),("blocked","partial"))
                    self.assertEqual(trace.call_args.args[3]["projectInterval"],hold["projectInterval"])

    @unittest.skipUnless(os.environ.get("ROCKINGEST_ASSEMBLY_TEST_BUNDLE"),"requires the pinned assembler")
    def test_normal_assembler_retains_two_drawings_and_the_unnamed_project(self):
        from test_website_repeated_boulders import OwnerRepeatedBoulderTests
        plates,entries,images=fixture()
        recover_project_exits(entries,plates,images.__getitem__)
        candidate,photos=OwnerRepeatedBoulderTests.project(self,entries[0],plates,images,PRIMARY)
        fields=candidate["records"][0]["fields"]
        self.assertEqual(fields["printedLabel"],"81")
        self.assertEqual(fields["name"],"")
        self.assertEqual(fields["grade"],{"system":"UNSPECIFIED","value":"Proj."})
        self.assertEqual(fields["climb"]["drawings"],[p["drawing"] for p in photos])
        self.assertEqual(len(photos),2)
        self.assertIn("name",candidate["missing"])
        self.assertNotIn("line",candidate["missing"])


if __name__=="__main__":
    unittest.main()
