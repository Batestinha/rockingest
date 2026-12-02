"""Read a pair of labelled routes sharing a station and a painted stem on a panorama."""
from collections import Counter, defaultdict
from itertools import permutations

import cv2
import numpy as np

from numbered_web_photo import verified_number
from solid_web_lines import centre_path
from website_pitch_topo import station_rings


def around_lettering(mask, image, radius):
    """Reconnect short straight strokes across white overprinting on the original."""
    white = (image.min(axis=2) > 174) & (np.ptp(image, axis=2) < 53)
    nearby = cv2.dilate(white.astype(np.uint8), np.ones((7, 7), np.uint8)) != 0
    result = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    reach = max(2, round(.67 * radius))
    for angle in np.arange(18) * np.pi / 18:
        dx, dy = round(reach * np.cos(angle)), round(reach * np.sin(angle))
        kernel = np.zeros((2 * reach + 1, 2 * reach + 1), np.uint8)
        cv2.line(kernel, (reach-dx, reach-dy), (reach+dx, reach+dy), 1)
        result |= cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel) * nearby
    return result


def distinct_stations(rings, radius):
    # A hardware glyph can overprint a differently coloured ring. Only merge
    # centres within the same eye. A chain of neighbouring eyes is ambiguous.
    groups = []
    for x, y, _ in rings:
        close = [group for group in groups if any(np.hypot(x-a, y-b) < .8*radius for a, b in group)]
        if len(close) > 1:
            return []
        if close:
            if not all(np.hypot(x-a, y-b) < .8*radius for a, b in close[0]):
                return []
            close[0].append((x, y))
        else:
            groups.append([(x, y)])
    return [tuple(np.mean(group, axis=0).round().astype(int)) for group in groups]


def fork_paths(component, rings, discs, radius):
    """Assign both upper rings only if their paths allow exactly one label assignment."""
    stations = sorted(distinct_stations(rings, radius), key=lambda p: p[1])
    if len(stations) != 3 or len(discs) != 2:
        return []
    bottom = stations[-1]
    if any(bottom[1] <= y + .75*r for x, y, r in discs):
        return []
    paths = [np.asarray(centre_path(component, bottom, top), dtype=np.int32) for top in stations[:2]]
    if any(len(path) < 3 for path in paths):
        return []
    # Independent rings are ends. A path running through a different upper
    # station describes successive pitches, rather than a fork.
    if any(np.linalg.norm(path - top, axis=1).min() <= radius
           for path, top in zip(paths, reversed(stations[:2]))):
        return []
    fits = [[top[1] < y-.75*r and np.linalg.norm(path-(x,y), axis=1).min() <= .75*r
             for path, top in zip(paths, stations[:2])] for x, y, r in discs]
    orders = [order for order in permutations(range(2)) if all(fits[i][j] for i, j in enumerate(order))]
    if len(orders) != 1:
        return []
    # Reject an unexplained arm or long loop. Short bolt ticks and the width
    # of each printed disc are allowed beside the two measured centre lines.
    remainder = component.astype(np.uint8)
    for path in paths:
        cv2.polylines(remainder, [path], False, 0, max(3, round(4*radius)))
    if remainder.any():
        return []
    distances = cv2.distanceTransform(cv2.polylines(np.ones(component.shape, np.uint8),
                                      [paths[0]], False, 0, 1), cv2.DIST_L2, 5)
    common = paths[1][distances[paths[1][:,1], paths[1][:,0]] <= .5*radius]
    if not len(common) or np.linalg.norm(common-bottom, axis=1).max() < 2*radius:
        return []
    return [paths[j] for j in orders[0]]


def shared_station_lines(rgb, marks, colours, labels, original_sha):
    from website_panorama import blended_pigment, paint_core

    eligible = Counter(m["label"] for m in marks if verified_number(m) and m["label"] in labels)
    by_colour = defaultdict(list)
    for mark in marks:
        if verified_number(mark) and eligible[mark["label"]] == 1:
            by_colour[mark["colour"]].append(mark)
    targets = {colour for colour, group in by_colour.items() if len(group) >= 2}
    if not targets:
        return []
    oh, ow = rgb.shape[:2]
    w = min(2000, ow)
    h = round(oh*w/ow)
    image = cv2.resize(rgb, (w,h), interpolation=cv2.INTER_AREA)
    hsv = cv2.cvtColor(image, cv2.COLOR_RGB2HSV)
    discs = [(round(m["x"]*w), round(m["y"]*h), max(2,round(m["radiusPixels"]*w/ow)), m) for m in marks]
    radius = float(np.median([r for _,_,r,m in discs if verified_number(m)]))
    inks, rings = {}, []
    for colour in sorted({m["colour"] for m in marks} & colours.keys()):
        sample = colours[colour]
        tone = cv2.cvtColor(np.uint8([[sample]]), cv2.COLOR_RGB2HSV)[0,0]
        core = cv2.dilate(paint_core(image, sample), np.ones((7,7), np.uint8))
        ink = (blended_pigment(hsv, *map(float,tone)) & (core != 0)).astype(np.uint8)
        inks[colour] = ink
        rings.extend((x,y,r) for x,y,r in station_rings(image, ink, radius)
                     if not any((x-a)**2+(y-b)**2 < (1.35*s)**2
                                for a,b,s,m in discs if verified_number(m)))
    result = []
    for colour in sorted(targets & inks.keys()):
        ink = around_lettering(inks[colour], image, radius)
        for x,y,r in rings:
            cv2.circle(ink, (x,y), round(1.27*r), 1, -1)
        numbers = [(x,y,r,m) for x,y,r,m in discs if m["colour"] == colour]
        for x,y,r,_ in numbers:
            cv2.circle(ink, (x,y), r, 1, -1)
        _, ids, stats, _ = cv2.connectedComponentsWithStats(ink)
        for component in {ids[round(m["y"]*h),round(m["x"]*w)] for m in by_colour[colour]}:
            group = [(x,y,r,m) for x,y,r,m in numbers if ids[y,x] == component]
            members = [m for x,y,r,m in group]
            if len(group) != 2 or not all(m in by_colour[colour] for m in members):
                continue
            left, top, width, height, area = stats[component]
            if width*height > 500000 or area > 55000:
                continue
            region = ids[top:top+height,left:left+width] == component
            hubs = [(x-left,y-top,r) for x,y,r in rings if ids[y,x] == component]
            paths = fork_paths(region, hubs, [(x-left,y-top,r) for x,y,r,_ in group], radius)
            for path, mark in zip(paths, members):
                points = cv2.approxPolyDP(path.astype(np.float32), .75, False).reshape(-1,2)
                points = ((points+[left,top])/[w,h]).round(7).tolist()
                result.append({"label":mark["label"], "colour":colour, "points":points,
                               "originalSha256":original_sha, "recipe":"numbered-shared-station-fork-v1",
                               "startKind":"station", "sharedInk":True, "sourceAnchors":[[mark["x"],mark["y"]]],
                               "stationFork":{"start":points[0], "finish":points[-1],
                                              "numbers":sorted(m["label"] for m in members)}})
    return result
