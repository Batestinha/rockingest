"""Trace a connected coloured route from its printed number to its unambiguous anchor."""
import heapq
import math

import cv2
import numpy as np

from numbered_web_photo import colour_mask, disc_centres, glyph_bitmap, printed_discs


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
