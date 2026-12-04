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
from website_aid_stations import aid_sequence, aid_word, observe_aid_paths, register_aid_paths
from website_clean_photo import clean
from website_entry_inventory import record_traces
from website_grade_intervals import register_grade_intervals
from website_photo_sources import matched_views, visual_fields
from website_pitch_records import stage as stage_pitches
from website_station_spans import register_station_spans
from website_swatch_numbers import RECIPE as SWATCH_RECIPE


ROOT=Path(__file__).resolve().parents[2]
ROW={"label":"46","name":"Small Roof","grade":"5c/A0, A3"}


def drawn_plate(mode="plain", offset=0, sha="a"*64):
    rgb=np.full((640,540,3),[96,87,77],np.uint8)
    own=(114,49,188)
    other=(13,150,84)
    x,y=rgb.shape[1::-1]
    def p(a,b):
        return a+offset,b
    def stroke(points,colour=own):
        cv2.polylines(rgb,[np.asarray([p(*point) for point in points])],False,colour,5)
    def ring(a,b,colour):
        cv2.circle(rgb,p(a,b),8,(247,247,247),-1)
        cv2.circle(rgb,p(a,b),9,colour,4)
    stroke([(278,494),(269,460),(257,432),(255,413),(244,399),(232,362)])
    stroke([(232,362),(224,329),(220,311),(218,293)])
    stroke([(218,293),(219,265),(220,225),(223,178)],other if mode=="cross_colour" else own)
    ring(278,494,other)
    if mode!="missing_middle":
        ring(232,362,own)
    if mode=="wrong_ring":
        ring(190,178,other)
    else:
        ring(223,178,other)
    if mode=="broken":
        cv2.rectangle(rgb,p(207,239),p(230,260),(96,87,77),-1)
    if mode=="fork":
        stroke([(218,283),(193,247),(169,205),(165,181)])
        ring(165,181,other)
    centre=p(255+44*(mode=="displaced"),413)
    cv2.circle(rgb,centre,16,own,-1)
    cv2.putText(rgb,"46",(centre[0]-11,centre[1]+6),cv2.FONT_HERSHEY_SIMPLEX,.57,(248,248,248),2)
    box=[(217+offset)/x,279/y,(247+offset)/x,299/y]
    if mode!="no_grade":
        cv2.putText(rgb,"A3",p(216,296),cv2.FONT_HERSHEY_SIMPLEX,.63,(249,249,249),2)
    swatch={"recipe":SWATCH_RECIPE,"colour":"violet","originalSha256":sha,"legend":ROW,"label":ROW["label"],
            "x":centre[0]/x,"y":centre[1]/y,"radiusPixels":16,"inkContinuations":[{},{}]}
    reading={"marks":[],"lines":[],"held":[],"originalSha256":sha,"pixels":[x,y],"title":"Original",
             "printing":[{"text":"A3","recognized":True,"box":box}] if mode!="no_grade" else [],
             "panorama":{"pigments":{"violet":own,"green":other}},
             "swatchNumerals":[swatch] if mode!="unbound" else [{**swatch,"originalSha256":"f"*64}]}
    return rgb,reading


def sources(label, name, grade, slots):
    citations=[{"sourceUrl":f"https://guide.test/{lang}/topo","sourceSha256":c*64,"language":lang,"block":"8"}
               for lang,c in (("pt","c"),("en","d"))]
    table=[{"fields":{"Type":"Multipitch","Grade":grade,"#":label,"Route Name":name},"citation":c} for c in citations]
    caption=f"{label}\t{name}\t{grade}"
    legends=[{"label":label,"name":name,"grade":grade,"slot":slot,"slug":f"plate-{slot}","quote":caption,
              "citation":{**c,"block":str(slot)}} for slot in slots for c in citations]
    return {"label":label,"name":name,"place":"Guide face","table":table,"legends":legends,"overview":[]}


def dense(points):
    return np.concatenate([np.linspace(a,b,max(2,int(np.linalg.norm(b-a)*3)+1)) for a,b in zip(points,points[1:])])


class AidPathTests(unittest.TestCase):
    def plates(self, mode="plain"):
        plates={}
        item=sources(ROW["label"],ROW["name"],ROW["grade"],(2,3))
        for slot,sha in ((2,"a"*64),(3,"b"*64)):
            rgb,reading=drawn_plate(mode=mode,offset=10*(slot-2),sha=sha)
            observe_aid_paths(rgb,reading,[ROW],sha)
            plates[slot]={"gallery":{"slug":f"plate-{slot}","caption":item["legends"][2*(slot-2)]["quote"]},"reading":reading}
        return item,plates

    def test_artwork_with_another_number_colour_and_layout_requires_both_views(self):
        item,plates = self.plates()
        self.assertEqual(register_aid_paths([item],plates),[2,3])
        for plate in plates.values():
            line,=plate["reading"]["lines"]
            self.assertEqual(line["label"],"46")
            lower,upper=line["pitchSegments"]
            self.assertEqual(lower[-1],upper[0])
            self.assertEqual(line["points"],lower+upper[1:])
            self.assertEqual(line["aidStationProof"]["upperPhotographedGrade"]["grade"],"A3")
            self.assertEqual(len(line["aidStationProof"]["pairedViews"]),2)
        self.assertEqual(register_aid_paths([item],plates),[])
        self.assertTrue(all(len(p["reading"]["lines"])==1 for p in plates.values()))

    def test_disconnected_shifted_discs_wrong_coloured_or_competing_stations_hold(self):
        for mode in ("displaced","broken","missing_middle","wrong_ring","cross_colour","fork","unbound"):
            with self.subTest(mode=mode):
                item,plates=self.plates(mode)
                self.assertEqual(register_aid_paths([item],plates),[])
                self.assertTrue(all(not p["reading"]["lines"] for p in plates.values()))
                if mode!="unbound":
                    for plate in plates.values():
                        hold,=plate["reading"]["held"]
                        self.assertEqual(hold["originalSha256"],plate["reading"]["originalSha256"])
                        self.assertTrue(hold["code"].startswith("aid_station_"))

    def test_photo_captions_and_table_have_independent_source_scope(self):
        item,plates=self.plates()
        for issue in ("caption","table","same_original","ambiguous_placement","different_upper_grade"):
            with self.subTest(issue=issue):
                candidate,views=deepcopy(item),deepcopy(plates)
                if issue=="caption":
                    candidate["legends"][1]["grade"]="5c/A0, A2"
                elif issue=="table":
                    candidate["table"][1]["fields"]["Grade"]="5c/A0, A2"
                elif issue=="same_original":
                    views[3]["reading"]=deepcopy(views[2]["reading"])
                elif issue=="different_upper_grade":
                    views[3]["reading"]["aidStationCandidates"][0]["aidStationProof"]["upperPhotographedGrade"]["grade"]="A2"
                entries=[candidate,deepcopy(candidate)] if issue=="ambiguous_placement" else [candidate]
                self.assertEqual(register_aid_paths(entries,views),[])
                self.assertTrue(all(not p["reading"]["lines"] for p in views.values()))

    def test_literal_route_geometry_may_stand_while_the_upper_word_remains_unread(self):
        item,plates=self.plates("no_grade")
        self.assertEqual(register_aid_paths([item],plates),[2,3])
        for plate in plates.values():
            line,=plate["reading"]["lines"]
            self.assertIsNone(line["aidStationProof"]["upperPhotographedGrade"])
            hold,=plate["reading"]["held"]
            self.assertEqual(hold["code"],"aid_station_upper_printed_grade_unbound")
            write=lambda *a,**kw: None
            with patch("website_pitch_records.register_entities") as create:
                children,_=stage_pitches(None,{},"text",{"route":({"citation":{}},item)},
                    {"route":[("photo",{"locator":{"sourceOriginalSha256":line["originalSha256"]}},{},line)]},{},write)
            self.assertEqual(children,{})
            create.assert_not_called()
        path=np.array([[20,y] for y in range(120,0,-1)])
        self.assertIsNone(aid_word(path,[({"text":"V","recognized":True},np.array([[19,50],[30,68]])),
                                        ({"text":"A3","recognized":True},np.array([[28,48],[38,58]]))],10))
        self.assertEqual(aid_sequence("5c/A0, A2, A3"),[])
        self.assertEqual(aid_sequence("5c/A0, A2 (7b?)"),["5c/A0","A2 (7b?)"])
        self.assertEqual(aid_sequence("5c/A0, A2 (7b)"),[])


@unittest.skipUnless(os.getenv("ROCKINGEST_ASSEMBLY_TEST_BUNDLE"),"requires the pinned assembler")
class OwnerAidPathTests(unittest.TestCase):
    def test_owner_projection_preserves_rock_pitches_source_grades_and_distinct_drawings(self):
        from foreground_website_rows import printed_grade_fields
        from rockingest_engine import climb_assembly

        entry,plates=AidPathTests().plates()
        self.assertEqual(register_aid_paths([entry],plates),[2,3])
        source,edition,route,rock,sector=(str(uuid4()) for _ in range(5))
        cite={"sourceDocumentId":edition,"pageId":str(uuid4()),"pageNumber":1,"sourceText":"Source cliff",
              "imageUrl":None,"locator":{},"evidenceSha256":"a"*64}
        entity={"key":route,"kind":"route","name":entry["name"],"citation":cite,"path":[entry["place"],entry["name"]]}
        rows,media,staged=[],[],[]

        def fact(subject,kind,field,value,citation=cite):
            record={"sourceSubjectId":subject,"subjectKind":kind,"observationId":str(uuid4()),
                    "revisionId":str(uuid4()),"revision":1,"previousRevisionId":None,"sourceVersionId":edition,
                    "operation":"upsert","field":field,"value":value,"retractionReason":None,"visibility":"PUBLIC",
                    "uncertain":False,"verificationNote":None,"citation":citation,"approval":{"kind":"fact_decision"},
                    "derivation":{"origin":"SOURCE","recipe":"test-reading","inputs":[],"scannerDerived":False}}
            rows.append({"sequence":len(rows)+1,"receivedAt":"2026-12-01T10:00:00Z","fact":record})

        def write(db,version,unit,entity,subject,citation,fields,counts,**kwargs):
            if "topo_line" in fields:
                photo_sha=fields["topo_line"]["imageSha256"]
                asset=str(uuid4())
                media.append({"subjectId":subject,"media":{"id":asset,"assetId":asset,"kind":"PHOTO","status":"READY",
                    "provider":"CATALOG","sha256":photo_sha,"byteSize":100,"mimeType":"image/jpeg","revision":1,"problemIds":[]},
                    "drawing":{"photoId":asset,"photoSha256":photo_sha,"points":fields["topo_line"]["geometry"]["points"]}})
            for field,value in fields.items():
                fact(subject,entity["kind"],field,value,citation)

        for subject,kind,name in ((route,"route",entry["name"]),(rock,"cliff","Cited Rock"),(sector,"sector","Cited Sector")):
            fact(subject,kind,"name",name)
        for child,kind,parent in ((route,"route",rock),(rock,"cliff",sector)):
            fact(child,kind,"subject_relation",{"schemaVersion":1,"contract":"source.subject-relation.v1",
                 "relation":"parent","targetSourceSubjectId":parent})
        for kind in ("TABLE","PHOTO_CAPTION"):
            write(None,{},"source",entity,route,cite,printed_grade_fields(ROW["grade"],kind),{})
        for slot,ref,marks in matched_views(entry,plates,entry["table"][0]["citation"]["sourceUrl"],{"pt","en"}):
            reading=plates[slot]["reading"]
            sha=reading["originalSha256"]
            rgb,_=drawn_plate(offset=10*(slot-2),sha=sha)
            photo={"id":str(uuid4()),"version_id":edition,"number":slot,"sha256":sha,"image_blob":sha}
            cited,fields=visual_fields(photo,plates[slot],ref,marks,rgb)
            self.assertIn("topo_line",fields)
            write(None,{},"photo",entity,route,cited,fields,{})
            staged.append(("photo",cited,fields,reading["lines"][0]))
        with patch("website_pitch_records.register_entities",side_effect=lambda db,graph,version:{
                e["key"]:e["key"] for e in graph["entities"]}):
            children,_=stage_pitches(None,{},"table",{route:(entity,entry)},{route:staged},{},write)
        self.assertEqual(len(children),2)
        snapshot={"sourceId":source,"aliases":[],"records":[],"heads":[],"imports":[],"boundaryRecords":[]}
        data={"sourceId":source,"rows":rows,"snapshot":snapshot,"photos":media,
              "settledSubjectIds":[route,rock,sector,*children],"pendingMediaSubjects":[]}

        def assemble(subject):
            try:
                result=climb_assembly.compiler("assembleClimb",{**data,"climbSubjectId":subject})
            except climb_assembly.CompilerFailure as error:
                self.fail(error.detail)
            self.assertTrue(result["records"],result["errors"])
            return result["records"]

        def owner_receives(records):
            for record in records:
                if "fields" not in record or any(state["record"]["id"]==record["id"] for state in snapshot["records"]):
                    continue
                snapshot["aliases"].extend([[alias,record["id"]] for alias in record["aliases"]])
                snapshot["records"].append({"record":{**record["fields"],"id":record["id"],"revision":1},"createdByHuman":False,
                                            "contributions":[],"corrections":{},"independent":False})

        with patch.object(climb_assembly,"BUNDLE",Path(os.environ["ROCKINGEST_ASSEMBLY_TEST_BUNDLE"])):
            root=assemble(route)
            self.assertEqual(root[0]["fields"]["route"]["pitchIds"],[])
            owner_receives(root)
            ordered=[]
            for child,grade in zip(children,("A0","A3"),strict=True):
                records=assemble(child)
                pitch=records[0]["fields"]
                self.assertEqual(pitch["kind"],"PITCH")
                self.assertEqual(pitch["roped"]["aidGrade"],grade)
                self.assertEqual(pitch["climb"]["rockId"],root[0]["fields"]["climb"]["rockId"])
                self.assertEqual(pitch["climb"]["drawings"],[item["drawing"] for item in media if item["subjectId"]==child])
                ordered.append(records[0]["id"])
                owner_receives(records)
            record=assemble(route)[0]["fields"]
        self.assertEqual(record["route"]["pitchIds"],ordered)
        self.assertTrue(record["route"]["pitchSequenceComplete"])
        self.assertEqual(record["climb"]["drawings"],[item["drawing"] for item in media if item["subjectId"]==route])
        self.assertEqual([(g["kind"],g["text"]) for g in record["information"]["gradeReadings"]],
                         [("TABLE",ROW["grade"]),("PHOTO_CAPTION",ROW["grade"])])


@unittest.skipUnless(os.getenv("ROCKINGEST_AID_STATIONS_SOURCE"),"requires frozen originals and their bilingual roster")
class OriginalAidPathTests(unittest.TestCase):
    def test_normal_optics_stage_distinct_pitches_and_clean_both_registered_views(self):
        from numbered_photo_lines import glyphs
        source=Path(os.environ["ROCKINGEST_AID_STATIONS_SOURCE"]).resolve()
        gold_path=Path(os.getenv("ROCKINGEST_AID_STATIONS_GOLD",ROOT/"scripts/qualification/gold/cabo-espinhaco-paralelismos-v1.json"))
        reference=json.loads(gold_path.read_bytes())
        label=reference["printedNumber"]
        rows=json.loads((source/"sector-rows.json").read_bytes())["tableClimbs"]
        entry=next(r for r in rows if (r["label"],r["name"])==(label,reference["printedName"]))
        available={}
        for key,frame in reference["plates"].items():
            slot=int(key)
            raw=(source/f"main-{slot}.jpg").read_bytes()
            self.assertEqual(sha256(raw).hexdigest(),frame["originalSha256"])
            available[frame["originalSha256"]]=raw
        specimens,plates={},{}
        glyphs.cache_clear()
        self.addCleanup(glyphs.cache_clear)
        cv2.setNumThreads(1)
        with patch("numbered_photo_lines.Path",return_value=source/"receiver-fonts"):
            self.assertTrue(glyphs())
        for key,frame in reference["plates"].items():
            slot=int(key)
            gallery=json.loads((source/f"reading-{slot}.json").read_bytes())
            single={a["label"] for r in rows if r.get("table") and all(t["fields"]["Type"].strip().casefold()=="single"
                    for t in r["table"]) for a in r["legends"] if a["slot"]==slot}
            reading=inspect_original(available[frame["originalSha256"]],frame["originalSha256"],gallery,
                                     type_specimens=specimens,single_pitch_labels=single)
            reading.update(originalSha256=frame["originalSha256"],title="Captured publisher topo")
            plates[slot]={"gallery":gallery,"reading":reading}
        register_station_spans(rows,plates)
        register_grade_intervals(rows,plates)
        before={slot:deepcopy(plate["reading"]["lines"]) for slot,plate in plates.items()}
        self.assertTrue(all(not any(line["label"]==label for line in lines) for lines in before.values()))
        self.assertTrue(all({"5","12","23"}<={line["label"] for line in lines} for lines in before.values()))
        self.assertEqual(register_aid_paths(rows,plates),sorted(plates))
        views=matched_views(entry,plates,entry["table"][0]["citation"]["sourceUrl"],{"pt","en"})
        self.assertEqual(len(views),len(plates))
        staged=[]
        for slot,ref,marks in views:
            frame=reference["plates"][str(slot)]
            plate=plates[slot]
            self.assertEqual([line for line in plate["reading"]["lines"] if line["label"] not in (label,"24")],before[slot])
            held={issue.get("label") for issue in plate["reading"]["held"]}
            self.assertIn("15",held)
            [line]=[run for run in plate["reading"]["lines"] if run["label"]==label]
            word=line["aidStationProof"]["upperPhotographedGrade"]
            self.assertEqual(word["grade"] if word else None,"A2")
            width,height=frame["pixels"]
            scale=np.array([1000,1000*height/width])
            for run,gold in zip(line["pitchSegments"],frame["pitchPaths"],strict=True):
                actual,expected=dense(np.array(run)*scale),dense(np.array(gold))
                self.assertLess(float(cKDTree(actual).query(expected)[0].max()),reference["toleranceAtWidth1000"])
                self.assertLess(float(cKDTree(expected).query(actual)[0].max()),reference["toleranceAtWidth1000"])
            self.assertGreater(float(cKDTree(dense(np.array(line["points"])*scale)).query(frame["wrongStations"])[0].min()),
                               reference["toleranceAtWidth1000"])
            original=frame["originalSha256"]
            with Image.open(io.BytesIO(available[original])) as img:
                rendition=img.convert("RGB")
                rendition.thumbnail((2400,2400))
                encoded=io.BytesIO()
                rendition.save(encoded,"JPEG",quality=92)
            projected=sha256(encoded.getvalue()).hexdigest()
            available[projected]=encoded.getvalue()
            photo={"id":"photo","version_id":str(uuid4()),"number":slot,"sha256":original,"image_blob":projected}
            with Image.open(io.BytesIO(available[projected])) as image:
                cite,fields=visual_fields(photo,plate,ref,marks,np.asarray(image.convert("RGB")))
            self.assertIn("aidStationProof",cite["locator"])
            geometry=fields["topo_line"]["geometry"]
            staged.append((f"unit-{slot}",cite,fields,line))
            view={"slot":slot,"number":label,"source":ref["citation"]}
            with patch("website_entry_inventory.source_appearances.trace",return_value="trace") as trace:
                record_traces(None,photo["version_id"],[{"number":label,"place":entry["place"],"name":entry["name"],
                    "appearances":[view]}],plates,{("route",slot,label):geometry},{(entry["place"],label,entry["name"]):"route"})
            self.assertEqual(view["trace"],"verified")
            self.assertEqual(trace.call_args.args[3]["aidStationProof"],line["aidStationProof"])
            with patch("website_clean_photo.blobs.read",side_effect=available.__getitem__), \
                    patch("website_clean_photo.blobs.put",side_effect=lambda data:sha256(data).hexdigest()):
                art,_,residual=clean({"image_blob":projected,"sha256":projected},{"lines":[{"label":label,"points":geometry["points"]}]},plate,{})
                wrong=deepcopy(geometry["points"])
                wrong[-1]["x"]+=.025
                with self.assertRaisesRegex(ValueError,"differs from its measured source segment"):
                    clean({"image_blob":projected,"sha256":projected},{"lines":[{"label":label,"points":wrong}]},plate,{})
            self.assertEqual(art["maskOutcome"],"INK_REMOVED")
            self.assertLess(residual[line["colour"]],.035)
        self.assertEqual(len(staged),2)
        writes=[]
        def write(db,version,unit,entity,subject,cite,fields,counts,**kwargs):
            writes.append((subject,fields,cite))
        entity={"key":str(uuid4()),"name":entry["name"],"path":[entry["place"],entry["name"]],
                "citation":{"locator":{}}}
        with patch("website_pitch_records.register_entities",side_effect=lambda db,reading,version:{
                reading["entities"][0]["key"]:reading["entities"][0]["key"]}):
            children,_=stage_pitches(None,{},"table",{"route":(entity,entry)},{"route":staged},{},write)
        self.assertEqual(len(children),2)
        self.assertEqual([w[1]["aid_grade"] for w in writes if "aid_grade" in w[1]],["A1","A2"])
        self.assertEqual([w[1]["source_photo_grade"] for w in writes if "source_photo_grade" in w[1]],["A2","A2"])
        self.assertEqual(sum("topo_line" in w[1] for w in writes),4)


    @unittest.skipUnless(os.getenv("ROCKINGEST_AID_STATIONS_RETAINED"),"requires frozen packaged reader observations")
    def test_fragmented_packaged_lettering_cannot_connect_to_the_neighbouring_upper_stroke(self):
        from rockingest_engine.web_sector_reading import caption_rows
        from website_plate_evidence import refine_plates

        source=Path(os.environ["ROCKINGEST_AID_STATIONS_SOURCE"])
        witness=Path(os.environ["ROCKINGEST_AID_STATIONS_RETAINED"])
        rows=json.loads((source/"sector-rows.json").read_bytes())["tableClimbs"]
        plates={}
        def rgb(slot):
            with Image.open(source/f"main-{slot}.jpg") as photo:
                return np.asarray(photo.convert("RGB"))
        for slot in (6,7):
            reading=json.loads((witness/f"actual-gallery-{slot}.json").read_bytes())
            sha=sha256((source/f"main-{slot}.jpg").read_bytes()).hexdigest()
            self.assertEqual(reading["originalSha256"],sha)
            self.assertFalse(any(line["label"]=="25" for line in reading["lines"]))
            self.assertTrue(any(hold.get("label")=="25" and hold["code"]=="panorama_swatch_trace_unverified"
                                for hold in reading["held"]))
            gallery={"slug":reading["slug"],"caption":reading["caption"]}
            plates[slot]={"reading":reading,"gallery":gallery}
            observe_aid_paths(rgb(slot),reading,list(caption_rows(gallery["caption"])),sha)
        refine_plates(plates,rgb)
        self.assertEqual(register_aid_paths(rows,plates),[6,7])
        [line]=[run for run in plates[6]["reading"]["lines"] if run["label"]=="25"]
        self.assertAlmostEqual(line["points"][-1][0]*1000,674.61,delta=4.)
        self.assertGreater(abs(line["points"][-1][0]*1000-659.35),9.)


if __name__=="__main__":
    unittest.main()
