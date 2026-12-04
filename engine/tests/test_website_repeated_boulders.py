from collections import Counter
from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch
from uuid import uuid4

import cv2
import numpy as np
from PIL import Image
from scipy.spatial import cKDTree

from read_website_photos import inspect_original
from solid_web_lines import dense_path
from website_boulder_exits import recover_common_exits
from website_entry_inventory import inventory_rows, record_traces
from website_photo_sources import matched_views, visual_fields
from website_plate_evidence import refine_plates
from website_repeated_boulders import between_numbers, independent_view, recover_repeated_boulders


PRIMARY = "https://publisher.test/en/rock"
ROOT = Path(__file__).resolve().parents[2]


def specimens(mode=None, *, label="64", grade="Proj."):
    width,height = 515,555
    paint = (15,44,218)
    background = (92,92,92)
    sources = [{"language":lang,"sourceUrl":f"https://publisher.test/{lang}/rock","sourceSha256":ch*64}
               for lang,ch in (("en","a"),("pt","b"))]
    fields = {"Type":"Boulder","Grade":grade,"#":label,"Route Name":"?","Sub Sector":"Pillar"}
    publisher = {"collection":"routes","sourceRowId":"boulder-row","sourceSectorId":"source-sector"}
    entry = {"place":"Pillar","label":label,"name":None,
             "table":[{"fields":dict(fields),"citation":c,"publisherRecord":publisher} for c in sources],"legends":[]}
    plates,originals = {},{}
    for slot,shift in ((1,0),(2,54)):
        upper_shift = 0 if slot==1 or mode=="translated_copy" else 35
        upper = (167-upper_shift,234-upper_shift)
        rgb = np.full((height,width,3),92,np.uint8)
        branches = [
            [(180,474),(180,430),(195,386),(224,340),(230,306)],
            [(230,306),(185-upper_shift,258-upper_shift//2),upper,(144-upper_shift,191-upper_shift),
             (124-upper_shift,113-upper_shift)],
            [(230,306),(277,263),(301,207)],
        ]
        if mode=="foot_interior":
            branches.append([(180,474),(176,522)])
        if mode=="competing_exit":
            branches.append([(147-upper_shift,196-upper_shift),(196-upper_shift,151-upper_shift),
                             (216-upper_shift,101-upper_shift)])
        for branch in branches:
            cv2.polylines(rgb,[np.asarray(branch)+[shift,0]],False,paint,6)
        if mode=="disconnected":
            cv2.rectangle(rgb,(174+shift,397),(211+shift,419),background,-1)
        marks = []
        for x,y in [(180+shift,474),(upper[0]+shift,upper[1])]:
            if mode=="only_one" and marks:
                continue
            cv2.circle(rgb,(x,y),13,paint,-1)
            cv2.putText(rgb,label,(x-10,y+5),cv2.FONT_HERSHEY_DUPLEX,.46,(250,250,250),1)
            marks.append({"label":label,"colour":"blue","x":x/width,"y":y/height,"radiusPixels":13,
                          "ocr":label,"glyph":label,"ocrConfidence":98,"glyphScore":.95})
        print_text = "7B" if mode=="wrong_word" else grade
        gx,gy = 185+shift,443
        cv2.putText(rgb,print_text,(gx,gy),cv2.FONT_HERSHEY_DUPLEX,.5,(250,250,250),1)
        box = (np.array([gx,gy-11,gx+31,gy+1])/[width,height,width,height]).tolist()
        words = [{"text":print_text,"recognized":True,"box":box}]
        slug = f"plate-{slot}.jpg"
        caption = f"{label}\t?\t{grade}"
        entry["legends"].extend({"label":label,"name":None,"grade":grade,"slot":slot,"slug":slug,
                                 "citation":source,"quote":caption} for source in sources)
        checksum = ("c" if slot==1 or mode=="same_original" else "d")*64
        incumbent = {"label":"81","colour":"blue","points":[[.09,.75],[.08,.45]],"recipe":"already-verified"}
        reading = {"pixels":[width,height],"title":"Pillar view","originalSha256":checksum,"marks":marks,"printing":words,
                   "lines":[incumbent],"held":[],"caption":caption}
        plates[slot] = {"gallery":{"caption":caption,"slug":slug},"reading":reading}
        originals[slot] = rgb
    return originals,plates,entry


class RepeatedBoulderRulesTests(unittest.TestCase):
    def setUp(self):
        cv2.setNumThreads(1)

    def test_two_independent_project_or_numeric_views_install_only_the_boulder_drawing(self):
        for grade in ("Proj.","7B"):
            with self.subTest(grade=grade):
                originals,plates,entry = specimens(grade=grade)
                self.assertEqual(recover_repeated_boulders([entry],plates,originals.__getitem__),[1,2])
                self.assertEqual(recover_repeated_boulders([entry],plates,originals.__getitem__),[])
                views = matched_views(entry,plates,PRIMARY,{"en","pt"})
                self.assertEqual([slot for slot,_,_ in views],[1,2])
                for slot,ref,marks in views:
                    reading = plates[slot]["reading"]
                    incumbent,new = reading["lines"]
                    self.assertEqual(incumbent["recipe"],"already-verified")
                    photo = {"id":"photo","version_id":"edition","number":slot+10,"sha256":reading["originalSha256"],
                             "image_blob":reading["originalSha256"]}
                    cite,values = visual_fields(photo,plates[slot],ref,marks,originals[slot])
                    self.assertEqual(set(values),{"rock_photo","topo_line"})
                    proof = cite["locator"]["repeatedBoulderProof"]
                    self.assertEqual(proof["number"],entry["label"])
                    self.assertEqual(proof["photographedGrade"]["grade"],grade)
                    self.assertEqual(len(proof["tableCitations"]),2)
                    self.assertEqual(proof["otherOriginal"]["slot"],3-slot)
                    self.assertLess(proof["finish"][0],proof["foot"][0])
                    wrong_citation = {**ref,"citation":{**ref["citation"],"sourceSha256":"e"*64}}
                    self.assertEqual(set(visual_fields(photo,plates[slot],wrong_citation,marks,originals[slot])[1]),{"rock_photo"})
                    new["points"] = new["points"][1:]
                    self.assertEqual(set(visual_fields(photo,plates[slot],ref,marks,originals[slot])[1]),{"rock_photo"})

    def test_rejects_unproven_lower_terminal_alternate_exit_and_one_or_duplicate_view(self):
        expected = {"foot_interior":"lower_number_is_not_a_foot","disconnected":"disconnected_number_anchors",
                    "competing_exit":"upper_competing_exits","wrong_word":"foot_printing_unverified",
                    "same_original":"independent_original_unverified","translated_copy":"independent_original_unverified",
                    "only_one":None}
        for mode,reason in expected.items():
            with self.subTest(mode=mode):
                originals,plates,entry = specimens(mode)
                self.assertEqual(recover_repeated_boulders([entry],plates,originals.__getitem__),[1,2] if reason else [])
                for plate in plates.values():
                    reading = plate["reading"]
                    self.assertEqual([v["label"] for v in reading["lines"]],["81"])
                    if reason:
                        hold, = [v for v in reading["sourceHolds"] if v["code"]=="repeated_boulder_"+reason]
                        self.assertEqual(hold["originalSha256"],reading["originalSha256"])
                        self.assertEqual(len(hold["numberCentres"]),2)

    def test_no_decimal_guesses_and_no_promotion_from_unrelated_or_conflicting_publisher_rows(self):
        for mode in ("decimal","row_collision","caption_conflict","tentative_grade"):
            with self.subTest(mode=mode):
                originals,plates,entry = specimens(label="64.1" if mode=="decimal" else "64",
                                                    grade="Proj. (7A?)" if mode=="tentative_grade" else "Proj.")
                entries = [entry]
                if mode=="row_collision":
                    competing = deepcopy(entry)
                    for row in competing["table"]:
                        row["publisherRecord"]["sourceRowId"] = "other-row"
                    entries.append(competing)
                if mode=="caption_conflict":
                    entry["legends"][1]["grade"] = "7B"
                recover_repeated_boulders(entries,plates,originals.__getitem__)
                self.assertTrue(all([v["label"] for v in p["reading"]["lines"]]==["81"] for p in plates.values()))

    def test_anchors_do_not_choose_a_shorter_limb_when_both_reconnect(self):
        foot,branch,left,right,upper = (40,120),(40,100),(25,75),(54,77),(40,52)
        edges = {i:[a,b] for i,(a,b) in enumerate([(foot,branch),(branch,left),(left,upper),
                                                     (branch,right),(right,upper)])}
        neighbours = {point:[i for i,path in edges.items() if point in path]
                      for point in (foot,branch,left,right,upper)}
        self.assertEqual(between_numbers(edges,neighbours,foot,upper,10),(None,"competing_paths_between_numbers"))

    def test_rotated_copy_does_not_provide_independent_crossing_evidence(self):
        first = {"originalSha256":"a"*64,"pixels":[500,500],"crossings":[],
                 "numerals":[{"x":.3,"y":.8,"radiusPixels":10},{"x":.4,"y":.4,"radiusPixels":10}]}
        rotated = {"originalSha256":"b"*64,"pixels":[600,600],"crossings":[],
                   "numerals":[{"x":.6,"y":.6,"radiusPixels":12},{"x":.2,"y":.5,"radiusPixels":12}]}
        self.assertFalse(independent_view(first,rotated))

    def test_partial_project_annotation_requires_two_agreeing_original_reads(self):
        from website_plate_evidence import project_annotation
        image = np.zeros((100,200,3),np.uint8)
        word = {"text":"Pro.","recognized":False,"box":[.25,.25,.5,.4]}
        caption = [{"grade":"Proj."}]
        bounds = np.array([2,2,52,17])
        for texts in (("Proj.","Pro."),("Proj.","Proj."),("Proj.",None)):
            with self.subTest(texts=texts), patch("website_plate_evidence.type_read",
                    side_effect=[(text,bounds) if text else None for text in texts]):
                resolved = project_annotation(image,word,15,caption)
            if texts[0]==texts[1]:
                self.assertEqual((resolved["text"],resolved["box"],resolved["sourceOcr"]),("Proj.",word["box"],"Pro."))
            else:
                self.assertIsNone(resolved)


@unittest.skipUnless(os.environ.get("ROCKINGEST_ASSEMBLY_TEST_BUNDLE"),"requires the pinned assembler")
class OwnerRepeatedBoulderTests(unittest.TestCase):
    def test_ordinary_staged_photographs_and_project_reading_project_identically_on_replay(self):
        cv2.setNumThreads(1)
        originals,plates,entry = specimens()
        self.assertEqual(recover_repeated_boulders([entry],plates,originals.__getitem__),[1,2])
        result,photos = self.project(entry,plates,originals,PRIMARY)
        record = result["records"][0]["fields"]
        self.assertEqual(record["printedLabel"],entry["label"])
        self.assertEqual(record["name"],"")
        self.assertEqual(record["grade"],{"system":"UNSPECIFIED","value":"Proj."})
        self.assertEqual(record["climb"]["omissions"],[])
        self.assertEqual(record["climb"]["drawings"],[p["drawing"] for p in photos])
        self.assertEqual([(g["kind"],g["text"]) for g in record["information"]["gradeReadings"]],
                         [("TABLE","Proj."),("PHOTO_CAPTION","Proj.")])
        self.assertIn("name",result["missing"])
        self.assertNotIn("line",result["missing"])

    def project(self,entry,plates,originals,primary):
        from rockingest_engine import climb_assembly
        from foreground_website_rows import fields_for, printed_grade_fields

        grade = entry["table"][0]["fields"]["Grade"]
        source,edition,subject,rock,sector = [str(uuid4()) for _ in range(5)]
        approved,photos = [],[]
        citation = {"sourceDocumentId":edition,"pageId":str(uuid4()),"pageNumber":1,
                    "sourceText":"Boulder above the beach","imageUrl":None,"locator":{},"evidenceSha256":"a"*64}

        def append(target,kind,field,value,cite):
            fact = {"sourceSubjectId":target,"subjectKind":kind,"observationId":str(uuid4()),"revisionId":str(uuid4()),
                    "revision":1,"previousRevisionId":None,"sourceVersionId":edition,"operation":"upsert","field":field,
                    "value":value,"retractionReason":None,"visibility":"PUBLIC","uncertain":False,"verificationNote":None,
                    "derivation":{"origin":"SOURCE","recipe":"original-numbered-ink","inputs":[],"scannerDerived":False},
                    "citation":cite,"approval":{"kind":"fact_decision"}}
            approved.append({"sequence":len(approved)+1,"receivedAt":"2026-11-14T00:00:00Z","fact":fact})

        append(rock,"boulder","name","Pillar",citation)
        append(sector,"sector","name","Coast",citation)
        for child,kind,parent in ((subject,"problem",rock),(rock,"boulder",sector)):
            append(child,kind,"subject_relation",{"schemaVersion":1,"contract":"source.subject-relation.v1",
                   "relation":"parent","targetSourceSubjectId":parent},citation)
        append(subject,"problem","source_label",entry["label"],citation)
        if entry["name"]:
            append(subject,"problem","name",entry["name"],citation)
        append(subject,"problem","location_description","Pillar above the beach",citation)
        append(subject,"problem","grade",grade,{**citation,"sourceText":grade})
        for provenance in ("TABLE","PHOTO_CAPTION"):
            for name,value in printed_grade_fields(grade,provenance).items():
                append(subject,"problem",name,value,{**citation,"sourceText":grade})
        for slot,ref,marks in matched_views(entry,plates,primary,{"en","pt"}):
            photo,checksum = str(uuid4()),plates[slot]["reading"]["originalSha256"]
            cite,values = visual_fields({"id":photo,"version_id":edition,"number":slot+10,
                                        "sha256":checksum,"image_blob":checksum},plates[slot],ref,marks,originals[slot])
            entity = {"key":subject,"kind":"problem","name":""}
            with patch("foreground_website_rows.persist") as persist:
                fields_for(None,{"id":edition},"media",entity,subject,cite,values,Counter(),placement=checksum)
            for call in persist.call_args_list:
                fact = call.args[3]
                append(subject,"problem",fact["field"],fact["value"],fact["citation"])
            proof = cite["locator"].get("repeatedBoulderProof") or {}
            if proof.get("sharedFoot"):
                optical = proof["photographedGrade"]
                append(subject,"problem","source_photo_grade",optical["grade"],
                       {**cite,"sourceText":optical["grade"],"locator":{**cite["locator"],"gradeBox":optical["box"]}})
            photos.append({"subjectId":subject,"media":{"id":photo,"assetId":photo,"kind":"PHOTO",
                "status":"READY","provider":"CATALOG","sha256":checksum,"byteSize":100,"mimeType":"image/jpeg",
                "revision":1,"problemIds":[]},"drawing":{"photoId":photo,"photoSha256":checksum,
                "points":values["topo_line"]["geometry"]["points"]}})
        data = {"sourceId":source,"rows":approved,"climbSubjectId":subject,
                "snapshot":{"sourceId":source,"aliases":[],"records":[],"boundaryRecords":[],"heads":[],"imports":[]},
                "settledSubjectIds":[subject,rock,sector],"pendingMediaSubjects":[],"photos":photos}
        with patch.object(climb_assembly,"BUNDLE",Path(os.environ["ROCKINGEST_ASSEMBLY_TEST_BUNDLE"])):
            result = climb_assembly.compiler("assembleClimb",data)
            self.assertEqual(climb_assembly.compiler("assembleClimb",deepcopy(data)),result)
        return result,photos


@unittest.skipUnless(os.environ.get("ROCKINGEST_REPEATED_BOULDER_SOURCE"),"requires frozen photographs and their roster")
class OriginalRepeatedBoulderTests(unittest.TestCase):
    def test_both_original_paths_and_absence_through_normal_staging(self):
        source = Path(os.environ["ROCKINGEST_REPEATED_BOULDER_SOURCE"]).resolve()
        reference = json.loads((ROOT/"scripts/qualification/gold/cabo-moedinhas-repeated-number-2-v1.json").read_bytes())
        cv2.setNumThreads(1)
        with patch("numbered_photo_lines.Path",return_value=source/"receiver-fonts"):
            from numbered_photo_lines import glyphs
            glyphs.cache_clear()
            self.addCleanup(glyphs.cache_clear)
            self.assertTrue(glyphs())
        rows = json.loads((source/"sector-rows.json").read_bytes())
        metadata = json.loads((source/"base-readings.json").read_bytes())
        plates,originals,original_bytes = {},{},{}
        for frame in reference["plates"]:
            slot = frame["slot"]
            path = source/f"{slot}.jpg"
            raw = original_bytes[slot] = path.read_bytes()
            checksum = sha256(raw).hexdigest()
            self.assertEqual(checksum,frame["originalSha256"])
            gallery = metadata[str(slot)]
            reading = inspect_original(raw,checksum,gallery)
            reading.update({k:gallery[k] for k in ("title","caption","slug","originalSha256")})
            reading["sourceHolds"] = list(reading["held"])
            plates[slot] = {"gallery":gallery,"reading":reading,"original":{"image":checksum,"original":checksum}}
            with Image.open(path) as image:
                originals[slot] = np.asarray(image.convert("RGB"))
        refine_plates(plates,originals.__getitem__)
        self.assertTrue(all(w["recognized"] or w.get("cleanupGrade") for w in plates[9]["reading"]["printing"]))
        recover_common_exits(rows["tableClimbs"],plates,originals.__getitem__)
        before = deepcopy(plates)
        number,place = reference["sourceNumber"],reference["subsector"]
        self.assertTrue(all(number not in {v["label"] for v in p["reading"]["lines"]} for p in before.values()))
        self.assertEqual(recover_repeated_boulders(rows["tableClimbs"],plates,originals.__getitem__),[9,10])
        first = deepcopy(plates)
        recover_repeated_boulders(rows["tableClimbs"],plates,originals.__getitem__)
        self.assertEqual(plates,first)
        entry = next(r for r in rows["tableClimbs"] if r["place"]==place and r["label"]==number)
        primary = plates[9]["gallery"]["sourceUrl"]
        self.assertIsNone(entry["name"])
        views = matched_views(entry,plates,primary,{"en","pt"})
        self.assertEqual([slot for slot,_,_ in views],[9,10])
        bindings = {}
        for slot,ref,marks in views:
            frame = next(p for p in reference["plates"] if p["slot"]==slot)
            checksum = frame["originalSha256"]
            photo = {"id":"photo","version_id":"edition","number":slot+10,"sha256":checksum,"image_blob":checksum}
            cite,values = visual_fields(photo,plates[slot],ref,marks,originals[slot])
            proof = cite["locator"]["repeatedBoulderProof"]
            self.assertEqual(len(proof["crossings"]),int(slot==9))
            self.assertEqual(proof["photographedGrade"]["grade"],reference["grade"])
            self.assertEqual(len(proof["numerals"]),2)
            points = bindings[(number,slot,number)] = values["topo_line"]["geometry"]
            target = dense_path(np.asarray(frame["path"]))
            actual = dense_path(np.array([[p["x"],p["y"]] for p in points["points"]])*frame["pixels"])
            factor,tolerance = 1000/frame["pixels"][0],reference["toleranceAtWidth1000"]
            self.assertLess(cKDTree(actual).query(target)[0].max()*factor,tolerance)
            self.assertLess(cKDTree(target).query(actual)[0].max()*factor,tolerance)
            self.assertGreater(cKDTree(actual).query(frame["excludedPoints"])[0].min()*factor,tolerance)
            np.testing.assert_array_less(np.linalg.norm((actual[[0,-1]]-target[[0,-1]])*factor,axis=1),tolerance)
        # Fresh OCR and refinement must also stage the independently supported shared-foot line.
        interior_reference = json.loads((ROOT/"scripts/qualification/gold/cabo-moedinhas-interior-number-3-v1.json").read_bytes())
        interior_number = interior_reference["sourceNumber"]
        interior_entry = next(r for r in rows["tableClimbs"] if r["place"]==place and r["label"]==interior_number)
        interior_views = matched_views(interior_entry,plates,primary,{"en","pt"})
        self.assertEqual([slot for slot,_,_ in interior_views],[9,10])
        for slot,ref,marks in interior_views:
            checksum = plates[slot]["reading"]["originalSha256"]
            photo = {"id":"photo","version_id":"edition","number":slot+10,"sha256":checksum,"image_blob":checksum}
            cite,values = visual_fields(photo,plates[slot],ref,marks,originals[slot])
            self.assertEqual(cite["locator"]["repeatedBoulderProof"]["photographedGrade"]["grade"],interior_reference["grade"])
            bindings[(interior_number,slot,interior_number)] = values["topo_line"]["geometry"]
        for slot,plate in plates.items():
            self.assertEqual([v for v in plate["reading"]["lines"] if v["label"] not in (number,interior_number)],
                             before[slot]["reading"]["lines"])
        inventory = [r for r in inventory_rows(rows,primary) if r["place"]==place and r["number"] in (number,interior_number)]
        subjects = {(r["place"],r["number"],r["name"]):r["number"] for r in inventory}
        with (patch("website_entry_inventory.source_appearances.absent",return_value="absence") as absent,
              patch("website_entry_inventory.source_appearances.trace",return_value="trace") as trace):
            record_traces(None,"edition",inventory,plates,bindings,subjects)
        self.assertEqual((trace.call_count,absent.call_count),(4,2))
        for label in (number,interior_number):
            measured = next(r["appearances"] for r in inventory if r["number"]==label)
            self.assertEqual([v["trace"] for v in measured],["verified","verified","absent"])
        for slot in (9,10):
            self.check_cleanup(original_bytes[slot],before[slot],plates[slot],number)

    def check_cleanup(self, raw, before, after, label):
        from website_clean_photo import clean
        from website_printed_grades import registered_grades

        def run(plate):
            grades = registered_grades(raw,plate)
            lines = [{"label":line["label"],"points":[{"x":x,"y":y} for x,y in line["points"]]}
                     for line in plate["reading"]["lines"] if line["label"] in grades]
            with (patch("website_clean_photo.blobs.read",return_value=raw),
                  patch("website_clean_photo.blobs.put",side_effect=lambda data:sha256(data).hexdigest())):
                return clean({"image_blob":plate["reading"]["originalSha256"]},{"lines":lines},plate,grades)

        incumbent,_,_ = run(before)
        result,verdict,residual = run(after)
        self.assertEqual(verdict["outcome"],"CLEANED")
        self.assertIn(label,residual)
        self.assertLess(residual[label],.16)
        self.assertEqual(result["imageSha256"],incumbent["imageSha256"])


if __name__=="__main__":
    unittest.main()
