"""Verify and prepare an individual photograph from a historical gallery sheet."""
from collections import defaultdict
from hashlib import sha256
from io import BytesIO

import cv2
import numpy as np
from PIL import Image

from rockingest_engine import blobs, climb_assets, climb_topos
from rockingest_engine.db import digest
from solid_web_lines import dense_path
from website_composite_panels import colour_contrasts


RECIPE = "historical-panel-localized-ink-v2"


class UnverifiedPanel(ValueError):
    def __init__(self,reason,boxes=()):
        super().__init__(reason)
        self.boxes = list(boxes)[:16]


def identify(inventory, photos, groups):
    """Resolve the actual cropped asset and independently rebind every source line."""
    views = defaultdict(list)
    for row in inventory:
        for view in row["appearances"]:
            if view.get("trace")=="verified" and (panel:=view.get("panel")) and panel.get("solidStroke"):
                views[view["slot"],panel["panelId"]].append((row["subjectId"],view))
    candidates = defaultdict(list)
    held = []
    for (slot,panel_id), entries in views.items():
        identity={"slot":slot,"panelId":panel_id,"sourceOriginalSha256":entries[0][1]["originalSha256"]}
        if slot not in photos:
            held.append({**identity,"basis":digest(identity),"reason":"historical_panel_source_binding_mismatch"})
            continue
        page,plate=photos[slot]
        sheet=plate["reading"]["compositePanels"]
        panels=[panel for panel in sheet["panels"] if panel["id"]==panel_id]
        if len(panels)!=1 or sheet["originalSha256"]!=page["sha256"] or page["sha256"]!=identity["sourceOriginalSha256"]:
            held.append({**identity,"basis":digest(identity),"reason":"historical_panel_source_binding_mismatch"})
            continue
        panel,=panels
        width,height=sheet["pixels"]
        l,t,r,b=panel["box"]
        box=(l/width,t/height,(r-l)/width,(b-t)/height)
        jpeg,w,h,crop=climb_assets.source_photo_jpeg(blobs.read(page["image_blob"]),box)
        checksum=sha256(jpeg).hexdigest()
        asset=str(climb_assets.asset_id(checksum))
        lines=[{"subjectId":subject,"label":view["number"],"points":[{"x":(x/width-crop[0])/crop[2],
               "y":(y/height-crop[1])/crop[3]} for x,y in view["panel"]["solidStroke"]["points"]]}
               for subject,view in entries]
        proof={**identity,"sourcePageId":str(page["id"]),"sourcePage":page["number"],"sourcePixels":sheet["pixels"],
               "projectionSha256":page["image_blob"],"crop":crop,"assetSha256":checksum,"assetPixels":[w,h],
               "panel":panel,"sourcePlacements":[view["source"] for _,view in entries],"lines":lines}
        candidates[asset].append(proof)
    accepted={}
    for asset, options in candidates.items():
        group=groups.get(asset,{})
        for proof in options:
            identity={key:proof[key] for key in ("slot","panelId","sourceOriginalSha256")}
            if len(options)!=1:
                reason="historical_panel_asset_alias_ambiguous"
            elif (group.get("pages")!=[proof["sourcePage"]] or
                  group.get("originalPage")!={"number":proof["sourcePage"],"crop":proof["crop"]} or
                  sorted(map(climb_topos.wire_digest,group.get("lines",())))!=sorted(map(climb_topos.wire_digest,proof["lines"]))):
                reason="historical_panel_asset_or_source_lines_unverified"
            else:
                accepted[asset]=proof
                continue
            held.append({**identity,"originalAsset":asset,"basis":digest([RECIPE,proof]),"reason":reason})
    return accepted,held


def rectangles(mask,minimum):
    _,_,stats,_=cv2.connectedComponentsWithStats(mask.astype(np.uint8))
    return [(int(x),int(y),int(x+w),int(y+h),int(area)) for x,y,w,h,area in stats[1:] if area>=minimum]


def painting(rgb, panel, origin):
    """Use the verified glyphs, paths and local key paints to isolate visible annotation ink."""
    h,w=rgb.shape[:2]
    fields=colour_contrasts(rgb)
    fields["magenta"]=np.minimum(rgb[:,:,0],rgb[:,:,2]).astype(np.int16)-rgb[:,:,1]
    keyed={(row["number"],row["pigment"],tuple(row["box"])) for row in panel["colourKeyRows"]}
    marks=[mark for mark in panel["numerals"] if (key:=mark.get("colourKey")) and
           (mark["number"],mark["pigment"],tuple(key["box"])) in keyed]
    if not marks or not panel["solidStrokes"]:
        raise UnverifiedPanel("historical_panel_overlay_inventory_unverified")
    if len(marks)!=len(keyed) or len({mark["number"] for mark in marks})!=len(marks):
        raise UnverifiedPanel("historical_panel_required_key_numeral_unlocated")
    em=float(np.median([mark["box"][3]-mark["box"][1] for mark in marks]))
    radius=max(2,round(em*.26))
    shape=(h,w)
    known={paint:np.zeros(shape,np.uint8) for paint in fields}
    numbered=np.zeros(shape,np.uint8)
    for mark in marks:
        x,y,X,Y=np.array(mark["box"])-np.tile(origin,2)
        for mask in (numbered,known[mark["pigment"]]):
            cv2.rectangle(mask,(x-1,y-1),(X+1,Y+1),1,-1)
    by_number={mark["number"]:mark for mark in marks}
    for stroke in panel["solidStrokes"]:
        mark=by_number.get(stroke["number"])
        if (not mark or (stroke["pigment"],stroke["numeralBox"],stroke["printedKeyBox"])!=
                (mark["pigment"],mark["box"],mark["colourKey"]["box"])):
            raise UnverifiedPanel("historical_panel_stroke_pigment_unverified")
        points=np.asarray(stroke["points"])-origin
        # A shared lower section carries the peer's measured paint. This
        # stroke's pigment is supported only from the actual junction upwards.
        if shared:=stroke.get("sharedLower"):
            path=dense_path(points)
            distance=np.linalg.norm(path-(np.asarray(shared["point"])-origin),axis=1)
            index=int(distance.argmin())
            if distance[index]>1.5 or index==len(path)-1:
                raise UnverifiedPanel("historical_panel_shared_pigment_boundary_unverified")
            points=path[index:]
        cv2.polylines(known[stroke["pigment"]],[np.rint(points).astype(np.int32)],False,1,2*radius+1)
        for terminal in (stroke["stationStart"],stroke["stationFinish"]):
            point=tuple(np.rint(np.asarray(terminal["centre"])-origin).astype(int))
            cv2.circle(known[terminal["pigment"]],point,max(radius,round(terminal["width"])),1,-1)
    localized=np.logical_or.reduce([mask!=0 for mask in known.values()])
    keyed_colours={paint for _,paint,_ in keyed}
    low,high={},{}
    for paint,raw in fields.items():
        ridge=raw-cv2.morphologyEx(raw,cv2.MORPH_OPEN,np.ones((7,7),np.uint8))
        low[paint]=(raw>=10)&(ridge>=12)
        high[paint]=(raw>=65)&(ridge>=18)
    # A compact, detached graphic using a second ink family is preserved.
    # Its broad colour fields differ from the fine painted routes and symbols.
    artwork=np.zeros(shape,np.uint8)
    large=[(paint,(x,y,X,Y)) for paint,raw in fields.items()
           for x,y,X,Y,area in rectangles(raw>=95,max(40,round(em*em*.55)))
           if max(X-x,Y-y)<5*em and .45<(X-x)/(Y-y)<2.2 and area>(X-x)*(Y-y)*.25]
    for paint,box in large:
        x,y,X,Y=box
        mates=[other for colour,other in large if colour!=paint and (paint not in keyed_colours or colour not in keyed_colours)
               and max(0,other[0]-X,x-other[2])<radius and max(0,other[1]-Y,y-other[3])<radius]
        for a,b,A,B in mates:
            left,top,right,bottom=min(a,x),min(b,y),max(A,X),max(B,Y)
            if not localized[top:bottom,left:right].any():
                cv2.rectangle(artwork,(left-2,top-2),(right+2,bottom+2),1,-1)
    # A clipped flat band belongs to the publisher's frame. Leave its exact
    # raster and antialiasing outside the painting mask.
    border=np.zeros(shape,np.uint8)
    for paint,mask in high.items():
        for x,y,X,Y,_ in rectangles(mask,10):
            if y<=1 and Y<=radius and X-x>=.8*w:
                border[:Y+2]=1
            if x<=1 and X<=radius and Y-y>=.25*h:
                border[:,:X+2]=1
    protected=(artwork|border)!=0
    neutral,brightness=rgb.min(axis=2),rgb.max(axis=2)
    window=np.ones((5,5),np.uint8)
    light=(neutral>=140)&(neutral-cv2.morphologyEx(neutral,cv2.MORPH_OPEN,window)>=21)
    dark=(brightness<=65)&(cv2.morphologyEx(brightness,cv2.MORPH_CLOSE,window)-brightness>=24)
    neutral_ink=(light|dark)&(np.ptp(rgb,axis=2)<=30)&~protected&(numbered==0)
    # A coherent light marking outside the proved colour/glyph inventory can
    # be an access route or printed caption, and can look like rock highlights.
    # Require source localization before attempting to alter it.
    neutral_groups=rectangles(cv2.dilate(neutral_ink.astype(np.uint8),np.ones((3,3),np.uint8)),
                              max(14,round(em)))
    if neutral_groups:
        raise UnverifiedPanel("historical_panel_unaccounted_neutral_or_access_ink",
                              [box[:4] for box in sorted(neutral_groups,key=lambda box:-box[4])])
    mask=numbered!=0
    for paint,ink in high.items():
        # The legend defines a glyph's pigment. Detached paint still needs
        # its own localized observation before the pixels can be removed.
        outside=ink&~protected&(known[paint]==0)
        groups=rectangles(outside,3)
        if groups:
            raise UnverifiedPanel("historical_panel_unaccounted_colour_ink",
                                  [box[:4] for box in sorted(groups,key=lambda box:-box[4])])
        mask |= low[paint] & (known[paint]!=0)
    mask=cv2.dilate(mask.astype(np.uint8),cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(3,3)))!=0
    if (mask&protected).any() or not .001<mask.mean()<.12:
        raise UnverifiedPanel("historical_panel_repair_mask_unbounded_or_overlaps_preserved_artwork")
    return mask,artwork!=0


def clean(original, group, proof):
    """Restore only the evidenced annotation mask on the exact framed asset."""
    with Image.open(BytesIO(blobs.read(proof["projectionSha256"]))) as projected:
        projected=np.array(projected.convert("RGB"))
    with Image.open(BytesIO(blobs.read(proof["sourceOriginalSha256"]))) as source:
        source=np.array(source.convert("RGB"))
    if not np.array_equal(projected,source) or list(source.shape[1::-1])!=proof["sourcePixels"]:
        raise UnverifiedPanel("historical_panel_projection_pixels_differ_from_source")
    l,t,r,b=proof["panel"]["box"]
    rgb=source[t:b,l:r].copy()
    if (original["sha256"]!=proof["assetSha256"] or
            sha256(blobs.read(original["image_blob"])).hexdigest()!=proof["assetSha256"] or
            list(rgb.shape[1::-1])!=proof["assetPixels"]):
        raise UnverifiedPanel("historical_panel_registered_crop_mismatch")
    mask,artwork=painting(rgb,proof["panel"],[l,t])
    repaired=cv2.inpaint(rgb,mask.astype(np.uint8),3,cv2.INPAINT_TELEA)
    output=BytesIO()
    Image.fromarray(repaired).save(output,"JPEG",quality=96,subsampling=0)
    data=output.getvalue()
    with Image.open(BytesIO(data)) as decoded:
        decoded=np.array(decoded.convert("RGB"))
    difference=np.abs(decoded.astype(np.int16)-rgb.astype(np.int16))
    outside=cv2.dilate(mask.astype(np.uint8),np.ones((5,5),np.uint8))==0
    if difference[outside].mean()>3.5 or (artwork.any() and np.quantile(difference[artwork],.98)>10):
        raise UnverifiedPanel("historical_panel_surroundings_or_artwork_changed")
    residual={}
    original_paints,restored_paints=colour_contrasts(rgb),colour_contrasts(decoded)
    for paint,channel in original_paints.items():
        before=channel>=65
        count=np.count_nonzero(before&mask)
        if count:
            residual[paint]=float(np.count_nonzero((restored_paints[paint]>=65)&before&mask)/count)
    if any(fraction>.16 for fraction in residual.values()):
        raise UnverifiedPanel("historical_panel_coloured_ink_remains")
    sha=blobs.put(data)
    result={"imageBlob":sha,"imageSha256":sha,"width":rgb.shape[1],"height":rgb.shape[0],"lines":group["lines"],
            "attempted":True,"pixelCleanupRecipe":RECIPE,"lineTracingRecipe":"local-colour-key-solid-itinerary-v1",
            "maskOutcome":"INK_REMOVED","panelId":proof["panelId"],"panelBox":proof["panel"]["box"],
            "nativeMaskSha256":sha256(mask.astype(np.uint8).tobytes()).hexdigest()}
    verdict={"outcome":"CLEANED","reason":"Localized panel markings were removed and the crop, artwork and source lines were verified.",
             "rockPhotograph":True,"linesRegistered":True,"remainingInk":[]}
    return result,verdict,residual
