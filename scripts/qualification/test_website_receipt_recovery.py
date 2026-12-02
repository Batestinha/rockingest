"""Regression cases for numbered entries that could not reach the owner on Cabo."""
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from website_ascending_stations import ascending_stroke
from website_entry_inventory import record_traces
from website_plate_evidence import printed_roster, standalone_boulders
from website_unnamed import roster_name_omission


def mark(label):
    return dict(label=label,ocr=label,glyph=label,ocrConfidence=90,glyphScore=.95)


class ReceiptRecoveryTests(unittest.TestCase):
    def test_overview_with_a_competing_name_does_not_close_the_name_question(self):
        from website_unnamed import overview_name_pages
        fields={"#":"2.1","Name":"?","Grade":"Proj."}
        block=dict(kind="row",key="4",headings=["Boulder Pedra"],headers=list(fields),cellValues=list(fields.values()))
        doc=dict(originalSha256="capture",blocks=[block])
        entry=dict(place="Pedra",label="2.1",overview=[dict(fields=fields,citation={
            "sourceUrl":"catalogue","sourceSha256":"capture","block":"4"})])
        self.assertEqual(overview_name_pages(entry,"Proj.",{"catalogue":doc}),["capture"])
        block["cellValues"][1]="Named on the overview"
        self.assertIsNone(overview_name_pages(entry,"Proj.",{"catalogue":doc}))

    def test_unaccounted_number_or_clipped_paint_prevents_an_absence(self):
        image=np.zeros((220,400,3),np.uint8)
        marks=[]
        for i,x in enumerate((55,160,265),1):
            cv2.line(image,(x,120),(x+18,60),(0,0,240),3)
            cv2.circle(image,(x,130),12,(0,0,240),-1)
            cv2.putText(image,str(i),(x-4,134),cv2.FONT_HERSHEY_SIMPLEX,.38,(250,250,250),1)
            marks.append(dict(mark(str(i)),colour="blue",x=x/400,y=130/220,radiusPixels=12))
        reading=dict(originalSha256="source",marks=marks)
        self.assertEqual(printed_roster(image,reading)["labels"],["1","2","3"])
        unnumbered=image.copy()
        cv2.line(unnumbered,(0,45),(55,45),(0,0,240),3)
        self.assertIsNone(printed_roster(unnumbered,reading))
        cv2.circle(image,(342,100),12,(230,220,0),-1)
        cv2.putText(image,"4",(336,106),cv2.FONT_HERSHEY_SIMPLEX,.55,(255,255,255),2)
        self.assertIsNone(printed_roster(image,reading))

    def test_a_grade_does_not_name_a_numbered_route(self):
        pages={lang:{"originalSha256":lang} for lang in ("pt","en")}
        caption="4 Other 7B\n4.1 ? 6C+"
        plates={n:{"gallery":{"slug":str(n),"caption":caption},"reading":{"originalSha256":str(n)}} for n in (1,2)}
        refs=[dict(slot=n,name=None,label="4.1",slug=str(n),quote="4.1 ? 6C+",citation={"language":lang})
              for n in plates for lang in pages]
        entry=dict(place="Stone",label="4.1",name=None,legends=refs,table=[])
        descriptions={"Boulder Stone":[caption]}
        def read():
            return roster_name_omission(entry,pages,plates,[],descriptions,None,"map")
        proof=read()
        self.assertEqual((proof["grade"],proof["photos"]),("6C+",["1","2"]))
        refs[1]["quote"]="4.1 Other 6C+"
        self.assertIsNone(read())
        refs[1]["quote"]="4.1 ? 6C+"
        plates[2]["reading"]["originalSha256"]="1"
        self.assertIsNone(read())
        entry["table"]=[{"citation":{"language":lang},"publisherRecord":{"sourceRowId":"row"},
                         "fields":{"Route Name":"?","Grade":"6C+"}} for lang in pages]
        self.assertEqual(read()["sourceRowId"],"row")
        descriptions["Boulder Stone"][0]+="\n4.1 Another 6C+"
        self.assertIsNone(read())

    def test_directed_stroke_accepts_convergence_and_holds_an_upward_fork(self):
        ink=np.zeros((140,110),np.uint8)
        center=(46,120)
        cv2.circle(ink,center,7,1,-1)
        cv2.line(ink,center,(46,70),1,2)
        cv2.line(ink,(62,112),(46,70),1,2)
        cv2.line(ink,(46,70),(46,20),1,2)
        cv2.circle(ink,(46,20),5,1,-1)
        ends=[(np.array([46,20]),5,"printed station disc")]
        measured=ascending_stroke(ink,center,7,ends,[((62,116),7)])
        self.assertIsNotNone(measured)
        self.assertEqual(measured[0][-1].tolist(),[46,20])
        cv2.line(ink,(46,52),(65,25),1,2)
        self.assertIsNone(ascending_stroke(ink,center,7,ends,[((62,116),7)]))

    def test_a_repeated_caption_needs_an_optical_census_and_a_number_on_another_original(self):
        ref=dict(source={"block":"1"},number="3")
        row=dict(place="Stone",number="3",name="A",appearances=[dict(ref,slot=1),dict(ref,slot=2)])
        plates={1:{"reading":dict(caption="3 A 7A",originalSha256="a",marks=[mark("3")])},
                2:{"original":{"image":"receiver-b"},"reading":dict(caption="3 A 7A",originalSha256="b",marks=[])}}
        with patch("website_entry_inventory.source_appearances.trace",return_value="trace"), \
             patch("website_entry_inventory.source_appearances.absent",return_value="absent") as absence:
            def check():
                record_traces(None,"edition",[row],plates,{},{("Stone","3","A"):"subject"})
                return row["appearances"][1]["visibility"]
            self.assertEqual(check(),"unresolved")
            plates[2]["reading"]["visibleRoster"]={"originalSha256":"b","labels":["1","2"]}
            self.assertEqual(check(),"absent")
            self.assertEqual(absence.call_args.args[-1]["receiverOriginalSha256"],"receiver-b")
            plates[1]["reading"]["caption"]="3 Other 7A"
            self.assertEqual(check(),"unresolved")

    def test_named_boulder_retains_the_catalogue_climb_type_and_disputed_grade(self):
        from website_unlocated import matches_photo_identity
        g=dict(index=0,slug="rock.jpg",title="Boulder da Rocha",caption="6 Boulder da Rocha V")
        docs=[{"language":lang,"url":lang,"blocks":[{"key":"1","galleryItem":dict(g)}]} for lang in ("pt","en")]
        e=dict(place="Sector Rocha",label="6",name=g["title"],legends=[{"slot":1}],
               table=[{"fields":{"Type":"Single","Grade":"6b"},"citation":{"sourceUrl":d["url"]}} for d in docs])
        p={1:{"gallery":g,"reading":{"originalSha256":"photo","marks":[mark("6")],"lines":[{"label":"6","originalSha256":"photo"}]}}}
        proof,=standalone_boulders(docs,[e],p)
        self.assertEqual((proof["name"],proof["climbKind"],proof["routes"]),(g["title"],"ROUTE",["6"]))
        scoped=dict(proof,sourceRouteName=proof["name"])
        self.assertTrue(matches_photo_identity(dict(kind="ROUTE",name=proof["name"]),scoped))
        self.assertFalse(matches_photo_identity(dict(kind="ROUTE",name=proof["name"],printedLabel="5"),scoped))
        self.assertFalse(matches_photo_identity(dict(kind="ROUTE",name="Other"),scoped))
        docs[1]["blocks"][0]["galleryItem"]["title"]="Rocha"
        self.assertEqual(standalone_boulders(docs,[e],p),[])

