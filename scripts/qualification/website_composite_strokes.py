"""Verify short, coloured photographic itineraries within their own printed panel."""
import math
import re

import cv2
import numpy as np
from scipy.spatial import cKDTree

from climbing_ingest_worker.numbered_topo import GRAPH_LIMITS, stroke_network
from climbing_ingest_worker.topo_extraction import simplify_path
from solid_web_lines import centre_path


RECIPE = "local-colour-key-solid-itinerary-v1"
MAX_STROKE_PIXELS = 8500
MASKS = ((15,-24), (17,-22), (18,-22), (26,-15))


def single_printed_span(row):
    """The local key must describe one length with no separate pitch labels."""
    _, comma, details = row["text"].partition(",")
    return bool(comma and re.match(r"\s*\d{1,3}\s*m\s*,\s*\S", details, re.I) and
                len(re.findall(r"\b\d+\s*m\b", details, re.I)) == 1 and
                not re.search(r"\b(?:[lp]\s*\d|pitch\s+\d)\b", details, re.I))


def paint_fields(rgb):
    from website_composite_panels import colour_contrasts

    return {name: (contrast, contrast-cv2.morphologyEx(contrast,cv2.MORPH_OPEN,np.ones((7,7),np.uint8)))
            for name,contrast in colour_contrasts(rgb).items()}


def local_rectangle(box, origin):
    return np.asarray(box)-np.tile(origin,2)


def supported_stroke(contrast, detail, nearby, boxes, numeral, index):
    threshold,chromatic_floor = MASKS[index]
    original = np.uint8((detail>=threshold) & (contrast>=chromatic_floor))
    for left,top,right,bottom in boxes:
        original[top:bottom,left:right] = 0
    paint = cv2.morphologyEx(original,cv2.MORPH_CLOSE,cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(3,3)))
    _,components,stats,_ = cv2.connectedComponentsWithStats(paint,connectivity=8)
    left,top,right,bottom = nearby
    counts = np.bincount(components[top:bottom,left:right].ravel(),minlength=len(stats))
    em = numeral[3]-numeral[1]
    feet = [i for i in np.flatnonzero(counts>=em) if i and stats[i,3]>=5*em]
    if len(feet)!=1:
        return None
    x,y,width,height,area = map(int,stats[feet[0]])
    if area>MAX_STROKE_PIXELS:
        return None
    component=(components[y:y+height,x:x+width]==feet[0]).astype(np.uint8)
    seed=((left+right)//2-x,(top+bottom)//2-y)
    try:
        edges,nodes,_ = stroke_network(component,[(seed,max(2,round(.65*em)),{"index":0})])
    except ValueError as error:
        if str(error) not in GRAPH_LIMITS:
            raise
        return None
    leaves = [node for node,arms in nodes.items() if len(arms)==1]
    if len(leaves)<2:
        return None
    foot=max(leaves,key=lambda node:(node[1],node[0]))
    tip=min(leaves,key=lambda node:(node[1],node[0]))
    path=np.asarray(centre_path(component,foot,tip))
    if len(path)<5*em:
        return None
    path=path+[x,y]
    middle=(numeral[1]+numeral[3])/2
    if path[0,1]<=middle+.32*em or path[-1,1]>=middle-.32*em:
        return None
    steps = np.diff(path,axis=0)
    if np.max(path[:,1]-np.minimum.accumulate(path[:,1]))>.65*em or np.linalg.norm(steps,axis=1).sum()>2.2*(path[0,1]-path[-1,1]):
        return None
    nearest=cKDTree(path)
    if nearest.query([(left+right)/2,(top+bottom)/2])[0]>.7*em:
        return None
    for branch in edges.values():
        away = nearest.query(np.asarray(branch)+[x,y])[0] > .24*em
        if away.sum()>.75*em:
            return None
    witnessed = cv2.dilate(original,np.ones((3,3),np.uint8))[path[:,1],path[:,0]]
    gaps = np.diff(np.flatnonzero(np.r_[True,witnessed,True])).max()-1
    if witnessed.mean()<.90 or gaps>round(.28*em):
        return None
    return path


def station(point, em, fields, masks, ink, own_paint, *, uphill):
    """Find a compact paint terminal where the measured stroke actually stops."""
    x,y = point
    radius=max(4,round(.70*em))
    height,width=next(iter(masks.values())).shape
    left,right=max(0,x-radius),min(width,x+radius+1)
    top,bottom=max(0,y-radius),min(height,y+radius+1)
    observed=[]
    for paint,widths in masks.items():
        distances=widths[top:bottom,left:right]
        yy,xx=np.where(distances >= max(1.7,.12*em))
        xx,yy=xx+left,yy+top
        allowed=(np.hypot(xx-x,yy-y)<=radius) & (((y-yy) if uphill else (yy-y))>=-.18*em)
        if not allowed.any():
            continue
        xx,yy=xx[allowed],yy[allowed]
        signal=widths[yy,xx]
        quality=signal-.09*np.hypot(xx-x,yy-y)
        chosen=int(np.argmax(quality))
        if max(signal)<max(2.,.145*em):
            continue
        point=[int(xx[chosen]),int(yy[chosen])]
        p,q=point
        raw,detail=fields[paint]
        if detail[q,p] < 20 or raw[q,p] < 43:
            continue
        if not ink_contact((x,y),point,ink[own_paint] | ink[paint]):
            continue
        observed.append({"centre":point,"pigment":paint,"width":round(2*float(widths[q,p]),2)})
    if len(observed)==1:
        return observed[0]
    return None


def distance(a,b):
    return float(np.linalg.norm(np.asarray(a)-b))


def same_stroke(a,b,em):
    return (cKDTree(a).query(b)[0].max()<=max(2.,.25*em) and
            cKDTree(b).query(a)[0].max()<=max(2.,.25*em))


def ink_contact(a,b,mask):
    """A raster contact may be antialiased but may not jump to nearby artwork."""
    xs,ys=np.rint(np.linspace(a,b,max(2,math.ceil(distance(a,b))+1))).astype(int).T
    witness=mask[ys,xs]
    return witness.mean()>=.8 and not np.any(~witness[:-1] & ~witness[1:])


def contact(path, parent, em, ink):
    """A terminating limb can adopt a uniquely measured existing lower stroke."""
    limb = path[0]
    joined = parent["path"]
    distances = np.linalg.norm(joined-limb,axis=1)
    tangent = path[min(len(path)-1,round(.48*em))]-limb
    if distances.min()>max(2.,.34*em) or not tangent.any():
        return None
    index = int(distances.argmin())
    if not .65*em<=index<=.48*len(joined):
        return None
    lower = joined[index]-joined[max(0,index-round(.48*em))]
    if not lower.any() or np.dot(tangent,lower)<.48*np.linalg.norm(tangent)*np.linalg.norm(lower):
        return None
    separate = path[round(1.3*em):round(2.6*em)]
    if len(separate)<.8*em or cKDTree(joined).query(separate)[0].min()<.22*em:
        return None
    return index if ink_contact(limb,joined[index],ink) else None


def keyed_rows(panel):
    for mark in panel["numerals"]:
        if key:=mark.get("colourKey"):
            rows=[row for row in panel["legend"]["rows"] if row["number"]==mark["number"] and row["box"]==key["box"]]
            if len(rows)==1:
                yield mark,rows[0]


def native_frame_holds(panel, native_pixels, analysis_pixels, max_edge):
    keyed={(key["number"],tuple(key["box"])) for key in panel["colourKeyRows"]}
    return [{"number":row["number"],"printedKeyBox":row["box"],
             "reason":"native_stroke_unverified_after_analysis_resize",
             "nativePixels":native_pixels,"analysisPixels":analysis_pixels,"maxTraceFrameEdgePixels":max_edge}
            for row in panel["legend"]["rows"] if (row["number"],tuple(row["box"])) in keyed and single_printed_span(row)]


def trace_panel(rgb, panel, original_sha):
    """Keep ordered paths with positive endpoints and two independent paint masks."""
    if not panel.get("colourKeyRows"):
        return [],[]
    left,top,right,bottom = panel["box"]
    origin=np.asarray([left,top])
    fields=paint_fields(rgb[top:bottom,left:right])
    marks=[mark for mark in panel["numerals"] if mark.get("colourKey")]
    boxes=[local_rectangle(mark["box"],origin) for mark in panel["numerals"]]
    masks={paint: cv2.distanceTransform(np.uint8((raw>=43)&(detail>=24)),cv2.DIST_L2,5)
           for paint,(raw,detail) in fields.items() if any(mark["pigment"]==paint for mark in marks)}
    ink={paint: cv2.dilate(np.uint8((raw>=-16)&(detail>=15)),np.ones((3,3),np.uint8)).astype(bool)
         for paint,(raw,detail) in fields.items() if paint in masks}
    by_number,held={},[]
    for mark,row in keyed_rows(panel):
        if not single_printed_span(row):
            held.append({"number":mark["number"],"reason":"complete_historical_itinerary_unverified",
                         "printedKeyBox":row["box"]})
            continue
        raw,detail=fields[mark["pigment"]]
        numeral=local_rectangle(mark["box"],origin)
        near=local_rectangle(mark["nearbyPigmentBox"],origin)
        em=numeral[3]-numeral[1]
        options=[]
        for index in range(len(MASKS)):
            path=supported_stroke(raw,detail,near,boxes,numeral,index)
            if path is None:
                continue
            upper=station(path[-1],em,fields,masks,ink,mark["pigment"],uphill=True)
            if upper is None:
                continue
            lower=station(path[0],em,fields,masks,ink,mark["pigment"],uphill=False)
            options.append({"path":path,"upper":upper,"lower":lower,"mask":index})
        # A looser raster can reach a ghost branch. Require another extraction
        # to reach the same contacts and ordered ink before using either.
        agreeing=[candidate for candidate in options if any(other is not candidate and
                  same_stroke(candidate["path"],other["path"],em) and
                  compatible_stations(candidate["upper"],other["upper"],em) and
                  compatible_stations(candidate["lower"],other["lower"],em) for other in options)]
        if not agreeing or any(not same_stroke(agreeing[0]["path"],other["path"],em) for other in agreeing[1:]):
            held.append({"number":mark["number"],"reason":"continuous_solid_ink_or_terminal_unverified",
                         "printedKeyBox":row["box"]})
            continue
        by_number[mark["number"]]={**agreeing[0],"mark":mark,"em":em,"masks":[v["mask"] for v in agreeing]}

    direct={n:v for n,v in by_number.items() if v["lower"] is not None}
    complete=[]
    for number,trace in by_number.items():
        lower=trace["lower"]
        path=trace["path"]
        junction=None
        if lower is None:
            peers=[(name,other,index) for name,other in direct.items()
                   if (index:=contact(path,other,trace["em"],ink[trace["mark"]["pigment"]]
                                       | ink[other["mark"]["pigment"]])) is not None]
            if len(peers)!=1:
                held.append({"number":number,"reason":"shared_lower_terminal_unverified",
                             "printedKeyBox":trace["mark"]["colourKey"]["box"]})
                continue
            peer,other,join=peers[0]
            lower=other["lower"]
            junction={"peerNumber":peer,"point":(other["path"][join]+origin).tolist()}
            path=np.vstack((other["path"][:join+1],path))
        upper=trace["upper"]
        joined=np.vstack((lower["centre"],path,upper["centre"]))
        points=(np.asarray(simplify_path(joined.tolist(),epsilon_pixels=.8))+origin).tolist()
        complete.append({"number":number,"recipe":RECIPE,"originalSha256":original_sha,"panelId":panel["id"],
                         "panelBox":panel["box"],"points":points,"numeralBox":trace["mark"]["box"],
                         "printedKeyBox":trace["mark"]["colourKey"]["box"],"pigment":trace["mark"]["pigment"],
                         "stationStart":{**lower,"centre":(np.asarray(lower["centre"])+origin).tolist()},
                         "stationFinish":{**upper,"centre":(np.asarray(upper["centre"])+origin).tolist()},
                         "paintThresholds":[{"localContrast":MASKS[i][0],"colourContrast":MASKS[i][1]}
                                            for i in trace["masks"]],
                         **({"sharedLower":junction} if junction else {})})
    return complete,held


def compatible_stations(a,b,em):
    if a is None or b is None:
        return a is b
    return a["pigment"]==b["pigment"] and distance(a["centre"],b["centre"])<=.30*em
