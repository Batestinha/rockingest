import io
import json
import os
import unittest
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import cv2
import numpy as np
from PIL import Image

from rockingest_engine.web_sector_reading import caption_rows
from website_aid_stations import aid_word, observe_aid_paths, optical_aid_words, register_aid_paths
from website_clean_photo import clean
from website_panorama import word_pixels
from website_photo_sources import matched_views, visual_fields


class OpticalWordTests(unittest.TestCase):
    def test_isolates_a_whole_word_on_its_own_stroke_inside_a_merged_measurement(self):
        patch=np.full((172,245,3),[97,93,76],np.uint8)
        for text,position in (("A2",(30,108)),("V+/A1",(93,92))):
            cv2.putText(patch,text,position,cv2.FONT_HERSHEY_SIMPLEX,1.35,(248,248,248),3,cv2.LINE_AA)
        size=np.asarray(patch.shape[1::-1])
        box=(np.array([28,60,222,110])/np.tile(size,2)).tolist()
        whole=optical_aid_words(patch,box,34)
        self.assertEqual([w["grade"] for w in whole],["A2"])
        to_local=lambda coords:coords*size
        words=[({"box":box,"recognized":False,"text":"merged"},to_local(np.asarray(box).reshape(2,2)))]
        stem=lambda x:np.asarray([(x,y) for y in range(160,20,-1)])
        self.assertEqual(aid_word(stem(44),words,16,original=patch,native_radius=34,to_local=to_local),whole[0])
        self.assertIsNone(aid_word(stem(109),words,16,original=patch,native_radius=34,to_local=to_local))
        obsolete=patch.copy()
        obsolete[66:112,26:91]=[97,93,76]
        cv2.putText(obsolete,"2A",(30,108),cv2.FONT_HERSHEY_SIMPLEX,1.35,(248,248,248),3,cv2.LINE_AA)
        self.assertEqual(optical_aid_words(obsolete,box,34),[])
        erased=patch.copy()
        erased[66:112,26:91]=[97,93,76]
        self.assertEqual(optical_aid_words(erased,box,34),[])
        fragmented=patch.copy()
        fragmented[96:113,30:54]=[97,93,76]
        self.assertEqual(optical_aid_words(fragmented,box,34),[])
        shifted=patch.copy()
        shifted[66:112,26:91]=[97,93,76]
        cv2.putText(shifted,"A",(30,106),cv2.FONT_HERSHEY_SIMPLEX,1.35,(248,248,248),3,cv2.LINE_AA)
        cv2.putText(shifted,"2",(62,125),cv2.FONT_HERSHEY_SIMPLEX,1.35,(248,248,248),3,cv2.LINE_AA)
        self.assertEqual(optical_aid_words(shifted,box,34),[])


@unittest.skipUnless(all(os.getenv(key) for key in ("ROCKINGEST_AID_STATIONS_SOURCE","ROCKINGEST_AID_STATIONS_RETAINED",
                                                  "ROCKINGEST_AID_OPTICAL_GOLD")),"requires independently frozen originals and boxes")
class OriginalOpticalWordTests(unittest.TestCase):
    def test_retained_packaged_boxes_resolve_each_upper_word_and_clean_each_owner_jpeg(self):
        source=Path(os.environ["ROCKINGEST_AID_STATIONS_SOURCE"])
        witness=Path(os.environ["ROCKINGEST_AID_STATIONS_RETAINED"])
        gold_path=Path(os.environ["ROCKINGEST_AID_OPTICAL_GOLD"])
        raw_reference=gold_path.read_bytes()
        self.assertEqual(sha256(raw_reference).hexdigest(),"38275e3a1c287810246173e38b21c237a53c07f0ba1183db32f40102e5b9a581")
        reference=json.loads(raw_reference)
        rows=json.loads((source/"sector-rows.json").read_bytes())["tableClimbs"]
        target=next(r for r in rows if r["label"]==reference["printedNumber"] and r["name"]==reference["printedName"])
        label=target["label"]
        plates,available={},{}
        for key,expected in reference["plates"].items():
            slot=int(key)
            reading=json.loads((witness/f"actual-gallery-{slot}.json").read_bytes())
            original=(source/f"main-{slot}.jpg").read_bytes()
            sha=sha256(original).hexdigest()
            self.assertEqual(sha,expected["originalSha256"])
            self.assertEqual(sha,reading["originalSha256"])
            available[sha]=original
            with Image.open(io.BytesIO(original)) as photo:
                rgb=np.asarray(photo.convert("RGB"))
            observe_aid_paths(rgb,reading,list(caption_rows(reading["caption"])),sha)
            plates[slot]={"reading":reading,"gallery":{"caption":reading["caption"],"slug":reading["slug"]}}
            if slot==6:
                self.assertFalse(any(w.get("recognized") and w.get("text")=="A2" and w["box"][1]<.43
                                     and .66<w["box"][0]<.69 for w in reading["printing"]))
                height,width=rgb.shape[:2]
                native=np.array([width,height,width,height])/np.array([1000,1000*height/width]*2)
                grade=np.rint(np.asarray(expected["photographicBoxes"]["upperA2"])*native).astype(int)
                merged=next(w for w in reading["printing"] if not w.get("recognized") and
                            w["box"][0]*width<=grade[0]+3 and w["box"][2]*width>grade[2]+10 and
                            abs(w["box"][3]*height-grade[3])<=4)
                left,top,right,bottom=np.rint(np.array(merged["box"])*[width,height,width,height]).astype(int)
                border=20
                erased=rgb[top-border:bottom+border,left-border:right+border].copy()
                sx,sy,ex,ey=grade-np.array([left-border,top-border]*2)
                erased[sy:ey,sx:ex]=[96,87,77]
                ph,pw=erased.shape[:2]
                crop_box=np.array([border,border,pw-border,ph-border])/[pw,ph,pw,ph]
                self.assertEqual(optical_aid_words(erased,crop_box,next(mark["radiusPixels"] for mark in reading["swatchNumerals"] if mark["label"]==label)),[])
        self.assertEqual(register_aid_paths(rows,plates),sorted(plates))
        views=matched_views(target,plates,target["table"][0]["citation"]["sourceUrl"],{"pt","en"})
        self.assertEqual(len(views),len(plates))
        for slot,ref,marks in views:
            plate=plates[slot]
            expected=reference["plates"][str(slot)]
            sha=expected["originalSha256"]
            line,=[v for v in plate["reading"]["lines"] if v["label"]==label]
            word=line["aidStationProof"]["upperPhotographedGrade"]
            self.assertEqual(word["grade"],expected["upperPitchGrade"])
            with Image.open(io.BytesIO(available[sha])) as photo:
                native_frame=photo.size
                projected=photo.convert("RGB")
                projected.thumbnail((2400,2400))
                output=io.BytesIO()
                projected.save(output,"JPEG",quality=92)
            projected=output.getvalue()
            projected_sha=sha256(projected).hexdigest()
            available[projected_sha]=projected
            native_scale=np.array([1000,1000*native_frame[1]/native_frame[0]])
            pixels=np.asarray(word["box"]).reshape(2,2)*native_scale
            gold=np.asarray(expected["photographicBoxes"]["upperA2"]).reshape(2,2)
            self.assertLess(float(np.linalg.norm(pixels.mean(0)-gold.mean(0))),reference["wordCentreToleranceAt1000"])
            for foreign in ("foreignLowerA2","foreignRightWord"):
                other=np.asarray(expected["photographicBoxes"][foreign]).reshape(2,2)
                self.assertGreater(float(np.linalg.norm(pixels.mean(0)-other.mean(0))),reference["wordCentreToleranceAt1000"])
            with Image.open(io.BytesIO(projected)) as photo:
                before=np.asarray(photo.convert("RGB"))
            source_photo={"id":"photo","version_id":str(uuid4()),"number":slot,"sha256":sha,"image_blob":projected_sha}
            cite,fields=visual_fields(source_photo,plate,ref,marks,before)
            self.assertEqual(cite["locator"]["aidStationProof"]["upperPhotographedGrade"],word)
            group={"lines":[{"label":label,"points":fields["topo_line"]["geometry"]["points"]}]}
            def retain(data):
                k=sha256(data).hexdigest()
                available[k]=data
                return k
            with patch("website_clean_photo.blobs.read",side_effect=available.__getitem__), \
                    patch("website_clean_photo.blobs.put",side_effect=retain):
                art,_,_=clean({"image_blob":projected_sha,"sha256":projected_sha},group,plate,{})
            with Image.open(io.BytesIO(available[art["imageSha256"]])) as photo:
                after=np.asarray(photo.convert("RGB"))
            sensitive=np.asarray(expected["photographicBoxes"]["upperA2"])/np.tile(native_scale,2)
            region,ink=word_pixels(before,sensitive,1.)
            ink=ink.astype(bool)
            self.assertGreater(np.count_nonzero(ink),15)
            remnant=float(np.mean(after[region].min(2)[ink]>=178))
            self.assertLess(remnant,reference["remnantFractionLimit"])
            for point in expected["exteriorRockControls"]:
                x,y=np.rint(np.asarray(point)/native_scale*np.array(before.shape[1::-1])).astype(int)
                box=np.s_[y-3:y+4,x-3:x+4]
                self.assertLess(float(np.abs(before[box].astype(int)-after[box]).mean()),5)


if __name__=="__main__":
    unittest.main()
