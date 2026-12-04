from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import cv2
import numpy as np
from PIL import Image

from read_website_photos import inspect_original
from website_entry_inventory import inventory_overlaid_keys, inventory_rows, record_preparations, record_traces
from website_photo_sources import checked_plates


URLS=("https://guide.test/pt/cliff","https://guide.test/en/cliff")


def encoded(rgb):
    stream=BytesIO()
    Image.fromarray(rgb).save(stream,"PNG")
    return stream.getvalue()


def sources(raw, names, *, slot=3, place="West face", inventory=None):
    """Use the ordinary archive reader and publisher citations for one sealed photo."""
    sha=sha256(raw).hexdigest()
    stream=BytesIO()
    with ZipFile(stream,"w") as archive:
        archive.writestr("sha256/"+sha,raw)
    slot_docs=[]
    citations=[]
    image_url=f"https://guide.test/gallery/{slot}.png"
    for i,language in enumerate(("pt","en")):
        if inventory:
            published=inventory[language]
            source,doc_sha=published["url"],published["rawHtmlSha256"]
            record,=[photo for gallery in published["galleries"] for photo in gallery["slots"] if photo["slot"]==slot]
            assert sha in record["archivedAcquisitionSha256s"]
            image_url=f"https://static.wixstatic.com/media/{record['slug']}"
            item={"title":record["title"],"caption":record["caption"],"slug":record["slug"]}
        else:
            source,doc_sha=URLS[i],str(i)*64
            item={"title":place+" magazine topo","caption":"","slug":f"{slot}.png"}
        item.update(index=slot-1,assetUrl=image_url)
        slot_docs.append({"url":source,"language":language,"originalSha256":doc_sha,"blocks":[{"key":f"gallery-{language}","sourceUrl":source,
            "sourceSha256":doc_sha,"galleryItem":item}]})
        citations.append({"sourceUrl":source,"sourceSha256":doc_sha,"language":language})
    plates=with_archive(stream,sha,slot_docs[0],image_url)
    entries=[{"place":place,"label":label,"name":name,"legends":[],
              "table":[{"citation":{**citation,"block":f"row-{label}-{citation['language']}"}}
                       for citation in citations]} for label,name in names]
    return plates,entries,slot_docs


def with_archive(stream,sha,primary,image_url):
    manifest={"documents":[{},{}],"originals":[{"url":image_url,"image":sha,"original":sha}]}
    with ZipFile(stream) as archive:
        return checked_plates(None,("manifest",manifest),primary,archive=archive)


def bind(plates, entries, docs):
    rows=inventory_rows({"tableClimbs":entries,"legendOnlyReadings":[]},docs[0]["url"])
    holds=inventory_overlaid_keys(rows,entries,plates,docs,docs[0]["url"])
    subjects={(row["place"],row["number"],row["name"]):"subject-"+row["number"] for row in rows}
    with patch("website_entry_inventory.source_appearances.trace",side_effect=lambda *args:args[2]) as trace:
        record_traces(None,"edition",rows,plates,{},subjects)
    assert all(call.args[4] is None for call in trace.call_args_list)
    return {row["number"]:row["appearances"] for row in rows},holds


def synthetic(*, erased=False, wrong_number=False):
    w,h=850,580
    y,x=np.indices((h,w))
    shade=np.uint8(82+8*np.sin(x*.061)+5*np.cos((x+y)*.04))
    rgb=np.repeat(shade[:,:,None],3,axis=2)
    # The key is on the other side of a different raster. Its local numeric
    # identity and the independent numerals on the rock are separate readings.
    magenta=(223,29,220)
    labels=("21-Talus", "22-Overhang", "23-Corner", "24-Ridge", "25-Summit", "26-Mantle")
    for i,text in enumerate(labels):
        row_y=425+17*i
        cv2.rectangle(rgb,(703,row_y-4),(708,row_y-2),magenta,-1)
        if not erased:
            text=text.replace("23-","28-") if wrong_number else text
            cv2.putText(rgb,text,(714,row_y),cv2.FONT_HERSHEY_DUPLEX,.36,(247,247,247),1,cv2.LINE_AA)
    cv2.line(rgb,(442,362),(421,300),magenta,2,cv2.LINE_AA)
    cv2.putText(rgb,"23",(425,381),cv2.FONT_HERSHEY_DUPLEX,.42,magenta,1,cv2.LINE_AA)
    return encoded(rgb)


class OverlaidPhotoKeyTests(unittest.TestCase):
    def setUp(self):
        cv2.setNumThreads(1)

    def test_right_edge_numbered_transfer_and_erased_or_changed_key(self):
        names=[("21","Talus"),("22","Overhang"),("23","Corner"),("24","Ridge"),("25","Summit"),("26","Mantle"),
               ("23.a","Corner (variant)")]
        for kind in ("complete","erased","changed"):
            with self.subTest(kind=kind):
                raw=synthetic(erased=kind=="erased",wrong_number=kind=="changed")
                plates,entries,docs=sources(raw,names)
                self.assertEqual(plates[3]["reading"]["reading"],"overlaid_photo_key")
                rows,holds=bind(plates,entries,docs)
                self.assertEqual(rows["23.a"],[])
                if kind=="complete":
                    view,=rows["23"]
                    self.assertEqual(view["overlaidKey"]["namespace"],"number")
                    self.assertEqual(view["trace"],"blocked")
                    self.assertEqual(view["photoHold"]["reason"],"overlaid_photo_key_clean_background_unverified")
                else:
                    self.assertEqual(rows["23"],[])
                    self.assertIn("overlaid_photo_key_rows_unreadable" if kind=="erased" else
                                  "overlaid_photo_key_entry_unverified",{hold["code"] for hold in holds})

    def test_plain_photo_caption_cannot_create_an_embedded_key(self):
        plain=encoded(np.full((580,850,3),75,np.uint8))
        plates,entries,docs=sources(plain,[("23","Corner")])
        with patch("website_overlaid_key.optical_words",side_effect=AssertionError("no optical key")):
            reading=inspect_original(plain,sha256(plain).hexdigest(),plates[3]["gallery"])
        self.assertEqual(reading["reading"],"no_numbered_text_legend")
        self.assertEqual(bind(plates,entries,docs),({"23":[]},[]))

    @unittest.skipUnless(os.environ.get("ROCKINGEST_OVERLAID_KEY_FIXTURES"),"requires frozen published source")
    def test_archived_gif_places_verified_cuba_key_and_only_its_observed_numeral(self):
        fixtures=Path(os.environ["ROCKINGEST_OVERLAID_KEY_FIXTURES"])
        raw=(fixtures/"original-slot-42.gif").read_bytes()
        inventory=json.loads((fixtures.parent/"reference-census/gallery-bindings.json").read_bytes())["espinhaco"]
        fields=inventory["pt"]["rows"]
        names=[(row["#"],row["Route Name"]) for row in fields if row["Sub Sector"]=="Espinhaço"]
        plates,entries,docs=sources(raw,names,slot=42,place="Espinhaço",inventory=inventory)
        reading=plates[42]["reading"]["overlaidKey"]
        self.assertEqual(reading["pixels"],[873,617])
        self.assertEqual(reading["originalSha256"],"1300f04665b6f035a3cafe0cde19da3793a88711a5924e8c9ae1fc12a090dfea")
        self.assertEqual([col["namespace"] for col in reading["columns"]],["number","letter"])
        rows,holds=bind(plates,entries,docs)
        cuba,=rows["15"]
        self.assertEqual((cuba["slot"],cuba["number"],cuba["visibility"],cuba["trace"]),(42,"15","visible","blocked"))
        key=cuba["overlaidKey"]
        self.assertEqual(key["printedKeyRow"]["name"],"Cuba livre")
        self.assertEqual(key["printedKeyRow"]["namespace"],"number")
        x,y,X,Y=key["printedKeyRow"]["box"]
        self.assertTrue(x<=48<X and y<=565<Y)
        glyph,=key["photoGlyphs"]
        x,y,X,Y=glyph["box"]
        self.assertTrue(x<=628<X and y<=458<Y)
        self.assertEqual(glyph["pigment"],"magenta")
        self.assertEqual(len(key["catalogueCitations"]),2)
        self.assertEqual(cuba["issues"][0]["code"],"overlaid_photo_key_stroke_unverified")
        record_preparations([{"appearances":[cuba]}],{"prepared":[{"slot":42,"verificationId":"unrelated",
                                                                  "cleanedAsset":"unrelated"}]})
        self.assertNotIn("cleanPhoto",cuba)
        self.assertIn("photoHold",cuba)
        self.assertEqual(rows["15.a"],[])
        self.assertIn("overlaid_photo_key_rows_unreadable",{hold["code"] for hold in holds})
        for number in ("8","13","16","17"):
            view,=rows[number]
            self.assertEqual(view["visibility"],"unresolved")
            self.assertEqual(view["overlaidKey"]["printedKeyRow"]["label"],number)
        # An independently measured legible letter survives the reader as a
        # separate printed identity. Even an exact name does not locate a line.
        found={row["label"]:row["name"] for row in reading["columns"][1]["rows"]}
        self.assertEqual(found["Q"],"Diedro")
        self.assertEqual(found["R"],"Palacete")
        self.assertNotIn("15",found)

        crossed=deepcopy(docs)
        crossed[1]["blocks"][0]["galleryItem"]["assetUrl"]="https://guide.test/other-image"
        mismatched,holds=bind(plates,entries,crossed)
        self.assertFalse(any(mismatched.values()))
        self.assertEqual([hold["code"] for hold in holds],["overlaid_photo_key_placement_unverified"])

        wrong_table=deepcopy(entries)
        changed_entry=next(entry for entry in wrong_table if entry["label"]=="15")
        changed_entry["table"][0]["citation"]["sourceSha256"]="0"*64
        wrong_rows,holds=bind(plates,wrong_table,docs)
        self.assertEqual(wrong_rows["15"],[])
        self.assertTrue(any(hold.get("printedKeyRow",{}).get("label")=="15" for hold in holds))
        wrong_slot,holds=bind({43:plates[42]},entries,docs)
        self.assertFalse(any(wrong_slot.values()))
        self.assertEqual([hold["code"] for hold in holds],["overlaid_photo_key_placement_unverified"])

        # Erase only the light name pixels in the original indexed GIF. The
        # numbered prefix, swatch, and the separate on-rock numeral stay put.
        with Image.open(BytesIO(raw)) as photo:
            palette=photo.getpalette()
            indexed=np.asarray(photo).copy()
            original_pixels=np.asarray(photo.convert("RGB"))
        name=original_pixels[559:570,49:90].astype(int)
        letters=(name.min(axis=2)>105)&(name.mean(axis=2)>127)
        self.assertEqual(np.count_nonzero(letters),111)
        indexed[559:570,49:90][letters]=indexed[569,48]
        erased=Image.fromarray(indexed,"P")
        erased.putpalette(palette)
        data=BytesIO()
        erased.save(data,"GIF")
        damaged=data.getvalue()
        damaged_sha=sha256(damaged).hexdigest()
        damaged_photo=inspect_original(damaged,damaged_sha,plates[42]["gallery"])
        isolated=deepcopy(plates)
        isolated[42]["reading"]=damaged_photo
        isolated[42]["original"]["original"]=damaged_sha
        damaged_rows,_=bind(isolated,entries,docs)
        self.assertEqual(damaged_rows["15"],[])
        self.assertEqual([number for number,views in wrong_rows.items() if views],
                         [number for number,views in damaged_rows.items() if views])
        def other_rows(photo):
            return [([row for row in column["rows"] if row["label"]!="15"],column["namespace"])
                    for column in photo["columns"]]
        self.assertEqual(other_rows(reading),other_rows(damaged_photo["overlaidKey"]))

        ambiguous=deepcopy(plates)
        ambiguous[42]["reading"]["overlaidKey"]["numerals"].append({**glyph,"box":[x+25,y,X+25,Y]})
        rows,_=bind(ambiguous,entries,docs)
        self.assertEqual(rows["15"][0]["visibility"],"unresolved")
        self.assertEqual(rows["15"][0]["issues"][0]["code"],"overlaid_photo_key_glyph_ambiguous")

        # Remove the original magenta print, preserving both authentic key
        # columns. The printed name remains and the route view stays unlocated.
        with Image.open(BytesIO(raw)) as photo:
            modified=np.asarray(photo.convert("RGB")).copy()
        modified[453:464,622:635]=modified[464:475,622:635]
        changed=encoded(modified)
        changed_reading=inspect_original(changed,sha256(changed).hexdigest(),plates[42]["gallery"])
        altered=deepcopy(plates)
        altered[42]["reading"]=changed_reading
        altered[42]["original"]["original"]=sha256(changed).hexdigest()
        rows,_=bind(altered,entries,docs)
        self.assertEqual(rows["15"][0]["visibility"],"unresolved")
        self.assertEqual(rows["15"][0]["issues"][0]["code"],"overlaid_photo_key_glyph_unlocated")
