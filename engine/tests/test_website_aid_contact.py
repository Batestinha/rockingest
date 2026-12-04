import io
import json
import os
import unittest
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import cv2
import numpy as np
from PIL import Image
from scipy.spatial import cKDTree

from read_website_photos import inspect_original
from rockingest_engine.web_sector_reading import caption_rows
from test_website_aid_stations import dense, sources
from website_aid_stations import aid_sequence, observe_aid_paths, register_aid_paths
from website_clean_photo import clean
from website_entry_inventory import record_traces
from website_photo_sources import matched_views, visual_fields
from website_pitch_records import stage as stage_pitches
from website_plate_evidence import refine_plates
from website_swatch_numbers import RECIPE as SWATCH_RECIPE


ROOT=Path(__file__).resolve().parents[2]
ROW={"label":"38","name":"Distant Rib","grade":"5c/A0, A4 (7B+?)"}


def drawn_contact(upper, shade, *, mode=None):
    rgb=np.full((640,580,3),[96,87,77],np.uint8)
    own=(168,48,217)
    foreign=(13,150,84)
    frame=rgb.shape[1::-1]
    foot=np.array((340,550))
    mid=np.array((295,335))
    top=np.array((245,107))

    def stroke(points, colour=own):
        cv2.polylines(rgb,[np.asarray(points)],False,colour,5)

    if mode=="runs_through_disc":
        stroke([mid,foot,(355,601)])
    else:
        stroke([mid,foot])
    stroke([mid,top])
    if mode=="dead_tail":
        for a,b in (((266,201),(257,191)),((254,187),(248,181)),((244,177),(234,167))):
            stroke([a,b])
    if mode=="broken":
        cv2.rectangle(rgb,(308,453),(337,484),(96,87,77),-1)
    cv2.circle(rgb,tuple(top),9,(248,248,248),-1)
    cv2.circle(rgb,tuple(top),10,foreign,4)
    cv2.circle(rgb,tuple(mid),9,(248,248,248),-1)
    cv2.circle(rgb,tuple(mid),10,own,4)
    cv2.line(rgb,tuple(mid+[-6,7]),tuple(mid+[6,-7]),own,3)
    if mode=="foreign_displaced":
        foot=foot+[32,0]
    cv2.circle(rgb,tuple(foot),15,foreign,-1)
    cv2.putText(rgb,"57",tuple(foot+[-10,6]),cv2.FONT_HERSHEY_SIMPLEX,.57,(250,250,250),2)
    centre=tuple(mid+((top-mid) if upper else (np.array((340,550))-mid))//2)
    cv2.circle(rgb,centre,16,own,-1)
    cv2.putText(rgb,"38",(centre[0]-11,centre[1]+6),cv2.FONT_HERSHEY_SIMPLEX,.57,(250,250,250),2)
    words=[]
    for first,grade,low in ((top,"A4",149),(mid,"A0",510)):
        second=mid if low<300 else np.array((340,550))
        point=first+(second-first)*((low-first[1])/(second[1]-first[1]))
        x,y=np.rint(point).astype(int)
        cv2.putText(rgb,grade,(x-8,y+7),cv2.FONT_HERSHEY_SIMPLEX,.66,(248,248,248),2)
        words.append({"text":grade,"recognized":True,"box":(np.array([x-9,y-9,x+19,y+8])/np.tile(frame,2)).tolist()})
    sha=shade*64
    swatch={"recipe":SWATCH_RECIPE,"colour":"violet","originalSha256":sha,"legend":ROW,"label":ROW["label"],
            "x":centre[0]/frame[0],"y":centre[1]/frame[1],"radiusPixels":16,"inkContinuations":[{},{}]}
    if mode=="wrong_identity":
        swatch["legend"]={**ROW,"name":"Wrong Rib"}
    fm={"colour":"green","x":foot[0]/frame[0],"y":foot[1]/frame[1],"radiusPixels":15,
        "label":"57","ocr":"57","glyph":"57","ocrConfidence":97.,"glyphScore":.92}
    return rgb,{"marks":[fm],"lines":[],"printing":words,"held":[],"pixels":list(frame),"originalSha256":sha,
                "title":"Original","panorama":{"pigments":{"violet":own,"green":foreign}},"swatchNumerals":[swatch]}


def synthetic(mode=None):
    entry=sources(ROW["label"],ROW["name"],ROW["grade"],(2,3))
    plates={}
    for slot,sha in ((2,"a"),(3,"b")):
        rgb,reading=drawn_contact(slot==2,sha,mode=mode)
        observe_aid_paths(rgb,reading,[ROW],reading["originalSha256"])
        plates[slot]={"gallery":{"slug":f"plate-{slot}","caption":entry["legends"][2*(slot-2)]["quote"]},"reading":reading}
    return entry,plates


class AidContactTests(unittest.TestCase):
    def test_one_number_can_cross_either_pitch_and_dead_tail_does_not_replace_the_station(self):
        for mode in (None,"dead_tail"):
            with self.subTest(mode=mode):
                entry,plates=synthetic(mode)
                self.assertEqual(register_aid_paths([entry],plates),[2,3])
                for slot,plate in plates.items():
                    line,=plate["reading"]["lines"]
                    proof=line["aidStationProof"]
                    self.assertEqual(proof["numberOnPitch"],2 if slot==2 else 1)
                    self.assertEqual(proof["lowerContact"],{"kind":"paintedNumber","number":"57"})
                    self.assertAlmostEqual(line["points"][-1][1]*640,107,delta=4.)
                    self.assertEqual(line["printedPitchGrades"],aid_sequence(ROW["grade"]))
        self.assertEqual(aid_sequence("5c/A0, A4 (7B+)"),[])
        self.assertEqual(aid_sequence("5c/A0, A4 (7B+?), A5"),[])

    def test_independent_painted_contact_and_bilingual_scope_are_required(self):
        for mode in ("runs_through_disc","foreign_displaced","broken","wrong_identity"):
            with self.subTest(mode=mode):
                entry,plates=synthetic(mode)
                self.assertEqual(register_aid_paths([entry],plates),[])
        for mode in ("swapped_name","missing_translation"):
            with self.subTest(mode=mode):
                entry,plates=synthetic()
                if mode=="swapped_name":
                    entry["legends"][1]["name"]="Another Rib"
                else:
                    entry["legends"].pop()
                self.assertEqual(register_aid_paths([entry],plates),[])


@unittest.skipUnless(all(os.getenv(k) for k in ("ROCKINGEST_AID_STATIONS_SOURCE","ROCKINGEST_AID_STATIONS_RETAINED")),
                     "requires original photographs and retained packaged readings")
class OriginalAidContactTests(unittest.TestCase):
    def test_normal_contact_stages_cited_optical_grades_and_two_pitches_in_both_roles(self):
        self.check_contact()

    @unittest.skipUnless(os.getenv("ROCKINGEST_AID_CONTACT_FRESH"),"requires fresh OCR runtime")
    def test_fresh_original_detector_and_staging_reach_two_contact_drawings(self):
        self.check_contact(fresh=True)

    def check_contact(self, fresh=False):
        source=Path(os.environ["ROCKINGEST_AID_STATIONS_SOURCE"])
        witness=Path(os.environ["ROCKINGEST_AID_STATIONS_RETAINED"])
        reference=json.loads((ROOT/"scripts/qualification/gold/cabo-espinhaco-interior-aid-number-v1.json").read_bytes())
        label=reference["printedNumber"]
        rows=json.loads((source/"sector-rows.json").read_bytes())["tableClimbs"]
        entry=next(r for r in rows if (r["label"],r["name"])==(label,reference["printedName"]))
        plates,available,specimens={},{},{}
        cv2.setNumThreads(1)
        if fresh:
            from numbered_photo_lines import glyphs
            glyphs.cache_clear()
            self.addCleanup(glyphs.cache_clear)
            with patch("numbered_photo_lines.Path",return_value=source/"receiver-fonts"):
                self.assertTrue(glyphs())
        for key,expected in reference["plates"].items():
            slot=int(key)
            reading=json.loads((witness/f"actual-gallery-{slot}.json").read_bytes())
            raw=(source/f"main-{slot}.jpg").read_bytes()
            sha=sha256(raw).hexdigest()
            self.assertEqual(sha,expected["originalSha256"])
            self.assertEqual(sha,reading["originalSha256"])
            self.assertFalse(any(l["label"]==label for l in reading["lines"]))
            self.assertTrue(any(h["code"]=="panorama_swatch_trace_unverified" and h.get("label")==label for h in reading["held"]))
            available[sha]=raw
            if fresh:
                gallery=json.loads((source/f"reading-{slot}.json").read_bytes())
                single={leg["label"] for row in rows if row.get("table") and all(
                        t["fields"]["Type"].strip().casefold()=="single" for t in row["table"])
                        for leg in row["legends"] if leg["slot"]==slot}
                reading=inspect_original(raw,sha,gallery,type_specimens=specimens,single_pitch_labels=single)
                reading.update(originalSha256=sha,title=gallery["title"],caption=gallery["caption"],slug=gallery["slug"])
            else:
                with Image.open(io.BytesIO(raw)) as photo:
                    rgb=np.asarray(photo.convert("RGB"))
                observe_aid_paths(rgb,reading,list(caption_rows(reading["caption"])),sha)
            plates[slot]={"reading":reading,"gallery":{"caption":reading["caption"],"slug":reading["slug"]}}
        def rgb_at(slot):
            with Image.open(io.BytesIO(available[plates[slot]["reading"]["originalSha256"]])) as photo:
                return np.asarray(photo.convert("RGB"))
        refine_plates(plates,rgb_at)
        before={slot:deepcopy(plate["reading"]["lines"]) for slot,plate in plates.items()}
        self.assertEqual(register_aid_paths(rows,plates),sorted(plates))
        views=matched_views(entry,plates,entry["table"][0]["citation"]["sourceUrl"],{"pt","en"})
        self.assertEqual(len(views),len(plates))
        staged=[]
        for slot,ref,marks in views:
            frame=reference["plates"][str(slot)]
            plate=plates[slot]
            self.assertEqual([l for l in plate["reading"]["lines"] if l["label"] not in (label,"25")],before[slot])
            self.assertTrue(any(h.get("label")=="15" for h in plate["reading"]["held"]))
            line,=[v for v in plate["reading"]["lines"] if v["label"]==label]
            proof=line["aidStationProof"]
            self.assertEqual(proof["numberOnPitch"],frame["numberOnPitch"])
            contact=proof["lowerContact"]
            if slot==6:
                self.assertEqual(contact["kind"],"paintedArrow")
            elif fresh and contact["kind"]=="paintedNumber":
                self.assertEqual(contact["number"],"10")
            else:
                self.assertEqual(contact["kind"],"paintedDisc")
            self.assertEqual(proof["upperPhotographedGrade"]["grade"],"A3")
            self.assertEqual({w["grade"] for w in proof["photographedPitchWords"][0]},{"A2"})
            self.assertEqual({w["grade"] for w in proof["photographedPitchWords"][1]}, {"A3","A2+"} if slot==6 else {"A3"})
            w,h=frame["pixels"];scale=np.array([1000,1000*h/w])
            for run,surveyed in zip(line["pitchSegments"],frame["pitchPaths"],strict=True):
                found,expected=dense(np.asarray(run)*scale),dense(np.asarray(surveyed))
                self.assertLess(float(cKDTree(found).query(expected)[0].max()),reference["toleranceAtWidth1000"])
                self.assertLess(float(cKDTree(expected).query(found)[0].max()),reference["toleranceAtWidth1000"])
            stations=np.asarray([s["point"] for s in proof["stations"]])*scale
            self.assertTrue(np.all(np.linalg.norm(stations-np.asarray([frame["lowerContact"],frame["intermediateOrangeBelay"],
                                                                        frame["upperBelay"]]),axis=1)<4))
            self.assertLess(np.linalg.norm(stations[1]-frame["intermediateOrangeBelay"]),np.linalg.norm(stations[1]-frame["exclude"]["adjacentMid"]))
            names={"A2":["lowerA2"],"A3":["upperA3"],"A2+":["additionalUpperWord"]}
            for word in [w for pitch in proof["photographedPitchWords"] for w in pitch]:
                location=np.asarray(word["box"]).reshape(2,2).mean(0)*scale
                self.assertLess(np.linalg.norm(location-frame["printedPositions"][names[word["grade"]][0]]),4.)
            sha=frame["originalSha256"]
            with Image.open(io.BytesIO(available[sha])) as photo:
                rendition=photo.convert("RGB")
                rendition.thumbnail((2400,2400))
                output=io.BytesIO()
                rendition.save(output,"JPEG",quality=92)
            data=output.getvalue()
            rendition_sha=sha256(data).hexdigest()
            available[rendition_sha]=data
            photo={"id":"photo","version_id":str(uuid4()),"number":slot,"sha256":sha,"image_blob":rendition_sha}
            with Image.open(io.BytesIO(data)) as decoded:
                rgb=np.asarray(decoded.convert("RGB"))
                cite,fields=visual_fields(photo,plate,ref,marks,rgb)
                wrong=deepcopy(plate)
                shifted,=[candidate for candidate in wrong["reading"]["lines"] if candidate["label"]==label]
                shifted["aidStationProof"]["numberOnPitch"]=3-proof["numberOnPitch"]
                self.assertNotIn("topo_line",visual_fields(photo,wrong,ref,marks,rgb)[1])
            self.assertEqual(cite["locator"]["aidStationProof"],proof)
            geometry=fields["topo_line"]["geometry"]
            staged.append((f"unit-{slot}",cite,fields,line))
            view={"slot":slot,"number":label,"source":ref["citation"]}
            with patch("website_entry_inventory.source_appearances.trace",return_value="trace") as trace:
                record_traces(None,photo["version_id"],[{"number":label,"place":entry["place"],"name":entry["name"],
                    "appearances":[view]}],plates,{("route",slot,label):geometry},{(entry["place"],label,entry["name"]):"route"})
            self.assertEqual(view["trace"],"verified")
            self.assertEqual(trace.call_args.args[3]["aidStationProof"],proof)
            group={"lines":[{"label":label,"points":geometry["points"]}]}
            with patch("website_clean_photo.blobs.read",side_effect=available.__getitem__), \
                    patch("website_clean_photo.blobs.put",side_effect=lambda retained:sha256(retained).hexdigest()):
                art,_,residual=clean({"image_blob":rendition_sha,"sha256":rendition_sha},group,plate,{})
            self.assertEqual(art["maskOutcome"],"INK_REMOVED")
            self.assertLess(residual[line["colour"]],.035)
        writes=[]
        def write(db,version,unit,entity,subject,cite,fields,counts,**kwargs):
            writes.append((subject,fields,cite,kwargs.get("placement")))
        entity={"key":str(uuid4()),"name":entry["name"],"path":[entry["place"],entry["name"]],"citation":{"locator":{}}}
        with patch("website_pitch_records.register_entities",side_effect=lambda db,reading,version:{
                val["key"]:val["key"] for val in reading["entities"]}):
            children,_=stage_pitches(None,{},"table",{"route":(entity,entry)},{"route":staged},{},write)
        self.assertEqual(len(children),2)
        grades=[values for _,values,_,_ in writes if "pitch_order" in values]
        self.assertEqual([(v.get("grade"),v["aid_grade"]) for v in grades],[("6a+","A2"),(None,"A3")])
        self.assertEqual(grades[1]["record_information"]["gradeReadings"][0]["text"],"A3 (8C+?)")
        observations=[(values["source_photo_grade"],cite["locator"]["pitchOrdinal"],placement) for _,values,cite,placement in writes
                      if "source_photo_grade" in values]
        self.assertEqual([(grade,pitch) for grade,pitch,_ in observations],[("A2",1),("A2",1),("A2+",2),("A3",2),("A3",2)])
        self.assertEqual(len({place for _,_,place in observations}),5)
        extra,=[values["source_grade_finding"] for _,values,_,_ in writes if "source_grade_finding" in values]
        self.assertEqual((extra["printed"],extra["entryGrade"]),("A2+","A3"))
        self.assertEqual(sum("topo_line" in v for _,v,_,_ in writes),4)
        if os.getenv("ROCKINGEST_ASSEMBLY_TEST_BUNDLE") and not fresh:
            self.owner_projection(entry,children,staged,writes)

    def owner_projection(self, entry, children, staged, writes):
        from foreground_website_rows import printed_grade_fields
        from rockingest_engine import climb_assembly

        source,edition,route,rock,sector=(str(uuid4()) for _ in range(5))
        citation={"sourceDocumentId":edition,"pageId":str(uuid4()),"pageNumber":1,"sourceText":"Source cliff",
                  "imageUrl":None,"locator":{},"evidenceSha256":"a"*64}
        rows,media=[],[]
        def append(subject,kind,values,cite):
            for field,value in values.items():
                c={**cite,"sourceDocumentId":edition,"pageId":citation["pageId"]}
                rows.append({"sequence":len(rows)+1,"receivedAt":"2026-12-01T10:00:00Z","fact":{
                    "sourceSubjectId":subject,"subjectKind":kind,"observationId":str(uuid4()),"revisionId":str(uuid4()),
                    "revision":1,"previousRevisionId":None,"sourceVersionId":edition,"operation":"upsert","field":field,
                    "value":value,"retractionReason":None,"visibility":"PUBLIC","uncertain":False,"verificationNote":None,
                    "citation":c,"approval":{"kind":"fact_decision"},
                    "derivation":{"origin":"SOURCE","recipe":"fixture","inputs":[],"scannerDerived":False}}})
            if drawing:=values.get("topo_line"):
                sha=drawing["imageSha256"]
                asset=str(uuid4())
                media.append({"subjectId":subject,"media":{"id":asset,"assetId":asset,"kind":"PHOTO","status":"READY",
                    "provider":"CATALOG","sha256":sha,"byteSize":100,"mimeType":"image/jpeg","revision":1,"problemIds":[]},
                    "drawing":{"photoId":asset,"photoSha256":sha,"points":drawing["geometry"]["points"]}})
        for subject,kind,name in ((route,"route",entry["name"]),(rock,"cliff","Cited Rock"),(sector,"sector","Cited Sector")):
            append(subject,kind,{"name":name},citation)
        for child,kind,parent in ((route,"route",rock),(rock,"cliff",sector)):
            append(child,kind,{"subject_relation":{"schemaVersion":1,"contract":"source.subject-relation.v1",
                                                    "relation":"parent","targetSourceSubjectId":parent}},citation)
        cell=entry["table"][0]["fields"]["Grade"]
        for kind in ("TABLE","PHOTO_CAPTION"):
            append(route,"route",printed_grade_fields(cell,kind),citation)
        for _,cite,values,_ in staged:
            append(route,"route",values,cite)
        for subject,values,cite,_ in writes:
            if subject=="route":
                append(route,"route",values,citation)
                continue
            if "subject_relation" in values:
                values={**values,"subject_relation":{**values["subject_relation"],"targetSourceSubjectId":route}}
            append(subject,"pitch",values,cite if cite.get("evidenceSha256") else citation)
        snapshot={"sourceId":source,"aliases":[],"records":[],"heads":[],"imports":[],"boundaryRecords":[]}
        data={"sourceId":source,"rows":rows,"snapshot":snapshot,"photos":media,
              "settledSubjectIds":[route,rock,sector,*children],"pendingMediaSubjects":[]}
        def assemble(subject):
            result=climb_assembly.compiler("assembleClimb",{**data,"climbSubjectId":subject})
            self.assertTrue(result["records"],result["errors"])
            return result["records"]
        def accept(records):
            existing={v["record"]["id"] for v in snapshot["records"]}
            for record in records:
                if "fields" not in record or record["id"] in existing:
                    continue
                snapshot["aliases"].extend([[alias,record["id"]] for alias in record["aliases"]])
                snapshot["records"].append({"record":{**record["fields"],"id":record["id"],"revision":1},
                                            "independent":False,"createdByHuman":False,"contributions":[],"corrections":{}})
        with patch.object(climb_assembly,"BUNDLE",Path(os.environ["ROCKINGEST_ASSEMBLY_TEST_BUNDLE"])):
            accept(assemble(route))
            ordered=[]
            for child,grade in zip(children,("A2","A3"),strict=True):
                records=assemble(child)
                pitch=records[0]["fields"]
                self.assertEqual(pitch["kind"],"PITCH")
                self.assertEqual(pitch["roped"]["aidGrade"],grade)
                self.assertEqual(pitch["climb"]["drawings"],[item["drawing"] for item in media if item["subjectId"]==child])
                if grade=="A3":
                    self.assertIsNone(pitch["grade"])
                    self.assertEqual(pitch["sourceGradeFindings"][0]["printed"],"A2+")
                ordered.append(records[0]["id"])
                accept(records)
            root=assemble(route)[0]["fields"]
        self.assertEqual(root["route"]["pitchIds"],ordered)
        self.assertTrue(root["route"]["pitchSequenceComplete"])
        self.assertEqual(root["climb"]["drawings"],[item["drawing"] for item in media if item["subjectId"]==route])
        self.assertEqual([(g["kind"],g["text"]) for g in root["information"]["gradeReadings"]],[("TABLE",cell),("PHOTO_CAPTION",cell)])


if __name__=="__main__":
    unittest.main()
