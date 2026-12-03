from copy import deepcopy
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np
from PIL import Image

from rockingest_engine import source_appearances
from rockingest_engine.web_sector_reading import caption_rows
from website_entry_inventory import inventory_rows, inventory_swatch_numerals, record_traces
from website_panorama import palette
from website_swatch_numbers import glyph_pieces, read_candidates, read_swatch_numbers


ROOT = Path(__file__).resolve().parents[2]
PDF_SHA = "e"*64
PRIMARY = "https://example.test/guide"
PEER = "https://example.test/en/guide"


def printed_disc(image, centre, paint, text, *, stroke=False):
    x,y = centre
    if stroke:
        cv2.line(image,(x,y-72),(x,y+68),paint,3,cv2.LINE_AA)
    cv2.circle(image,centre,22,paint,-1,cv2.LINE_AA)
    font = cv2.FONT_HERSHEY_DUPLEX
    size,_ = cv2.getTextSize(text,font,.76,2)
    cv2.putText(image,text,(x-size[0]//2,y+size[1]//2),font,.76,(248,248,248),2,cv2.LINE_AA)


def synthetic(pigment):
    height,width = 490,720
    rng = np.random.default_rng(42)
    image = cv2.resize(rng.integers(59,100,(40,63,3),dtype=np.uint8),(width,height))
    legacy = (23,65,215)
    marks = []
    for (x,y),label in [((100,150),"12"),((100,285),"34")]:
        printed_disc(image,(x,y),legacy,label,stroke=True)
        marks.append({"x":x/width,"y":y/height,"radiusPixels":22,"colour":"blue","label":label,
                      "ocr":label,"glyph":label,"ocrConfidence":95,"glyphScore":.90})
    for x,label in ((280,"42"), (425,"42")):
        printed_disc(image,(x,230),pigment,label,stroke=x==280)
    cv2.circle(image,(430,363),16,pigment,-1,cv2.LINE_AA)
    cv2.circle(image,(430,363),11,(250,250,250),-1,cv2.LINE_AA)
    cv2.circle(image,(480,363),13,pigment,4,cv2.LINE_AA)
    cv2.line(image,(470,373),(490,353),pigment,3,cv2.LINE_AA)
    cv2.ellipse(image,(608,347),(60,34),14,0,360,(176,104,72),-1,cv2.LINE_AA)
    cv2.line(image,(572,337),(659,358),(192,109,66),9,cv2.LINE_AA)
    cv2.circle(image,(609,337),5,(235,232,224),-1,cv2.LINE_AA)
    return image,{"marks":marks,"lines":[],"panorama":{"pigments":palette(image,marks,width)}}


class PigmentTransferTests(unittest.TestCase):
    def test_learns_neither_a_colour_category_nor_a_route_from_unattached_graphics(self):
        for pigment in ((174,26,239),(246,139,17)):
            with self.subTest(pigment=pigment):
                image,reading = synthetic(pigment)
                self.assertIn(True,[key.startswith("pigment-") for key in reading["panorama"]["pigments"]])
                legend = [{"label":"42","name":"Overhang","grade":"6a+"}]
                numerals,holds = read_swatch_numbers(image,reading,legend,PDF_SHA)
                mark, = numerals
                self.assertLessEqual(math.dist(mark["centre"],[280,230]),3)
                self.assertEqual(mark["label"],"42")
                self.assertEqual(mark["legend"],legend[0])
                self.assertNotIn("style",mark)
                self.assertEqual(len(mark["inkContinuations"]),2)
                hold, = holds
                self.assertEqual(hold["traceReason"],"multiple_local_ink_continuations")
                self.assertEqual(hold["printedLegendGrade"],"6a+")
                self.assertFalse(reading["lines"])
                ambiguous = [*legend,{"label":"42","name":"Different climb","grade":"6b"}]
                numerals,holds = read_swatch_numbers(image,reading,ambiguous,PDF_SHA)
                self.assertFalse(numerals)
                self.assertEqual({h["code"] for h in holds},{"panorama_swatch_number_ambiguous"})
                numerals,_ = read_swatch_numbers(image,reading,[{"label":"43","name":"Overhang","grade":"6a+"}],PDF_SHA)
                self.assertFalse(numerals)

    def test_confident_conflicting_optical_text_does_not_yield_to_the_glyph_or_legend(self):
        bitmap = np.zeros((8,8),np.uint8)
        candidates = [({"centre":[40,60]},[(140+i,bitmap,[bitmap]) for i in range(3)])]
        with patch("website_swatch_numbers.ocr_discs",return_value={0:("42",95),1:("42",94),2:("43",93)}), patch(
                "website_swatch_numbers.shape_read",return_value=("42",.94)):
            self.assertEqual(read_candidates(candidates,{}),[])

    def test_delimited_suffix_cannot_be_read_as_the_bare_integer(self):
        bitmap = np.zeros((45,45),np.uint8)
        bitmap[16:32,12:18] = 1
        bitmap[16:32,24:30] = 1
        self.assertEqual(len(glyph_pieces(bitmap,22)),2)
        bitmap[29:32,20:22] = 1
        self.assertFalse(glyph_pieces(bitmap,22))


def entry(label, name, grade, slots):
    return {"place":"North Face","label":label,"name":name,
            "table":[{"citation":{"sourceUrl":url,"block":"table-"+label},"fields":{"Grade":grade}}
                     for url in (PRIMARY,PEER)],
            "legends":[{"slot":slot,"label":label,"name":name,"grade":grade,"quote":f"{label} {name} {grade}",
                        "citation":{"sourceUrl":url,"block":f"gallery-{slot}"}} for slot in slots for url in (PRIMARY,PEER)]}


class OrdinaryAppearanceTests(unittest.TestCase):
    def test_repeated_discs_make_one_held_appearance_and_keep_another_verified_drawing(self):
        published = entry("15","Traverse","6a, A2",(1,2))
        recovered = [{"label":"15","originalSha256":PDF_SHA,"centre":[100,40+70*i],"inkContinuations":[{},{}],
                      "legend":{"label":"15","name":"Traverse","grade":"6a, A2"}} for i in range(3)]
        issue = {"label":"15","originalSha256":PDF_SHA,"code":"panorama_swatch_trace_unverified",
                 "point":[.2,.3],"traceReason":"multiple_local_ink_continuations","numerals":recovered}
        plates = {1:{"reading":{"originalSha256":PDF_SHA,"swatchNumerals":recovered,"sourceHolds":[issue]}},
                  2:{"reading":{"originalSha256":"a"*64,"lines":[{"label":"15","points":[[.05,.08],[.1,.2]]}]}}}
        args = {"tableClimbs":[published],"legendOnlyReadings":[]}
        rows = inventory_rows(args,PRIMARY)
        geometry = {"type":"polyline","points":[{"x":.05,"y":.08},{"x":.1,"y":.2}]}
        inventory_swatch_numerals(rows,[published],plates)
        self.assertEqual(len(rows[0]["appearances"]),2)
        evidence = rows[0]["appearances"][0]["swatchNumerals"]
        self.assertEqual(len(evidence["numerals"]),3)
        self.assertEqual({r["citation"]["sourceUrl"] for r in evidence["captions"]},{PRIMARY,PEER})
        self.assertEqual({r["grade"] for r in evidence["table"]},{"6a, A2"})
        self.assertFalse({"style","discipline","pitch_count","geometry"} & evidence.keys())
        with patch.object(source_appearances,"trace",side_effect=["held","verified"]) as trace:
            record_traces(None,"edition",rows,plates,{("subject",2,"15"):geometry},
                          {("North Face","15","Traverse"):"subject"})
        first,second = rows[0]["appearances"]
        self.assertEqual((first["trace"],first["visibility"],first["extent"]),("blocked","visible","partial"))
        self.assertEqual(first["issues"][0]["traceReason"],"multiple_local_ink_continuations")
        self.assertEqual(second["trace"],"verified")
        self.assertEqual([call.args[4] for call in trace.call_args_list],[None,geometry])
        rows[0]["climbId"] = "climb"
        second["cleanPhoto"] = {"verificationId":"prep"}
        edition = {"id":"edition"}
        section = {"input":{"entries":rows,"section":PRIMARY,"unresolved":[]},"updated_at":None}
        published_drawing = {"publishedRevisionId":"drawing","publishedSha256":"png"}
        check = {"resource_key":"verified","input":{"preparation":"prep","payloadSha256":"payload"},
                 "receipt":published_drawing}
        db = Mock()
        db.execute.side_effect = [
            Mock(fetchone=Mock(return_value=edition)),Mock(fetchall=Mock(return_value=[section])),
            [{"climb_id":"climb","payload_sha256":"payload","revision":1}],[check],
            Mock(fetchone=Mock(return_value={"publication_observation":{"sourceVersion":"edition",
                 "publishedDrawings":{"climb":[["drawing","png"]]}}})),
            Mock(fetchall=Mock(return_value=[])),
        ]
        progress = source_appearances.report(db,"source")
        self.assertEqual(progress["entries"][0]["appearances"][1]["publicationCheck"],published_drawing)
        self.assertEqual(progress["allViewsChecked"],0)

        renamed = deepcopy(published)
        renamed["legends"][1]["name"] = "Unrelated stripe"
        for entries in ([renamed],[published,published]):
            unbound = inventory_rows({"tableClimbs":entries,"legendOnlyReadings":[]},PRIMARY)
            inventory_swatch_numerals(unbound,entries,plates)
            self.assertFalse(any("swatchNumerals" in v for row in unbound for v in row["appearances"]))


@unittest.skipUnless(os.environ.get("ROCKINGEST_PANORAMA_FIXTURES"),"frozen panorama photographs unavailable")
class OriginalPanoramaTests(unittest.TestCase):
    def test_all_twelve_independent_numerals_without_altering_existing_lines(self):
        fixtures = Path(os.environ["ROCKINGEST_PANORAMA_FIXTURES"])
        reference = json.loads((ROOT/"scripts/qualification/gold/cabo-espinhaco-panorama-pigments-v1.json").read_bytes())
        with patch("numbered_photo_lines.Path",lambda _:fixtures/"receiver-fonts"):
            for measured in reference["photos"]:
                with self.subTest(slot=measured["slot"]):
                    slot = measured["slot"]
                    path = fixtures/f"main-{slot}.jpg"
                    original = sha256(path.read_bytes()).hexdigest()
                    self.assertEqual(original,measured["originalSha256"])
                    reading = json.loads((fixtures/f"reading-{slot}.json").read_bytes())
                    before = deepcopy(reading["lines"])
                    with Image.open(path) as image:
                        numerals,holds = read_swatch_numbers(np.asarray(image.convert("RGB")),reading,
                                                            list(caption_rows(reading["caption"])),original)
                    for target in measured["discs"]:
                        observed = [mark for mark in numerals if mark["label"]==target["number"] and
                                    math.dist(mark["centre"],target["printedCentre"])<=.30*target["radiusPixels"]]
                        self.assertEqual(len(observed),1,target)
                        self.assertTrue(observed[0]["inkContinuations"])
                    self.assertEqual(len([m for m in numerals if m["label"]=="15"]),3)
                    self.assertEqual(reading["lines"],before)
                    self.assertTrue(any(h["code"]=="panorama_swatch_trace_unverified" and
                                        h["traceReason"]=="multiple_local_ink_continuations" for h in holds))
