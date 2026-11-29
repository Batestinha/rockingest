"""Locate printed yellow numbers and follow the dashed ink in native PDF photos.

A trace is a candidate. Endpoints, uncertain digit readings and junctions stay
visible to the verifier. No adjacent text list supplies a missing photo number.
"""
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np
import re
from PIL import Image, ImageDraw, ImageFont
from dashed_line_graph import entire_branches, route_graph, unlabelled_ink

cv2.setNumThreads(1)


def normalized(bitmap):
    return cv2.resize(bitmap.astype(np.float32), (24, 32), interpolation=cv2.INTER_AREA)


@lru_cache(maxsize=1)
def glyphs():
    result = []
    for path in sorted(Path("/usr/share/fonts/truetype/dejavu").glob("DejaVu*.ttf")):
        if "Oblique" in path.name or "Condensed" in path.name:
            continue
        font = ImageFont.truetype(str(path), 66)
        for number in "0123456789":
            image = Image.new("L", (100, 100))
            ImageDraw.Draw(image).text((10, 0), number, font=font, fill=255)
            glyph = np.asarray(image.crop(image.getbbox())) > 100
            result.append((number, normalized(glyph), glyph.shape[1] / glyph.shape[0]))
    return result


def read_digit(bitmap):
    height, width = bitmap.shape
    if not .40 <= width / height <= 1.05:
        return None
    candidate = normalized(bitmap)
    choices = {}
    for char, glyph, aspect in glyphs():
        overlap = np.minimum(candidate, glyph).sum() / max(1, np.maximum(candidate, glyph).sum())
        score = float(overlap) - .12 * abs(width / height - aspect)
        choices[char] = max(score, choices.get(char, 0))
    ordered = sorted(choices, key=choices.get, reverse=True)
    char = ordered[0]
    return (char, round(choices[char], 3)) if choices[char] >= .66 else None


def ink_parts(rgb):
    red, green, blue = rgb.transpose(2, 0, 1).astype(np.int16)
    mask = ((red > 175) & (green > 170) & (blue < np.minimum(red, green) - 70)
            & (np.abs(red - green) < 80)).astype(np.uint8)
    _, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    # Estimate the print size along each dash's own axis. All strokes of a
    # diagonal line can have almost square image-aligned bounding boxes.
    hsv = cv2.cvtColor(rgb,cv2.COLOR_RGB2HSV)
    edge = cv2.inRange(hsv,(19,100,155),(38,255,255))
    _, islands = cv2.connectedComponents(edge)
    centres = (edge!=0)&(red>205)&(green>200)&(blue<98)
    true_ink = np.bincount(islands[centres],minlength=int(islands.max())+1)>0
    _, native, boxes, _ = cv2.connectedComponentsWithStats(true_ink[islands].astype(np.uint8))
    lengths = []
    for i,(x,y,w,h,size) in enumerate(boxes[1:],1):
        if size<12 or not 5<=max(w,h)<min(rgb.shape[:2])/7:
            continue
        yy,xx=np.nonzero(native[y:y+h,x:x+w]==i)
        points=np.column_stack((xx,yy)).astype(np.float32)
        short,long=sorted(cv2.minAreaRect(points)[1])
        if short>=1 and long>short*2.3:
            lengths.append(long+1)
    if not lengths:
        return [], []
    em = round(float(np.median(lengths)))
    glyph_parts, strokes, marks = [], [], []
    for index, (x, y, w, h, size) in enumerate(stats[1:], 1):
        x, y, w, h, size = map(int, (x, y, w, h, size))
        crop = labels[y:y+h, x:x+w] == index
        digit = read_digit(crop) if .83 * em <= h <= 1.18 * em and size >= em ** 2 * .17 else None
        if digit:
            glyph_parts.append((x, y, w, h, *digit))
            continue
        if .17*em <= h <= .45*em and .09*em <= w <= .32*em:
            marks.append((x, y))
        if size < .06 * em ** 2 or max(w, h) < .32 * em or max(w, h) > 2.1 * em:
            continue
        yy, xx = np.nonzero(crop)
        pts = np.column_stack((xx+x, yy+y)).astype(float)
        direction = np.linalg.eigh(np.cov(pts.T))[1][:, -1]
        centre = pts.mean(axis=0)
        offsets = (pts-centre) @ direction
        strokes.append(np.stack((centre+offsets.min()*direction, centre+offsets.max()*direction)))
    # A printed digit can touch a similarly coloured stone in the first mask.
    # Keep recognizable digits resolved by either colour separation, once.
    for i,(x,y,w,h,size) in enumerate(boxes[1:],1):
        if not .8*em<=h<=1.18*em or size<em**2*.16:
            continue
        digit=read_digit(native[y:y+h,x:x+w]==i)
        if digit and not any(abs(x+w/2-(gx+gw/2))<em*.25 and abs(y+h/2-(gy+gh/2))<em*.25
                             for gx,gy,gw,gh,_,_ in glyph_parts):
            glyph_parts.append((int(x),int(y),int(w),int(h),*digit))
    labels_out = []
    for x, y, w, h, char, score in sorted(glyph_parts):
        prior = next((g for g in reversed(labels_out) if 0 <= x-g["right"] <= .38*em
                      and abs(y-g["y"]) < .25*em), None)
        if prior:
            prior.update(number=prior["number"]+char, right=x+w, score=min(score, prior["score"]))
        else:
            labels_out.append(dict(number=char, x=x, y=y, right=x+w, bottom=y+h, score=score))
    for label in labels_out:
        if any(-1 <= x-label["right"] <= .33*em and abs(y-label["y"]) <= .24*em for x,y in marks):
            label["number"] += "'"
    return labels_out, strokes


def chains(strokes):
    if not strokes:
        return {}
    edges = np.asarray(strokes).reshape(-1, 2)
    direction = edges - edges[np.arange(len(edges)) ^ 1]
    length = np.linalg.norm(direction, axis=1)
    typical = np.median(length)
    direction /= np.maximum(length[:, None], .01)
    proposed = []
    for a, p in enumerate(edges):
        displacement = edges[a+1:] - p
        distances = np.linalg.norm(displacement, axis=1)
        for offset in np.flatnonzero((distances > .2) & (distances <= typical * 1.05)):
            b = a+1+int(offset)
            if b == a ^ 1:
                continue
            step = displacement[offset] / distances[offset]
            left, right = step @ direction[a], -step @ direction[b]
            if min(left, right) >= .12:
                proposed.append((distances[offset] + (2-left-right)*typical*.55, a, b))
    joins = {}
    for _, a, b in sorted(proposed):
        if a not in joins and b not in joins:
            joins[a], joins[b] = b, a
    return joins


def nearest_chains(photo, labels, strokes):
    if not strokes:
        return []
    values = np.asarray(strokes).reshape(-1, 2)
    joins = chains(strokes)

    def walk(start):
        seen, points = set(), []
        while start // 2 not in seen:
            seen.add(start // 2)
            points.extend((values[start], values[start ^ 1]))
            if start ^ 1 not in joins:
                break
            start = joins[start ^ 1]
        return points

    found = []
    for label in labels:
        middle = np.array([(label["x"]+label["right"])/2, (label["y"]+label["bottom"])/2])
        near = int(np.argmin(np.linalg.norm(values-middle, axis=1)))
        if np.linalg.norm(values[near]-middle) > photo.shape[0] * .14:
            continue
        part = walk(near)
        if near in joins:
            part = list(reversed(walk(joins[near]))) + part
        if len(part) < 4:
            continue
        if np.linalg.norm(part[0]-middle) > np.linalg.norm(part[-1]-middle):
            part.reverse()
        poly = cv2.approxPolyDP(np.asarray(part, np.float32), .9, False).reshape(-1, 2).tolist()
        found.append(dict(number=label["number"], glyphScore=label["score"],
                          label=middle.tolist(), points=poly))
    return found


def turning_cost(points, em):
    steps = np.linalg.norm(np.diff(points,axis=0),axis=1)
    positions = np.r_[0,steps.cumsum()]
    if positions[-1] < em:
        return 0.
    sample = np.linspace(0,positions[-1],max(3,round(positions[-1]/em)+1))
    path = np.column_stack([np.interp(sample,positions,axis) for axis in points.T])
    velocity = np.diff(path,axis=0)
    velocity /= np.maximum(.1,np.linalg.norm(velocity,axis=1))[:,None]
    # A wrong turn onto a crossing generally explains the same amount of yellow
    # ink. Compare both alternatives at the scale of the printed dash.
    bends = 1 - (velocity[:-1]*velocity[1:]).sum(axis=1)
    return float(np.square(bends).sum())*em*1.8


def finish_shared_paths(photo, labels, em, traced, descriptions):
    branches,tips=entire_branches(photo,labels,em)
    if not len(tips):
        return traced
    completed={r["number"]:r for r in traced}
    ink=unlabelled_ink(photo,labels)
    red,green,blue=photo.transpose(2,0,1)
    core=(ink>0)&(red>205)&(green>200)&(blue<98)
    pen=np.zeros(ink.shape,np.uint8)
    for route in traced:
        cv2.polylines(pen,[np.rint(route["points"]).astype(np.int32)],False,255,1)
    unexplained=np.count_nonzero(cv2.distanceTransform(255-pen,cv2.DIST_L2,5)[core]>em*.4)>em*.6
    wider=None
    for glyph in labels:
        number=glyph["number"]
        marker=np.array([(glyph["x"]+glyph["right"])/2,(glyph["y"]+glyph["bottom"])/2])
        old=completed.get(number)
        words=(descriptions.get(number) or "").casefold()
        side=re.search(r"(?:exit|finish|traverse)[^.!?]{0,34}?\b(left|right)\b",words)
        options=[b for b in branches if b["number"]==number]
        if old:
            old_path=np.array(old["points"])
            terminal_distances=np.linalg.norm(old_path[[0,-1],None,:]-tips[None,:,:],axis=2).min(axis=1)
            returns=old_path[:,1].max()>max(old_path[0,1],old_path[-1,1])+em*1.6
            toward=(old_path[-1,0]-old_path[0,0])*(1 if side and side[1]=="right" else -1)
            contrary=unexplained and side and toward<em*.5 and abs(old_path[0,0]-marker[0])<em*2
            # Two lines starting separately can really share their exit. At
            # more complex junctions a line can also finish on another climb's
            # hold. Extending every such line would invent its upper section.
            shared_exit=re.search(r"(?:exit|finish)[^.!?]{0,25}\bsame\b",words)
            neighbour_paths=[np.array(r["points"]) for r in traced if r["number"]!=number]
            def touches(path):
                line=np.zeros(photo.shape[:2],np.uint8)
                cv2.polylines(line,[np.rint(path).astype(np.int32)],False,255,1)
                x,y=np.rint(old_path[-1]).astype(int)
                return cv2.distanceTransform(255-line,cv2.DIST_L2,5)[y,x]<em*.8
            fork=(len(options)==1 and terminal_distances[0]<em*.8 and terminal_distances[1]>em
                  and any(touches(path) for path in neighbour_paths))
            same_tip={tuple(b["points"][0]) for b in branches
                      if fork and b["points"][-1]==options[0]["points"][-1]}
            top_out=re.search(r"\bexit\b",words) and not re.search(r"drop[- ]?off",words)
            if not (returns or contrary or (fork and (shared_exit or (top_out and len(same_tip)==2)))):
                continue
            if contrary:
                if wider is None:
                    wider,_=entire_branches(photo,labels,em,gap_radius=.48)
                options+= [b for b in wider if b["number"]==number]
        def cost(option):
            coords=np.array(option["points"])
            pen=np.zeros(photo.shape[:2],np.uint8)
            cv2.polylines(pen,[np.round(coords).astype(np.int32)],False,255,1)
            distance=cv2.distanceTransform(255-pen,cv2.DIST_L2,5)
            x,y=np.rint(marker).astype(int)
            weight=distance[y,x]*2+min(np.linalg.norm(coords[0]-marker),em*4)*.7
            if old:
                x,y=np.rint(old_path).astype(int).T
                deviation=distance[y.clip(0,pen.shape[0]-1),x.clip(0,pen.shape[1]-1)]
                weight+=np.minimum(deviation,em*3).mean()*(.35 if contrary else 1.5)
            if side:
                shift=(coords[-1,0]-coords[0,0])/em
                weight-=np.clip(shift,-8,8)*em*(.75 if old and contrary else .2)*(1 if side[1]=="right" else -1)
            return weight+turning_cost(coords,em)*.2
        if options:
            completed[number]=min(options,key=cost)
    for number,line in completed.items():
        description=descriptions.get(number) or ""
        shared=re.search(r"\b(?:same\s+start\s+as|start\s+(?:the\s+)?same\s+as)\s+(\d+[’'′]?)",description,re.I)
        if not shared or shared[1] not in completed:
            continue
        path=np.asarray(line["points"])
        other=np.asarray(completed[shared[1]]["points"])
        marker=np.array(line["label"])
        if np.linalg.norm(marker-path[0])<em*2 or np.linalg.norm(path[0]-other[0])>em*.65:
            continue
        layer=np.zeros(photo.shape[:2],np.uint8)
        cv2.polylines(layer,[np.rint(other).astype(np.int32)],False,255,1)
        arc=np.r_[0,np.linalg.norm(np.diff(path,axis=0),axis=1).cumsum()]
        step=np.arange(0,arc[-1],1.)
        points=np.column_stack([np.interp(step,arc,v) for v in path.T])
        x,y=np.rint(points).astype(int).T
        apart=np.flatnonzero(cv2.distanceTransform(255-layer,cv2.DIST_L2,5)[y,x]>em*.34)
        if len(apart) and apart[0]>em:
            cut=max(0,apart[0]-round(em*.35))
            visible=np.vstack([points[cut],path[arc>step[cut]]])
            completed[number]={**line,"points":visible.tolist()}
    return list(completed.values())


def trace(photo, descriptions=None):
    labels, strokes = ink_parts(photo)
    if not labels:
        return []
    em = np.median([g["bottom"]-g["y"] for g in labels])
    by_label = {}
    for candidate in nearest_chains(photo,labels,strokes) + route_graph(photo,labels):
        by_label.setdefault(tuple(candidate["label"]), []).append(candidate)
    if not by_label:
        return finish_shared_paths(photo,labels,em,[],descriptions or {})
    ink = unlabelled_ink(photo, labels)
    # Score against the actual printed pixels, including the ends. A line cannot
    # improve its score by collecting ink already accounted for by another route.
    _, ids, stats, _ = cv2.connectedComponentsWithStats(ink)
    use = (stats[:,4] >= max(8,em*em*.025)) & (np.maximum(stats[:,2],stats[:,3]) >= em*.22)
    use[0] = False
    ink = (use[ids]*255).astype(np.uint8)
    if not ink.any():
        return []
    ys,xs = np.nonzero(ink)
    gaps = cv2.distanceTransform(255-ink,cv2.DIST_L2,5)
    options = []
    for variants in by_label.values():
        choices = []
        for line in variants:
            poly = np.round(line["points"]).astype(np.int32)
            pen = np.zeros_like(ink)
            cv2.polylines(pen,[poly],False,255,1)
            distance = cv2.distanceTransform(255-pen,cv2.DIST_L2,5)[ys,xs]
            coverage = np.maximum(0,1-np.maximum(0,distance-em*.13)/(em*.32))
            blank = np.maximum(0,gaps[pen!=0]-em*.38)
            # Both detections describe a centreline. Only source pixels decide
            # which explanation covers a previously unclaimed branch of a crossing.
            cost = min(1000,float(blank.sum())*2) + np.count_nonzero(pen)*.055 + turning_cost(poly,em)
            choices.append((line,coverage,cost))
        options.append(choices)
    def fit(chosen):
        for _ in range(4):
            previous = chosen.copy()
            for i,options_for_label in enumerate(options):
                if len(options_for_label)==1:
                    continue
                other = np.zeros(len(xs),np.float32)
                for j,group in enumerate(options):
                    if i!=j:
                        np.maximum(other,group[chosen[j]][1],out=other)
                chosen[i] = max(range(len(options_for_label)), key=lambda k:
                    float(np.maximum(0,options_for_label[k][1]-other).sum()) - options_for_label[k][2])
            if chosen == previous:
                break
        result = [group[k] for group,k in zip(options,chosen)]
        score = float(np.maximum.reduce([v[1] for v in result]).sum()) - sum(v[2] for v in result)
        return score,[v[0] for v in result]
    base=max((fit([0]*len(options)),fit([len(group)-1 for group in options])),key=lambda v:v[0])[1]
    return finish_shared_paths(photo,labels,em,base,descriptions or {})
