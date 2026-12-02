"""Resolve numbered starts only when their original paint has a single route to a printed station."""
from collections import Counter, defaultdict
import math

import cv2
import numpy as np
from PIL import Image

from climbing_ingest_worker.numbered_topo import GRAPH_LIMITS, disc_ink, outward, stroke_network
from numbered_web_photo import colour_mask, verified_number
from website_single_pitch import stations


RECIPE = "numbered-station-contact-v1"


def pigment_contact(rgb, route_colour, station_colour, center, radius, approach):
    """Require adjacent source pixels belonging to the incoming stroke and the station disc."""
    h, w = rgb.shape[:2]
    reach = math.ceil(2.6 * radius)
    x, y = np.rint(center).astype(int)
    left, top = max(0, x-reach), max(0, y-reach)
    tile = rgb[top:min(h, y+reach+1), left:min(w, x+reach+1)]
    hsv = cv2.cvtColor(tile, cv2.COLOR_RGB2HSV)
    paint = colour_mask(hsv, station_colour)
    yy, xx = np.ogrid[:tile.shape[0], :tile.shape[1]]
    inset = np.hypot(xx-(x-left), yy-(y-top)) <= .90*radius
    if route_colour == station_colour:
        # A printed outline can darken the join. Admit its own measured hue
        # only in pixels immediately neighbouring the full-strength pigment.
        specimen = hsv[:,:,0][inset & (paint != 0)]
        if not len(specimen):
            return None
        hue = int(np.bincount(specimen, minlength=180).argmax())
        delta = np.abs(hsv[:,:,0].astype(np.int16)-hue)
        edge = (np.minimum(delta,180-delta)<=6) & (hsv[:,:,1]>=85) & (hsv[:,:,2]>=20)
        paint |= cv2.dilate(paint,np.ones((3,3),np.uint8)) * edge
    _, station = cv2.connectedComponents(paint)
    hubs = set(np.unique(station[inset])) - {0}
    if len(hubs) != 1:
        return None
    hub = hubs.pop()
    incoming = station if route_colour == station_colour else cv2.connectedComponents(colour_mask(hsv, route_colour))[1]
    # Sample the actual incoming arm outside the station, away from its antialiased edge.
    offset = np.array([left, top])
    samples = np.asarray(approach) - offset
    distance = np.linalg.norm(samples - (center-offset), axis=1)
    shaft = np.rint(samples[(distance > 1.45*radius) & (distance < 2.15*radius)]).astype(int)
    shaft = shaft[(shaft[:,0]>=0) & (shaft[:,0]<tile.shape[1]) & (shaft[:,1]>=0) & (shaft[:,1]<tile.shape[0])]
    if not len(shaft):
        return None
    owners = set(incoming[shaft[:, 1], shaft[:, 0]]) - {0}
    if len(owners) != 1:
        return None
    arm = owners.pop()
    if route_colour == station_colour:
        if arm != hub:
            return None
        touching = (incoming == arm) & inset
    else:
        touching = (incoming == arm) & (cv2.dilate((station == hub).astype(np.uint8),
                                                   np.ones((3, 3), np.uint8)) != 0)
    ys, xs = np.nonzero(touching)
    points = np.column_stack((xs, ys)) + offset
    near = points[(np.linalg.norm(points-center, axis=1) <= 1.16*radius) &
                  (np.linalg.norm(points-approach[-1], axis=1) <= .34*radius)]
    return near.mean(axis=0) if len(near) else None


def station_tree(mask, ids, stats, discs, targets, ends, point, frame):
    """After removing station glyphs, account for every limb of the connected stroke."""
    wanted = set(targets)
    starts = [d for d in discs if d[2].get("label") in wanted]
    components = {ids[y, x] for (x, y), _, _ in starts}
    detail = {"labels": sorted(wanted), "point": list(point)}
    if len(starts) != len(wanted) or len(components) != 1 or 0 in components:
        return None, {**detail, "reason": "distinct_numbered_starts_required"}
    component = components.pop()
    x, y, width, height, area = stats[component]
    if area >= .16*mask.size:
        return None, {**detail, "reason": "component_limit"}
    packed = [((u-x, v-y), r, m) for (u, v), r, m in discs if ids[v, u] == component]
    try:
        edges, nodes, anchors = stroke_network(ids[y:y+height, x:x+width] == component, packed)
    except ValueError as exc:
        if str(exc) not in GRAPH_LIMITS:
            raise
        return None, {**detail, "reason": "component_limit"}
    offset = np.array([x, y])
    radius = float(np.median([r for _, r, _ in starts]))
    forks = [p for p, arms in nodes.items() if len(arms) > 2]
    observed = [p for p in forks if np.linalg.norm(p + offset - np.asarray(point)*frame) <= .65*radius]
    pair = len(wanted) == 2
    detail.update(numberedStarts=len(packed), junctionArms=len(nodes[observed[0]]) if len(observed)==1 else 0)
    if pair and (len(observed) != 1 or len(nodes[observed[0]]) != 3):
        return None, {**detail, "reason": "junction_has_no_unique_three_arms"}
    if (len(packed) != len(starts) or len(forks) != int(pair) or len(edges) != len(nodes)-1 or
            len(anchors) != len(starts)):
        return None, {**detail, "reason": "other_number_or_unexplained_arm"}
    leaves = {p for p, arms in nodes.items() if len(arms) == 1}
    feet = {m["label"]: anchors[m["index"]] for _, _, m in starts}
    for center, r, m in starts:
        node = feet[m["label"]]
        if node not in leaves or np.linalg.norm(node + offset - center) > .6*r:
            return None, {**detail, "reason": "number_is_not_a_foot"}
    tops = leaves - set(feet.values())
    if len(tops) != 1:
        return None, {**detail, "reason": "multiple_terminal_arms"}
    top, = tops
    close = [(c, r, kind, col) for c, r, kind, col in ends
             if np.linalg.norm(top + offset - c) <= r+max(3,.26*r) and all(c[1]+2*radius < p[1] for p, _, _ in starts)]
    if len(close) != 1:
        return None, {**detail, "reason": "no_unique_printed_station", "nearbyStations": len(close)}
    if pair and (np.linalg.norm(np.subtract(top, observed[0])) < 2*radius or
                 any(np.linalg.norm(np.subtract(foot, observed[0])) < 2*radius for foot in feet.values())):
        return None, {**detail, "reason": "short_shared_or_numbered_arm"}
    if not pair and np.linalg.norm(top + offset - np.asarray(point)*frame) > .7*radius:
        return None, {**detail, "reason": "held_tip_differs_from_measured_tip"}
    paths = {}
    for number, foot in feet.items():
        path = [foot]
        if pair:
            limb, = nodes[foot]
            first = outward(edges[limb], foot)
            stem = [k for k in nodes[observed[0]] if outward(edges[k], observed[0])[-1] == top]
            if first[-1] != observed[0] or len(stem) != 1:
                return None, {**detail, "reason": "non_unique_station_path"}
            path = first + outward(edges[stem[0]], observed[0])[1:]
        else:
            edge, = nodes[foot]
            path = outward(edges[edge], foot)
            if path[-1] != top:
                return None, {**detail, "reason": "non_unique_station_path"}
        paths[number] = np.asarray(path) + offset
    return (paths, close[0]), detail


def held_station_groups(reading):
    eligible = defaultdict(set)
    existing = {line["label"] for line in reading.get("lines", [])}
    for h in reading.get("sourceHolds", []):
        if h.get("label") not in existing and h.get("colour") and h.get("point") and h["code"] in ("ambiguous_junction","no_unique_printed_finish"):
            eligible[h["colour"], h["code"], tuple(h["point"])].add(h["label"])
    return [(c, code, p, labels) for (c, code, p), labels in sorted(eligible.items())
            if len(labels) == (2 if code == "ambiguous_junction" else 1)]


def recover_contacts(rgb, reading):
    groups = held_station_groups(reading)
    if not groups:
        return
    check = reading.get("singlePitchCheck", {})
    marks = reading["marks"]
    oh, ow = rgb.shape[:2]
    scale = min(1., 1400/max(ow,oh))
    frame = np.array([round(ow*scale), round(oh*scale)])
    native = np.array([ow, oh])/frame
    small = np.asarray(Image.fromarray(rgb).resize(tuple(frame)))
    numbers = Counter(m.get("label") for m in marks)
    discs, ends = defaultdict(list), []
    for i, m in enumerate(marks):
        discs[m["colour"]].append((tuple(np.rint([m["x"],m["y"]]*frame).astype(int)),
                                   max(2, round(m["radiusPixels"]*scale)), {**m, "index":i}))
    for colour, group in discs.items():
        radii = [r for _, r, m in group if verified_number(m)]
        if radii:
            ends.extend((c,r,k,colour) for c,r,k in stations(rgb,small,colour,marks,float(np.median(radii)),
                        check.get("secondarySymbols",[])) if k in ("printed station ring","printed station disc"))
    recovered, evidence = set(), []
    for colour in sorted({c for c, _, _, _ in groups}):
        group = discs[colour]
        ink = disc_ink(small,group)
        for center, r, _, col in ends:
            if col == colour:
                cv2.circle(ink, tuple(center.astype(int)), round(1.04*r), 0, -1)
        _, ids, stats, _ = cv2.connectedComponentsWithStats(ink)
        for c, code, point, labels in groups:
            if c != colour or not all(numbers[n] == 1 and any(m.get("label")==n and verified_number(m)
                                                              for _,_,m in group) for n in labels):
                continue
            result, detail = station_tree(ink, ids, stats, group, labels, ends, point, frame)
            evidence.append(detail)
            if not result:
                continue
            paths, (center, r, kind, station_colour) = result
            detail.update(station=(center/frame).round(7).tolist(), stationColour=station_colour)
            if check.get("originalSha256") != reading["originalSha256"] or not labels <= set(check.get("labels",[])):
                detail["reason"] = "printed_station_finish_unconfirmed"
                continue
            if station_colour != colour:
                peers = sorted({line["label"] for line in reading["lines"] if line["colour"] == station_colour and
                    (proof := line.get("stationProof",{})).get("originalSha256") == reading["originalSha256"] and
                    np.linalg.norm(np.asarray(proof["finish"])*frame-center) <= .45*r})
                if len(paths) != 1 or len(peers) < 2 or kind != "printed station disc":
                    detail["reason"] = "uncorroborated_foreign_station"
                    continue
                detail["sharedWith"] = peers
            elif code != "ambiguous_junction":
                continue
            # The two numbered limbs have the same proven stem here. Follow
            # its original pixels into the actual disc, also for the same hue.
            contact = pigment_contact(rgb,colour,station_colour,center*native,r*native[0],
                                      next(iter(paths.values()))*native)
            if contact is None:
                detail["reason"] = "no_pigment_contact"
                continue
            detail["contact"] = (contact/[ow,oh]).round(7).tolist()
            detail["reason"] = "verified"
            for number, path in paths.items():
                points = cv2.approxPolyDP(np.vstack([path,center]).astype(np.float32),.75,False).reshape(-1,2)
                points = (points/frame).round(7).tolist()
                proof = dict(recipe=check["recipe"],tracingRecipe=RECIPE,originalSha256=reading["originalSha256"],
                             number=number,start=points[0],finish=points[-1],finishKind=kind,stationContact=detail)
                reading["lines"].append(dict(label=number,colour=colour,points=points,recipe=RECIPE,
                                             originalSha256=reading["originalSha256"],stationProof=proof))
                recovered.add(number)
    if evidence:
        reading["stationContactReadings"] = evidence
    if recovered:
        if reading.get("printing"):
            from website_printed_grades import paired_annotations
            grades = paired_annotations(reading)
            reading.setdefault("locatedGrades",{}).update({n:grades[n] for n in recovered if n in grades})
        for key in ("held","sourceHolds"):
            reading[key] = [h for h in reading.get(key,[]) if h.get("label") not in recovered]
