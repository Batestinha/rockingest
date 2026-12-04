from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np
from PIL import Image

from rockingest_engine import climb_assets, climb_topos
from rockingest_engine.db import digest
from website_clean_photo import prepare
from website_composite_panels import read_sheet
from website_entry_inventory import record_preparations
from website_historical_photo import UnverifiedPanel, identify, painting


def image_bytes(rgb):
    buffer=BytesIO()
    Image.fromarray(rgb).save(buffer,format="PNG")
    return buffer.getvalue()


def fixture():
    height,width=440,700
    yy,xx=np.indices((height,width))
    shade=np.uint8(89+9*np.sin(xx/9)+7*np.cos(yy/7)+7*np.sin((xx+yy)/4))
    photo=np.repeat(shade[:,:,None],3,axis=2)
    artwork,panels,rows,associations={},{},[],[]
    store={}

    def put(raw):
        digest=sha256(raw).hexdigest()
        store[digest]=raw
        return digest

    for offset,slot in ((0,2),(350,2)):
        left,top,right,bottom=offset+20,90,offset+320,410
        markings,strokes,colour_rows=[],[],[]
        for i,(label,colour,paint) in enumerate((
                ("51","cyan",(35,223,227)),("67","yellow",(237,223,25)),("84","red",(229,23,19)))):
            path=[[offset+86+i*50,335],[offset+104+i*50,265],[offset+102+i*50,224],[offset+114+i*48,140]]
            mark_x=offset+117+i*49
            cv2.putText(photo,label,(mark_x,249),cv2.FONT_HERSHEY_DUPLEX,.63,paint,2,cv2.LINE_AA)
            for x,y in (path[0],path[-1]):
                cv2.circle(photo,(x,y),4,paint,-1,cv2.LINE_AA)
            if label=="84":
                for a,b in zip(path,path[1:]):
                    for d in np.arange(0.,.95,.17):
                        start=np.rint(np.asarray(a)*(1-d)+np.asarray(b)*d).astype(int)
                        finish=np.rint(np.asarray(a)*(1-d-.085)+np.asarray(b)*(d+.085)).astype(int)
                        cv2.line(photo,tuple(start),tuple(finish),paint,2,cv2.LINE_AA)
            else:
                cv2.polylines(photo,[np.asarray(path)],False,paint,2,cv2.LINE_AA)
                strokes.append({"number":label,"points":path,
                                "stationStart":{"centre":path[0],"width":7},
                                "stationFinish":{"centre":path[-1],"width":7}})
            key={"number":label,"box":[offset+21,28+14*i,offset+166,40+14*i]}
            markings.append({"number":label,"pigment":colour,"colourKey":key,"box":[mark_x,235,mark_x+26,251]})
            colour_rows.append({**key,"pigment":colour})
        # A detached illustration and a neutral access overlay are different features.
        cv2.ellipse(photo,(offset+255,360),(13,8),12,0,360,(230,24,16),-1)
        cv2.ellipse(photo,(offset+267,371),(13,8),-25,0,360,(18,24,236),-1)
        artwork[offset]=(offset+242,350,offset+282,382)
        if offset:
            for x in range(offset+45,offset+89,8):
                cv2.line(photo,(x,367),(x+5,368),(240,240,240),1,cv2.LINE_AA)
        panels[offset]={"box":[left,top,right,bottom],"numerals":markings,"solidStrokes":strokes,
                        "colourKeyRows":colour_rows}
    original=put(image_bytes(photo))
    page={"id":"page","number":102,"sha256":original,"image_blob":original}
    sheet={"originalSha256":original,"panels":list(panels.values()),"pixels":[width,height]}
    for offset,panel in panels.items():
        panel["id"]=digest([original,panel["box"]])
        l,t,r,b=panel["box"]
        cropped,_,_,crop=climb_assets.source_photo_jpeg(store[original],(l/width,t/height,(r-l)/width,(b-t)/height))
        crop_sha=put(cropped)
        asset=str(climb_assets.asset_id(crop_sha))
        for stroke in panel["solidStrokes"]:
            number=stroke["number"]
            subject=f"subject-{offset}-{number}"
            points=[{"x":(x/width-crop[0])/crop[2],"y":(y/height-crop[1])/crop[3]} for x,y in stroke["points"]]
            associations.append({"assetId":asset,"subjectId":subject,"kind":"PHOTO","sourcePages":[102],
                "originalPage":{"number":102,"crop":crop},"drawings":[{"label":number,"points":points}],
                "photographEstablished":True})
            rows.append({"subjectId":subject,"appearances":[{"slot":2,"number":number,"trace":"verified",
                "originalSha256":original,"source":{"sourceUrl":"https://guide.test/area"},
                "panel":{"panelId":panel["id"],"originalSha256":original,"solidStroke":stroke}}]})
    rows.append({"subjectId":"red-itinerary","appearances":[{"slot":2,"number":"84","trace":"blocked",
                "originalSha256":original,"panel":{"panelId":panels[0]["id"],"originalSha256":original}}]})
    historical={2:(page,{"reading":{"compositePanels":sheet}})}
    return photo,artwork,panels,rows,associations,store,put,historical


class HistoricalPhotoTests(unittest.TestCase):
    def test_exact_framed_asset_prepares_only_its_own_panel_and_preserves_artwork(self):
        image,artwork,panels,rows,associations,store,put,historical=fixture()
        db=Mock()

        def execute(query,values):
            cursor=Mock()
            cursor.fetchone.return_value=None
            if "FROM climb_media_assets" in query:
                checksum=next(sha for sha in store if str(climb_assets.asset_id(sha))==values[0])
                cursor.fetchone.return_value={"sha256":checksum,"image_blob":checksum}
            return cursor

        db.execute.side_effect=execute
        ctx=Mock()
        ctx.__enter__=Mock(return_value=db)
        ctx.__exit__=Mock()
        with (patch("website_clean_photo.connect",return_value=ctx),
              patch("website_historical_photo.blobs.read",side_effect=store.__getitem__),
              patch("website_historical_photo.blobs.put",side_effect=put),
              patch("website_clean_photo.proof_unit",side_effect=lambda *args: args[2]) as receipts,
              patch.object(climb_topos,"commit",side_effect=lambda db,unit,verdict,**kw:
                           {"assetId":unit["input"]["result"]["imageSha256"]}) as commit):
            results=prepare("edition",associations,{},historical=historical,inventory=rows)
        commit.assert_called_once()
        finished,=results["prepared"]
        held,=results["held"]
        self.assertEqual(finished["panelId"],panels[0]["id"])
        self.assertEqual(held["panelId"],panels[350]["id"])
        self.assertEqual(held["reason"],"historical_panel_unaccounted_neutral_or_access_ink")
        self.assertTrue(held["panelPixelBoxes"])
        data=commit.call_args.args[1]["input"]
        self.assertEqual(len(data["lines"]),2)
        self.assertEqual(data["historicalPanel"]["panel"]["box"],panels[0]["box"])
        self.assertEqual({call.args[2] for call in receipts.call_args_list},
                         {"website_photo_hold","climb_topo_cleanup","climb_topo_verify"})
        with Image.open(BytesIO(store[finished["cleanedAsset"]])) as cleaned:
            pixels=np.array(cleaned.convert("RGB"))
        a,b,c,d=panels[0]["box"]
        x,y,X,Y=artwork[0]
        repair_error=np.abs(pixels.astype(int)-image[b:d,a:c].astype(int))
        self.assertLess(np.quantile(repair_error[y-b:Y-b,x-a:X-a],.98),10)
        self.assertLess(repair_error[:27,:26].mean(),2)
        self.assertLess(repair_error[135:165,7:26].mean(),2)
        self.assertGreater(repair_error[180:245,60:95].max(),90)
        record_preparations(rows,results)
        for row in rows:
            view,=row["appearances"]
            if row["subjectId"].startswith("subject-0-"):
                self.assertEqual(view["cleanPhoto"]["assetId"],finished["cleanedAsset"])
            elif row["subjectId"].startswith("subject-350-"):
                self.assertEqual(view["photoHold"]["reason"],held["reason"])
                self.assertNotIn("cleanPhoto",view)
            else:
                self.assertNotIn("cleanPhoto",view)

    def test_an_asset_with_a_mismatched_crop_does_not_inherit_the_other_panel_proof(self):
        _,_,panels,rows,associations,store,_,historical=fixture()
        groups=climb_topos.groups(associations)
        first=associations[0]["assetId"]
        groups[first]["originalPage"]=deepcopy(groups[associations[2]["assetId"]]["originalPage"])
        with patch("website_historical_photo.blobs.read",side_effect=store.__getitem__):
            jobs,holds=identify(rows,historical,groups)
        self.assertNotIn(first,jobs)
        hold,=holds
        self.assertEqual(hold["panelId"],panels[0]["id"])
        self.assertEqual(hold["reason"],"historical_panel_asset_or_source_lines_unverified")
        self.assertEqual(len(jobs),1)

    @unittest.skipUnless(os.environ.get("ROCKINGEST_COMPOSITE_PANEL_FIXTURES"),"requires historical original")
    def test_original_historical_panel_retains_the_unlocalized_pale_overlay_hold(self):
        root=Path(os.environ["ROCKINGEST_COMPOSITE_PANEL_FIXTURES"])
        raw=(root/"ravina-gallery-2.jpg").read_bytes()
        digest=sha256(raw).hexdigest()
        parsed=read_sheet(raw,digest,None)
        panel=parsed["panels"][1]
        self.assertEqual({stroke["number"] for stroke in panel["solidStrokes"]},{"14","15"})
        with Image.open(BytesIO(raw)) as image:
            crop=np.asarray(image.convert("RGB").crop(tuple(panel["box"])))
        with self.assertRaisesRegex(UnverifiedPanel,"historical_panel_unaccounted_neutral_or_access_ink") as reason:
            painting(crop,panel,panel["box"][:2])
        self.assertTrue(reason.exception.boxes)
