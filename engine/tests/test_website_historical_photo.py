from contextlib import nullcontext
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
from foreground_website_rows import delivery_photos
from rockingest_engine.db import digest
from website_clean_photo import prepare
from website_composite_panels import read_sheet
from website_entry_inventory import record_preparations
from website_historical_photo import UnverifiedPanel, identify, painting


def image_bytes(rgb):
    buffer=BytesIO()
    Image.fromarray(rgb).save(buffer,format="PNG")
    return buffer.getvalue()


def fixture(*, extra_ink=None):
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
            key={"number":label,"box":[offset+21,28+14*i,offset+166,40+14*i]}
            numeral=[mark_x,235,mark_x+26,251]
            if label!="84":
                for x,y in (path[0],path[-1]):
                    cv2.circle(photo,(x,y),4,paint,-1,cv2.LINE_AA)
                cv2.polylines(photo,[np.asarray(path)],False,paint,2,cv2.LINE_AA)
                strokes.append({"number":label,"points":path,"pigment":colour,
                                "numeralBox":numeral,"printedKeyBox":key["box"],
                                "stationStart":{"centre":path[0],"width":7,"pigment":colour},
                                "stationFinish":{"centre":path[-1],"width":7,"pigment":colour}})
            markings.append({"number":label,"pigment":colour,"colourKey":key,"box":numeral})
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
    if extra_ink:
        extra_ink(photo)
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


def modern_photo(store):
    rgb=np.full((220,280,3),105,np.uint8)
    cv2.line(rgb,(131,173),(131,47),(225,24,17),3,cv2.LINE_AA)
    cv2.putText(rgb,"6a",(155,113),cv2.FONT_HERSHEY_DUPLEX,.55,(248,248,248),2,cv2.LINE_AA)
    jpeg,_,_,crop=climb_assets.source_photo_jpeg(image_bytes(rgb),(0,0,1,1))
    sha=sha256(jpeg).hexdigest()
    asset=climb_assets.asset_id(sha)
    store[sha]=jpeg
    points=[[131/280,173/220],[131/280,47/220]]
    record={"assetId":asset,"subjectId":"modern","kind":"PHOTO","sourcePages":[101],
            "originalPage":{"number":101,"crop":crop},"photographEstablished":True,"attribution":"",
            "drawings":[{"label":"7","points":[{"x":x,"y":y} for x,y in points]}]}
    reading={"slot":1,"originalSha256":sha,"pixels":[280,220],"held":[],"marks":[{"label":"7","radiusPixels":8}],
             "singlePitchCheck":{"labels":["7"]},"lines":[{"label":"7","colour":"red","points":points,
               "stationProof":{"number":"7","originalSha256":sha}}]}
    plate={"reading":reading}
    grades={"7":{"box":[150/280,98/220,181/280,118/220]}}
    return record,{101:(plate,grades)},{("modern",101):{"7":points}}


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

    def test_detached_or_wrong_pigment_on_a_documented_panel_is_held(self):
        image,_,panels,*_=fixture()
        panel=panels[0]
        l,t,r,b=panel["box"]
        rgb=image[t:b,l:r]
        before,_=painting(rgb,panel,[l,t])
        for control in ("detached keyed colour","foreign arm beside known path","unbound dashes"):
            with self.subTest(control=control):
                altered=rgb.copy()
                if control=="detached keyed colour":
                    cv2.line(altered,(20,42),(31,46),(210,36,31),2,cv2.LINE_AA)
                    changed=np.any(rgb!=altered,axis=2)
                    self.assertGreater(np.count_nonzero(changed),50)
                    self.assertFalse((changed&before).any())
                elif control=="foreign arm beside known path":
                    cv2.line(altered,(82,149),(85,169),(210,36,31),2,cv2.LINE_AA)
                else:
                    for y in range(75,106,10):
                        cv2.line(altered,(30,y),(31,y+4),(210,36,31),2,cv2.LINE_AA)
                with self.assertRaisesRegex(UnverifiedPanel,"historical_panel_unaccounted_colour_ink") as reason:
                    painting(altered,panel,[l,t])
                self.assertTrue(reason.exception.boxes)

    def test_mixed_gallery_prepares_and_projects_only_the_exact_original_assets(self):
        _,_,panels,rows,associations,store,put,historical=fixture()
        modern,plates,checked=modern_photo(store)
        source=store[next(sha for sha in store if climb_assets.asset_id(sha)==modern["assetId"])]
        cropped,_,_,crop=climb_assets.source_photo_jpeg(source,(0,0,.7,1))
        crop_id=climb_assets.asset_id(put(cropped))
        unrelated={**modern,"assetId":crop_id,"originalPage":{"number":101,"crop":crop},"drawings":[]}
        associations.extend((modern,unrelated))
        for row in rows:
            if row["subjectId"].startswith("subject-350-"):
                row["appearances"][0]["cleanPhoto"]={"assetId":"superseded-clean-crop"}
        images={}
        units={}
        wrong_reuse=[]
        historical_held=associations[2]["assetId"]
        historical_clean=associations[0]["assetId"]
        for record in associations:
            record["attribution"]=""
        for checksum,data in store.items():
            images[climb_assets.asset_id(checksum)]={"sha256":checksum,"image_blob":checksum,
                "receipt":{"sha256":checksum,"byteSize":len(data),"mimeType":"image/jpeg"}}

        def proof_unit(_db,_version,kind,key,data,receipt=None):
            identifier=f"{kind}:{key}"
            units[identifier]={"kind":kind,"input":data,"receipt":receipt}
            return identifier

        def execute(query,values):
            cursor=Mock()
            row=None
            all_rows=[]
            if "WHERE id=%s AND kind='climb_topo_cleanup'" in query:
                self.assertEqual(units[values[0]]["kind"],"climb_topo_cleanup")
                row=units[values[0]]
            elif "UPDATE units SET receipt=" in query:
                units[values[2]]["receipt"]=values[0].obj
            elif "AND input->>'assetId'=%s" in query and "SELECT receipt FROM units WHERE id=%s" in query:
                row=units[values[0]]
                self.assertEqual(row["input"]["assetId"],values[2])
            elif "SELECT source_id FROM versions" in query:
                row={"source_id":"source"}
            elif "INSERT INTO climb_media_assets" in query:
                asset,_,checksum,kind,_,_,blob=values
                images[asset]={"sha256":checksum,"image_blob":blob,"receipt":{
                    "sha256":checksum,"byteSize":len(store[blob]),"mimeType":kind}}
            elif "FROM climb_media_assets WHERE asset_id=%s" in query:
                row=images[values[0]]
            elif "SELECT u.id,u.input,u.receipt FROM units" in query:
                if values[0]==historical_held:
                    wrong_reuse.append(values[0])
            cursor.fetchone.return_value=row
            cursor.fetchall.return_value=all_rows
            return cursor

        db=Mock()
        db.execute.side_effect=execute
        with (patch("website_clean_photo.connect",side_effect=lambda:nullcontext(db)),
              patch("website_clean_photo.proof_unit",side_effect=proof_unit),
              patch("website_historical_photo.blobs.read",side_effect=store.__getitem__),
              patch("website_historical_photo.blobs.put",side_effect=put),
              patch.object(climb_assets,"attachments",return_value=associations)):
            preparations=prepare("edition",associations,plates,historical=historical,inventory=rows)
            record_preparations(rows,preparations)
            projected,pending=delivery_photos(db,"edition",associations,preparations,checked)
            # Substituting a clean hash from the other gallery frame does not
            # satisfy the modern route's exact expected clean rendition.
            wrong=deepcopy(preparations)
            by_asset={p["originalAsset"]:p for p in wrong["prepared"]}
            by_asset[modern["assetId"]]["cleanedAsset"]=by_asset[historical_clean]["cleanedAsset"]
            _,wrong_pending=delivery_photos(db,"edition",associations,wrong,checked)
        clean={p["originalAsset"]:p for p in preparations["prepared"]}
        held,=preparations["held"]
        self.assertEqual(set(clean),{modern["assetId"],historical_clean})
        self.assertEqual((clean[historical_clean]["panelId"],held["panelId"]),(panels[0]["id"],panels[350]["id"]))
        self.assertEqual(held["originalAsset"],historical_held)
        self.assertTrue(all("cleanPhoto" not in row["appearances"][0] for row in rows
                            if row["subjectId"].startswith("subject-350-")))
        self.assertFalse(pending)
        self.assertEqual(wrong_pending,["modern"])
        self.assertFalse(wrong_reuse)
        cleaned=[(r["subjectId"],r["media"]["imageView"]["id"],r["media"]["assetId"],r["drawing"]["label"])
                 for r in projected if r["media"]["imageView"]["role"]=="CLEANED"]
        self.assertCountEqual(cleaned,[
            ("modern",modern["assetId"],clean[modern["assetId"]]["cleanedAsset"],"7"),
            ("subject-0-51",historical_clean,clean[historical_clean]["cleanedAsset"],"51"),
            ("subject-0-67",historical_clean,clean[historical_clean]["cleanedAsset"],"67")])
        self.assertEqual({r["media"]["imageView"]["role"] for r in projected
                          if r["media"]["imageView"]["id"] in {historical_held,crop_id}},{"ORIGINAL"})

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
