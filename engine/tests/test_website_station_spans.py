from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

import cv2
import numpy as np
from PIL import Image
from scipy.spatial import cKDTree

from read_website_photos import inspect_original
from website_entry_inventory import record_traces
from website_photo_sources import matched_views, reliable_marks, visual_fields
from website_station_spans import admit_station_spans, observe_station_spans, register_station_spans


ROOT = Path(__file__).resolve().parents[2]
ORIGINAL = "c"*64
LEGEND = {"label":"42","name":"Overhang","grade":"6c+"}


def drawn_plate(mode="normal"):
    width = height = 600
    paint = (171,31,232)
    other = (226,111,12)
    image = np.full((height,width,3),91,np.uint8)
    bottom,number,top = (292,510),(300,353),(300,125)
    if mode=="fork":
        upper = [(241,125),(359,125)]
    else:
        upper = [top]
    if mode=="loop":
        paths = [[bottom,number,(300,231),(x,179),top] for x in (249,351)]
    else:
        paths = [[bottom,number,(300,231),finish] for finish in upper]
    for path in paths:
        cv2.polylines(image,[np.array(path)],False,paint,6,cv2.LINE_AA)

    def ring(point, pigment):
        cv2.circle(image,point,13,(248,248,248),-1)
        cv2.circle(image,point,13,pigment,4)
        x,y = point
        cv2.line(image,(x-10,y+8),(x+10,y-8),pigment,2,cv2.LINE_AA)

    if mode not in ("missing","other_colour"):
        ring(bottom,paint)
    for point in upper:
        ring(point,paint)
    if mode in ("adjacent","other_colour"):
        ring((317,510),other)
        cv2.line(image,(313,504),(331,463),other,5)

    marks = []
    def disc(point, label):
        x,y = point
        cv2.circle(image,(x,y),17,paint,-1)
        cv2.putText(image,label,(x-10,y+5),cv2.FONT_HERSHEY_DUPLEX,.46,(250,250,250),1)
        return {"x":x/width,"y":y/height,"radiusPixels":17,"colour":"pigment-144","label":label}

    mark={**disc(number,"42"),"originalSha256":ORIGINAL,"legend":LEGEND}
    if mode=="foreign_number":
        marks.append({**disc((300,197),"61"),"ocr":"61","ocrConfidence":98,"glyph":"61","glyphScore":.93})
    swatches=[mark]
    if mode=="duplicate":
        swatches.append({**mark,**disc((450,354),"42")})
    letter_x=350 if mode=="wrong_arm" else 285
    if mode=="wrong_arm":
        cv2.line(image,(364,314),(364,128),paint,5,cv2.LINE_AA)
    grade="7b" if mode=="wrong_grade" else LEGEND["grade"]
    cv2.putText(image,grade,(letter_x,283),cv2.FONT_HERSHEY_DUPLEX,.6,(250,250,250),1)
    words=[{"box":[letter_x/width,267/height,(letter_x+41)/width,286/height],"text":grade,"recognized":True}]
    reading={"swatchNumerals":swatches,"marks":marks,"lines":[],"held":[],"printing":words,
             "panorama":{"pigments":{"pigment-144":paint,"pigment-14":other}},
             "pixels":[width,height],"title":"Fixture","originalSha256":ORIGINAL}
    return image,reading


class StationSpanTests(unittest.TestCase):
    def setUp(self):
        cv2.setNumThreads(1)

    def test_scoped_span_stages_its_original_and_traces_both_rings(self):
        rgb,reading = drawn_plate("adjacent")
        # OCR can read a slashed white ring as a Roman glyph.
        reading["printing"].append({"box":[289/600,113/600,310/600,136/600],"text":"i","recognized":True})
        incumbent={"label":"6","colour":"blue","points":[[.2,.9],[.16,.5]]}
        reading["lines"].append(deepcopy(incumbent))
        reading["stationSpanCandidates"] = observe_station_spans(rgb,reading,[LEGEND],ORIGINAL)
        self.assertEqual(reading["lines"],[incumbent])
        self.assertTrue(admit_station_spans(reading,{"42"}))
        old,line = reading["lines"]
        self.assertEqual(old,incumbent)
        self.assertFalse(reading["held"])
        self.assertNotIn("pitchSegments",line)
        stations = np.array([ring["point"] for ring in line["stationSpanProof"]["stations"]])*600
        np.testing.assert_allclose(stations,[[292,510],[300,125]],atol=10)
        self.assertLess(np.linalg.norm(stations[0]-[292,510]),np.linalg.norm(stations[0]-[317,510]))
        self.assertEqual(line["stationSpanProof"]["photographedGrade"]["grade"],"6c+")

        plate = {"reading":reading}
        photo = {"id":"photo","version_id":"edition","sha256":ORIGINAL,"image_blob":ORIGINAL,"number":6}
        primary = "https://example.test/guide"
        ref = {**LEGEND,"slot":4,"quote":"42 Overhang 6c+","citation":{"language":"en","sourceUrl":primary}}
        peer = {**ref,"citation":{"language":"pt","sourceUrl":"https://example.test/pt/guide"}}
        views = matched_views({"label":"42","legends":[ref,peer]},{4:plate},primary,{"en","pt"})
        [(slot,source,marks)] = views
        self.assertEqual((slot,source),(4,ref))
        cite,fields = visual_fields(photo,plate,ref,marks,rgb)
        self.assertEqual(cite["locator"]["stationSpanProof"],line["stationSpanProof"])
        geometry=fields["topo_line"]["geometry"]
        self.assertEqual(list(geometry["points"][0].values()),line["points"][0])
        self.assertEqual(list(geometry["points"][-1].values()),line["points"][-1])
        self.assertNotIn("topo_line",visual_fields({**photo,"sha256":"a"*64},plate,ref,marks,rgb)[1])
        self.assertNotIn("topo_line",visual_fields(photo,plate,{**ref,"grade":"7a"},marks,rgb)[1])

        from website_clean_photo import clean
        screenshot=BytesIO()
        Image.fromarray(rgb).save(screenshot,format="PNG")
        reading["detectorRecipe"]="fixture"
        cropped={"label":"42","points":geometry["points"][1:]}
        with patch("website_clean_photo.blobs.read",return_value=screenshot.getvalue()), \
                self.assertRaisesRegex(ValueError,"Station span differs from its measured source path"):
            clean(photo,{"lines":[cropped]},plate,{})

        appearance={"slot":4,"number":"42","source":ref["citation"]}
        row={"place":"Fixture","number":"42","name":LEGEND["name"],"appearances":[appearance]}
        key=("Fixture","42",LEGEND["name"])
        with patch("website_entry_inventory.source_appearances.trace",return_value="trace") as trace:
            record_traces(None,"edition",[row],{4:plate},{("subject",4,"42"):geometry},{key:"subject"})
        self.assertEqual(appearance["trace"],"verified")
        self.assertEqual(trace.call_args.args[3]["stationSpanProof"],line["stationSpanProof"])
        self.assertEqual(trace.call_args.args[4],geometry)

    def test_competing_or_unmeasured_spans_stay_held(self):
        for mode,allowed in (
                ("missing",{"station_span_lower_ring_unverified","station_span_bounding_rings_unverified"}),
                ("other_colour",{"station_span_lower_ring_unverified","station_span_bounding_rings_unverified"}),
                ("fork",{"station_span_station_choices_ambiguous"}),
                ("loop",{"station_span_ink_path_ambiguous"}),
                ("wrong_arm",{"station_span_printed_grade_unbound"}),
                ("wrong_grade",{"station_span_printed_grade_unbound"}),
                ("foreign_number",{"station_span_upper_ring_unverified"}),
                ("duplicate",{"station_span_numeral_ambiguous"})):
            with self.subTest(mode=mode):
                image,reading = drawn_plate(mode)
                reading["stationSpanCandidates"] = observe_station_spans(image,reading,[LEGEND],ORIGINAL)
                self.assertTrue(admit_station_spans(reading,{"42"}))
                self.assertEqual(reading["lines"],[])
                hold, = reading["held"]
                self.assertIn(hold["code"],allowed)
                self.assertEqual((hold["label"],hold["originalSha256"]),("42",ORIGINAL))

    def test_incumbent_station_path_wins_over_the_fallback(self):
        image,reading = drawn_plate()
        reading["stationSpanCandidates"] = observe_station_spans(image,reading,[LEGEND],ORIGINAL)
        known={"label":"42","colour":"pigment-144","points":[[.4,.85],[.6,.24]]}
        reading["lines"].append(deepcopy(known))
        self.assertTrue(admit_station_spans(reading,{"42"}))
        self.assertEqual(reading["lines"],[known])

    def test_batch_needs_agreement_between_both_captions_and_the_table(self):
        image,reading = drawn_plate()
        reading["stationSpanCandidates"] = observe_station_spans(image,reading,[LEGEND],ORIGINAL)
        en,pt = [{**LEGEND,"slot":4,"citation":{"language":language}} for language in ("en","pt")]
        table = [{"fields":{"Grade":"6c+","Type":"Multipitch"},"citation":ref["citation"]} for ref in (en,pt)]
        for legends,tables,accepted in (([en,pt],table,True),([en],table,False),
                                       ([en,{**pt,"grade":"6b+"}],table,False),
                                       ([en,pt],[table[0],{**table[1],"fields":{"Grade":"7a","Type":"Multipitch"}}],False)):
            with self.subTest(accepted=accepted,legends=legends,tables=tables):
                placed = deepcopy(reading)
                self.assertEqual(register_station_spans([{**LEGEND,"legends":legends,"table":tables}],{4:{"reading":placed}}),[4])
                self.assertEqual(bool(placed["lines"]),accepted)


def dense_line(points):
    return np.concatenate([np.linspace(a,b,max(2,int(np.linalg.norm(b-a))+1)) for a,b in zip(points,points[1:])])


@unittest.skipUnless(os.environ.get("ROCKINGEST_STATION_SPAN_SOURCE"),"requires both frozen originals and their roster")
class OriginalStationSpanTests(unittest.TestCase):
    def test_ordinary_photo_reader_and_staging_preserve_the_original_ring_span(self):
        source = Path(os.environ["ROCKINGEST_STATION_SPAN_SOURCE"]).resolve()
        with patch("numbered_photo_lines.Path",return_value=source/"receiver-fonts"):
            from numbered_photo_lines import glyphs
            glyphs.cache_clear()
            self.addCleanup(glyphs.cache_clear)
            self.assertTrue(glyphs())
        cv2.setNumThreads(1)
        rows = json.loads((source/"sector-rows.json").read_bytes())["tableClimbs"]
        gold = json.loads((ROOT/"scripts/qualification/gold/cabo-espinhaco-station-span-23-v1.json").read_bytes())
        target = next(row for row in rows if row["name"]==gold["name"])
        label = gold["sourceNumber"]
        self.assertEqual({row["fields"]["Type"] for row in target["table"]},{gold["printedTableType"]})
        baseline = os.environ.get("ROCKINGEST_STATION_SPAN_BASE_READINGS")
        specimens = {}
        for frame in gold["plates"]:
            slot = frame["slot"]
            original = source/f"main-{slot}.jpg"
            raw = original.read_bytes()
            checksum = sha256(raw).hexdigest()
            self.assertEqual(checksum,frame["originalSha256"])
            cap = json.loads((source/f"reading-{slot}.json").read_bytes())
            single = {l["label"] for r in rows if r.get("table") and all(t["fields"]["Type"].strip().casefold()=="single"
                      for t in r["table"]) for l in r["legends"] if l["slot"]==slot}
            reading = inspect_original(raw,checksum,cap,type_specimens=specimens,single_pitch_labels=single)
            reading.update(originalSha256=checksum,title="Archived topo")
            plate={"reading":reading}
            self.assertEqual(register_station_spans([target],{slot:plate}),[slot])
            lines = [l for l in reading["lines"] if l["label"]==label]
            issues=[h["code"] for h in reading.get("held",()) if h.get("label")==label]
            self.assertEqual(len(lines),1,f"gallery {slot} has no unique station span ({issues})")
            [line] = lines
            self.assertEqual(line["stationSpanProof"]["photographedGrade"]["grade"].casefold(),frame["photographedGrade"].casefold())
            self.assertNotIn("pitchSegments",line)
            if baseline:
                incumbent=json.loads((Path(baseline)/f"slot-{slot}.json").read_bytes())["lines"]
                self.assertNotIn(label,{l["label"] for l in incumbent})
                self.assertEqual([l for l in reading["lines"] if l["label"] in {old["label"] for old in incumbent}],incumbent)
            points=np.array(line["points"])*frame["pixels"]
            measured=dense_line(points)
            expected=dense_line(np.asarray(frame["path"]))
            observed=cKDTree(measured)
            peak=max(observed.query(expected)[0].max(),cKDTree(expected).query(measured)[0].max())
            self.assertLessEqual(peak*1000/frame["pixels"][0],gold["toleranceAtWidth1000"])
            self.assertLess(np.linalg.norm(points[0]-frame["lowerStation"]),
                            np.linalg.norm(points[0]-frame["adjacentOrangeLowerStation"]))
            negative=[item["point"] for item in frame["excluded"]]
            self.assertTrue(np.all(observed.query(negative)[0]>=.70*cKDTree(expected).query(negative)[0]))
            photo = {"id":"photo","version_id":"edition","sha256":checksum,"image_blob":checksum,"number":slot}
            primary=target["legends"][0]["citation"]["sourceUrl"]
            [(view,ref,marks)] = matched_views(target,{slot:plate},primary,{"en","pt"})
            self.assertEqual(view,slot)
            with Image.open(original) as image:
                cite,fields = visual_fields(photo,plate,ref,marks,np.asarray(image.convert("RGB")))
            self.assertIn("topo_line",fields)
            self.assertEqual(cite["locator"]["stationSpanProof"]["originalSha256"],checksum)
