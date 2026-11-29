"""Trace a connected coloured route from its printed number to its unambiguous anchor."""
import heapq
import math
from collections import Counter

import cv2
import numpy as np

from numbered_web_photo import colour_mask, disc_centres, glyph_bitmap, printed_discs


def numbered_routes(rgb, marks, *, original_sha, legend, placement):
    """Bind geometry to an exact, unique number in this original's own legend."""
    from PIL import Image
    from climbing_ingest_worker.topo_extraction import detect_topo, match_topo_labels
    from climbing_ingest_worker.numbered_topo import RECIPE

    result = isolated_routes(rgb, marks)
    by_number = Counter(m.get("label") for m in marks)
    caption_numbers = Counter(row["label"] for row in legend)
    legacy = [v for v in result["lines"] if by_number[v["label"]] == caption_numbers[v["label"]] == 1]
    if not result["held"] and len(legacy) == len(result["lines"]):
        return result
    h,w = rgb.shape[:2]
    labels = []
    for m in marks:
        r = m["radiusPixels"]
        number = m.get("label") or ""
        labels.append({"text":number,"colour":m["colour"],
                       "verified":bool(number and m.get("ocr") == m.get("glyph") == number and
                                       m.get("ocrConfidence",0) >= 65 and m.get("glyphScore",0) >= .62),
                       "boundingBox":{"x":m["x"]-r/w,"y":m["y"]-r/h,"width":2*r/w,"height":2*r/h}})
    topo = detect_topo(Image.fromarray(rgb), asset_sha256=original_sha, labels=labels,
                       source_role="numbered_photo", citation_ids=[original_sha])
    candidates = [{"id":str(i),"entityType":"numbered_climb","sourceDocumentId":original_sha,
                   "sourceLocalIdentity":{"hierarchy":[placement],"hierarchyCertain":True,"sourceLabel":row["label"]}}
                  for i,row in enumerate(legend)]
    matched = match_topo_labels(topo["features"], candidates, source_document_id=original_sha, hierarchy=[placement])
    known = {v["label"] for v in legacy}
    proposed = Counter(f["displayLabel"] for f in topo["features"])
    added = []
    held = list(topo["issues"])
    for feature,m in zip(topo["features"], matched, strict=True):
        label = feature["displayLabel"]
        if label in known:
            continue
        if proposed[label]!=1 or m.get("basis") != "exact_source_label" or m["status"] != "proposed":
            held.append({"code":"ambiguous_legend_identity","label":label,"point":feature["sourceAnchors"][0]})
            continue
        added.append({"label":label,"colour":feature["colour"],"points":feature["polylines"][0],
                      "recipe":RECIPE,"sourceAnchors":feature["sourceAnchors"],"originalSha256":original_sha})
    complete = known | {v["label"] for v in added}
    return {"marks":marks,"lines":[*legacy,*added],"detectorRecipe":RECIPE,
            "held":[{**v,"originalSha256":original_sha} for v in held if v["label"] not in complete]}


def centre_path(region, start, end):
    """A shortest path on printed ink, with a preference for the middle of the stroke."""
    h, w = region.shape
    boundary = cv2.distanceTransform(region.astype(np.uint8), cv2.DIST_L2, 3)
    cost, previous = {start: 0.}, {}
    queue = [(math.dist(start, end), 0., start)]
    while queue:
        _, spent, point = heapq.heappop(queue)
        if spent != cost[point]:
            continue
        if point == end:
            path = [point]
            while path[-1] != start:
                path.append(previous[path[-1]])
            return path[::-1]
        x, y = point
        for dy, dx in ((-1,-1),(-1,0),(-1,1),(0,-1),(0,1),(1,-1),(1,0),(1,1)):
            nx, ny = x+dx, y+dy
            if not (0 <= nx < w and 0 <= ny < h and region[ny, nx]):
                continue
            target = (nx, ny)
            candidate = spent + math.hypot(dx, dy) * (1 + .9 / max(1., boundary[ny, nx]))
            if candidate < cost.get(target, math.inf):
                cost[target] = candidate
                previous[target] = point
                heapq.heappush(queue, (candidate + math.dist(target, end), candidate, target))
    return []


def isolated_routes(rgb, marks=None):
    original_h, original_w = rgb.shape[:2]
    marks = printed_discs(rgb) if marks is None else marks
    scale = min(1., 1400 / max(original_w, original_h))
    small = cv2.resize(rgb, (round(original_w*scale), round(original_h*scale)), interpolation=cv2.INTER_AREA)
    h, w = small.shape[:2]
    hsv = cv2.cvtColor(small, cv2.COLOR_RGB2HSV)
    lines, held = [], []
    for colour in sorted({mark["colour"] for mark in marks if mark["label"]}):
        mask = colour_mask(hsv, colour)
        starts = [(round(mark["x"]*w), round(mark["y"]*h), round(mark["radiusPixels"]*scale), mark["label"])
                  for mark in marks if mark["colour"] == colour and mark["label"]]
        terminals = []
        for x, y, radius in disc_centres(mask):
            if any(math.hypot(x-sx,y-sy) < 1.6*max(radius, sr) for sx, sy, sr, _ in starts):
                continue
            bitmap = glyph_bitmap(rgb, x/scale, y/scale, radius/scale)
            if bitmap is not None and bitmap.mean() < .018:
                terminals.append((x, y, radius))
        connected = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((3,3), np.uint8))
        for x, y, radius, _ in starts:
            cv2.circle(connected, (x, y), max(2, radius), 255, -1)
        _, ids, stats, _ = cv2.connectedComponentsWithStats(connected)
        for sx, sy, sr, number in starts:
            component = ids[sy, sx]
            ends = [(x, y) for x, y, r in terminals if ids[y, x] == component and .63*sr <= r <= 1.48*sr]
            siblings = [label for x, y, _, label in starts if ids[y, x] == component]
            if not component or len(ends) != 1 or len(siblings) != 1:
                held.append({"label": number, "colour": colour, "connectedTerminals": len(ends),
                             "connectedNumberedMarkers": siblings})
                continue
            ex, ey = ends[0]
            left, top, width, height, _ = stats[component]
            crop = ids[top:top+height, left:left+width] == component
            path = centre_path(crop, (sx-left, sy-top), (ex-left, ey-top))
            if len(path) < 3:
                held.append({"label": number, "colour": colour, "reason": "no continuous path"})
                continue
            polyline = cv2.approxPolyDP(np.asarray(path, np.float32), 1.15, False).reshape(-1, 2)
            points = [[round(float(x+left)/w, 6), round(float(y+top)/h, 6)] for x, y in polyline]
            lines.append({"label": number, "colour": colour, "points": points})
    return {"marks": marks, "lines": lines, "held": held}
