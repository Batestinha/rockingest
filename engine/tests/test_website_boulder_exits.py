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


ORIGINAL = "d"*64
PRIMARY = "https://publisher.test/en/rock"
PAINT = (8,185,40)


def fixture(mode=None):
    width,height = 515,555
    paint = PAINT
    rgb = np.full((height,width,3),92,np.uint8)
    join = (258,202)
    branches = [[(152,487),(165,440),(178,396),(193,348),(227,283),join],
                [(392,475),(379,426),(354,389),(327,349),(292,289),join],
                [join,(262,162),(251,105),(248,70)]]
    if mode=="competing":
        branches.append([(262,162),(306,130),(333,70)])
    if mode=="crossing":
        branches.append([(149,145),(251,105),(381,78)])
    for path in branches:
        cv2.polylines(rgb,[np.array(path)],False,paint,6)
    if mode=="disconnected":
        cv2.rectangle(rgb,(182,295),(235,325),(92,92,92),-1)
    marks, words = [],[]
    rows = (("42","Pillar start","6C+",(193,348),(163,428)),
            ("74",None,"7B",(327,349),(364,414)))
    sources = [{"language":lang,"sourceUrl":f"https://publisher.test/{lang}/rock","sourceSha256":ch*64}
               for lang,ch in (("en","a"),("pt","b"))]
    entries,captions = [],[]
    for number,name,grade,(x,y),(gx,gy) in rows:
        cv2.circle(rgb,(x,y),13,paint,-1)
        cv2.putText(rgb,number,(x-10,y+5),cv2.FONT_HERSHEY_DUPLEX,.46,(250,250,250),1)
        if not (mode=="caption_only" and name is None):
            marks.append({"label":number,"colour":"green","x":x/width,"y":y/height,"radiusPixels":13,
                          "ocr":number,"glyph":number,"ocrConfidence":98,"glyphScore":.95})
        if name is None and mode=="wrong_word":
            gx -= 92
        cv2.putText(rgb,grade,(gx-16,gy),cv2.FONT_HERSHEY_DUPLEX,.50,(250,250,250),1)
        words.append({"text":grade,"recognized":True,"box":((np.array([gx-16,gy-11,gx+13,gy+1]))/
                      [width,height,width,height]).tolist()})
        quote = f"{number}\t{name or '?'}\t{grade}"
        captions.append(quote)
        fields = {"Type":"Boulder","Grade":grade,"#":number,"Route Name":name or "?","Sub Sector":"Pillar"}
        publisher = {"collection":"routes","sourceRowId":number,"sourceSectorId":"source-sector"}
        entries.append({"place":"Pillar","label":number,"name":name,
                        "table":[{"fields":dict(fields),"citation":c,"publisherRecord":publisher} for c in sources],
                        "legends":[{"label":number,"name":name,"grade":grade,"slot":1,"slug":"plate.jpg",
                                    "citation":c,"quote":quote} for c in sources]})
    gallery = {"caption":"\n".join(captions),"slug":"plate.jpg"}
    incumbent = {"label":"81","colour":"green","points":[[.09,.75],[.08,.45]],"recipe":"already-verified"}
    reading = {"pixels":[width,height],"title":"Pillar view","originalSha256":ORIGINAL,"marks":marks,"printing":words,
               "lines":[incumbent],"held":[],"caption":gallery["caption"]}
    return rgb,{1:{"gallery":gallery,"reading":reading}},entries


class SharedExitRulesTests(unittest.TestCase):
    def setUp(self):
        cv2.setNumThreads(1)

    def test_two_numbered_graded_limbs_remain_separate_until_their_identical_exit(self):
        rgb,plates,entries = fixture()
        self.assertEqual(recover_common_exits(entries,plates,lambda _:rgb),[1])
        reading = plates[1]["reading"]
        incumbent,*lines = reading["lines"]
        self.assertEqual(incumbent["recipe"],"already-verified")
        self.assertEqual({line["label"] for line in lines},{"42","74"})
        first,second = [line["commonExitProof"] for line in lines]
        self.assertEqual(first["sharedPoints"],second["sharedPoints"])
        self.assertNotEqual(first["ownPoints"][0],second["ownPoints"][0])
        with patch("foreground_website_rows.persist") as persist:
            from foreground_website_rows import fields_for
            for entry in entries:
                (_,ref,marks), = matched_views(entry,plates,PRIMARY,{"en","pt"})
                photo = {"id":"photo","version_id":"edition","number":1,"sha256":ORIGINAL,"image_blob":ORIGINAL}
                cite,values = visual_fields(photo,plates[1],ref,marks,rgb)
                self.assertEqual(set(values),{"rock_photo","topo_line"})
                self.assertEqual(cite["locator"]["commonExitProof"]["photographedGrade"]["grade"],ref["grade"])
                entity = {"key":entry["label"],"kind":"problem","name":entry["name"] or ""}
                fields_for(None,{"id":"edition"},"media",entity,entry["label"],cite,values,Counter(),placement=ORIGINAL)
                wrong = {**ref,"grade":"5A"}
                self.assertEqual(set(visual_fields(photo,plates[1],wrong,marks,rgb)[1]),{"rock_photo"})
                from website_clean_photo import clean
                with self.assertRaisesRegex(ValueError,"checked common exit"):
                    clean(None,{"lines":[{"label":entry["label"],"points":values["topo_line"]["geometry"]["points"][1:]}]},
                          plates[1],reading["locatedGrades"])
        facts = [call.args[3] for call in persist.call_args_list if call.args[3]["field"]=="topo_line"]
        self.assertEqual([(fact["subject_key"],fact["subject_name"]) for fact in facts],[("42","Pillar start"),("74","")])
        self.assertTrue(all(fact["citation"]["locator"]["sourceOriginalSha256"]==ORIGINAL for fact in facts))

    def test_competing_crossing_disconnected_and_caption_only_hold(self):
        expected = {"competing":"upper_competing_exits","crossing":"upper_crossing",
                    "disconnected":"separate_or_disconnected_ink","caption_only":None,"wrong_word":"foot_grade_unverified"}
        for mode,reason in expected.items():
            with self.subTest(mode=mode):
                rgb,plates,entries = fixture(mode)
                reading = plates[1]["reading"]
                result = recover_common_exits(entries,plates,lambda _:rgb)
                self.assertEqual([v["label"] for v in reading["lines"]],["81"])
                if reason is None:
                    self.assertEqual(result,[])
                else:
                    self.assertEqual(result,[1])
                    self.assertIn("boulder_common_exit_"+reason,{h["code"] for h in reading["held"]})

    def test_different_edition_or_overlapping_catalogue_identity_cannot_bind(self):
        for reason in ("different_page","duplicate_row","different_place","wrong_type"):
            with self.subTest(reason=reason):
                rgb,plates,entries = fixture()
                if reason=="different_page":
                    entries[0]["legends"][1]["citation"] = {**entries[0]["legends"][1]["citation"],"sourceSha256":"a"*64}
                elif reason=="duplicate_row":
                    entries.append(deepcopy(entries[0]))
                elif reason=="different_place":
                    entries[0]["place"] = "Another rock"
                    for row in entries[0]["table"]:
                        row["fields"]["Sub Sector"] = "Another rock"
                else:
                    entries[0]["table"][0]["fields"]["Type"]="Single"
                recover_common_exits(entries,plates,lambda _:rgb)
                self.assertEqual([v["label"] for v in plates[1]["reading"]["lines"]],["81"])


@unittest.skipUnless(os.environ.get("ROCKINGEST_ASSEMBLY_TEST_BUNDLE"),"requires the pinned assembler")
class OwnerSharedExitTests(unittest.TestCase):
    def test_owner_projection_has_two_independent_drawings_and_keeps_name_work(self):
        from rockingest_engine import climb_assembly
        from foreground_website_rows import fields_for

        cv2.setNumThreads(1)
        rgb,plates,entries = fixture()
        self.assertEqual(recover_common_exits(entries,plates,lambda _:rgb),[1])
        source,edition,rock,sector,photo = [str(uuid4()) for _ in range(5)]
        subjects = {entry["label"]:str(uuid4()) for entry in entries}
        approved,photos = [],[]
        citation = {"sourceDocumentId":edition,"pageId":str(uuid4()),"pageNumber":1,
                    "sourceText":"Boulder above the beach","imageUrl":None,"locator":{},"evidenceSha256":"a"*64}

        def append(subject,kind,field,value,cite):
            fact = {"sourceSubjectId":subject,"subjectKind":kind,"observationId":str(uuid4()),"revisionId":str(uuid4()),
                    "revision":1,"previousRevisionId":None,"sourceVersionId":edition,"operation":"upsert","field":field,
                    "value":value,"retractionReason":None,"visibility":"PUBLIC","uncertain":False,"verificationNote":None,
                    "derivation":{"origin":"SOURCE","recipe":"original-numbered-ink","inputs":[],"scannerDerived":False},
                    "citation":cite,"approval":{"kind":"fact_decision"}}
            approved.append({"sequence":len(approved)+1,"receivedAt":"2026-11-14T00:00:00Z","fact":fact})

        def parent(subject,kind,owner):
            append(subject,kind,"subject_relation",{"schemaVersion":1,"contract":"source.subject-relation.v1",
                   "relation":"parent","targetSourceSubjectId":owner},citation)

        append(rock,"boulder","name","Pillar",citation)
        append(sector,"sector","name","Coast",citation)
        parent(rock,"boulder",sector)
        for entry in entries:
            label = entry["label"]
            subject = subjects[label]
            append(subject,"problem","source_label",label,citation)
            append(subject,"problem","location_description","Pillar above the beach",citation)
            if entry["name"]:
                append(subject,"problem","name",entry["name"],citation)
            parent(subject,"problem",rock)
            (_,ref,marks), = matched_views(entry,plates,PRIMARY,{"en","pt"})
            cite,values = visual_fields({"id":photo,"version_id":edition,"number":2,
                                        "sha256":ORIGINAL,"image_blob":ORIGINAL},plates[1],ref,marks,rgb)
            entity = {"key":subject,"kind":"problem","name":entry["name"] or ""}
            with patch("foreground_website_rows.persist") as persist:
                fields_for(None,{"id":edition},"media",entity,subject,cite,values,Counter(),placement=ORIGINAL)
            for call in persist.call_args_list:
                fact = call.args[3]
                append(subject,"problem",fact["field"],fact["value"],fact["citation"])
            photos.append({"subjectId":subject,"media":{"id":photo,"assetId":photo,"kind":"PHOTO",
                "status":"READY","provider":"CATALOG","sha256":ORIGINAL,"byteSize":100,"mimeType":"image/jpeg",
                "revision":1,"problemIds":[]},"drawing":{"photoId":photo,"photoSha256":ORIGINAL,
                "points":values["topo_line"]["geometry"]["points"]}})
        with patch.object(climb_assembly,"BUNDLE",Path(os.environ["ROCKINGEST_ASSEMBLY_TEST_BUNDLE"])):
            candidates = climb_assembly.compiler("assemble",{"sourceId":source,"rows":approved,
                "snapshot":{"sourceId":source,"aliases":[],"records":[],"boundaryRecords":[],"heads":[],"imports":[]},
                "settledSubjectIds":[*subjects.values(),rock,sector],"pendingMediaSubjects":[],"photos":photos})
        roots = {c["subjectId"]:c for c in candidates}
        self.assertEqual(set(roots),set(subjects.values()))
        for entry,drawing in zip(entries,photos,strict=True):
            root = roots[subjects[entry["label"]]]
            fields = root["records"][0]["fields"]
            self.assertEqual((fields["printedLabel"],fields["name"]),(entry["label"],entry["name"] or ""))
            self.assertEqual(fields["climb"]["drawings"],[drawing["drawing"]])
            self.assertEqual(fields["climb"]["omissions"],[])
            self.assertEqual("name" in root["missing"],entry["name"] is None)
            self.assertNotIn("line",root["missing"])


@unittest.skipUnless(os.environ.get("ROCKINGEST_COMMON_EXIT_SOURCE") and os.environ.get("ROCKINGEST_COMMON_EXIT_REFERENCE"),
                     "requires the three frozen originals and their independent reference")
class OriginalSharedExitTests(unittest.TestCase):
    def test_three_original_appearances_preserve_the_off_photo_absences_and_neighbours(self):
        source = Path(os.environ["ROCKINGEST_COMMON_EXIT_SOURCE"])
        reference = json.loads(Path(os.environ["ROCKINGEST_COMMON_EXIT_REFERENCE"]).read_bytes())
        with patch("numbered_photo_lines.Path",return_value=source/"receiver-fonts"):
            from numbered_photo_lines import glyphs
            glyphs.cache_clear()
            self.addCleanup(glyphs.cache_clear)
            self.assertTrue(glyphs())
        cv2.setNumThreads(1)
        rows = json.loads((source/"sector-rows.json").read_bytes())
        metadata = json.loads((source/"base-readings.json").read_bytes())
        originals,plates,baseline = {},{},{}
        for frame in reference["plates"]:
            slot = frame["slot"]
            path = source/f"{slot}.jpg"
            raw = path.read_bytes()
            self.assertEqual(sha256(raw).hexdigest(),frame["originalSha256"])
            gallery = metadata[str(slot)]
            reading = inspect_original(raw,frame["originalSha256"],gallery)
            reading.update({k:gallery[k] for k in ("title","caption","slug","originalSha256")})
            reading["sourceHolds"] = list(reading["held"])
            plates[slot] = {"gallery":gallery,"reading":reading,
                           "original":{"image":frame["originalSha256"],"original":frame["originalSha256"]}}
            with Image.open(path) as image:
                originals[slot] = np.asarray(image.convert("RGB"))
        refine_plates(plates,originals.__getitem__)
        for slot,plate in plates.items():
            baseline[slot] = deepcopy(plate)
            self.assertTrue(set(reference["routes"]).isdisjoint(l["label"] for l in baseline[slot]["reading"]["lines"]))
        self.assertEqual(recover_common_exits(rows["tableClimbs"],plates,originals.__getitem__),
                         [f["slot"] for f in reference["plates"] if f.get("sharedUphillStroke")])
        primary = next(iter(metadata.values()))["sourceUrl"]
        entries = [e for e in rows["tableClimbs"] if e["place"]==reference["subsector"] and e["label"] in reference["routes"]]
        bindings,subjects = {},{}
        for entry in entries:
            label = entry["label"]
            subjects[(entry["place"],label,entry["name"])] = label
            views = matched_views(entry,plates,primary,{"en","pt"})
            drawn = {f["slot"] for f in reference["plates"] if f["routes"][label]["visibility"]=="drawn"}
            self.assertEqual({slot for slot,_,_ in views},drawn)
            for slot,ref,marks in views:
                frame = next(p for p in reference["plates"] if p["slot"]==slot)
                known = frame["routes"][label]
                photo = {"id":"photo","version_id":"edition","number":slot+10,"sha256":frame["originalSha256"],
                         "image_blob":frame["originalSha256"]}
                cite,fields = visual_fields(photo,plates[slot],ref,marks,originals[slot])
                proof = cite["locator"]["commonExitProof"]
                self.assertEqual(proof["photographedGrade"]["grade"].casefold(),known["printedGrade"].casefold())
                points = fields["topo_line"]["geometry"]
                bindings[(label,slot,label)] = points
                factor = 1000/frame["pixels"][0]
                allowable = reference["toleranceAtWidth1000"]
                word = np.asarray(proof["photographedGrade"]["box"]).reshape(2,2).mean(axis=0)*frame["pixels"]
                printed = np.asarray(known["gradeBox"]).reshape(2,2).mean(axis=0)
                self.assertLess(float(np.linalg.norm(word-printed))*factor,allowable)
                target = dense_path(np.array(known["path"]))
                actual = dense_path(np.array([[p["x"],p["y"]] for p in points["points"]])*frame["pixels"])
                self.assertLess(float(cKDTree(actual).query(target)[0].max())*factor,allowable)
                self.assertLess(float(cKDTree(target).query(actual)[0].max())*factor,allowable)
                self.assertGreater(float(cKDTree(actual).query(known["excludedNeighbourPoints"])[0].min())*factor,allowable)
                shared = dense_path(np.array(proof["sharedPoints"])*frame["pixels"])
                measured = dense_path(np.array(frame["sharedUphillStroke"]))
                self.assertLess(float(cKDTree(shared).query(measured)[0].max())*factor,allowable)
                self.assertLess(float(cKDTree(measured).query(shared)[0].max())*factor,allowable)
        for slot,plate in plates.items():
            self.assertEqual([v for v in plate["reading"]["lines"] if v["label"] not in reference["routes"]],
                             baseline[slot]["reading"]["lines"])
            if not any(key[1]==slot for key in bindings):
                continue
            from website_clean_photo import clean
            from website_printed_grades import registered_grades
            raw = (source/f"{slot}.jpg").read_bytes()
            old = baseline[slot]
            old_grades = registered_grades(raw,old)
            new_grades = registered_grades(raw,plate)
            existing = [{"label":line["label"],"points":[{"x":x,"y":y} for x,y in line["points"]]}
                        for line in old["reading"]["lines"] if line["label"] in old_grades]
            added = [{"label":label,"points":shape["points"]} for (_,placement,label),shape in bindings.items()
                     if placement==slot]
            self.assertTrue(existing)
            with (patch("website_clean_photo.blobs.read",return_value=raw),
                  patch("website_clean_photo.blobs.put",side_effect=lambda data:sha256(data).hexdigest())):
                asset = {"image_blob":plate["reading"]["originalSha256"]}
                before,_,_ = clean(asset,{"lines":existing},old,old_grades)
                after,verdict,residual = clean(asset,{"lines":existing+added},plate,new_grades)
            self.assertEqual(verdict["outcome"],"CLEANED")
            self.assertTrue(all(residual[line["label"]]<.016 for line in added))
            self.assertEqual(before["imageSha256"],after["imageSha256"])
        inventory = [e for e in inventory_rows(rows,primary) if e["place"]==reference["subsector"] and
                     e["number"] in reference["routes"]]
        with (patch("website_entry_inventory.source_appearances.absent",return_value="absence") as absent,
              patch("website_entry_inventory.source_appearances.trace",return_value="trace") as trace):
            record_traces(None,"edition",inventory,plates,bindings,subjects)
        self.assertEqual(absent.call_count,2)
        self.assertEqual(trace.call_count,4)
        for row in inventory:
            self.assertEqual([v["trace"] for v in row["appearances"]],[
                "verified" if f["routes"][row["number"]]["visibility"]=="drawn" else "absent"
                for f in reference["plates"]])


if __name__=="__main__":
    unittest.main()
