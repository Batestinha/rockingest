from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

import cv2
import numpy as np
from PIL import Image
from scipy.spatial import cKDTree

from read_website_photos import inspect_original
from website_photo_sources import matched_views, reliable_marks, visual_fields
from website_pitch_records import stage


ORIGINAL = "f"*64
LEGEND = {"label":"42","name":"Overhang","grade":"6b+, 6c+"}
ROOT = Path(__file__).resolve().parents[2]


def drawn_plate(mode="normal", pigment=(33,226,56), colour="green"):
    width = height = 600
    image = np.full((height,width,3),97,np.uint8)
    foot,mid,upper,terminal = (300,530),(300,368),(300,246),(300,83)

    def path(*points):
        cv2.polylines(image,[np.array(points)],False,pigment,6,cv2.LINE_AA)

    path(foot,mid)
    if mode=="loop":
        path(mid,(262,315),upper)
        path(mid,(338,315),upper)
    elif mode!="gap":
        path(mid,upper)
    stations = [mid,terminal]
    if mode=="fork":
        stations = [mid,(244,87),(356,87)]
        for end in stations[1:]:
            path(upper,(300,190),end)
    else:
        path(upper,terminal)
    for point in stations:
        cv2.circle(image,point,10,(248,248,248),-1)
        cv2.circle(image,point,10,pigment,3)
        x,y = point
        cv2.line(image,(x-8,y+7),(x+8,y-7),pigment,2,cv2.LINE_AA)
    marks = []
    for x,y in (foot,upper):
        cv2.circle(image,(x,y),15,pigment,-1)
        cv2.putText(image,"42",(x-10,y+6),cv2.FONT_HERSHEY_DUPLEX,.45,(255,255,255),1)
        marks.append({"x":x/width,"y":y/height,"radiusPixels":15,"colour":colour,"label":"42",
                      "glyph":"42","glyphScore":.92,"ocr":"42","ocrConfidence":98.})
    words = [{"box":[x/width,y/height,u/width,v/height],"text":word,"recognized":True}
             for x,y,u,v,word in ((287,440,317,456,"6b"),(288,303,321,320,"6c+"))]
    return image,{"lines":[],"marks":marks,"held":[],"printing":words,"panorama":{"pigments":{colour:pigment}},
                  "originalSha256":ORIGINAL,"pixels":[width,height],"title":"Fixture"}


class RepeatedPitchTests(unittest.TestCase):
    def setUp(self):
        cv2.setNumThreads(1)

    def test_orders_two_pitches_and_stages_the_two_independent_grade_readings(self):
        from website_repeated_pitches import recover_repeated_pitches

        image,reading = drawn_plate(pigment=(172,29,235),colour="pigment-141")
        # A second numeral read by the swatch detector still has to bind to
        # this exact image and caption before it reaches drawing approval.
        upper = {key:value for key,value in reading["marks"].pop().items() if key not in
                 ("glyph","glyphScore","ocr","ocrConfidence")}
        reading["swatchNumerals"] = [{**upper,"originalSha256":ORIGINAL,"legend":LEGEND}]
        reading["lines"].append({"label":"56","colour":"red","points":[[.4,.8],[.4,.2]]})
        incumbent = deepcopy(reading["lines"])
        recover_repeated_pitches(image,reading,[LEGEND],ORIGINAL)
        self.assertEqual(reading["lines"][:1],incumbent)
        line = reading["lines"][1]
        self.assertEqual(line["gradeWitnesses"],["6b","6c+"])
        self.assertEqual(line["printedPitchGrades"],["6b+","6c+"])
        a,b = line["pitchSegments"]
        self.assertEqual(a[-1],b[0])
        self.assertAlmostEqual(a[-1][1]*600,368,delta=2)
        self.assertAlmostEqual(b[-1][1]*600,83,delta=2)
        plate = {"reading":reading}
        photo = {"id":"photo","version_id":"edition","sha256":ORIGINAL,"image_blob":ORIGINAL,"number":6}
        primary = "https://example.test/guide"
        ref = {**LEGEND,"slot":4,"quote":"42 Overhang 6b+, 6c+",
               "citation":{"language":"en","sourceUrl":primary}}
        peer = {**ref,"citation":{"language":"pt","sourceUrl":"https://example.test/pt/guide"}}
        entry = {"label":"42","legends":[ref,peer]}
        [(slot,matched,marks)] = matched_views(entry,{4:plate},primary,{"en","pt"})
        self.assertEqual((slot,matched),(4,ref))
        cite,values = visual_fields(photo,plate,ref,marks,image)
        self.assertIn("topo_line",values)
        self.assertNotIn("topo_line",visual_fields({**photo,"sha256":"e"*64},plate,ref,marks,image)[1])

        facts = []
        def capture(db,version,unit,entity,child,citation,values,counts,**kwargs):
            facts.append((child,citation,values))

        entity = {"key":"15954d71-7bcc-450c-b2b9-1315b279253a","path":["Fixture"],"citation":cite,"name":"Overhang"}
        entry = {"place":"Fixture","table":[{"fields":{"Grade":LEGEND["grade"]},
                  "citation":{"sourceSha256":"a"*64}}],"overview":[]}
        with patch("website_pitch_records.register_entities",side_effect=lambda db,graph,version:
                   {item["key"]:str(item["key"]) for item in graph["entities"]}):
            children,_ = stage(None,{"id":"edition"},"table",{"route":(entity,entry)},
                               {"route":[("photo",cite,values,line)]},{},capture)
        self.assertEqual(len(children),2)
        self.assertEqual([v["pitch_order"] for _,_,v in facts if "pitch_order" in v],[1,2])
        self.assertEqual([v["grade"] for _,_,v in facts if "pitch_order" in v],["6b+","6c+"])
        reading_facts = [(c,v) for _,c,v in facts if "source_photo_grade" in v]
        self.assertEqual([v["source_photo_grade"] for _,v in reading_facts],["6b","6c+"])
        first_cite,first = reading_facts[0]
        self.assertEqual(first_cite["sourceText"],"6b")
        self.assertEqual(first_cite["locator"]["sourceOriginalSha256"],ORIGINAL)
        self.assertEqual(first_cite["locator"]["pitchOrdinal"],1)
        self.assertEqual(first_cite["locator"]["sourceStations"],[a[0],a[-1]])
        self.assertEqual(first_cite["locator"]["region"],{"x":287/600,"y":440/600,
            "width":317/600-287/600,"height":456/600-440/600})
        self.assertNotEqual(first_cite["evidenceSha256"],cite["evidenceSha256"])
        self.assertEqual(first["source_grade_finding"],{"kind":"unclear","printed":"6b","entryGrade":"6b+","page":6})
        self.assertNotIn("source_grade_finding",reading_facts[1][1])

    def test_disconnected_competing_or_unread_numbered_paths_are_held(self):
        from website_repeated_pitches import recover_repeated_pitches

        for mode,code in (("gap","repeated_pitch_upper_number_disconnected"),
                          ("fork","repeated_pitch_terminal_ambiguous"),
                          ("loop","repeated_pitch_upper_number_path_ambiguous"),
                          ("grade","repeated_pitch_grade_identity_conflict"),
                          ("no_grade","repeated_pitch_photographed_grade_unverified"),
                          ("duplicate","repeated_pitch_numerals_ambiguous")):
            with self.subTest(mode=mode):
                image,reading = drawn_plate(mode)
                if mode=="grade":
                    reading["printing"][0]["text"]="8b"
                if mode=="no_grade":
                    reading["printing"].pop()
                if mode=="duplicate":
                    reading["marks"].append({**reading["marks"][0],"x":.75})
                recover_repeated_pitches(image,reading,[LEGEND],ORIGINAL)
                self.assertFalse(reading["lines"])
                hold, = reading["held"]
                self.assertEqual((hold["code"],hold["label"],hold["originalSha256"]),(code,"42",ORIGINAL))

    def test_leaves_incumbent_single_pitch_and_non_unique_caption_alone(self):
        from website_repeated_pitches import recover_repeated_pitches

        for legend,controls in (([LEGEND],{"single_pitch_labels":{"42"}}),
                                ([LEGEND,{**LEGEND,"name":"Unrelated"}],{})):
            image,reading = drawn_plate()
            recover_repeated_pitches(image,reading,legend,ORIGINAL,**controls)
            self.assertFalse(reading["lines"])
            self.assertFalse(reading["held"])


def dense_line(points):
    points = np.asarray(points)
    chunks = [np.linspace(a,b,max(2,int(np.linalg.norm(b-a))+1)) for a,b in zip(points,points[1:])]
    return np.concatenate(chunks)


@unittest.skipUnless(os.environ.get("ROCKINGEST_REPEATED_PITCH_SOURCE"),"requires frozen originals and their source roster")
class OriginalRepeatedPitchTests(unittest.TestCase):
    def test_normal_reader_and_staging_from_both_originals(self):
        source = Path(os.environ["ROCKINGEST_REPEATED_PITCH_SOURCE"]).resolve()
        with patch("numbered_photo_lines.Path",return_value=source/"receiver-fonts"):
            from numbered_photo_lines import glyphs
            glyphs.cache_clear()
            self.addCleanup(glyphs.cache_clear)
            self.assertTrue(glyphs())
        cv2.setNumThreads(1)
        rows = json.loads((source/"sector-rows.json").read_bytes())["tableClimbs"]
        gold = json.loads((ROOT/"scripts/qualification/gold/cabo-espinhaco-two-pitch-12-v1.json").read_bytes())
        label = gold["sourceNumber"]
        specimens = {}
        for frame in gold["plates"]:
            slot = frame["slot"]
            original = source/f"main-{slot}.jpg"
            raw = original.read_bytes()
            checksum = sha256(raw).hexdigest()
            self.assertEqual(checksum,frame["originalSha256"])
            cap = json.loads((source/f"reading-{slot}.json").read_bytes())
            single = {l["label"] for r in rows if r.get("table") and all(t["fields"]["Type"].strip().casefold()=="single"
                      for t in r["table"]) for l in r["legends"] if l["slot"]==slot}
            reading = inspect_original(raw,checksum,cap,type_specimens=specimens,single_pitch_labels=single)
            reading.update(originalSha256=checksum,title="Archived topo")
            lines = [l for l in reading["lines"] if l["label"]==label]
            self.assertEqual(len(lines),1,f"gallery {slot} has no unique two-pitch trace")
            [line] = lines
            self.assertEqual(line["gradeWitnesses"],[word["printedGrade"] for word in frame["gradeOnStroke"]])
            self.assertEqual(line["printedPitchGrades"],gold["printedTableAndCaptionGrades"])
            negatives = [*frame["excludedBranchPoints"],frame["nearbyDifferentStation"]]
            for segment,key in zip(line["pitchSegments"],("lowerPitchFromFoot","upperPitchFromIntermediateStation"),strict=True):
                measured = dense_line(np.array(segment)*frame["pixels"])
                expected = dense_line(frame[key])
                observed = cKDTree(measured)
                peak = max(observed.query(expected)[0].max(),cKDTree(expected).query(measured)[0].max())
                self.assertLessEqual(peak*1000/frame["pixels"][0],gold["toleranceAtWidth1000"])
                self.assertTrue(np.all(observed.query(negatives)[0]>=.70*cKDTree(expected).query(negatives)[0]))
            photo = {"id":"photo","version_id":"edition","sha256":checksum,"image_blob":checksum,"number":slot}
            ref = {"slot":slot,"quote":frame["captions"][0]["quote"],"citation":frame["captions"][0]["citation"],
                   "label":label,"grade":", ".join(gold["printedTableAndCaptionGrades"])}
            plate = {"reading":reading}
            with Image.open(original) as image:
                cite,fields = visual_fields(photo,plate,ref,reliable_marks(plate,label),np.asarray(image.convert("RGB")))
            self.assertIn("topo_line",fields)
            self.assertEqual(cite["locator"]["originalInkCoverage"],1.)
