"""Read individually numbered, station-to-station strokes on a crowded panorama."""
from collections import Counter, defaultdict
import io
import re

import cv2
import numpy as np
from PIL import Image
from scipy.spatial import cKDTree

from numbered_web_photo import HUES, colour_mask, glyph_bitmap, ocr_discs, read_disc, topology_digit, verified_number
from solid_web_lines import centre_path, dense_path
from website_panorama import GRADE, ellipse, source_ink, word_owner
from website_pitch_topo import station_rings
from website_station_forks import around_lettering


def numeral_disc(rgb, word, radius, colours):
    """Use a printed word to locate a disc missed by the reduced-resolution detector."""
    h, w = rgb.shape[:2]
    box = np.rint(np.array(word["box"]) * [w, h, w, h]).astype(int)
    x, y = np.rint((box[:2] + box[2:]) / 2).astype(int)
    pad = round(2 * radius)
    if min(x, y, w-1-x, h-1-y) < pad:
        return None
    tile = rgb[y-pad:y+pad+1, x-pad:x+pad+1]
    hsv = cv2.cvtColor(tile, cv2.COLOR_RGB2HSV)
    discs = []
    for colour in HUES.keys() & colours.keys():
        mask = colour_mask(hsv, colour)
        solid = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, ellipse(max(2, round(.18*radius))))
        solid = cv2.morphologyEx(solid, cv2.MORPH_OPEN, ellipse(max(2, round(.2*radius))))
        contours, _ = cv2.findContours(solid, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for contour in contours:
            if cv2.pointPolygonTest(contour, (float(pad), float(pad)), False) < 0:
                continue
            _, outer = cv2.minEnclosingCircle(contour)
            moments = cv2.moments(contour)
            area = moments["m00"]
            if area < .78*np.pi*outer*outer or area == 0:
                continue
            u, v = moments["m10"]/area, moments["m01"]/area
            r = np.sqrt(area/np.pi)
            if .72*radius <= r <= 1.4*radius and np.hypot(u-pad,v-pad) < .3*r:
                discs.append((colour, x+u-pad, y+v-pad, r))
    if len(discs) != 1:
        return None
    colour, cx, cy, r = discs[0]
    bitmap = glyph_bitmap(rgb, cx, cy, r)
    shape = read_disc(bitmap, topology_digit)
    if not shape or shape[0] != word["text"]:
        return None
    optical = ocr_discs([bitmap], single=True).get(0)
    if not optical:
        return None
    mark = dict(label=word["text"], colour=colour, x=round(cx/w,7), y=round(cy/h,7), radiusPixels=round(r,2),
                singleOcr=optical[0], singleOcrConfidence=optical[1], contourGlyph=shape[0], contourScore=shape[1],
                printingBox=word["box"])
    return mark if verified_number(mark) else None


def ring_centres(image, ink, radius, discs):
    """Fit the outer rim even when hardware covers part of the white eye."""
    rings = []
    for x, y, seed_radius in station_rings(image, ink, radius):
        if any(np.hypot(x-a,y-b) < 1.45*r for a,b,r,_ in discs):
            continue
        pad = round(2.4*radius)
        if min(x, y, ink.shape[1]-1-x, ink.shape[0]-1-y) < pad:
            continue
        tile = ink[y-pad:y+pad+1,x-pad:x+pad+1] * 255
        # A closed white eye measures small rings more precisely than votes on
        # two concentric edges. A slashed or overprinted eye may stay open.
        _, holes, stats, centres = cv2.connectedComponentsWithStats((tile==0).astype(np.uint8))
        eye = holes[pad,pad]
        left,top,w,h,area = stats[eye]
        if (eye and min(left,top)>0 and max(left+w,top+h)<tile.shape[0] and
                .75*seed_radius<=min(w,h)<=max(w,h)<=1.85*seed_radius and area>=.55*w*h):
            u,v = centres[eye]
            rings.append((round(x+u-pad),round(y+v-pad),seed_radius))
            continue
        fitted = cv2.HoughCircles(tile, cv2.HOUGH_GRADIENT, 1, 1.35*radius, param1=55, param2=12,
                                  minRadius=max(3,round(.38*radius)), maxRadius=round(1.2*radius))
        fits = [] if fitted is None else [(round(x+u-pad),round(y+v-pad),round(r)) for u,v,r in fitted[0]
                                           if np.hypot(u-pad,v-pad) < .85*radius]
        if len(fits) == 1 and fits[0] not in rings:
            rings.extend(fits)
    return rings


def numbered_segments(ink, rings, discs, wanted):
    """Cut at stations, then require exactly two ring contacts and one number per remaining stroke."""
    cut = ink.copy()
    for x,y,r,_ in discs:
        cv2.circle(cut, (x,y), round(.9*r), 1, -1)
    cuts = [(x,y,round(1.25*r)+1) for x,y,r in rings]
    for x,y,r in cuts:
        cv2.circle(cut, (x,y), r, 0, -1)
    _, ids, stats, _ = cv2.connectedComponentsWithStats(cut)
    touches = defaultdict(list)
    for x,y,r in cuts:
        pad = r+2
        left,top = max(0,x-pad),max(0,y-pad)
        region = ids[top:y+pad+1,left:x+pad+1]
        yy,xx = np.ogrid[:region.shape[0],:region.shape[1]]
        annulus = np.hypot(xx+left-x,yy+top-y) <= pad
        for component in set(np.unique(region[annulus])) - {0}:
            touches[component].append((x,y,r))

    lines, holds = [], []
    owners = Counter(ids[y,x] for x,y,_,_ in discs)
    for x,y,r,mark in discs:
        label = mark.get("label")
        if label not in wanted or not verified_number(mark):
            continue
        i = ids[y,x]
        contacts = sorted(touches[i], key=lambda p:p[1], reverse=True)
        detail = {"label":label,"point":[x,y],"contacts":[[u,v] for u,v,_ in contacts]}
        if not i or owners[i] != 1 or len(contacts) != 2:
            holds.append({**detail,"reason":"number_or_station_contacts_ambiguous"})
            continue
        lower, upper = contacts
        if not upper[1]+r < y < lower[1]-r:
            holds.append({**detail,"reason":"number_outside_station_interval"})
            continue
        left,top,width,height,_ = stats[i]
        if width*height > 500000:
            holds.append({**detail,"reason":"component_limit"})
            continue
        margin = max(lower[2],upper[2])+3
        left,top = max(0,left-margin),max(0,top-margin)
        right,bottom = stats[i,:2] + stats[i,2:4] + margin
        region = (ids[top:bottom,left:right] == i).astype(np.uint8)
        offset = np.array([left,top])
        for a,b,s in contacts:
            cv2.circle(region,(a-left,b-top),s+1,1,-1)
        path = np.asarray(centre_path(region,tuple(lower[:2]-offset),tuple(upper[:2]-offset)),np.int32)
        if len(path)<3 or np.linalg.norm(path+offset-[x,y],axis=1).min() > .78*r:
            holds.append({**detail,"reason":"number_off_station_path"})
            continue
        # A second branch or loop between these same terminals is ambiguous.
        remainder = (ids[top:bottom,left:right] == i).astype(np.uint8)
        cv2.polylines(remainder,[path],False,0,max(3,round(.95*r)))
        cv2.circle(remainder,(x-left,y-top),round(1.25*r),0,-1)
        points = cv2.approxPolyDP(path.astype(np.float32),.75,False).reshape(-1,2) + offset
        if remainder.any():
            # A single antialiased edge pixel beside a disc is not a limb.
            _,_,bits,centres = cv2.connectedComponentsWithStats(remainder)
            longest = 1+np.argmax(bits[1:,2:4].max(axis=1))
            if bits[longest,2:4].max()>max(2,.34*r) or remainder.sum()>.25*r*r:
                holds.append({**detail,"reason":"unexplained_station_arm","point":centres[longest]+offset,
                              "candidatePath":points})
                continue
        lines.append((mark,points,lower[:2],upper[:2]))
    return lines, holds


def shared_grade_owner(word, lines, solved, frame, radius):
    """A grade can sit on the same ink as an already witnessed pitch of a longer itinerary."""
    box = np.array(word["box"]) * np.tile(frame,2)
    centre = (box[:2]+box[2:])/2
    arms = []
    for line in lines:
        segments = line.get("pitchSegments") or [line["points"]]
        for i, segment in enumerate(segments):
            points = np.asarray(segment)*frame
            # Only sample strokes near this word at native resolution.
            if np.any(points.min(0)>box[2:]+3*radius) or np.any(points.max(0)<box[:2]-3*radius):
                continue
            points = dense_path(points)
            distance = np.linalg.norm(np.maximum(0,np.maximum(box[:2]-points,points-box[2:])),axis=1)
            if distance.min() <= .52*radius:
                local = points[np.linalg.norm(points-centre,axis=1)<3*radius]
                witnesses = line.get("gradeWitnesses") or []
                grade = witnesses[i] if i<len(witnesses) else None
                arms.append((line,local,grade))
    own = [a for a in arms if a[0]["label"] in solved]
    if len(own)!=1 or len(arms)<2:
        return None
    line,path,_ = own[0]
    if len(path)<2 or np.linalg.norm(path[-1]-path[0])<2*radius:
        return None
    for other,points,grade in arms:
        if other is line:
            continue
        if (other["colour"]!=line["colour"] or not grade or grade.casefold()!=word["text"].casefold()
                or not len(points) or cKDTree(points).query(path)[0].max()>.45*radius
                or cKDTree(path).query(points)[0].max()>.45*radius):
            return None
    return line["label"]


def read_branches(rgb, reading, labels):
    existing = {v["label"] for v in reading["lines"]}
    wanted = set(labels) - existing
    original = reading["originalSha256"]
    marks = list(reading["marks"])
    reliable = [m for m in marks if verified_number(m)]
    if not reliable or len(wanted)<2:
        return {}
    radius = float(np.median([m["radiusPixels"] for m in reliable]))
    colours = reading["panorama"]["pigments"]
    oh,ow = rgb.shape[:2]
    for word in reading["printing"]:
        if word["text"] not in wanted or not re.fullmatch(r"\d+(?:\.\d+)?",word["text"]):
            continue
        if found := numeral_disc(rgb,word,radius,colours):
            close = [m for m in marks if np.hypot((m["x"]-found["x"])*ow,(m["y"]-found["y"])*oh) < .75*radius]
            if not close:
                marks.append(found)
            elif len(close)==1 and not verified_number(close[0]) and close[0].get("label") in (None,found["label"]):
                marks[marks.index(close[0])] = found
    count = Counter(m["label"] for m in marks if verified_number(m))
    eligible = {n for n in wanted if count[n]==1}
    colours_wanted = Counter(m["colour"] for m in marks if verified_number(m) and m["label"] in eligible)
    width = min(2000,ow)
    frame = np.array([width,round(oh*width/ow)])
    image = cv2.resize(rgb,tuple(frame),interpolation=cv2.INTER_AREA)
    lines, holds = [], []
    for colour,numbers in colours_wanted.items():
        if numbers<2 or colour not in colours:
            continue
        discs = [(round(m["x"]*frame[0]),round(m["y"]*frame[1]),max(2,round(m["radiusPixels"]*width/ow)),m)
                 for m in marks if m["colour"]==colour]
        # Isolate hairline pigment on the original before averaging the pixels
        # down to the tracing frame. The overview can otherwise lose whole arms.
        ink = (source_ink(rgb,{colour:colours[colour]},radius,width)>0).astype(np.uint8)
        rings = ring_centres(image,ink,radius*width/ow,discs)
        paths, issues = numbered_segments(around_lettering(ink,image,radius*width/ow),rings,discs,eligible)
        starts = Counter(low for _,_,low,_ in paths)
        pairs = Counter((low,high) for _,_,low,high in paths)
        for mark,points,low,high in paths:
            if starts[low]<2 or pairs[low,high]!=1:
                issues.append(dict(label=mark["label"],point=points[0],contacts=[low,high],reason="no_independent_sibling"))
                continue
            normalized = (points/frame).round(7).tolist()
            lines.append(dict(label=mark["label"],colour=colour,points=normalized,originalSha256=original,
                              sourceAnchors=[[mark["x"],mark["y"]]],recipe="numbered-station-branches-v1",
                              startKind="station",stationBranch={"start":normalized[0],"end":normalized[-1]}))
        for issue in issues:
            hold=dict(label=issue["label"],code=issue["reason"],point=(issue["point"]/frame).tolist(),
                              candidateStations=(np.asarray(issue["contacts"]).reshape(-1,2)/frame).tolist(),
                              originalSha256=original)
            if "candidatePath" in issue:
                hold["candidatePath"]=(issue["candidatePath"]/frame).round(7).tolist()
            holds.append(hold)
    if not lines and not holds:
        return {}
    solved = {line["label"] for line in lines}
    printing = [dict(word) for word in reading["printing"]]
    all_lines = reading["lines"]+lines
    for word in printing:
        if not word.get("recognized") or word.get("printedLabel"):
            continue
        owner = word_owner(word["box"],all_lines,existing|solved,np.array([ow,oh]),radius)
        if not owner and word_owner(word["box"],lines,solved,np.array([ow,oh]),radius):
            owner = shared_grade_owner(word,all_lines,solved,np.array([ow,oh]),radius)
        if owner in solved:
            word["printedLabel"] = owner
    return dict(marks=marks,lines=all_lines,printing=printing,stationBranchHolds=holds,
                held=[v for v in reading["held"] if v.get("label") not in solved],
                sourceHolds=[v for v in reading["sourceHolds"] if v.get("label") not in solved])


def recover_branches(entries, plates, original_rgb, *, version=None):
    """Bind the depicted station interval without inferring the catalogue route's pitch count."""
    from rockingest_engine import blobs
    from rockingest_engine.db import digest
    from rockingest_engine.source_imports import module_revision
    from website_photo_sources import retain_reading, stored_reading
    labels_by_slot = defaultdict(set)
    for entry in entries:
        grades = {v["fields"]["Grade"].strip().casefold() for v in entry.get("table",[])}
        if len(grades)==1 and GRADE.fullmatch(next(iter(grades))):
            for ref in entry["legends"]:
                if ref["grade"].strip().casefold() in grades:
                    labels_by_slot[ref["slot"]].add(ref["label"])
    for slot, labels in labels_by_slot.items():
        reading = plates.get(slot,{}).get("reading",{})
        if not reading.get("panorama") or len(labels - {v["label"] for v in reading["lines"]})<2:
            continue
        if version:
            basis = dict(reader=module_revision(("website_station_branches","website_station_forks","website_pitch_topo",
                                                 "website_panorama","solid_web_lines","numbered_web_photo","numbered_photo_lines")),
                         observation=digest(reading),numbers=sorted(labels))
            saved = stored_reading(version,"source_station_branches",basis)
            if saved is not None:
                reading.update(saved)
                continue
        rgb = original_rgb(slot)
        changes = read_branches(rgb,reading,labels)
        for issue in changes.get("stationBranchHolds",[]):
            mark = next(m for m in changes["marks"] if m["label"]==issue["label"] and verified_number(m))
            x,y = np.array(issue["point"])*reading["pixels"]
            r = 2*mark["radiusPixels"]
            box = [max(0,round(x-r)),max(0,round(y-r)),min(rgb.shape[1],round(x+r)),min(rgb.shape[0],round(y+r))]
            if version:
                buf = io.BytesIO()
                Image.fromarray(rgb[box[1]:box[3],box[0]:box[2]]).save(buf,"PNG")
                issue["crop"] = dict(sha256=blobs.put(buf.getvalue()),sourcePixelBox=box,sourceOriginalSha256=reading["originalSha256"])
            changes["sourceHolds"].append(issue)
        if version:
            retain_reading(version,"source_station_branches",basis,changes)
        reading.update(changes)
