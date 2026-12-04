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

from solid_web_lines import dense_path
import test_website_repeated_boulders as boulder_tests
from website_entry_inventory import inventory_rows, record_traces
from website_photo_sources import matched_views, visual_fields
from website_repeated_boulders import recover_repeated_boulders


class InteriorBoulderTransferTests(unittest.TestCase):
    def test_two_arbitrary_numbers_and_their_own_foreign_branch(self):
        cv2.setNumThreads(1)
        width,height = 540,560
        ink = (15,44,218)
        sources = [{"language":language,"sourceUrl":f"https://publisher.test/{language}/ridge","sourceSha256":ch*64}
                   for language,ch in (("en","a"),("pt","b"))]
        caption = "52\tOther 6C\n64\tRib 7B+"
        rows = []
        for label,name,grade in (("52","Other","6C"),("64","Rib","7B+")):
            fields = {"Type":"Boulder","Grade":grade,"#":label,"Route Name":name,"Sub Sector":"Pillar"}
            rows.append({"place":"Pillar","label":label,"name":name,
                         "table":[{"fields":fields,"citation":cite,"publisherRecord":{"sourceRowId":label}}
                                  for cite in sources],
                         "legends":[{"label":label,"name":name,"grade":grade,"slot":slot,"slug":f"{slot}.jpg",
                                     "citation":cite,"quote":f"{label}\t{name} {grade}"}
                                    for slot in (1,2) for cite in sources]})
        plates,originals = {},{}
        for slot,shift in ((1,0),(2,40)):
            rgb = originals[slot] = np.full((height,width,3),93,np.uint8)
            foot,lower,upper,tip = (289,505),(245,394),(201,244-shift),(177,104-shift//2)
            branch,other = (231,347-shift//2),(354,222)
            for path in ([foot,lower,branch,upper,tip],
                         [branch,(312,265),other,(383,170)],[(187,486),(348,413)]):
                cv2.polylines(rgb,[np.asarray(path)],False,ink,6)
            marks = []
            for label,(x,y) in (("64",lower),("64",upper),("52",foot),("52",other)):
                cv2.circle(rgb,(x,y),13,ink,-1)
                cv2.putText(rgb,label,(x-10,y+5),cv2.FONT_HERSHEY_DUPLEX,.46,(250,250,250),1)
                marks.append({"label":label,"colour":"blue","x":x/width,"y":y/height,"radiusPixels":13,
                              "ocr":label,"glyph":label,"ocrConfidence":98,"glyphScore":.95})
            x,y = 191,152-shift//2
            cv2.putText(rgb,"7B+",(x,y),cv2.FONT_HERSHEY_DUPLEX,.52,(250,250,250),1)
            digest = sha256(rgb.tobytes()).hexdigest()
            reading = {"pixels":[width,height],"originalSha256":digest,"marks":marks,"lines":[],"held":[],
                       "printing":[{"recognized":True,"text":"7B+","box":[x/width,(y-12)/height,(x+34)/width,y/height]}]}
            plates[slot] = {"gallery":{"caption":caption,"slug":f"{slot}.jpg"},"reading":reading,
                            "original":{"original":digest,"image":digest}}
        self.assertEqual(recover_repeated_boulders(rows,plates,originals.__getitem__),[1,2])
        for slot,plate in plates.items():
            lines = [line for line in plate["reading"]["lines"] if line["label"]=="64"]
            self.assertEqual(len(lines),1)
            path, = lines
            proof = path["repeatedBoulderProof"]
            self.assertEqual(proof["sharedFoot"]["number"],"52")
            self.assertEqual(len(proof["crossings"]),1)
            self.assertEqual(proof["otherOriginal"]["slot"],3-slot)
            actual = dense_path(np.asarray(path["points"])*[width,height])
            self.assertGreater(cKDTree(actual).query([[383,170],[187,486],[348,413]])[0].min(),55)


@unittest.skipUnless(os.environ.get("ROCKINGEST_INTERIOR_BOULDER_SOURCE"), "requires original and retained reading fixtures")
class InteriorBoulderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cv2.setNumThreads(1)
        source = Path(os.environ["ROCKINGEST_INTERIOR_BOULDER_SOURCE"]).resolve()
        cls.reference = json.loads((boulder_tests.ROOT/"scripts/qualification/gold/cabo-moedinhas-interior-number-3-v1.json").read_bytes())
        cls.rows = json.loads((source/"rock-audit/sector-rows.json").read_bytes())
        metadata = json.loads((source/"rock-audit/base-readings.json").read_bytes())
        cls.plates,cls.originals,cls.raw = {},{},{}
        for frame in cls.reference["plates"]:
            slot = frame["slot"]
            path = source/f"rock-audit/{slot}.jpg"
            raw = cls.raw[slot] = path.read_bytes()
            checksum = sha256(raw).hexdigest()
            reading = json.loads((source/f"moedinhas-left-face-reference/candidate-reading-{slot}.json").read_bytes())
            if checksum != frame["originalSha256"] or reading["originalSha256"] != checksum:
                raise ValueError(f"Original binding changed for {slot}")
            cls.plates[slot] = {"gallery":metadata[str(slot)],"reading":reading,
                                "original":{"original":checksum,"image":checksum}}
            with Image.open(path) as image:
                cls.originals[slot] = np.asarray(image.convert("RGB"))
        cls.label,cls.place = cls.reference["sourceNumber"],cls.reference["subsector"]
        cls.entry = next(row for row in cls.rows["tableClimbs"] if (row["place"],row["label"])==(cls.place,cls.label))

    def test_explicit_shared_foot_both_paths_third_view_and_ordinary_cleanup(self):
        plates = deepcopy(self.plates)
        self.assertEqual(recover_repeated_boulders(self.rows["tableClimbs"],plates,self.originals.__getitem__),[9,10])
        for slot in (9,10):
            self.assertIn(self.label,{line["label"] for line in plates[slot]["reading"]["lines"]})
        first = deepcopy(plates)
        self.assertEqual(recover_repeated_boulders(self.rows["tableClimbs"],plates,self.originals.__getitem__),[])
        self.assertEqual(plates,first)
        for slot,plate in plates.items():
            self.assertEqual([line for line in plate["reading"]["lines"] if line["label"]!=self.label],
                             self.plates[slot]["reading"]["lines"])
        primary = plates[9]["gallery"]["sourceUrl"]
        views = matched_views(self.entry,plates,primary,{"en","pt"})
        self.assertEqual([slot for slot,_,_ in views],[9,10])
        bindings = {}
        for slot,ref,marks in views:
            frame = next(p for p in self.reference["plates"] if p["slot"]==slot)
            photo = {"id":"photo","version_id":"edition","number":slot+10,"sha256":frame["originalSha256"],
                     "image_blob":frame["originalSha256"]}
            cite,values = visual_fields(photo,plates[slot],ref,marks,self.originals[slot])
            self.assertIn("topo_line",values)
            proof = cite["locator"]["repeatedBoulderProof"]
            self.assertEqual(proof["sharedFoot"]["number"],frame["lowerSharedTerminal"]["label"])
            self.assertEqual(proof["photographedGrade"]["grade"],frame["ownUpperPrintedGrade"]["text"])
            self.assertEqual(len(proof["crossings"]),1)
            self.assertEqual([item["visibility"] for item in proof["galleryCoverage"]],["drawn","drawn","absent"])
            geometry = bindings[(self.label,slot,self.label)] = values["topo_line"]["geometry"]
            target = dense_path(np.asarray(frame["path"]))
            actual = dense_path(np.array([[p["x"],p["y"]] for p in geometry["points"]])*frame["pixels"])
            factor,tolerance = 1000/frame["pixels"][0],self.reference["toleranceAtWidth1000"]
            self.assertLess(cKDTree(actual).query(target)[0].max()*factor,tolerance)
            self.assertLess(cKDTree(target).query(actual)[0].max()*factor,tolerance)
            self.assertGreater(cKDTree(actual).query(frame["excludedTerminalsAndDiscs"])[0].min()*factor,tolerance)
            np.testing.assert_array_less(np.linalg.norm((actual[[0,-1]]-target[[0,-1]])*factor,axis=1),tolerance)
            box = np.asarray(proof["photographedGrade"]["box"]).reshape(2,2)*frame["pixels"]
            self.assertTrue(np.all(box[0]<=frame["ownUpperPrintedGrade"]["centre"]))
            self.assertTrue(np.all(box[1]>=frame["ownUpperPrintedGrade"]["centre"]))
            self.assertFalse(np.all((box[0]<=frame["decimalNeighbourGradeCentre"]) &
                                    (box[1]>=frame["decimalNeighbourGradeCentre"])))
            boulder_tests.OriginalRepeatedBoulderTests.check_cleanup(self,self.raw[slot],self.plates[slot],plates[slot],self.label)
            wrong = deepcopy(plates[slot])
            line = next(line for line in wrong["reading"]["lines"] if line["label"]==self.label)
            line["repeatedBoulderProof"]["otherOriginal"]["sharedFootIdentity"][1]="foreign-row"
            self.assertEqual(set(visual_fields(photo,wrong,ref,marks,self.originals[slot])[1]),{"rock_photo"})
        inventory = [row for row in inventory_rows(self.rows,primary)
                     if (row["place"],row["number"])==(self.place,self.label)]
        subjects = {(self.place,self.label,self.entry["name"]):self.label}
        with (patch("website_entry_inventory.source_appearances.absent",return_value="absence") as absent,
              patch("website_entry_inventory.source_appearances.trace",return_value="trace") as trace):
            record_traces(None,"edition",inventory,plates,bindings,subjects)
        self.assertEqual([v["trace"] for v in inventory[0]["appearances"]],["verified","verified","absent"])
        self.assertEqual((trace.call_count,absent.call_count),(2,1))

    @unittest.skipUnless(os.environ.get("ROCKINGEST_ASSEMBLY_TEST_BUNDLE"),"requires the pinned assembler")
    def test_signed_assembler_receives_two_staged_drawings_and_cited_grade(self):
        plates = deepcopy(self.plates)
        recover_repeated_boulders(self.rows["tableClimbs"],plates,self.originals.__getitem__)
        result,photos = boulder_tests.OwnerRepeatedBoulderTests.project(
            self,self.entry,plates,self.originals,plates[9]["gallery"]["sourceUrl"])
        record = result["records"][0]["fields"]
        self.assertEqual(record["printedLabel"],self.label)
        self.assertEqual(record["name"],self.reference["name"])
        self.assertEqual(record["grade"]["value"],self.reference["grade"])
        self.assertEqual([(g["kind"],g["text"]) for g in record["information"]["gradeReadings"]],
                         [("TABLE",self.reference["grade"]),("PHOTO_CAPTION",self.reference["grade"])])
        self.assertEqual(len(photos),2)
        self.assertEqual(record["climb"]["drawings"],[p["drawing"] for p in photos])
        self.assertNotIn("line",result["missing"])

    def test_refuses_unmeasured_third_view_wrong_ink_conflicting_grade_and_foot(self):
        def conflicting_grade(plates):
            reading = plates[9]["reading"]
            grade = next(word for word in reading["printing"] if word.get("recognized") and word["text"]==self.reference["grade"]
                         and word["box"][1]<.41)
            reading["printing"].append({**grade,"text":"7C+"})

        def decimal(plates):
            marks = [mark for mark in plates[9]["reading"]["marks"] if mark["label"]==self.label]
            min(marks,key=lambda mark:mark["y"])["glyph"]=self.label+".1"

        for role in ("census","missing","grade","decimal","crossing","foot"):
            plates = deepcopy(self.plates)
            originals = dict(self.originals)
            rows = deepcopy(self.rows["tableClimbs"])
            with self.subTest(role=role):
                if role=="census":
                    plates[11]["reading"]["visibleRoster"]["originalSha256"]="f"*64
                elif role=="missing":
                    del plates[11]
                elif role=="grade":
                    conflicting_grade(plates)
                elif role=="decimal":
                    decimal(plates)
                elif role=="crossing":
                    frame = self.reference["plates"][0]
                    rgb = originals[9] = originals[9].copy()
                    x,y = frame["lowerCrossingOfOtherRoute"]
                    rgb[y-13:y+14,x-13:x+14]=rgb[y+23,x-23]
                else:
                    partner_label = self.reference["plates"][0]["lowerSharedTerminal"]["label"]
                    partner = next(row for row in rows if (row["place"],row["label"])==(self.place,partner_label))
                    partner["legends"] = [ref for ref in partner["legends"] if ref["slot"]!=9]
                recover_repeated_boulders(rows,plates,originals.__getitem__)
                for slot in (9,10):
                    reading = plates[slot]["reading"]
                    self.assertNotIn(self.label,{line["label"] for line in reading["lines"]})
                    self.assertTrue(any(hold["label"]==self.label and hold["code"].startswith("repeated_boulder_")
                                        and hold["originalSha256"]==reading["originalSha256"]
                                        for hold in reading["sourceHolds"]))
