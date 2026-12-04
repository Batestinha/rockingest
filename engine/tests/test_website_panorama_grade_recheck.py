from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
import unittest

import cv2
import numpy as np
from PIL import Image
from scipy.spatial import cKDTree

from rockingest_engine.web_sector_reading import caption_rows
from website_grade_intervals import observe_intervals, register_grade_intervals
from website_photo_sources import matched_views, visual_fields
from website_station_spans import observe_station_spans, register_station_spans


ROOT = Path(__file__).resolve().parents[2]


def printed(rgb, text, origin):
    mask = np.zeros(rgb.shape[:2],np.uint8)
    cv2.putText(mask,text,origin,cv2.FONT_HERSHEY_DUPLEX,1.35,250,2,cv2.LINE_AA)
    region = mask>=191
    rgb[region] = mask[region,None]
    ys,xs = np.nonzero(region)
    return np.array([xs.min(),ys.min(),xs.max()+1,ys.max()+1])


def observation(rgb, text, bounds, *, recognized=False):
    return {"text":text,"recognized":recognized,
            "box":(bounds/np.tile(rgb.shape[1::-1],2)).tolist()},bounds.reshape(2,2)


class IsolatedGradeTests(unittest.TestCase):
    def setUp(self):
        cv2.setNumThreads(1)
        self.rgb = np.full((145,240,3),91,np.uint8)
        self.path = np.array([[x,y] for x,y in zip(np.full(128,49),range(135,7,-1))])

    def read_grade(self, words, *, primary=()):
        from website_repeated_pitches import grade_recheck, stroke_words
        [value] = stroke_words(self.rgb,[self.path],primary,18,recheck=grade_recheck(self.rgb,words))
        return value

    def test_reads_an_unknown_box_without_the_catalogue_and_preserves_a_split_suffix(self):
        bounds = printed(self.rgb,"5b-",(16,80))
        x,y,X,Y = bounds
        split = X-17
        for reads in [[observation(self.rgb,"",bounds)],
                      [observation(self.rgb,"Sb",np.array([x,y,split,Y])),
                       observation(self.rgb,"-",np.array([split+1,y+9,X,y+23]))]]:
            with self.subTest(reads=reads):
                result = self.read_grade(reads)
                self.assertEqual(result["grade"],"5b-")
                self.assertEqual({text.casefold() for text in result["isolatedReadings"]},{"5b-"})
                self.assertEqual(result["batchFragments"],[word["text"] for word,_ in reads])

    def test_confusable_letters_cropped_suffix_noise_and_unrelated_ink_stay_unread(self):
        for text,noise in (("7G+",False),("8@+",False),("8a?",False),("7cX",False),("5b-",True)):
            with self.subTest(text=text,noise=noise):
                self.rgb[:] = 91
                bounds = printed(self.rgb,text,(135 if noise else 16,80))
                self.assertIsNone(self.read_grade([observation(self.rgb,"?",bounds)]))
        self.rgb[:] = 91
        bounds = printed(self.rgb,"5b-",(16,80))
        recognized = observation(self.rgb,"6c+",bounds,recognized=True)
        recovered = observation(self.rgb,"?",bounds)
        self.assertEqual(self.read_grade([recovered],primary=[recognized])["grade"],"6c+")

    def test_refuses_two_complete_words_on_the_same_stroke(self):
        first = observation(self.rgb,"",printed(self.rgb,"5b-",(16,65)))
        second = observation(self.rgb,"",printed(self.rgb,"6c",(19,108)))
        self.assertIsNone(self.read_grade([first,second]))

    def test_requires_visible_word_boundaries_even_without_an_ocr_fragment(self):
        bounds = printed(self.rgb,"5b-",(16,80))
        x,y,X,Y = bounds
        parts = cv2.connectedComponentsWithStats((self.rgb.min(2)>=191).astype(np.uint8))[2][1:]
        core = sorted(parts,key=lambda part:part[0])[:2]
        stem_end = max(left+width for left,_,width,_,_ in core)
        with self.subTest(case="unreported suffix"):
            self.assertIsNone(self.read_grade([observation(self.rgb,"",np.array([x,y,stem_end,Y]))]))
        self.rgb[:] = 91
        bounds = printed(self.rgb,"5b",(16,80))
        x,y,X,Y = bounds
        clipped = ([x+5,y,X,Y],[x,y+3,X,Y],[x,y,X-2,Y])
        for box in clipped:
            with self.subTest(box=box):
                self.assertIsNone(self.read_grade([observation(self.rgb,"",np.array(box))]))
        self.assertEqual(self.read_grade([observation(self.rgb,"",bounds)])["grade"],"5b")


@unittest.skipUnless(all(os.environ.get("ROCKINGEST_GRADE_RUNTIME_"+part) for part in ("IMAGES","READINGS","CONTROL")),
                     "requires the original JPEGs and preserved gallery readings")
class OriginalRuntimeGradeRecoveryTests(unittest.TestCase):
    def test_unreliable_gallery_grade_observations_reach_ordinary_staging(self):
        source = Path(os.environ["ROCKINGEST_GRADE_RUNTIME_IMAGES"])
        captured = Path(os.environ["ROCKINGEST_GRADE_RUNTIME_READINGS"])
        prior = Path(os.environ["ROCKINGEST_GRADE_RUNTIME_CONTROL"])
        targets = {ref["sourceNumber"]:ref for key in ("numbered-grade-intervals-5","station-span-23")
                   for ref in [json.loads((ROOT/"scripts/qualification/gold"/f"cabo-espinhaco-{key}-v1.json").read_bytes())]}
        cv2.setNumThreads(1)
        rows = json.loads((source/"sector-rows.json").read_bytes())["tableClimbs"]
        readings,originals,incumbent = {},{},{}
        for slot in (6,7):
            checked = json.loads((prior/f"candidate-original-{slot}.json").read_bytes())
            with Image.open(source/f"main-{slot}.jpg") as image:
                originals[slot] = np.asarray(image.convert("RGB"))
            sha = sha256((source/f"main-{slot}.jpg").read_bytes()).hexdigest()
            if slot==6:
                original = json.loads(captured.read_bytes())
                self.assertEqual(original["originalSha256"],sha)
                if original.get("swatchNumerals"):
                    checked = original
                else:
                    checked["printing"] = original["printing"]
            self.assertEqual(checked["originalSha256"],sha)
            incumbent[slot] = [line for line in checked["lines"] if line["label"] not in targets]
            checked["lines"] = deepcopy(incumbent[slot])
            checked["held"] = []
            checked["sourceHolds"] = []
            checked.update(title="Verified original")
            gallery = json.loads((source/f"reading-{slot}.json").read_bytes())
            legend = list(caption_rows(gallery["caption"]))
            checked["gradeIntervalCandidates"] = observe_intervals(originals[slot],checked,legend,sha)
            checked["stationSpanCandidates"] = observe_station_spans(originals[slot],checked,legend,sha)
            readings[slot] = {"gallery":gallery,"reading":checked}
        register_station_spans(rows,readings)
        self.assertEqual(register_grade_intervals(rows,readings),[6,7])
        for number,reference in targets.items():
            entry = next(row for row in rows if row["name"]==reference["name"])
            views = matched_views(entry,readings,entry["table"][0]["citation"]["sourceUrl"],{"en","pt"})
            self.assertEqual([slot for slot,_,_ in views],[6,7])
            for slot,ref,marks in views:
                frame = next(p for p in reference["plates"] if p["slot"]==slot)
                sha = frame["originalSha256"]
                photo = {"id":"photo","version_id":"edition","sha256":sha,"image_blob":sha,"number":slot}
                cite,fields = visual_fields(photo,readings[slot],ref,marks,originals[slot])
                self.assertIn("topo_line",fields)
                proof = cite["locator"].get("stationSpanProof") or cite["locator"]["gradeIntervalProof"]
                annotated = proof["intervals"] if "intervals" in proof else [proof]
                expected = frame.get("intervalsFromBottom") or [{**frame,"printedGrade":frame["photographedGrade"]}]
                self.assertEqual([p["photographedGrade"]["grade"].casefold() for p in annotated],
                                 [p["printedGrade"].casefold() for p in expected])
                if slot==6:
                    self.assertTrue(any(v["photographedGrade"].get("isolatedReadings") for v in annotated))
                for observation,known in zip(annotated,expected,strict=True):
                    path = observation.get("points")
                    if path is None:
                        path = [[p["x"],p["y"]] for p in fields["topo_line"]["geometry"]["points"]]
                    a,b = [dense(np.asarray(points)) for points in (np.asarray(path)*frame["pixels"],known["path"])]
                    error = max(float(cKDTree(a).query(b)[0].max()),float(cKDTree(b).query(a)[0].max()))
                    self.assertLess(error*1000/frame["pixels"][0],reference["toleranceAtWidth1000"])
        for slot,plate in readings.items():
            self.assertEqual([line for line in plate["reading"]["lines"] if line["label"] not in targets],incumbent[slot])


def dense(points):
    return np.concatenate([np.linspace(a,b,max(2,int(np.linalg.norm(b-a))+1)) for a,b in zip(points,points[1:])])


if __name__=="__main__":
    unittest.main()
