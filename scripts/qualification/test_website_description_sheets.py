"""Independent identities and physical evidence for photographed description sheets."""
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from website_ascending_stations import printed_coverage
from website_description_sheets import bind_sheets
from website_entry_inventory import inventory_uncaptioned_panoramas, record_traces
from website_hardware_routes import hardware_stroke, recover_hardware_face
from website_observed_rocks import neighbouring_slab
from website_unlocated import matches_photo_identity


class DescriptionSheetTests(unittest.TestCase):
    def test_matched_boulder_does_not_enter_the_single_pitch_hardware_reader(self):
        face=dict(reuseName="Existing boulder",routes=["1","2"],slot=4)
        recover_hardware_face({},face,lambda slot:self.fail("unexpected photo read"))

    def test_uncaptioned_second_face_does_not_inherit_the_main_faces_number(self):
        gallery=dict(index=2,title="South & North",slug="wide",caption="1 Main line")
        blocks=[dict(key="1",galleryItem=gallery)]
        docs=[dict(url=lang,language=lang,blocks=blocks) for lang in ("pt","en")]
        marks=[dict(label=n,ocr=n,glyph=n,ocrConfidence=98,glyphScore=.95,colour="green",x=.2,y=.3)
               for n in ("1","41","42","43")]
        photo=dict(originalSha256="photo",detectorRecipe="reader",marks=marks,panorama={"recipe":"wide"})
        plates={3:dict(reading=photo,gallery=gallery)}
        rows=[dict(place="South",number="1",name="A",appearances=[],descriptionSheets=[
              dict(number=n,originalSha256="sheet") for n in ("41","42","43")])]
        inventory_uncaptioned_panoramas(rows,plates,docs,"pt")
        view,=rows[0]["appearances"]
        self.assertIsNone(view["number"])
        with patch("website_entry_inventory.source_appearances.trace",return_value="held") as trace:
            record_traces(None,"edition",rows,plates,{("subject",3,"1"):[1,2]}, {("South","1","A"):"subject"})
            self.assertIsNone(trace.call_args.args[-2])
        self.assertEqual((view["trace"],view["visibility"]),("blocked","unresolved"))
        docs[1]=dict(url="en",language="en",blocks=[dict(key="1",galleryItem=dict(gallery,slug="different"))])
        rows[0]["appearances"]=[]
        inventory_uncaptioned_panoramas(rows,plates,docs,"pt")
        self.assertEqual(rows[0]["appearances"],[])

    def test_hardware_crossing_requires_pigment_at_the_interruption(self):
        mask=np.zeros((120,100),np.uint8)
        cv2.circle(mask,(50,100),8,255,-1)
        cv2.line(mask,(50,98),(50,20),255,1)
        cv2.circle(mask,(50,18),3,255,-1)
        mask[54:60,:]=0
        hardware=np.zeros_like(mask)
        top=np.array([50,18])
        self.assertIsNone(hardware_stroke(mask,hardware,(50,100),8,[],[top]))
        hardware[54:60,49:52]=1
        points,gaps=hardware_stroke(mask,hardware,(50,100),8,[],[top])
        self.assertEqual(points[-1].tolist(),top.tolist())
        self.assertEqual(len(gaps),1)
        self.assertIsNone(hardware_stroke(mask,hardware,(50,100),8,[],[top,top+[1,0]]))

    def test_regular_dashes_require_paint_on_the_stroke_and_blank_intervals(self):
        size=200
        image=np.full((size,size,3),90,np.uint8)
        colour=(15,160,40)
        cv2.circle(image,(100,180),10,colour,-1)
        cv2.circle(image,(100,20),7,colour,-1)
        point=lambda y:[.5,y/size]
        gaps=[]
        for y in range(180,20,-20):
            cv2.line(image,(100,y),(100,y-10),colour,2)
            gaps.append([point(y-10),point(y-20)])
        points=[point(180),point(20)]
        mark=dict(label="2",glyph="2",ocr="2",ocrConfidence=95,glyphScore=.99,radiusPixels=10,x=.5,y=.9)
        reading=dict(pixels=[size,size],marks=[mark],originalSha256="photo")
        proof=dict(originalSha256="photo",number="2",start=points[0],finish=points[-1],
                   tracingRecipe="numbered-ascending-station-v1",paintGaps=gaps[:-1])
        line=dict(label="2",points=points,colour="green",stationProof=proof)
        cv2.line(image,(100,40),(100,20),colour,2)
        self.assertGreaterEqual(printed_coverage(image,line,reading),.98)
        cv2.circle(image,(100,125),2,colour,-1)
        self.assertEqual(printed_coverage(image,line,reading),0)

    def test_scoped_name_preserves_both_numbers_and_disagreement(self):
        gallery=dict(index=2,title="Vale de Ordes - descrição das vias",slug="sheet",caption="")
        docs=[dict(language=lang,url=lang,blocks=[dict(galleryItem=gallery)]) for lang in ("pt","en")]
        table=[dict(citation={"sourceUrl":d["url"]},publisherRecord={"sourceRowId":"source-17"}) for d in docs]
        lead=dict(place="Vale de Ordes",name="Turbo escalador",label="4",table=table)
        other=dict(lead,place="Outra parede")
        rows=[dict(number="19",name="TURBOESCALADOR",grade="6a",description="Via de placa",box=[.1,.2,.9,.3])]
        def bind(entries):
            plates={3:dict(reading=dict(originalSha256="original"),gallery=gallery)}
            with patch("website_description_sheets.read_rows",return_value=rows):
                return bind_sheets(docs,entries,plates,lambda slot:object())
        facts=bind([lead,other])[lead["place"],"4"]
        self.assertEqual([(r["number"],r["catalogueNumber"],r["grade"],r["sourceRowId"]) for r in facts],
                         [("19","4","6a","source-17")])
        self.assertFalse(bind([lead,dict(lead,label="7")]))
        rows.append(dict(rows[0],number="20"))
        self.assertFalse(bind([lead]))

    def test_a_separate_slab_requires_two_directions_and_a_distinguished_known_wall(self):
        names=["Edge","Crack","Left climb","Middle climb","Right climb"]
        texts=["Aresta que separa a parede principal das vias do rio.","Parede anexa.",
               "Via de placa à esquerda da Middle Climb.","Via de placa.","Via de placa à direita da via anterior."]
        marks=[]; sheets={}; catalogue={}
        for i,(name,desc,x,y) in enumerate(zip(names,texts,[.12,.15,.65,.68,.70],[.86,.85,.48,.47,.45]),1):
            n=str(i)
            marks.append(dict(x=x,y=y,label=n,ocr=n,glyph=n,ocrConfidence=90,glyphScore=.99,radiusPixels=7))
            sheets["Valley",n]=[dict(number=n,name=name,description=desc,originalSha256="sheet",sourceRowId="catalogue-"+n)]
            catalogue[n]=dict(name=name)
        overview=dict(gallery=dict(slug="scene"),reading=dict(marks=marks,lines=[dict(label="3")],pixels=[1000,700],
                                                             originalSha256="scene",slot=2))
        known=dict(routes=["1","2"],originalSha256="known")
        def read():
            return neighbouring_slab("Valley",overview,known,sheets,catalogue)
        result=read()
        self.assertIsNone(result["name"])
        self.assertEqual(result["routes"],["3","4","5"])
        self.assertEqual(result["knownOriginalSha256"],"known")
        sheets["Valley","1"][0]["description"]="Aresta."
        self.assertIsNone(read())
        sheets["Valley","1"][0]["description"]=texts[0]
        marks[2]["x"],marks[4]["x"]=marks[4]["x"],marks[2]["x"]
        self.assertIsNone(read())

    def test_location_omission_is_specific_to_the_route_on_the_face(self):
        proof=dict(climbKind="ROUTE",sourceRouteName="Left climb",routes=["3"])
        self.assertTrue(matches_photo_identity(dict(kind="ROUTE",name="Left climb"),proof))
        self.assertFalse(matches_photo_identity(dict(kind="ROUTE",name="Right climb"),proof))
        self.assertFalse(matches_photo_identity(dict(kind="PROBLEM",printedLabel="3"),proof))
