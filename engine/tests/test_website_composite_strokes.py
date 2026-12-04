from collections import Counter
from copy import deepcopy
from hashlib import sha256
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from foreground_website_rows import stage_composite_views
from rockingest_engine import source_appearances
from rockingest_engine.db import digest
from website_composite_strokes import trace_panel
from website_entry_inventory import record_traces


PAINT = {"cyan":(24,225,222),"yellow":(240,226,23),"red":(250,35,27),"blue":(40,25,242)}


def specimen(case="valid"):
    rgb=np.full((470,620,3),91,np.uint8)
    cyan=[(186,366),(207,339),(219,307),(224,280),(224,232),(242,176),(258,122)]
    yellow=[(207,339),(234,313),(251,292),(262,258),(267,207),(285,173),(303,157),(308,116)]
    for paint,path in (("cyan",cyan),("yellow",yellow)):
        if case=="bad_contact" and paint=="yellow":
            path=path[1:]
        cv2.polylines(rgb,[np.asarray(path)],False,PAINT["blue" if case=="foreign" and paint=="yellow" else paint],1,cv2.LINE_AA)
    for p,paint in ((cyan[0],"red"),(cyan[-1],"cyan"),(yellow[-1],"yellow")):
        if case!="no_terminal" or paint!="yellow":
            cv2.circle(rgb,p,4,PAINT[paint],-1,cv2.LINE_AA)
    # White annotated traversal, unrelated parallel ink, and paint outside the panel.
    for x in range(188,310,11):
        cv2.line(rgb,(x,365),(x+4,367),(225,225,225),1,cv2.LINE_AA)
    cv2.line(rgb,(92,180),(92,340),PAINT["yellow"],2,cv2.LINE_AA)
    cv2.line(rgb,(455,141),(455,352),PAINT["yellow"],3,cv2.LINE_AA)
    if case=="erased":
        rgb[216:242,253:285]=91
    if case=="fork":
        cv2.polylines(rgb,[np.asarray([(262,258),(282,238),(312,225),(342,177)])],False,PAINT["yellow"],1,cv2.LINE_AA)
        cv2.circle(rgb,(342,177),4,PAINT["yellow"],-1,cv2.LINE_AA)
    marks,rows=[],[]
    for i,(label,paint,name,point,near) in enumerate((
            ("62","cyan","Rib",(190,251),[219,231,228,275]),
            ("34","yellow","Corner",(281,252),[256,231,270,275]),
            ("77","red","Dihedral",(167,290),[155,275,177,315]))):
        x,y=point
        cv2.putText(rgb,label,(x,y),cv2.FONT_HERSHEY_DUPLEX,.63,PAINT[paint],2,cv2.LINE_AA)
        keybox=[80,36+i*16,190,49+i*16]
        marks.append({"number":label,"pigment":paint,"box":[x,y-14,x+26,y+1],"nearbyPigmentBox":near,
                      "colourKey":{"number":label,"box":keybox}})
        rows.append({"number":label,"name":name,"box":keybox,
                     "text":f"{label} - {name}, "+("24m+60m, L1: 6b; L2: 6c" if paint=="red" else "29m, 5c?")})
    return rgb,{"box":[61,103,418,423],"id":"pane-id","numerals":marks,
                "colourKeyRows":[mark["colourKey"] for mark in marks],
                "legend":{"box":[61,18,418,99],"rows":rows}}


class CompositeStrokeRulesTests(unittest.TestCase):
    def setUp(self):
        cv2.setNumThreads(1)

    def test_scoped_synthetic_itinerary_and_shared_foot_fail_closed_on_damaged_ink(self):
        for case in ("valid","bad_contact","foreign","erased","fork","no_terminal"):
            with self.subTest(case=case):
                image,panel=specimen(case)
                strokes,held=trace_panel(image,panel,sha256(image.tobytes()).hexdigest())
                by_number={line["number"]:line for line in strokes}
                self.assertEqual(set(by_number),{"34","62"} if case=="valid" else {"62"})
                red = next(issue for issue in held if issue["number"]=="77")
                self.assertEqual(red["reason"],"complete_historical_itinerary_unverified")
                direct=by_number["62"]
                self.assertLess(np.linalg.norm(np.asarray(direct["points"][0])-[186,366]),3)
                self.assertLess(np.linalg.norm(np.asarray(direct["points"][-1])-[258,122]),3)
                if case=="valid":
                    shared=by_number["34"]
                    self.assertLess(np.linalg.norm(np.asarray(shared["points"][-1])-[308,116]),3)
                    self.assertEqual(shared["stationStart"],direct["stationStart"])
                    self.assertEqual(shared["sharedLower"]["peerNumber"],"62")
                    self.assertTrue(all(185<=x<=310 and 114<=y<=368 for x,y in shared["points"]))

    def test_distinct_panels_for_the_same_subject_and_original_stage_separately(self):
        image,panel=specimen()
        width=460
        image=np.hstack((image[:,:width],image[:,:width]))
        original=sha256(image.tobytes()).hexdigest()

        def move(rectangle):
            return (np.asarray(rectangle)+[width,0,width,0]).tolist()

        shifted=deepcopy(panel)
        shifted["box"]=move(shifted["box"])
        for mark in shifted["numerals"]:
            for key in ("box","nearbyPigmentBox"):
                mark[key]=move(mark[key])
            mark["colourKey"]["box"]=move(mark["colourKey"]["box"])
        for row in shifted["legend"]["rows"]:
            row["box"]=move(row["box"])
        shifted["legend"]["box"]=move(shifted["legend"]["box"])
        views=[]
        for item in (panel,shifted):
            item["id"]=digest([original,item["box"]])
            strokes,_=trace_panel(image,item,original)
            path=next(stroke for stroke in strokes if stroke["number"]=="62")
            mark=next(mark for mark in item["numerals"] if mark["number"]=="62")
            views.append({"slot":2,"number":"62","source":{"sourceUrl":"https://guide.test/face"},
                          "panel":{"panelId":item["id"],"panelBox":item["box"],"originalSha256":original,
                                   "pixels":[width*2,image.shape[0]],"numeral":mark,"solidStroke":path,
                                   "legendBox":item["legend"]["box"]}})
        photo={"id":"photo","version_id":"edition","number":102,"sha256":original,"image_blob":"f"*64}
        bindings,counts={},Counter()
        with patch("foreground_website_rows.persist") as persist:
            stage_composite_views(None,{"id":"edition"},{"key":"climb","kind":"route","name":"Rib"},"subject",views,
                                  {},None,{2:(photo,"unit")},bindings,counts)
        self.assertEqual(counts,{"rock_photo":2,"topo_line":2})
        self.assertEqual(len({call.kwargs["slot"] for call in persist.call_args_list}),4)
        self.assertEqual(len(bindings),2)
        self.assertEqual(len({call.args[3]["value"]["geometry"]["points"][0]["x"]
                              for call in persist.call_args_list if call.args[3]["field"]=="topo_line"}),2)
        row={"place":"Wall","number":"62","name":"Rib","appearances":views}
        with patch.object(source_appearances,"trace",side_effect=["first","second"]) as trace:
            record_traces(None,"edition",[row],{},bindings,{("Wall","62","Rib"):"subject"})
        self.assertEqual(len({call.args[2] for call in trace.call_args_list}),2)
        self.assertTrue(all(view["trace"]=="verified" for view in views))
