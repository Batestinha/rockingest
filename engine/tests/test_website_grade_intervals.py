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
from website_entry_inventory import record_traces
from website_grade_intervals import (grade_alignment, observe_intervals, register_grade_intervals,
                                     sequence, stage_interval_grades)
from website_photo_sources import matched_views, visual_fields
from website_station_spans import register_station_spans


ROOT = Path(__file__).resolve().parents[2]
LEGEND = {"label":"42","name":"South pillar","grade":"6a, 6c+"}
PAINT = (161,28,219)


def fixture(slots=(1,2), *, mode=None):
    width,height = 400,680
    rgb = np.full((height,width,3),97,np.uint8)
    stations = [(185,603),(189,428),(179,254),(174,79)]
    centres = [(193,522),(190,343),(173,169)]
    for lower,mark,upper in zip(stations[:-1],centres,stations[1:],strict=True):
        cv2.polylines(rgb,[np.array([lower,mark,upper])],False,PAINT,5)
    if mode=="disconnected":
        cv2.rectangle(rgb,(163,359),(211,403),(97,97,97),-1)
    elif mode=="missing_station":
        cv2.circle(rgb,stations[2],14,PAINT,-1)
    for station in stations:
        if mode=="missing_station" and station==stations[2]:
            continue
        x,y = station
        cv2.circle(rgb,station,12,(252,252,252),-1)
        cv2.circle(rgb,station,12,PAINT,4)
        cv2.line(rgb,(x-8,y+7),(x+8,y-7),PAINT,2)
    marks, words = [], []
    for (x,y),grade in zip(centres,("6a","5c","6c+"),strict=True):
        cv2.circle(rgb,(x,y),15,PAINT,-1)
        cv2.putText(rgb,"42",(x-10,y+5),cv2.FONT_HERSHEY_DUPLEX,.47,(250,250,250),1)
        marks.append({"colour":"paint-31","label":"42","x":x/width,"y":y/height,"radiusPixels":15,
                      "ocr":"42","glyph":"42","ocrConfidence":98,"glyphScore":.95})
        gx = x+82 if mode=="wrong_word" and grade=="5c" else x-18
        gy = y-40
        cv2.putText(rgb,grade,(gx,gy),cv2.FONT_HERSHEY_DUPLEX,.60,(250,250,250),1)
        box = (np.array([gx,gy-14,gx+42,gy+1])/[width,height,width,height]).tolist()
        words.append({"text":grade,"recognized":True,"box":box})
    old_line = {"label":"61","points":[[.05,.81],[.05,.22]],"recipe":"incumbent"}
    caps = "42\tSouth pillar\t6a, 6c+"
    records = {slot:{"gallery":{"slug":f"view-{slot}.jpg","caption":caps},
               "reading":{"marks":deepcopy(marks),"printing":deepcopy(words),"lines":[deepcopy(old_line)],"held":[],
                          "panorama":{"pigments":{"paint-31":list(PAINT)}},"pixels":[width,height],
                          "originalSha256":str(slot)*64,"title":"Source view"}} for slot in slots}
    sources = [{"language":lang,"sourceUrl":f"https://publisher.test/{lang}","sourceSha256":p*64}
               for lang,p in (("en","a"),("pt","b"))]
    entry = {**LEGEND,"place":"Pillar","table":[{"fields":{"Grade":LEGEND["grade"],"Type":"Multipitch",
               "#":LEGEND["label"],"Route Name":LEGEND["name"]},
               "citation":c} for c in sources],
             "legends":[{**LEGEND,"slot":slot,"quote":caps,"slug":records[slot]["gallery"]["slug"],"citation":c}
                        for slot in slots for c in sources]}
    return rgb,records,entry


def observe(rgb, plates, entry):
    for plate in plates.values():
        reading = plate["reading"]
        result = observe_intervals(rgb,reading,[entry],reading["originalSha256"])
        reading["gradeIntervalCandidates"] = result
        reading["held"].extend(result["holds"])


class GradeIntervalRulesTests(unittest.TestCase):
    def setUp(self):
        cv2.setNumThreads(1)

    def test_middle_extra_interval_stages_full_parent_and_keeps_distinct_original_grades(self):
        rgb,plates,entry = fixture()
        observe(rgb,plates,entry)
        self.assertEqual(register_grade_intervals([entry],plates),[1,2])
        views = matched_views(entry,plates,entry["table"][0]["citation"]["sourceUrl"],{"en","pt"})
        self.assertEqual(len(views),2)
        for slot,ref,marks in views:
            plate = plates[slot]
            old,line = plate["reading"]["lines"]
            self.assertEqual(old["recipe"],"incumbent")
            self.assertNotIn("pitchSegments",line)
            proof = line["gradeIntervalProof"]
            self.assertEqual(proof["unlistedIntervalOrdinal"],2)
            self.assertEqual([i["photographedGrade"]["grade"] for i in proof["intervals"]],["6a","5c","6c+"])
            photo = {"id":"photo","version_id":"edition","number":slot+10,"sha256":line["originalSha256"],
                     "image_blob":line["originalSha256"]}
            cite,fields = visual_fields(photo,plate,ref,marks,rgb)
            self.assertIn("topo_line",fields)
            self.assertEqual(cite["locator"]["gradeIntervalProof"],proof)
            with patch("foreground_website_rows.persist") as persist:
                from foreground_website_rows import fields_for
                entity = {"key":"route","kind":"route","name":entry["name"]}
                stage_interval_grades(None,{"id":"edition"},"media",entity,"route",photo,ref,proof,Counter(),fields_for)
            facts = [call.args[3] for call in persist.call_args_list]
            self.assertEqual([f["value"] for f in facts[:-1]],["6a","5c","6c+"])
            for ordinal,fact in enumerate(facts[:-1],1):
                locator = fact["citation"]["locator"]
                self.assertEqual(locator["photographedGradeInterval"]["ordinal"],ordinal)
                self.assertEqual(locator["sourceOriginalSha256"],photo["sha256"])
                self.assertEqual(locator["evidenceKind"],"visual")
            self.assertEqual(facts[-1]["value"],{"kind":"unclear","printed":"6a, 5c, 6c+","entryGrade":"6a, 6c+","page":photo["number"]})
            tampered = deepcopy(plate)
            tampered["reading"]["lines"][-1]["points"].pop(2)
            self.assertNotIn("topo_line",visual_fields(photo,tampered,ref,marks,rgb)[1])

    def test_near_misses_keep_the_held_original_addressable(self):
        for mode in ("disconnected","missing_station","wrong_word"):
            with self.subTest(mode=mode):
                rgb,plates,entry = fixture((1,),mode=mode)
                observe(rgb,plates,entry)
                observations = plates[1]["reading"]["gradeIntervalCandidates"]
                self.assertEqual(observations["lines"],[])
                hold, = observations["holds"]
                self.assertEqual((hold["label"],hold["originalSha256"]),("42","1"*64))
                self.assertTrue(hold["code"].startswith("grade_intervals_"))

    def test_bilingual_pair_refuses_changed_caption_duplicate_image_and_conflicting_grade(self):
        rgb,original,entry = fixture()
        observe(rgb,original,entry)
        for fault in ("duplicate_photo","caption","source_page","different_photographed_grade","second_roster","discipline"):
            with self.subTest(fault=fault):
                plates,source = deepcopy(original),deepcopy(entry)
                if fault=="duplicate_photo":
                    plates[2]["reading"]["gradeIntervalCandidates"] = deepcopy(plates[1]["reading"]["gradeIntervalCandidates"])
                    plates[2]["reading"]["originalSha256"] = plates[1]["reading"]["originalSha256"]
                elif fault=="caption":
                    source["legends"].pop()
                elif fault=="source_page":
                    source["legends"][-1]["citation"] = {**source["legends"][-1]["citation"],"sourceSha256":"e"*64}
                elif fault=="different_photographed_grade":
                    plates[2]["reading"]["gradeIntervalCandidates"]["lines"][0]["gradeIntervalProof"]["intervals"][1][
                        "photographedGrade"]["grade"] = "5b"
                elif fault=="second_roster":
                    source["legends"].append({**source["legends"][-1],"grade":"5a, 6a"})
                else:
                    source["table"][0]["fields"]["Type"]="Boulder"
                self.assertEqual(register_grade_intervals([source],plates),[])
                self.assertTrue(all(plate["reading"]["sourceHolds"] for plate in plates.values()))

    def test_equal_forks_and_duplicate_or_unordered_grade_alignments_are_explicit(self):
        def segment(a,b,grade):
            return (a,b,[],{"grade":grade,"box":[a,b,a,b]})
        common = [segment(0,1,"6a")]
        middles = [segment(1,2,"5c"),segment(1,3,"5c")]
        finishes = [segment(2,4,"6c+"),segment(3,5,"6c+")]
        self.assertEqual(sequence([common,middles,finishes],["6a","6c+"]),
                         (None,"grade_intervals_station_sequence_ambiguous"))
        self.assertIsNone(grade_alignment(["6a","6a","6c+"],["6a","6c+"]))
        self.assertIsNone(grade_alignment(["6c+","5c","6a"],["6a","6c+"]))


def dense(points):
    return np.concatenate([np.linspace(a,b,max(2,int(np.linalg.norm(b-a))+1)) for a,b in zip(points,points[1:])])


@unittest.skipUnless(os.environ.get("ROCKINGEST_ASSEMBLY_TEST_BUNDLE"),"requires the pinned assembler")
class OwnerGradeIntervalTests(unittest.TestCase):
    def test_owner_projection_preserves_listing_and_discrepancy_without_pitch_claims(self):
        from foreground_website_rows import printed_grade_fields
        from rockingest_engine import climb_assembly
        from website_pitch_records import stage as stage_pitches

        cv2.setNumThreads(1)
        rgb,plates,entry = fixture()
        observe(rgb,plates,entry)
        self.assertEqual(register_grade_intervals([entry],plates),[1,2])
        source_id,edition,route,rock,sector = [str(uuid4()) for _ in range(5)]
        entity = {"key":route,"kind":"route","name":entry["name"],"citation":{}}
        rows,photos = [],[]

        def append(subject,kind,field,value,cite):
            fact = {"sourceSubjectId":subject,"subjectKind":kind,"observationId":str(uuid4()),"revisionId":str(uuid4()),
                    "revision":1,"previousRevisionId":None,"sourceVersionId":edition,"operation":"upsert","field":field,
                    "value":value,"retractionReason":None,"visibility":"PUBLIC","uncertain":False,"verificationNote":None,
                    "derivation":{"origin":"SOURCE","recipe":"precise-original","inputs":[],"scannerDerived":False},
                    "citation":cite,"approval":{"kind":"fact_decision"}}
            rows.append({"sequence":len(rows)+1,"receivedAt":"2026-11-14T00:00:00Z","fact":fact})

        def fields_for(db,version,unit,entity,subject,cite,values,counts,*,placement=None):
            for field,value in values.items():
                append(subject,entity["kind"],field,value,cite or citation)

        citation = {"sourceDocumentId":edition,"pageId":str(uuid4()),"pageNumber":1,"sourceText":"Cliff",
                    "imageUrl":None,"locator":{},"evidenceSha256":"a"*64}
        for subject,kind,name in ((route,"route",entry["name"]),(rock,"cliff","Pillar"),(sector,"sector","Coast")):
            append(subject,kind,"name",name,citation)
        for child,kind,parent in ((route,"route",rock),(rock,"cliff",sector)):
            append(child,kind,"subject_relation",{"schemaVersion":1,"contract":"source.subject-relation.v1",
                   "relation":"parent","targetSourceSubjectId":parent},citation)
        append(route,"route","location_description","Pillar in the coast sector",citation)
        for provenance in ("TABLE","PHOTO_CAPTION"):
            fields_for(None,None,None,entity,route,citation,printed_grade_fields(entry["grade"],provenance),None)
        views = matched_views(entry,plates,entry["table"][0]["citation"]["sourceUrl"],{"en","pt"})
        for slot,ref,marks in views:
            sha = plates[slot]["reading"]["originalSha256"]
            photo = {"id":str(uuid4()),"version_id":edition,"number":slot+10,"sha256":sha,"image_blob":sha}
            cite,fields = visual_fields(photo,plates[slot],ref,marks,rgb)
            stage_interval_grades(None,{"id":edition},"media",entity,route,photo,ref,
                                  cite["locator"]["gradeIntervalProof"],Counter(),fields_for)
            photos.append({"subjectId":route,"media":{"id":photo["id"],"assetId":photo["id"],"kind":"PHOTO",
                "status":"READY","provider":"CATALOG","sha256":sha,"byteSize":100,"mimeType":"image/jpeg",
                "revision":1,"problemIds":[]},"drawing":{"photoId":photo["id"],"photoSha256":sha,
                "points":fields["topo_line"]["geometry"]["points"]}})
        self.assertEqual(stage_pitches(None,{"id":edition},"table",{route:(entity,entry)},{},Counter(),fields_for),({},{}))
        with patch.object(climb_assembly,"BUNDLE",Path(os.environ["ROCKINGEST_ASSEMBLY_TEST_BUNDLE"])):
            candidate = climb_assembly.compiler("assembleClimb",{"sourceId":source_id,"rows":rows,
                "climbSubjectId":route,"snapshot":{"sourceId":source_id,"aliases":[],"records":[],
                "boundaryRecords":[],"heads":[],"imports":[]},"settledSubjectIds":[route,rock,sector],
                "pendingMediaSubjects":[],"photos":photos})
        record = candidate["records"][0]["fields"]
        self.assertEqual([(g["kind"],g["text"]) for g in record["information"]["gradeReadings"]],
                         [("TABLE","6a, 6c+"),("PHOTO_CAPTION","6a, 6c+")])
        self.assertEqual([(g["page"],g["printed"],g["entryGrade"]) for g in record["sourceGradeFindings"]],
                         [(11,"6a, 5c, 6c+","6a, 6c+"),(12,"6a, 5c, 6c+","6a, 6c+")])
        self.assertEqual({k:record["route"][k] for k in ("pitchIds","statedPitchCount","pitchSequenceComplete","startSegmentIds")},
                         {"pitchIds":[],"statedPitchCount":None,"pitchSequenceComplete":False,"startSegmentIds":[]})
        self.assertEqual(record["climb"]["drawings"],[p["drawing"] for p in photos])


@unittest.skipUnless(os.environ.get("ROCKINGEST_GRADE_INTERVALS_SOURCE"),"requires both frozen originals and their roster")
class OriginalGradeIntervalTests(unittest.TestCase):
    def test_original_panorama_intervals_reach_normal_staging_without_changing_incumbent_lines(self):
        source = Path(os.environ["ROCKINGEST_GRADE_INTERVALS_SOURCE"]).resolve()
        with patch("numbered_photo_lines.Path",return_value=source/"receiver-fonts"):
            from numbered_photo_lines import glyphs
            glyphs.cache_clear()
            self.addCleanup(glyphs.cache_clear)
            self.assertTrue(glyphs())
        cv2.setNumThreads(1)
        rows = json.loads((source/"sector-rows.json").read_bytes())["tableClimbs"]
        reference = json.loads((ROOT/"scripts/qualification/gold/cabo-espinhaco-numbered-grade-intervals-5-v1.json").read_bytes())
        entry = next(row for row in rows if row["name"]==reference["name"])
        label = reference["sourceNumber"]
        specimens,plates = {},{}
        for frame in reference["plates"]:
            slot = frame["slot"]
            raw = (source/f"main-{slot}.jpg").read_bytes()
            checksum = sha256(raw).hexdigest()
            self.assertEqual(checksum,frame["originalSha256"])
            gallery = json.loads((source/f"reading-{slot}.json").read_bytes())
            single = {l["label"] for r in rows if r.get("table") and all(t["fields"]["Type"].strip().casefold()=="single"
                      for t in r["table"]) for l in r["legends"] if l["slot"]==slot}
            reading = inspect_original(raw,checksum,gallery,type_specimens=specimens,single_pitch_labels=single)
            reading.update(originalSha256=checksum,title="Archived topo")
            plates[slot] = {"gallery":gallery,"reading":reading}
        register_station_spans(rows,plates)
        self.assertEqual(register_grade_intervals(rows,plates),[f["slot"] for f in reference["plates"]])
        views = matched_views(entry,plates,entry["table"][0]["citation"]["sourceUrl"],{"en","pt"})
        self.assertEqual({slot for slot,_,_ in views},set(plates))
        for slot,ref,marks in views:
            frame = next(p for p in reference["plates"] if p["slot"]==slot)
            [line] = [l for l in plates[slot]["reading"]["lines"] if l["label"]==label]
            measured = line["gradeIntervalProof"]["intervals"]
            self.assertEqual(len(measured),len(frame["intervalsFromBottom"]))
            unit = 1000/frame["pixels"][0]
            for actual, expected in zip(measured,frame["intervalsFromBottom"],strict=True):
                self.assertEqual(actual["photographedGrade"]["grade"].casefold(),expected["printedGrade"].casefold())
                left,top,right,bottom = actual["photographedGrade"]["box"]
                word = np.array([(left+right)/2,(top+bottom)/2]) * frame["pixels"]
                self.assertLess(float(np.linalg.norm(word-expected["approximateGradeTextCentre"]))*unit,
                                reference["toleranceAtWidth1000"])
                seen = np.array(actual["points"])*frame["pixels"]
                surveyed = np.array(expected["path"])
                self.assertLess(float(np.max(cKDTree(dense(seen)).query(dense(surveyed))[0]))*unit,reference["toleranceAtWidth1000"])
                self.assertLess(float(np.max(cKDTree(dense(surveyed)).query(dense(seen))[0]))*unit,reference["toleranceAtWidth1000"])
            self.assertGreater(float(cKDTree(dense(np.array(line["points"])*frame["pixels"])).query(
                np.array(frame["excludedNeighbourPoints"]))[0].min())*unit,reference["toleranceAtWidth1000"])
            with Image.open(source/f"main-{slot}.jpg") as image:
                rgb = np.asarray(image.convert("RGB"))
            photo = {"id":"photo","version_id":str(uuid4()),"number":slot+10,"sha256":line["originalSha256"],
                     "image_blob":line["originalSha256"]}
            cite,fields = visual_fields(photo,plates[slot],ref,marks,rgb)
            self.assertEqual(cite["locator"]["gradeIntervalProof"]["unlistedIntervalOrdinal"],1)
            view = {"slot":slot,"number":label,"source":ref["citation"]}
            units = [{"number":label,"place":entry["place"],"name":entry["name"],"appearances":[view]}]
            with patch("website_entry_inventory.source_appearances.trace",return_value="trace") as keep:
                record_traces(None,photo["version_id"],units,plates,{("route",slot,label):fields["topo_line"]["geometry"]},
                              {(entry["place"],label,entry["name"]):"route"})
            self.assertEqual(view["trace"],"verified")
            self.assertEqual(keep.call_args.args[3]["gradeIntervalProof"],line["gradeIntervalProof"])
            if baseline := os.environ.get("ROCKINGEST_GRADE_INTERVALS_BASE"):
                base = json.loads((Path(baseline)/f"base-{slot}.json").read_bytes())
                register_station_spans(rows,{slot:{"reading":base}})
                self.assertEqual([l for l in plates[slot]["reading"]["lines"] if l["label"]!=label],base["lines"])
