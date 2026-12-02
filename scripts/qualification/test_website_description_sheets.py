"""Independent identities and physical evidence for photographed description sheets."""
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from website_ascending_stations import printed_coverage
from website_description_sheets import bind_sheets
from website_observed_rocks import neighbouring_slab
from website_unlocated import matches_photo_identity


class DescriptionSheetTests(unittest.TestCase):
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
