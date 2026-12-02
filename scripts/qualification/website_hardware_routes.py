"""Read solid routes interrupted by printed protection symbols on a registered single-pitch face."""
import math
from collections import defaultdict

import cv2
import numpy as np

from climbing_ingest_worker.numbered_topo import disc_ink
from numbered_web_photo import HUES, colour_mask, verified_number
from website_ascending_stations import spans, upward_fork
from website_photo_sources import ink_coverage
from website_printed_grades import grade_key, paired_annotations
from website_sheet_annotations import stroke_distances


def hardware_stations(pigment, route_ink, radius, known):
    """Use paired signs at a verified end as specimens for a second station on this photo."""
    _, ids, stats, _ = cv2.connectedComponentsWithStats(pigment.astype(np.uint8))
    signs = []
    for index, (x, y, width, height, area) in enumerate(stats[1:], 1):
        if not (.30 * radius <= min(width, height) <= max(width, height) <= .84 * radius
                and .66 <= width / height <= 1.5 and .24 <= area / (width * height) <= .84):
            continue
        center = np.array([x + (width - 1) / 2, y + (height - 1) / 2])
        shape = (ids[y:y+height, x:x+width] == index).astype(np.uint8)
        glyph = cv2.resize(shape * 255, (16, 16), interpolation=cv2.INTER_AREA) > 110
        signs.append((center, glyph))

    reach = 1.31 * radius
    cells = defaultdict(list)
    for i, (center, _) in enumerate(signs):
        cells[tuple(np.floor(center / reach).astype(int))].append(i)

    def neighbours(center):
        col, row = np.floor(center / reach).astype(int)
        return [i for x in range(col-1, col+2) for y in range(row-1, row+2)
                for i in cells.get((x,y), ()) if .52 * radius < np.linalg.norm(center - signs[i][0]) < reach]

    pairs = []
    for i, (left, first) in enumerate(signs):
        nearby = neighbours(left)
        if len(nearby) != 1 or nearby[0] <= i:
            continue
        right, second = signs[nearby[0]]
        if neighbours(right) != [i]:
            continue
        mid = (left + right) / 2
        x, y = mid.round().astype(int)
        pad = max(2, round(.38 * radius))
        core = route_ink[max(0,y-pad):y+pad+1, max(0,x-pad):x+pad+1]
        if core.size and (core != 0).mean() >= .18:
            pairs.append((mid, first, second))
    specimens = [(a, b) for mid, a, b in pairs if any(np.linalg.norm(mid - p) < .55 * radius for p in known)]

    def similarity(a, b):
        return np.count_nonzero(a & b) / max(1, np.count_nonzero(a | b))

    def matches(a, b, c, d):
        return min(similarity(a, c), similarity(b, d)) >= .47

    return [mid for mid, a, b in pairs if any(matches(a, b, c, d) or matches(a, b, d, c) for c, d in specimens)]


def departures(mask, hardware, center, radius, others, sign):
    """Back-project two thin paint slices into this disc, checking its rim and neighbouring numerals."""
    x, y = center
    offset = round(1.19 * radius)
    delta = max(2, round(.25 * radius))
    row = y + sign * offset
    result = []
    for first in spans(mask, row, x, 2.2 * radius, .59 * radius):
        if math.hypot(first - x, row - y) > 1.97 * radius:
            continue
        for second in spans(mask, row + sign * delta, first, delta + 3, .60 * radius):
            slope = (second - first) / delta
            if abs(slope) > 1.65 or abs(first - offset * slope - x) > .70 * radius:
                continue
            ray = np.array([[first - t * slope, row - t * sign] for t in range(offset + 1)])
            ray = ray[np.linalg.norm(ray - center, axis=1) >= .77 * radius]
            if not len(ray) or any(np.linalg.norm(ray - other, axis=1).min() < .98 * r for other, r in others):
                continue
            if all(0 <= yy < mask.shape[0] and 0 < xx < mask.shape[1]-1 and
                   (mask[yy, xx-1:xx+2].any() or hardware[yy, xx-1:xx+2].any())
                   for xx, yy in np.rint(ray).astype(int)):
                result.append(((first, row), (second, row + sign * delta)))
    return result


def hardware_stroke(mask, hardware, center, radius, others, stations):
    starts = departures(mask, hardware, center, radius, others, -1)
    if len(starts) != 1 or departures(mask, hardware, center, radius, others, 1):
        return None
    samples = list(starts[0])
    crossings = []
    for _ in range(mask.shape[0]):
        x, y = samples[-1]
        px, py = next((p for p in reversed(samples[:-1]) if p[1]-y >= max(2,round(radius*.44))),samples[0])
        slope = (x-px) / max(1,py-y)
        near = [p for p in stations if math.hypot(p[0]-x,p[1]-y)<1.3*radius and
                0<=y-p[1]<1.4*radius and abs(p[0]-x-(y-p[1])*slope)<.65*radius]
        if near:
            if len(near)!=1 or center[1]-y < 5*radius:
                return None
            station, = near
            tail = np.linspace([x,y],station,math.ceil(math.dist([x,y],station))+1).round().astype(int)
            if all(mask[max(0,Y-1):Y+2,max(0,X-1):X+2].any() or
                   hardware[max(0,Y-1):Y+2,max(0,X-1):X+2].any() for X,Y in tail):
                points = np.array([center, *samples, station], np.float32)
                return cv2.approxPolyDP(points, .65, False).reshape(-1, 2), crossings
        if len(samples) % max(2,round(.5*radius)) == 1 and upward_fork(mask,x,y,radius):
            return None
        landing = None
        for dy in range(1, round(.93*radius)+1):
            yy = y-dy
            if yy<0:
                return None
            predicted = x+dy*slope
            options = [a for a in spans(mask,yy,predicted,max(5,.7*radius),.64*radius)
                       if abs(a-predicted) < min(.52*radius,1.9+.3*dy)]
            if len(options)>1:
                return None
            if not options:
                continue
            a, = options
            if dy>2:
                gap = np.linspace([x,y],[a,yy],dy+1)[1:-1].round().astype(int)
                if not all(hardware[max(0,Y-1):Y+2,max(0,X-1):X+2].any() or
                           mask[Y,max(0,X-1):X+2].any() for X,Y in gap):
                    continue
                crossings.append(([x,y],[a,yy]))
            landing = a,yy
            break
        if landing is None or any(math.dist(landing, other)<.98*r for other,r in others):
            return None
        samples.append(landing)
    return None


def recover_hardware_face(plate, face, original_rgb):
    if face.get("kind")!="cliff" or not face.get("descriptionRows"):
        return
    reading = plate["reading"]
    check = reading.get("singlePitchCheck", {})
    routes = set(face["routes"])
    existing = {line["label"]:line for line in reading["lines"] if line.get("stationProof")}
    wanted = routes - existing.keys()
    if (not wanted or not routes.intersection(existing) or not routes.issubset(check.get("labels",[]))
            or check.get("originalSha256") != face["originalSha256"] or reading.get("panorama")):
        return
    rgb = original_rgb(face["slot"])
    oh,ow = rgb.shape[:2]
    scale = min(1.,1400/max(ow,oh))
    width,height = round(ow*scale),round(oh*scale)
    frame = np.array([width,height])
    small = cv2.resize(rgb,(width,height),interpolation=cv2.INTER_AREA)
    hsv = cv2.cvtColor(small,cv2.COLOR_RGB2HSV)
    marks = [m for m in reading["marks"] if verified_number(m)]
    colours = {m["colour"] for m in marks if m["label"] in routes}
    if len(colours)!=1:
        return
    colour, = colours
    discs = [((round(m["x"]*width),round(m["y"]*height)),round(m["radiusPixels"]*scale),m)
             for m in marks if m["colour"]==colour]
    if any(sum(m["label"]==n for _,_,m in discs)!=1 for n in routes):
        return
    mask = disc_ink(small,discs)
    radius = float(np.median([r for _,r,m in discs if m["label"] in routes]))
    known = [np.asarray(existing[n]["points"][-1])*frame for n in routes.intersection(existing)]
    candidates = []
    for other in set(HUES)-{m["colour"] for m in marks}:
        hardware = (colour_mask(hsv,other)!=0) & (hsv[:,:,1]>155) & (hsv[:,:,2]>110)
        ends = hardware_stations(hardware,mask,radius,known)
        if ends:
            candidates.append((hardware,ends))
    if len(candidates)!=1:
        return
    hardware,ends = candidates[0]
    recovered = set()
    for center,r,mark in discs:
        number = mark["label"]
        if number not in wanted:
            continue
        others = [(p,rr) for p,rr,m in discs if m is not mark]
        if not any(math.dist(center,p)<2.8*r for p,_ in others):
            continue
        result = hardware_stroke(mask,hardware,center,r,others,ends)
        if result is None:
            continue
        pixels,crossings = result
        points = (pixels/frame).round(7).tolist()
        if not crossings or ink_coverage(rgb,points,colour)<.98:
            continue
        proof = dict(recipe=check["recipe"],tracingRecipe="paired-hardware-station-v1",originalSha256=reading["originalSha256"],
                     number=number,start=points[0],finish=points[-1],finishKind="paired station symbols",
                     hardwareCrossings=(np.asarray(crossings)/frame).round(7).tolist())
        reading["lines"].append(dict(label=number,colour=colour,points=points,originalSha256=reading["originalSha256"],
                                     recipe=proof["tracingRecipe"],stationProof=proof))
        recovered.add(number)
    for field in ("held","sourceHolds"):
        if recovered and field in reading:
            reading[field] = [v for v in reading[field] if v.get("label") not in recovered]
    if not recovered or not routes.issubset({line["label"] for line in reading["lines"]}):
        return
    located = reading.setdefault("locatedGrades",{})
    for number,annotation in paired_annotations(reading).items():
        if number in routes and number not in located:
            located[number] = annotation
    for row in face["descriptionRows"]:
        n = row["catalogueNumber"]
        if n in located:
            continue
        words = []
        for word in reading.get("printing",[]):
            if not word["recognized"] or grade_key(word["text"])!=grade_key(row["grade"] or ""):
                continue
            distances = stroke_distances(reading,word["box"])
            if (len(distances)>1 and distances[0][1]==n and distances[0][0]<=3.1 and
                    distances[1][0]-distances[0][0]>=.70):
                words.append(word)
        if len(words)==1:
            word, = words
            located[n] = dict(grade=word["text"],box=word["box"],descriptionSheet=row["originalSha256"],sheetNumber=row["number"])

