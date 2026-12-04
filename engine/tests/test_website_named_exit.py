from copy import deepcopy
from hashlib import sha256
import json
from os import environ
from pathlib import Path
import unittest
from unittest.mock import patch
from uuid import uuid4

import cv2
import numpy as np
from PIL import Image

from website_entry_inventory import inventory_rows, record_traces
from website_named_exit import named_exit, native_route, refine_named_exits
from website_photo_sources import matched_views, visual_fields
from website_pitch_records import stage


GRADES=["6b+","6c","7a"]
GRADE_TEXT="6b+, 6c, 7a (finish via Flint Ridge)"
GREEN=(16,141,61)


def scene(dx=0, wrong=None):
    h,w=580,650
    rgb=np.full((h,w,3),91,np.uint8)
    start=np.array([401+dx,502]); a=np.array([361+dx,355]); b=np.array([315+dx,225]); top=np.array([265+dx,71])
    outline=[start,a,b,top]
    curve=np.array([start,a,b,top])
    cv2.polylines(rgb,[curve],False,GREEN,5,cv2.LINE_AA)
    # The competing finish and its terminal use foreign red pigment.
    red=(225,24,17)
    cv2.line(rgb,tuple(b),(397+dx,107),red,4)
    for i,point in enumerate((a,b,top)):
        if wrong==f"station-{i+1}":
            if i==1:
                x,y=point
                cv2.line(rgb,(x-8,y+7),(x+8,y-7),red,3)
            continue
        cv2.circle(rgb,tuple(point),16,GREEN,4,cv2.LINE_AA)
        cv2.circle(rgb,tuple(point),11,(241,240,240),-1,cv2.LINE_AA)
    cv2.circle(rgb,tuple(start),22,GREEN,-1,cv2.LINE_AA)
    cv2.putText(rgb,"11.B",tuple(start+[-20,4]),cv2.FONT_HERSHEY_DUPLEX,.39,(245,245,245),1,cv2.LINE_AA)
    if wrong=="gap":
        rgb[238:275,b[0]-10:a[0]+15]=91
    frame=np.array([w,h])
    printing=[]
    for grade,p,q in zip(GRADES,outline[:-1],outline[1:],strict=True):
        x,y=np.rint((p+q)/2).astype(int)
        cv2.putText(rgb,grade,(x+6,y+5),cv2.FONT_HERSHEY_DUPLEX,.38,(245,245,245),1,cv2.LINE_AA)
        printing.append({"text":grade,"box":[(x+5)/w,(y-8)/h,(x+27)/w,(y+8)/h],"recognized":True})
    original=sha256(rgb.tobytes()).hexdigest()
    partner={"label":"44","colour":"green","originalSha256":original,
             "points":(np.array([b,top])/frame).tolist(),"stationBranch":True}
    reading={"title":"Facing north","marks":[],"printing":printing,"originalSha256":partner["originalSha256"],
             "pixels":[w,h],"lines":[partner],"sourceHolds":[],"panorama":{"pigments":{"green":GREEN,"red":red}}}
    foot={"label":"11.b","colour":"green","centre":start.tolist(),"radiusPixels":22,
          "x":start[0]/w,"y":start[1]/h,"swatch":GREEN,"originalSha256":original,
          "inkContinuations":[{"outerPoint":(start+[0,-30]).tolist()}]}
    return rgb,reading,foot,partner,outline


def catalogue_for(plates):
    entries=[]
    for label,name,kind,grade in (("11.b","Dawn variant","Multipitch",GRADE_TEXT),
                                  ("44","Flint Ridge","Single","7a"),("11","Dawn","Multipitch","A1, A2, A3")):
        tables,refs=[],[]
        for lang,digest in (("en","1"*64),("pt","2"*64)):
            cite={"language":lang,"sourceUrl":f"https://guide.test/{lang}/faces","sourceSha256":digest}
            tables.append({"citation":{**cite,"block":f"table-{label}"},
                           "fields":{"Grade":grade,"Type":kind,"#":label,"Route Name":name}})
            for slot,plate in plates.items():
                refs.append({"slot":slot,"label":label,"name":name,"slug":plate["gallery"]["slug"],"grade":grade,
                             "citation":{**cite,"block":f"gallery-{slot}"},"quote":f"{label} {name} {grade}"})
        entries.append({"place":"North face","name":name,"label":label,"table":tables,"legends":refs,"overview":[]})
    return entries


class NamedExitTests(unittest.TestCase):
    def setUp(self):
        cv2.setNumThreads(1)

    def test_explicit_choice_keeps_three_literal_grades_and_separate_named_exit(self):
        self.assertEqual(named_exit(GRADE_TEXT),{"grades":GRADES,"exit":"flint ridge"})
        self.assertEqual(named_exit("6a, 6c, 7b (saída pela Crista)")["exit"],"crista")
        self.assertIsNone(named_exit("6a, 6c, 7b (unclear finish)"))
        self.assertIsNone(named_exit("(finish via Flint Ridge)"))

    def test_native_graph_transfer_and_damaged_sources(self):
        for dx in (0,-85):
            with self.subTest(offset=dx):
                rgb,reading,foot,partner,expected=scene(dx)
                result,issue=native_route(rgb,reading,foot,[],partner,GRADES)
                self.assertIsNone(issue,result)
                self.assertEqual([x["ordinal"] for x in result["pitchObservations"]],[1,2,3])
                for i,span in enumerate(result["pitchObservations"]):
                    np.testing.assert_allclose(span["nativePoints"][0],expected[i],atol=5)
                    np.testing.assert_allclose(span["nativePoints"][-1],expected[i+1],atol=5)
                self.assertTrue(result["namedExitObservation"]["joinVerified"])
        for problem in ("gap","station-1","station-2","station-3","foreign-grade"):
            with self.subTest(erasure=problem):
                rgb,reading,foot,partner,_=scene(wrong=problem)
                if problem=="foreign-grade":
                    reading["printing"][1]["text"]="6c+"
                result,issue=native_route(rgb,reading,foot,[],partner,GRADES)
                self.assertIsNotNone(issue,result)
                self.assertFalse(result.get("namedExitObservation",{}).get("joinVerified"))

    def test_two_independent_cited_originals_and_named_partner_required(self):
        for case in ("complete","duplicate original","different partner name","foreign original","broken middle"):
            with self.subTest(case=case):
                first,second=scene(),scene(-85,wrong="gap" if case=="broken middle" else None)
                images={1:first[0],2:second[0]}
                feet={1:first[2],2:second[2]}
                caption="11.b\tDawn variant\t"+GRADE_TEXT+"\n44\tFlint Ridge\t7a\n11\tDawn\tA1, A2, A3"
                plates={slot:{"reading":data[1],"gallery":{"caption":caption,"slug":f"view-{slot}"}}
                        for slot,data in enumerate((first,second),1)}
                if case=="duplicate original":
                    second[1]["originalSha256"]=first[1]["originalSha256"]
                    second[3]["originalSha256"]=first[1]["originalSha256"]
                elif case=="foreign original":
                    second[3]["originalSha256"]="b"*64
                entries=catalogue_for(plates)
                if case=="different partner name":
                    entries[1]["name"]="Unknown Ridge"
                with patch("website_named_exit.suffix_marks",side_effect=[[feet[1]],[feet[2]]]):
                    refine_named_exits(entries,plates,images.__getitem__)
                for slot,data in plates.items():
                    reading=data["reading"]
                    self.assertEqual(reading["lines"][0]["label"],"44")
                    self.assertFalse(any(line["label"]=="11" for line in reading["lines"]))
                    if case=="complete":
                        line,=[v for v in reading["lines"] if v["label"]=="11.b"]
                        self.assertEqual(len(line["pitchSegments"]),3)
                        self.assertEqual(len(line["namedExitProof"]["pairedOriginals"]),2)
                        matches=matched_views(entries[0],plates,"https://guide.test/pt/faces",{"en","pt"})
                        self.assertEqual([match[0] for match in matches],[1,2])
                    else:
                        self.assertFalse(any(line["label"]=="11.b" for line in reading["lines"]))
                        self.assertTrue(any(hold["label"]=="11.b" for hold in reading["sourceHolds"]))

    def test_complete_source_geometry_reaches_photo_trace_and_pitch_staging(self):
        frames={1:scene(),2:scene(-85)}
        caption="11.b\tDawn variant\t"+GRADE_TEXT+"\n44\tFlint Ridge\t7a"
        plates={slot:{"reading":data[1],"gallery":{"caption":caption,"slug":f"view-{slot}"}}
                for slot,data in frames.items()}
        entry,*others=catalogue_for(plates)
        with patch("website_named_exit.suffix_marks",side_effect=[[v[2]] for v in frames.values()]):
            refine_named_exits([entry,*others],plates,lambda slot:frames[slot][0])
        primary="https://guide.test/pt/faces"
        views=matched_views(entry,plates,primary,{"en","pt"})
        self.assertEqual(len(views),2)
        proofs=[]
        geometry={}
        for slot,ref,marks in views:
            plate=plates[slot]
            line=plate["reading"]["lines"][-1]
            original=line["originalSha256"]
            photo={"id":str(slot),"version_id":"edition","sha256":original,"image_blob":original,"number":slot}
            cite,values=visual_fields(photo,plate,ref,marks,frames[slot][0])
            self.assertEqual(cite["locator"]["namedExitProof"],line["namedExitProof"])
            geom=values["topo_line"]["geometry"]
            self.assertEqual([list(p.values()) for p in geom["points"]],line["points"])
            proofs.append(("photo",cite,values,line))
            geometry["subject",slot,"11.b"]=geom
            self.assertNotIn("topo_line",visual_fields({**photo,"sha256":"a"*64},plate,ref,marks,frames[slot][0])[1])
            self.assertNotIn("topo_line",visual_fields(photo,plate,{**ref,"grade":ref["grade"].replace("Flint","Flute")},
                                                       marks,frames[slot][0])[1])
        rows=inventory_rows({"tableClimbs":[entry],"legendOnlyReadings":[]},primary)
        with patch("website_entry_inventory.source_appearances.trace",return_value="trace") as trace:
            record_traces(None,"edition",rows,plates,geometry,{("North face","11.b","Dawn variant"):"subject"})
        self.assertEqual(trace.call_count,2)
        self.assertTrue(all(call.args[3]["namedExitProof"] and call.args[4] for call in trace.call_args_list))
        entity={"key":str(uuid4()),"name":entry["name"],"path":[entry["name"]],"citation":proofs[0][1]}
        facts=[]
        def record(_,version,unit,entity,subject,cite,values,counts,**kwargs):
            facts.append((subject,values))
        with patch("website_pitch_records.register_entities",side_effect=lambda _,scope,version:{
                    entity["key"]:entity["key"] for entity in scope["entities"]}):
            children,_=stage(None,"edition","source",{"subject":(entity,entry)},{"subject":proofs},{},record)
        self.assertEqual(len(children),3)
        self.assertEqual([v["pitch_order"] for _,v in facts if "pitch_order" in v],[1,2,3])
        self.assertEqual([v["source_photo_grade"] for _,v in facts if "source_photo_grade" in v],
                         [grade for grade in GRADES for _ in frames])

    @unittest.skipUnless(environ.get("ROCKINGEST_NAMED_EXIT_ORIGINALS"),"requires archived source panoramas and captions")
    def test_actual_frames_keep_cuba_variants_separate_and_report_the_intermediate_hold(self):
        root=Path(environ["ROCKINGEST_NAMED_EXIT_ORIGINALS"])
        entries=json.loads((root/"sector-rows.json").read_bytes())["tableClimbs"]
        plates={}
        def rgb(slot):
            path=root/f"main-{slot}.jpg"
            self.assertEqual(sha256(path.read_bytes()).hexdigest(),plates[slot]["reading"]["originalSha256"])
            with Image.open(path) as image:
                return np.asarray(image.convert("RGB"))
        for slot in (6,7):
            reading=json.loads((root/f"reading-{slot}.json").read_bytes())
            plates[slot]={"reading":reading,"gallery":{"caption":reading["caption"],"slug":reading["slug"]}}
        incumbents={slot:p["reading"]["lines"][:] for slot,p in plates.items()}
        without_companion=[e for e in entries if not (e['label']=='15' and e['place']=='Espinhaço')]
        self.assertEqual(refine_named_exits(without_companion,plates,rgb),[6,7])
        expected={6:([5292.5,2644.5],[4818.5,1995],[4698,1181.5]),7:([3530.5,2744],[2956,1633.5],[2775,329.5])}
        measured=[]
        for slot,plate in plates.items():
            reading=plate["reading"]
            self.assertFalse(any(line["label"]=="15.a" for line in incumbents[slot]))
            self.assertEqual(reading["lines"],incumbents[slot])
            hold,=[h for h in reading["sourceHolds"] if h.get("label")=="15.a" and h["code"].startswith("named_exit_")]
            self.assertEqual(hold["ground"]["label"],"15.a")
            self.assertEqual(hold["ground"]["colour"],"green")
            self.assertTrue(hold["ground"]["decimalPointBox"])
            np.testing.assert_allclose(hold["ground"]["centre"],expected[slot][0],atol=5)
            measured.append(hold)
            exit=hold["namedExitObservation"]
            self.assertEqual(exit["namedRouteLabel"],"28")
            self.assertEqual(exit["photographedGrade"]["grade"],"7b")
            self.assertFalse(exit["joinVerified"])
            np.testing.assert_allclose(exit["to"]["centre"],expected[slot][2],atol=6)
            if hold["pitchObservations"]:
                lower,=hold["pitchObservations"]
                self.assertEqual(lower["ordinal"],1)
                self.assertEqual(lower["photographedGrade"]["grade"],"7a+")
                np.testing.assert_allclose(lower["to"]["centre"],expected[slot][1],atol=6)
        self.assertTrue(measured[1]["pitchObservations"])
        self.assertEqual(measured[1]["code"],"named_exit_intermediate_pigment_connection_unverified")
        self.assertTrue(measured[1]["intermediateGaps"])
        base,variant=[e for e in entries if e["place"]=="Espinhaço" and e["label"] in {"15","15.a"}]
        if variant["label"]=="15":
            variant,base=base,variant
        rows=inventory_rows({"tableClimbs":[base,variant],"legendOnlyReadings":[]},variant["table"][0]["citation"]["sourceUrl"])
        identity={(r["place"],r["number"],r["name"]):r["number"] for r in rows}
        with patch("website_entry_inventory.source_appearances.trace",return_value="trace") as trace:
            record_traces(None,"edition",rows,plates,{},identity)
        marked=[v for row in rows if row["number"]=="15.a" for v in row["appearances"] if v["slot"] in (6,7)]
        self.assertEqual([(v["visibility"],v["trace"]) for v in marked],[("visible","blocked")]*2)
        self.assertTrue(all(call.args[4] is None for call in trace.call_args_list))
