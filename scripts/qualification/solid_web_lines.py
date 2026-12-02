"""Trace a connected coloured route from its printed number to its unambiguous anchor."""
import heapq
import math
from collections import Counter

import cv2
import numpy as np

from numbered_web_photo import colour_mask, disc_centres, glyph_bitmap, printed_discs, verified_number


def numbered_routes(rgb, marks, *, original_sha, legend, placement):
    """Bind geometry to an exact, unique number in this original's own legend."""
    from PIL import Image
    from climbing_ingest_worker.topo_extraction import detect_topo, match_topo_labels
    from climbing_ingest_worker.numbered_topo import RECIPE

    result = isolated_routes(rgb, marks)
    by_number = Counter(m.get("label") for m in marks)
    caption_numbers = Counter(row["label"] for row in legend)
    legacy = [v for v in result["lines"] if by_number[v["label"]] == caption_numbers[v["label"]] == 1]
    # A photo is always read as a numbered solid photo, even when every route
    # was traced here: its printed grades are located from the printing and
    # its unnumbered discs stay accounted for. Only a photo with no traced
    # line at all keeps the isolated reading.
    if not result["lines"] and not result["held"]:
        return result
    h,w = rgb.shape[:2]
    labels = []
    for m in marks:
        r = m["radiusPixels"]
        number = m.get("label") or ""
        labels.append({"text":number,"colour":m["colour"],
                       "verified":verified_number(m),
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


def dense_path(points):
    return np.vstack([np.linspace(a,b,max(2,int(math.ceil(np.linalg.norm(a-b)))+1))[:-1]
                      for a,b in zip(points,points[1:])] + [points[-1:]])


def branch_check(points, ids, stats, radius, explained=(), discs=()):
    """Count untraced arms of the same stroke after excising the numbered and terminal glyphs.

    Arms covered by another numbered route traced on the same shared ink are
    explained by that route and do not count, and neither does the paint of a
    disc (x, y, r) left in the stroke.
    """
    h,w=ids.shape
    coords=np.rint(dense_path(points)).astype(int)
    selected=np.unique(ids[np.clip(coords[:,1],0,h-1),np.clip(coords[:,0],0,w-1)])
    selected=selected[selected!=0]
    if not len(selected):
        return False
    path=np.zeros((h,w),np.uint8)
    cv2.polylines(path,[np.rint(points).astype(np.int32)],False,1,max(5,round(1.8*radius)))
    for other in explained:
        cv2.polylines(path,[np.rint(other).astype(np.int32)],False,1,max(5,round(1.8*radius)))
    for x,y,r in discs:
        cv2.circle(path,(round(x),round(y)),round(1.25*r),1,-1)
    for i in selected:
        x,y,bw,bh,area=stats[i]
        if area<=.12*radius**2:
            continue
        box=np.s_[y:y+bh,x:x+bw]
        extra=((ids[box]==i)&(path[box]==0)).astype(np.uint8)
        if extra.any():
            _,_,regions,_=cv2.connectedComponentsWithStats(extra)
            if any(st[4]>=max(4,.13*radius**2) and max(st[2:4])>1.15*radius for st in regions[1:]):
                return False
    return True


def fill_small_holes(mask, max_area):
    """Fill enclosed unpainted areas no larger than a station: ring interiors and signs printed over a disc."""
    unpainted = (mask == 0).astype(np.uint8)
    _, labels, stats, _ = cv2.connectedComponentsWithStats(unpainted, connectivity=4)
    h, w = mask.shape
    x, y, bw, bh, area = (stats[:, i] for i in range(5))
    enclosed = (area <= max_area) & (x > 0) & (y > 0) & (x + bw < w) & (y + bh < h)
    enclosed[0] = False
    return np.where(enclosed[labels], 255, mask).astype(np.uint8)


def route_finishes(rgb, mask, starts, scale, signs=None):
    """Unnumbered printed discs or rings of this colour, which can end a route.

    Hardware signs printed over a station in another colour (red asterisks) count
    as part of the station's paint when its shape is measured.
    """
    radius = float(np.median([sr for _, _, sr, _ in starts]))
    found = []
    painted = mask if signs is None else cv2.bitwise_or(mask, signs)
    for x, y, r in disc_centres(fill_small_holes(painted, math.pi * (1.6 * radius) ** 2)):
        if any(math.hypot(x-sx, y-sy) < 1.6*max(r, sr) for sx, sy, sr, _ in starts):
            continue
        bitmap = glyph_bitmap(rgb, x/scale, y/scale, r/scale)
        # A solid station disc, or a ring station with an unpainted interior (some
        # carry a bar across it). Numbered discs fall between the two: their
        # numeral leaves about a tenth of the disc unpainted.
        if bitmap is not None and (bitmap.mean() < .018 or bitmap.mean() >= .18):
            found.append((x, y, r))
    return without_attached_signs(found)


def without_attached_signs(found):
    """Drop small blobs printed against a larger station, such as the arrowhead of its descent sign."""
    return [(x, y, r) for x, y, r in found
            if not any(R > r / .7 and math.hypot(x - X, y - Y) <= 3 * R for X, Y, R in found)]


def lowest_foot(region, start, upper):
    """The lowest printed end of a line that continues below its number.

    The number's own path to its finish is removed first. What stays connected to
    the number's disc is the part of its line below the number, if there is one.
    """
    sx, sy, sr = start
    rest = region.astype(np.uint8)
    width = max(3, round(.9 * sr))
    cv2.polylines(rest, [np.asarray(upper[min(len(upper) - 1, 2 * sr):], np.int32)], False, 0, width)
    cv2.circle(rest, (sx, sy), max(2, sr), 1, -1)
    _, parts = cv2.connectedComponents(rest)
    ys, xs = np.nonzero(parts == parts[sy, sx])
    below = ys > sy + 2 * sr
    if not below.any():
        return None
    i = int(np.argmax(np.where(below, ys, -1)))
    return int(xs[i]), int(ys[i])


def shared_route(component, start, others, finishes):
    """Follow one number on ink that it shares with other numbered routes.

    The other routes' numbered discs are removed first, so a route can never be
    traced through another route's number. The route is accepted only when that
    leaves one reachable finish, or one start station below its number and one
    finish above it. A number placed partway up a line also takes the line's
    printed foot below it.
    """
    sx, sy, sr = start
    own = component.astype(np.uint8)
    for ox, oy, orad in others:
        cv2.circle(own, (ox, oy), round(1.2 * orad), 0, -1)
    cv2.circle(own, (sx, sy), max(2, sr), 1, -1)
    _, parts = cv2.connectedComponents(own)
    region = parts == parts[sy, sx]
    reach = []
    for x, y, r in finishes:
        # A finish counts only when it is reached without passing another finish.
        alone = region.astype(np.uint8)
        for X, Y, R in finishes:
            if (X, Y) != (x, y):
                cv2.circle(alone, (X, Y), round(1.2 * R), 0, -1)
        _, pieces = cv2.connectedComponents(alone)
        if pieces[sy, sx] and pieces[y, x] == pieces[sy, sx]:
            reach.append((x, y))
    if len(reach) == 1:
        upper = centre_path(region, (sx, sy), reach[0])
        if len(upper) < 3:
            return None
        foot = lowest_foot(region, start, upper)
        if foot is None:
            return upper, "numeral"
        lower = centre_path(region, foot, (sx, sy))
        return (lower + upper[1:], "foot") if len(lower) >= 3 else None
    if len(reach) == 2:
        top, bottom = sorted(reach, key=lambda p: p[1])
        if not (top[1] < sy - sr and bottom[1] > sy + sr):
            return None
        lower = centre_path(region, bottom, (sx, sy))
        upper = centre_path(region, (sx, sy), top)
        if len(lower) < 3 or len(upper) < 3:
            return None
        return lower + upper[1:], "station"
    return None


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
        radius = float(np.median([sr for _, _, sr, _ in starts]))
        signs = printed_signs(hsv, radius) if colour != "red" else None
        terminals = route_finishes(rgb, mask, starts, scale, signs)
        # Red hardware signs printed across a line do not interrupt it.
        connected = cv2.morphologyEx(mask if signs is None else cv2.bitwise_or(mask, signs),
                                     cv2.MORPH_CLOSE, np.ones((3,3), np.uint8))
        for x, y, r, _ in starts:
            cv2.circle(connected, (x, y), max(2, r), 255, -1)
        # A ring station's unpainted centre still belongs to the station, and a
        # sign printed where the line meets the station does not cut it off.
        for x, y, r in terminals:
            cv2.circle(connected, (x, y), max(2, r) + 2, 255, -1)
        _, ids, stats, _ = cv2.connectedComponentsWithStats(connected)
        for sx, sy, sr, number in starts:
            component = ids[sy, sx]
            finishes = [(x, y, r) for x, y, r in terminals if ids[y, x] == component and .35*sr <= r <= 1.48*sr]
            siblings = [label for x, y, _, label in starts if ids[y, x] == component]
            if not component:
                held.append({"label": number, "colour": colour, "connectedTerminals": 0,
                             "connectedNumberedMarkers": siblings})
                continue
            left, top, width, height, _ = stats[component]
            crop = ids[top:top+height, left:left+width] == component
            shared = {}
            if len(finishes) == 1 and len(siblings) == 1:
                ex, ey, _ = finishes[0]
                path = centre_path(crop, (sx-left, sy-top), (ex-left, ey-top))
            else:
                others = [(x-left, y-top, r) for x, y, r, label in starts if label != number and ids[y, x] == component]
                route = shared_route(crop, (sx-left, sy-top, sr), others,
                                     [(x-left, y-top, r) for x, y, r in finishes])
                if route is None:
                    held.append({"label": number, "colour": colour, "connectedTerminals": len(finishes),
                                 "connectedNumberedMarkers": siblings})
                    continue
                path, kind = route
                shared = {"sharedInk": True, "startKind": kind, "numeral": [round(sx/w, 6), round(sy/h, 6)]}
            if len(path) < 3:
                held.append({"label": number, "colour": colour, "reason": "no continuous path"})
                continue
            polyline = cv2.approxPolyDP(np.asarray(path, np.float32), 1.15, False).reshape(-1, 2)
            points = [[round(float(x+left)/w, 6), round(float(y+top)/h, 6)] for x, y in polyline]
            lines.append({"label": number, "colour": colour, "points": points, **shared})
        for line in unexplained_lines(connected, starts, terminals, radius,
                                      [v for v in lines if v["colour"] == colour]):
            lines.remove(line)
            held.append({"label": line["label"], "colour": colour, "reason": "unexplained branch"})
        for line in [v for v in lines if v["colour"] == colour and v.get("startKind") in (None, "numeral")]:
            disc = next((x, y, r) for x, y, r, label in starts if label == line["label"])
            if continues_behind(np.asarray(line["points"]) * [w, h], mask, disc):
                lines.remove(line)
                held.append({"label": line["label"], "colour": colour, "reason": "line continues behind its number"})
    return {"marks": marks, "lines": lines, "held": held}


def printed_signs(hsv, radius):
    """Red hardware signs (asterisks, bolts) small enough to sit on another colour's line or station.

    A red route line or numbered disc is larger and never joins another colour's ink.
    """
    red = colour_mask(hsv, "red")
    count, labels, stats, _ = cv2.connectedComponentsWithStats(red)
    small = np.zeros(count, bool)
    small[1:] = np.maximum(stats[1:, 2], stats[1:, 3]) <= 1.6 * radius
    return np.where(small[labels], 255, 0).astype(np.uint8)


def unexplained_lines(connected, starts, terminals, radius, traced):
    """Lines with an untraced arm leaving their path or their own number.

    Every arm that leaves a traced path must be covered by another route traced
    on the same shared ink. The route's own numbered disc is kept, so ink that
    continues past the number (a number printed partway up or near the top of a
    line, or another line touching the disc) counts as an arm too. An arm nobody
    explains means a crossing or a continuation was not read, and the path may
    have followed the wrong branch. Removing one doubtful line can leave others
    unexplained, so the check repeats until the remaining lines explain each other.
    """
    frame = np.array(connected.shape[::-1])
    cut = connected.copy()
    for x, y, r in terminals:
        cv2.circle(cut, (x, y), round(r + .65 * radius), 0, -1)
    own = {}
    for line in traced:
        excised = cut.copy()
        for x, y, r, label in starts:
            if label != line["label"]:
                cv2.circle(excised, (x, y), round(1.25 * r), 0, -1)
        _, ids, stats, _ = cv2.connectedComponentsWithStats(excised)
        own[id(line)] = ids, stats, [(x, y, r) for x, y, r, label in starts if label == line["label"]]
    kept, doubtful = list(traced), []
    while True:
        failed = []
        for line in kept:
            ids, stats, discs = own[id(line)]
            explained = [np.asarray(other["points"]) * frame for other in kept
                         if other is not line and line.get("sharedInk") and other.get("sharedInk")]
            if not branch_check(np.asarray(line["points"]) * frame, ids, stats, radius, explained, discs):
                failed.append(line)
        if not failed:
            return doubtful
        doubtful += failed
        kept = [line for line in kept if all(line is not f for f in failed)]


def continues_behind(points, mask, disc):
    """A separate stroke of the route's colour that begins just behind its number.

    A number printed at the foot of its line has nothing of its colour starting
    behind it. A stroke that begins within a short printing gap behind the
    number and runs away from it means the number sits partway up a line or
    near its top, so a path from the number covers only part of the route.
    Vegetation speckle is too small to count, and another route's line passing
    beside the number runs past it rather than away from it.
    """
    x, y, r = disc
    centre = np.array([x, y], float)
    path = dense_path(points)
    away = path[np.linalg.norm(path - centre, axis=1) > 1.5 * r]
    if not len(away):
        return True
    behind = centre - away[0]
    behind /= max(1e-9, np.linalg.norm(behind))
    h, w = mask.shape
    reach = round(3.5 * r)
    y0, y1, x0, x1 = max(0, y - reach), min(h, y + reach + 1), max(0, x - reach), min(w, x + reach + 1)
    _, labels, stats, centroids = cv2.connectedComponentsWithStats((mask > 0).astype(np.uint8))
    yy, xx = np.ogrid[:h, :w]
    own = set(np.unique(labels[(yy - y) ** 2 + (xx - x) ** 2 <= r * r])) - {0}
    near = labels[y0:y1, x0:x1]
    for i in set(np.unique(near)) - own - {0}:
        if max(stats[i, 2], stats[i, 3]) < 2.5 * r:
            continue
        ys, xs = np.nonzero(near == i)
        pixels = np.column_stack((xs + x0, ys + y0)).astype(float)
        distance = np.linalg.norm(pixels - centre, axis=1)
        j = int(np.argmin(distance))
        if distance[j] > 3 * r or (pixels[j] - centre) @ behind < .5 * distance[j]:
            continue
        spread = centroids[i] - pixels[j]
        if spread @ behind >= .5 * np.linalg.norm(spread):
            return True
    return False
