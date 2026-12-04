"""Verify numbered discs using the photographed paint and independent glyph readings."""
from collections import Counter, defaultdict
from math import hypot
import re
import subprocess
from time import monotonic

import cv2
import numpy as np

from numbered_photo_lines import normalized
from numbered_web_photo import disc_centres, glyph_bitmap, ocr_discs, topology_digit, verified_number
from website_panorama import blended_pigment, paint_core


RECIPE = "native-panorama-swatch-numerals-v1"
MAX_CANDIDATES = 96
MAX_COARSE_CANDIDATES = 1800
MAX_PIXELS = 48_000_000
MAX_SWATCHES = 12
OCR_SECONDS = 25
OCR_BANDS = ((142, 74), (157, 62), (171, 53), (185, 45), (199, 36))
LABEL = re.compile(r"[1-9]\d{0,2}")
ANGLES = np.linspace(0, 2*np.pi, 48, endpoint=False)
RAYS = np.stack((np.sin(ANGLES), np.cos(ANGLES)), axis=1)


def glyph_pieces(ink, radius):
    """Keep tall strokes on one printed baseline. Rings and isolated flecks are insufficient."""
    _, ids, stats, _ = cv2.connectedComponentsWithStats(ink)
    minimum = max(3,.042*radius**2)
    parts = [(int(x),int(y),int(w),int(h),i) for i,(x,y,w,h,area) in enumerate(stats[1:],1) if area >= minimum]
    if not 1 <= len(parts) <= 3:
        return []
    height = max(h for _,_,_,h,_ in parts)
    if not .57*radius <= height <= 1.18*radius:
        return []
    parts.sort()
    if any(not .69*height<=h<=height or not .23*h<=w<=1.12*h for _,_,w,h,_ in parts):
        return []
    if any(not -.12*height<=b-a-w<=.50*height or abs((y+h)-(z+v))>.18*height
           for (a,y,w,h,_),(b,z,_,v,_) in zip(parts,parts[1:])):
        return []
    start = parts[0][0]
    x1,y1,w1,h1,_ = parts[-1]
    baseline = y1+h1
    if any(max(3,.012*radius**2)<=area<minimum and min(w,h)>=.10*height and
           start<x<x1+w1+.45*height and abs(y+h-baseline)<=.22*height
           for x,y,w,h,area in stats[1:]):
        return []
    return [ids[y:y+h,x:x+w]==i for x,y,w,h,i in parts]


def glyph_atlas(rgb, marks):
    examples = defaultdict(list)
    height,width = rgb.shape[:2]
    for mark in marks:
        label = mark.get("label") or ""
        if not verified_number(mark) or not LABEL.fullmatch(label):
            continue
        x,y = mark["x"]*width,mark["y"]*height
        radius = mark["radiusPixels"]
        glyph = glyph_bitmap(rgb,x,y,radius)
        parts = glyph_pieces(glyph,radius) if glyph is not None else []
        if len(parts)==len(label):
            for char,part in zip(label,parts,strict=True):
                if len(examples[char]) < 20:
                    examples[char].append((normalized(part),part.shape[1]/part.shape[0]))
    return examples


def shape_read(pieces, atlas, *, use_topology=True):
    digits,scores = [],[]
    for glyph in pieces:
        image,aspect = normalized(glyph),glyph.shape[1]/glyph.shape[0]
        choices = {}
        for char,examples in atlas.items():
            choices[char] = max(float(2*np.minimum(image,sample).sum()/(image.sum()+sample.sum()))
                                -.13*abs(aspect-ratio) for sample,ratio in examples)
        ranked = sorted(choices,key=choices.get,reverse=True)
        if (ranked and choices[ranked[0]]>=.78 and
                (len(ranked)==1 or choices[ranked[0]]-choices[ranked[1]]>=.04)):
            char,score = ranked[0],choices[ranked[0]]
        elif use_topology and (found := topology_digit(glyph)):
            char,score = found
        else:
            return None
        digits.append(char)
        scores.append(score)
    return "".join(digits),round(min(scores),3)


def placed_disc(rgb, swatch, x, y, radius):
    """Refine the coarse candidate against its original circular pigment boundary."""
    h,w = rgb.shape[:2]
    reach = round(2.6*radius)
    if not reach<=x<w-reach or not reach<=y<h-reach:
        return None
    paint = paint_core(rgb[y-reach:y+reach+1,x-reach:x+reach+1],swatch)!=0
    step = max(1,round(.09*radius))
    shifts = np.arange(-2,3)*step
    centres = np.stack(np.meshgrid(shifts,shifts),axis=-1).reshape(-1,2)+reach
    radii = np.arange(max(4,round(radius*.77)),round(radius*1.22)+1,step)
    samples = centres[:,None,None,None,:]+radii[None,:,None,None,None]*(np.array([.78,.91,1.10,1.28])[:,None,None]*RAYS)
    values = np.rint(samples).astype(int)
    rings = paint[values[...,0],values[...,1]].mean(axis=3)
    inner,outer = rings[:,:,:2].mean(axis=2),rings[:,:,2:].mean(axis=2)
    viable = (inner>=.77)&(outer<=.29)
    if not viable.any():
        return None
    yy,xx = np.ogrid[:paint.shape[0],:paint.shape[1]]
    merit = np.where(viable,inner-outer,-1.)
    for flat in np.argsort(-merit,axis=None,kind="stable")[:16]:
        index,rad = np.unravel_index(flat,merit.shape)
        if not viable[index,rad]:
            break
        dy,dx = centres[index]-reach
        fitted = int(radii[rad])
        field = np.hypot(yy-centres[index,0],xx-centres[index,1])/fitted
        if paint[field<.76].mean()<.46:
            continue
        border = ((field>1.02)&(field<2.0)&paint).astype(np.uint8)
        _, ids, stats, _ = cv2.connectedComponentsWithStats(border)
        near = set(np.unique(ids[(field>1.02)&(field<1.23)]))-{0}
        far = set(np.unique(ids[field>1.56]))-{0}
        lines = [i for i in near&far if fitted*.55<=stats[i,4]<=.50*fitted**2]
        if 1<=len(lines)<=3:
            exits=[]
            for i in sorted(lines):
                bounds = stats[i,:4]
                left,top,w,h = map(int,bounds)
                exit_y,exit_x = np.argwhere(ids==i)[field[ids==i].argmax()]
                exits.append({"pixelBox":[x-reach+left,y-reach+top,x-reach+left+w,y-reach+top+h],
                              "outerPoint":[x-reach+int(exit_x),y-reach+int(exit_y)]})
            return (int(x+dx),int(y+dy),fitted,round(float(inner[index,rad]),3),
                    round(float(outer[index,rad]),3),exits)
    return None


def bitmap_crops(rgb, x, y, radius):
    reach = max(3,round(.92*radius))
    crop = rgb[y-reach:y+reach+1,x-reach:x+reach+1]
    yy,xx = np.ogrid[-reach:reach+1,-reach:reach+1]
    centre = xx**2+yy**2 <= (.91*reach)**2
    light,chroma = crop.min(axis=2),np.ptp(crop,axis=2)
    for level,saturation in OCR_BANDS:
        ink = ((light>=level)&(chroma<=saturation)&centre).astype(np.uint8)
        if .025 < ink.mean() < .32 and (pieces := glyph_pieces(ink,radius)):
            yield level,ink,pieces


def same_disc(a,b):
    return hypot(a["centre"][0]-b["centre"][0],a["centre"][1]-b["centre"][1]) < .66*min(a["radiusPixels"],b["radiusPixels"])


def locate(rgb, pigments, marks):
    height,width = rgb.shape[:2]
    radius = float(np.median([m["radiusPixels"] for m in marks]))
    scale = min(1.,1800/max(width,height))
    reduced = cv2.resize(rgb,(round(width*scale),round(height*scale)),interpolation=cv2.INTER_AREA)
    hsv = cv2.cvtColor(reduced,cv2.COLOR_RGB2HSV)
    legacy = [{"centre":[m["x"]*width,m["y"]*height],"radiusPixels":m["radiusPixels"]}
              for m in marks if verified_number(m)]
    candidates = []
    coarse_count = 0
    for colour,swatch in sorted(pigments.items()):
        swatch_hsv = cv2.cvtColor(np.uint8([[swatch]]),cv2.COLOR_RGB2HSV)[0,0].astype(int)
        masks = (paint_core(reduced,swatch),blended_pigment(hsv,*swatch_hsv).astype(np.uint8)*255)
        visited = []
        for mask in masks:
            centres = disc_centres(mask,edge=True)
            coarse_count += len(centres)
            if coarse_count>MAX_COARSE_CANDIDATES:
                return None
            for x,y,r in centres:
                x,y,r = x*width/reduced.shape[1],y*height/reduced.shape[0],r/scale
                proposal = {"centre":[x,y],"radiusPixels":r}
                if not .64*radius<=r<=1.50*radius or any(same_disc(proposal,p) for p in (*legacy,*visited)):
                    continue
                disc = placed_disc(rgb,swatch,round(x),round(y),r)
                if not disc:
                    continue
                X,Y,R,rim,shell,exits = disc
                data = {"colour":colour,"swatch":swatch,"centre":[X,Y],"radiusPixels":R,
                        "x":round(X/width,7),"y":round(Y/height,7),"rimAgreement":rim,
                        "outerPaintFraction":shell,"inkContinuations":exits}
                crops = list(bitmap_crops(rgb,X,Y,R))
                if len(crops)>=2:
                    visited.append(data)
                    candidates.append((data,crops))
                    if len(candidates)>MAX_CANDIDATES:
                        return None
    return candidates


def read_candidates(candidates, atlas):
    bitmaps = [ink for _,crops in candidates for _,ink,_ in crops]
    optical = ocr_discs(bitmaps,deadline=monotonic()+OCR_SECONDS)
    matched,offset = [],0
    for candidate,crops in candidates:
        evidence = []
        for level,_,pieces in crops:
            number,confidence = optical.get(offset,("",0.))
            offset += 1
            glyph = shape_read(pieces,atlas)
            evidence.append({"threshold":level,"ocr":number,"confidence":confidence,
                             "glyph":glyph[0] if glyph else None,"glyphScore":glyph[1] if glyph else None})
        optical_votes = Counter(v["ocr"] for v in evidence if v["confidence"]>=60)
        strong_votes = Counter(v["ocr"] for v in evidence if v["confidence"]>=65)
        shape_votes = Counter(v["glyph"] for v in evidence if v["glyph"])
        verified = [label for label,count in optical_votes.items() if count>=2 and shape_votes[label]>=2 and
                    LABEL.fullmatch(label) and not any(other!=label and votes>=2 for other,votes in strong_votes.items()) and
                    not any(v["ocr"]!=label and v["confidence"]>=75 for v in evidence) and
                    not any(v["glyph"]!=label and (v["glyphScore"] or 0)>=.84 for v in evidence)]
        if len(verified)==1:
            matched.append({**candidate,"label":verified[0],"observations":evidence,"recipe":RECIPE})
    return matched


def connected_station_candidates(rgb, reading, numerals):
    """Measure station-like rings on the same ink component, without treating a ring as an endpoint."""
    from website_pitch_topo import station_rings

    height,width = rgb.shape[:2]
    scale = min(1.,1400/max(width,height))
    w,h = round(width*scale),round(height*scale)
    reduced = cv2.resize(rgb,(w,h),interpolation=cv2.INTER_AREA)
    by_colour = defaultdict(list)
    for mark in numerals:
        by_colour[mark["colour"]].append(mark)
    result = defaultdict(list)
    for colour,marks in by_colour.items():
        radius = float(np.median([m["radiusPixels"] for m in marks]))*w/width
        ink = paint_core(reduced,marks[0]["swatch"])
        stations = station_rings(reduced,ink!=0,radius)
        known = [m for m in [*reading["marks"],*marks] if m["colour"]==colour]
        stations = [(x,y,r) for x,y,r in stations if not any(
            hypot(x-m["x"]*w,y-m["y"]*h)<m["radiusPixels"]*w/width for m in known)]
        if len(stations)>96:
            continue
        # A small closure counters resampling gaps, so connectivity here is
        # diagnostic. It cannot certify which branch belongs to the climb.
        ink = cv2.morphologyEx(ink,cv2.MORPH_CLOSE,np.ones((3,3),np.uint8))
        for x,y,r in stations:
            cv2.circle(ink,(x,y),r,255,-1)
        for mark in marks:
            x,y = round(mark["x"]*w),round(mark["y"]*h)
            cv2.circle(ink,(x,y),round(.83*mark["radiusPixels"]*w/width),255,-1)
        _,components = cv2.connectedComponents(ink)
        printed = []
        pad = max(2,round(radius*.55))
        for word in reading.get("printing",()):
            if not word.get("recognized"):
                continue
            x,y,X,Y = [round(v*n) for v,n in zip(word["box"],(w,h,w,h),strict=True)]
            touching = set(np.unique(components[max(0,y-pad):Y+pad,max(0,x-pad):X+pad]))-{0}
            if touching:
                printed.append((touching,{"text":word["text"],"box":word["box"]}))
        for mark in marks:
            x0,y0 = round(mark["x"]*w),round(mark["y"]*h)
            component = components[y0,x0]
            close = sorted((hypot(x-x0,y-y0),x,y,r) for x,y,r in stations
                           if component and component==components[y,x])
            result[mark["label"]].append({"numeralCentre":mark["centre"],"candidateCount":len(close),
                "stations":[{"centre":[round(x*width/w),round(y*height/h)],"radiusPixels":round(r*width/w)}
                            for _,x,y,r in close[:8]],
                "nearbyPrintedGrades":[word for touching,word in printed if component in touching][:8]})
    return result


def read_swatch_numbers(rgb, reading, legend, original_sha, *, look_for_second=()):
    """Return original-pixel numeral observations. The unique legend scopes a verified reading."""
    marks,pigments = reading["marks"],reading["panorama"]["pigments"]
    if not marks or not pigments:
        return [],[]
    if len(pigments)>MAX_SWATCHES or rgb.shape[0]*rgb.shape[1]>MAX_PIXELS:
        return [],[{"code":"panorama_number_observation_limit","originalSha256":original_sha}]
    try:
        candidates = locate(rgb,pigments,marks)
        if candidates is None:
            return [],[{"code":"panorama_number_observation_limit","originalSha256":original_sha}]
        observed = read_candidates(candidates,glyph_atlas(rgb,marks))
    except (subprocess.TimeoutExpired,subprocess.CalledProcessError) as error:
        return [],[{"code":"panorama_number_ocr_unavailable","originalSha256":original_sha,
                    "reason":type(error).__name__}]
    roster = defaultdict(list)
    for row in legend:
        roster[row["label"]].append(row)
    existing = ({m["label"] for m in marks if verified_number(m)}-set(look_for_second) |
                {line["label"] for line in reading.get("lines",())})
    by_label = defaultdict(list)
    for item in observed:
        if item["label"] not in existing and item["label"] in roster:
            by_label[item["label"]].append(item)
    resolved,holds = [],[]
    for label,items in by_label.items():
        rows = roster[label]
        if len(rows)!=1 or not rows[0].get("name") or len({m["colour"] for m in items})!=1 or any(
                same_disc(item,other) for item in items for other in observed if other is not item):
            holds.append({"code":"panorama_swatch_number_ambiguous","label":label,"originalSha256":original_sha,
                          "numerals":items,"legendCandidates":rows})
            continue
        grade = rows[0]["grade"]
        confirmed = [{**item,"originalSha256":original_sha,"legend":{"label":label,"name":rows[0]["name"],"grade":grade}}
                     for item in items]
        resolved.extend(confirmed)
        holds.append({"code":"panorama_swatch_trace_unverified","label":label,"originalSha256":original_sha,
                      "point":[items[0]["x"],items[0]["y"]],"numerals":confirmed,"printedLegendGrade":grade,
                      "missing":["ordered_station_connection","independent_stroke_grade","terminal_station"]})
    if resolved:
        station_evidence = connected_station_candidates(rgb,reading,resolved)
        for issue in holds:
            if issue["code"]!="panorama_swatch_trace_unverified":
                continue
            possible = station_evidence[issue["label"]]
            multiple = any(len(m["inkContinuations"])>1 for m in issue["numerals"])
            issue["traceReason"] = ("multiple_local_ink_continuations" if multiple else "station_order_unverified")
            issue["stationCandidates"] = possible
    return resolved,holds
