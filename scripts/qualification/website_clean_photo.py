"""Prepare a photograph whose complete coloured route plate and grade captions have been read."""
import io

import cv2
import numpy as np
from PIL import Image

from rockingest_engine import blobs, climb_topos
from rockingest_engine.db import connect
from foreground_media import proof_unit
from numbered_web_photo import colour_mask
from website_photo_sources import ink_coverage


def clean(original, group, plate, grades):
    reading = plate["reading"]
    lines = {line["label"]:line for line in reading["lines"]}
    marks = {m["label"]:m for m in reading["marks"]}
    if (reading["held"] or set(lines) != set(grades) or set(lines) != set(marks) or
            {l.get("label") for l in group["lines"]} != set(lines) or len(group["lines"]) != len(lines)):
        raise ValueError("Independent labels, complete paths and printed grade locations are required")
    with Image.open(io.BytesIO(blobs.read(original["image_blob"]))) as im:
        rgb = np.asarray(im.convert("RGB"))
    h,w = rgb.shape[:2]
    frame = np.array([w,h])
    hsv = cv2.cvtColor(rgb,cv2.COLOR_RGB2HSV)
    mask = np.zeros((h,w),np.uint8)
    for number, line in lines.items():
        points = np.round(np.asarray(line["points"])*frame).astype(np.int32)
        if ink_coverage(rgb,line["points"],line["colour"]) < .98:
            raise ValueError("Native asset no longer matches the source ink")
        radius = max(3,round(marks[number]["radiusPixels"]*w/reading["pixels"][0]))
        corridor = np.zeros_like(mask)
        cv2.polylines(corridor,[points],False,255,max(6,round(radius*.9)))
        for tip in (points[0],points[-1]):
            cv2.circle(corridor,tuple(tip),round(3.4*radius),255,-1)
        coloured = cv2.bitwise_and(colour_mask(hsv,line["colour"]),corridor)
        mask |= cv2.dilate(coloured,cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(7,7)))
        for tip in (points[0],points[-1]):
            cv2.circle(mask,tuple(tip),round(radius*1.22),255,-1)
        x0,y0,x1,y1 = (round(c*n) for c,n in zip(grades[number]["box"],(w,h,w,h),strict=True))
        pad=max(2,round(.18*radius))
        cv2.rectangle(mask,(x0-pad,y0-pad),(x1+pad,y1+pad),255,-1)
    if not .0001 < np.mean(mask != 0) < .16:
        raise ValueError("The repair region does not isolate localized printed markings")
    repaired = cv2.inpaint(rgb,mask,4,cv2.INPAINT_TELEA)
    output = io.BytesIO()
    Image.fromarray(repaired).save(output,"JPEG",quality=96,subsampling=0)
    data = output.getvalue()
    with Image.open(io.BytesIO(data)) as im:
        decoded = np.asarray(im.convert("RGB"))
    region = cv2.dilate(mask,np.ones((9,9),np.uint8))==0
    if np.abs(decoded.astype(np.int16)-rgb.astype(np.int16))[region].mean() > 3.5:
        raise ValueError("The decoded photo changed outside the source markings")
    residual = {n:ink_coverage(decoded,line["points"],line["colour"]) for n,line in lines.items()}
    if any(v>.16 for v in residual.values()):
        raise ValueError("Coloured ink remains on a measured source route")
    for word in grades.values():
        x0,y0,x1,y1 = (round(c*n) for c,n in zip(word["box"],(w,h,w,h),strict=True))
        was = np.count_nonzero(rgb[y0:y1,x0:x1].min(axis=2)>218)
        after = np.count_nonzero(decoded[y0:y1,x0:x1].min(axis=2)>218)
        if not was or after > .08*was:
            raise ValueError("A printed grade is still visible")
    sha = blobs.put(data)
    result = {"imageBlob":sha,"imageSha256":sha,"width":w,"height":h,"lines":group["lines"],"attempted":True,
              "pixelCleanupRecipe":"website-coloured-plate-v1","lineTracingRecipe":"numbered-solid-web-line-v1",
              "maskOutcome":"INK_REMOVED"}
    verdict = {"outcome":"CLEANED", "reason":"All numbered strokes and grade labels were located on the original and the decoded repair passed independent ink and exterior pixel checks.",
               "rockPhotograph":True,"linesRegistered":True,"remainingInk":[]}
    return result,verdict,residual


def prepare(version, associations, plates_by_page):
    finished,held=[],[]
    for asset,group in climb_topos.groups(associations).items():
        if len(group["pages"])!=1 or group["pages"][0] not in plates_by_page:
            continue
        plate,grades=plates_by_page[group["pages"][0]]
        with connect() as db:
            previous=climb_topos.reusable(db,version,asset,group["lines"])
            if previous:
                finished.append({"slot":plate["reading"]["slot"],"cleanedAsset":previous["receipt"]["assetId"],"reused":True})
                continue
            original=db.execute("SELECT * FROM climb_media_assets WHERE asset_id=%s",(asset,)).fetchone()
        try:
            result,verdict,residual=clean(original,group,plate,grades)
        except ValueError as exc:
            held.append({"slot":plate["reading"]["slot"],"reason":str(exc)})
            continue
        key=climb_topos.key(asset,group["lines"])
        data={"assetId":asset,"originalSha256":original["sha256"],"imageBlob":original["image_blob"],
              "sourcePages":group["pages"],"subjectIds":group["subjects"],"lines":group["lines"]}
        with connect() as db:
            cleanup=proof_unit(db,version,"climb_topo_cleanup",key,data,result)
            check={**data,"cleanupId":cleanup,"result":result}
            identifier=proof_unit(db,version,"climb_topo_verify",key,check)
            receipt=climb_topos.commit(db,{"id":identifier,"version_id":version,"input":check},verdict,dispatch=False)
        finished.append({"slot":plate["reading"]["slot"],"cleanedAsset":receipt["assetId"],"originalAsset":asset,
                         "lines":len(group["lines"]),"remainingColourFractions":residual,"reused":False})
    return {"prepared":finished,"held":held}
