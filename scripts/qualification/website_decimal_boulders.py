"""Retain the attributable stroke of a printed decimal boulder at unresolved forks."""
from collections import defaultdict
import re

import cv2
import numpy as np

from climbing_ingest_worker.numbered_topo import GRAPH_LIMITS, disc_ink, outward, stroke_network
from climbing_ingest_worker.topo_extraction import simplify_path
from numbered_web_photo import verified_number
from rockingest_engine.web_sector_reading import normalized
from website_boulder_exits import FONT, MAX_COMPONENT_PIXELS, clearance, numbered_ink, published_boulders
from website_printed_grades import ANNOTATION, grade_key
from website_repeated_boulders import absent_view, observable_mark, source_scope


RECIPE = "decimal-boulder-branch-interval-v1"
HOLD = "decimal_boulder_"


def grade_by_limb(edges, active, printing, frame, origin, radius, expected):
    own = np.vstack([edges[key] for key in active])
    other = [edge for key, edge in edges.items() if key not in active]
    found = []
    for word in printing:
        text = grade_key(word["text"])
        if not word.get("recognized") or not (ANNOTATION.fullmatch(text) or text == "?"):
            continue
        distance = clearance(word, own, frame, origin)
        low, high = np.asarray(word["box"]).reshape(2, 2)*frame-origin
        close = np.linalg.norm(own-(low+high)/2, axis=1).min()
        if distance <= .58*radius and close <= 2.6*radius:
            found.append((word, distance))
    if len(found) != 1:
        return None
    word, distance = found[0]
    if (grade_key(word["text"]).casefold() != grade_key(expected).casefold() or
            any(clearance(word, np.asarray(path), frame, origin) <= distance+.55*radius for path in other)):
        return None
    return {"grade": word["text"], "box": word["box"]}


def opposed_paths(a, b, node, radius):
    for distance in (.82*radius, 1.18*radius):
        vectors = []
        for path in (a, b):
            offsets = path-node
            size = np.linalg.norm(offsets, axis=1)
            beyond = np.flatnonzero(size >= distance)
            if not len(beyond):
                return False
            index = beyond[0]
            vectors.append(offsets[index]/size[index])
        if np.dot(*vectors) > -.75:
            return False
    return True


def walk(edges, neighbours, node, edge, numbered, crossing=None):
    """Follow ink up to the next unresolved choice, retaining each printed anchor."""
    points = [node]
    nodes = {node}
    contacts = []
    while True:
        part = np.asarray(outward(edges[edge], node))
        points.extend(part[1:].tolist())
        node = tuple(part[-1])
        if node in nodes:
            return None
        nodes.add(node)
        continuations = [key for key in neighbours[node] if key != edge]
        if marks := numbered.get(node):
            if len(marks) != 1 or not verified_number(marks[0]):
                return np.asarray(points), node, edge, contacts, "unverified_number"
            mark = marks[0]
            if crossing is not None and len(continuations) == 1:
                onward = np.asarray(outward(edges[continuations[0]], node))
                if not crossing(mark) or not opposed_paths(part[::-1], onward, node, mark["graphRadius"]):
                    return np.asarray(points), node, edge, contacts, "number_continuation_unverified"
            contacts.append(mark)
        if len(continuations) != 1:
            return np.asarray(points), node, edge, contacts, "terminal" if not continuations else "junction"
        edge, = continuations


def connected_endings(edges, neighbours, armed, numbered, radius):
    """List nearby pigment terminals in an arm's direction without choosing one."""
    points, terminal, incoming, marks, reason = armed
    sign = np.sign(terminal[1]-points[0,1])
    if not sign:
        return []
    pending = [(terminal,incoming,marks,reason,{tuple(points[0])},0)]
    endings = {}
    while pending:
        node,previous,encountered,reason,seen,depth = pending.pop()
        if node in seen:
            continue
        if reason == "terminal":
            endings[node] = encountered
        if reason != "junction" or depth>=3:
            continue
        for key in neighbours[node]:
            if key==previous or not (route:=walk(edges,neighbours,node,key,numbered)):
                continue
            track,end,edge,others,kind = route
            advance = sign*(track[:,1]-node[1])
            if advance[-1]>.22*radius and advance.min()>=-.58*radius and advance.max()<=advance[-1]+.58*radius:
                pending.append((end,edge,[*encountered,*others],kind,seen|{node},depth+1))
    return sorted(endings.items())


def observed_interval(graph, anchors, marks, numbered, frame, origin, printing, own, roster):
    edges, neighbours = graph
    _, radius, mark = own
    node = anchors.get(mark["index"])
    if node is None or len(numbered[node]) != 1 or len(neighbours[node]) != 2:
        return None, "number_stroke_unverified"
    start = neighbours[node]
    word = grade_by_limb(edges, start, printing, frame, origin, radius, roster[mark["label"]]["grade"])
    if not word:
        return None, "own_photographed_grade_unverified"

    def cross(peer):
        # An integer numeral on the same ink is a geometric contact. Require
        # the same cited catalogue entry and per-view ordinal before pairing it.
        label = peer["label"]
        related = sorted((m for m in marks if verified_number(m) and m["label"]==label), key=lambda m:m["y"])
        return (label.isdigit() and label in roster and len(related) in (1, 2) and
                (len(related)==1 or (related[-1]["y"]-related[0]["y"])*frame[1]>=3*radius))

    limbs = [walk(edges, neighbours, node, edge, numbered, cross) for edge in start]
    if not all(limbs) or limbs[0][1] == limbs[1][1] or not any(limb[-1] == "junction" for limb in limbs):
        return None, "distinct_branch_boundaries_unverified"
    if any(len(part) < 1.65*radius for part, *_ in limbs):
        return None, "marked_interval_too_short"

    def position(point):
        return ((np.asarray(point)+origin)/frame).round(7).tolist()

    def path(points):
        return [position(point) for point in simplify_path(points.tolist(), epsilon_pixels=.8)]

    def citation(mark):
        return observable_mark({k:v for k,v in mark.items() if k != "graphRadius"})

    ordered = sorted(limbs, key=lambda limb:limb[1])
    sections, contacts = [], []
    for part, end, incoming, peers, reason in ordered:
        alternatives = []
        for edge in neighbours[end]:
            if edge == incoming or not (option:=walk(edges, neighbours, end, edge, numbered)):
                continue
            points, terminal, _, crossed, kind = option
            endings = connected_endings(edges,neighbours,option,numbered,radius)
            alternatives.append({"points":path(points), "to":position(terminal), "boundary":kind,
                                 "numerals":[citation(p) for p in crossed],
                                 "connectedTerminals":[{"point":position(tip),"numerals":[citation(p) for p in through]}
                                                       for tip,through in endings]})
        sections.append({"point":position(end), "reason":reason, "alternatives":alternatives})
        for peer in peers:
            if peer["index"] in {m["index"] for m in numbered.get(end, ())}:
                continue
            number = peer["label"]
            same = sorted((m for m in marks if m["label"]==number and verified_number(m)), key=lambda m:m["y"])
            role = "single" if len(same)==1 else "upper" if same[0]["index"]==peer["index"] else "lower"
            contacts.append({"number":number, "role":role, "sourceRowId":roster[number]["sourceRowId"],
                             "numeral":citation(peer)})
    a,b = (limb[0] for limb in ordered)
    return {"points":path(np.vstack([a[::-1],b[1:]])), "boundaries":sections, "photographedGrade":word,
            "contacts":contacts, "numeral":citation(mark)}, None


def observe(rgb, reading, selected, roster):
    lattice = numbered_ink(rgb, reading)
    if lattice is None:
        return {},dict.fromkeys(selected, "observation_limit")
    small, frame, colours = lattice
    observations, issues = {},dict.fromkeys(selected, "number_stroke_unverified")
    for discs in colours.values():
        candidates = [disc for disc in discs if disc[2]["label"] in selected and verified_number(disc[2])]
        if not candidates:
            continue
        mask = disc_ink(small,discs)
        _,components,stats,_ = cv2.connectedComponentsWithStats(mask)
        for own in candidates:
            (x,y),_,mark = own
            label = mark["label"]
            component = components[y,x]
            if not component:
                continue
            left,top,w,h,area = map(int,stats[component])
            if area > MAX_COMPONENT_PIXELS:
                issues[label] = "observation_limit"
                continue
            origin = np.array([left,top])
            local = [((a-left,b-top),r,{**m,"graphRadius":r}) for (a,b),r,m in discs if components[b,a]==component]
            try:
                edges, neighbours, anchors = stroke_network(components[top:top+h,left:left+w] == component,local)
            except ValueError as exc:
                if str(exc) not in GRAPH_LIMITS:
                    raise
                issues[label] = "observation_limit"
                continue
            numbered = defaultdict(list)
            for _,_,m in local:
                if m["index"] in anchors:
                    numbered[anchors[m["index"]]].append(m)
            interval, issue = observed_interval((edges,neighbours),anchors,[d[2] for d in local],numbered,
                                               frame,origin,reading["printing"],own,roster)
            if issue:
                issues[label] = issue
                continue
            observations[label] = {**roster[label], **interval, "recipe":RECIPE, "number":label,
                                   "pixels":reading["pixels"], "originalSha256":reading["originalSha256"]}
            issues.pop(label,None)
    return observations,issues


def contact_signature(proof):
    return sorted((m["sourceRowId"],m["number"],m["role"]) for m in proof["contacts"])


def recover_decimal_branches(entries, plates, original_rgb):
    """Report independently supported partial ink and gallery scope without delivering it."""
    roster = published_boulders(entries,plates,supported=bool)
    expected = defaultdict(set)
    for entry in entries:
        rows = entry["table"]
        label = entry["label"]
        if not (rows and entry.get("name") and re.fullmatch(r"\d+\.\d+",label)):
            continue
        source = rows[0].get("publisherRecord",{}).get("sourceRowId")
        if source:
            scope = source_scope(dict(sourceRowId=source,place=normalized(entry["place"]),grade=rows[0]["fields"]["Grade"],
                                      tableCitations=[row["citation"] for row in rows]),label)
            expected[scope].update(ref["slot"] for ref in entry["legends"])
    updates, sightings = {},defaultdict(dict)
    for slot,records in sorted(roster.items()):
        reading = plates[slot]["reading"]
        original = plates[slot].get("original") or {}
        sha = reading.get("originalSha256")
        if (reading.get("panorama") or not reading.get("printing") or
                not re.fullmatch(r"[0-9a-f]{64}",sha or "") or sha!=original.get("original")):
            continue
        existing = {line["label"] for line in reading.get("lines",())}
        local = defaultdict(list)
        for mark in reading.get("marks",()):
            local[mark["label"]].append(mark)
        selected = {label:marks[0] for label,marks in local.items() if len(marks)==1 and label not in existing and
                    label in records and source_scope(records[label],label) in expected and
                    FONT.fullmatch(grade_key(records[label]["grade"]).casefold())}
        if not selected:
            continue
        observations, issues = observe(original_rgb(slot),reading,selected,records)
        updates[slot] = (selected,observations,issues)
        for label,proof in observations.items():
            sightings[source_scope(proof,label)][slot] = proof
    for slot,(selected,observations,issues) in updates.items():
        reading = plates[slot]["reading"]
        new = []
        for label,mark in sorted(selected.items()):
            hold = {"label":label,"originalSha256":reading["originalSha256"],"point":[mark["x"],mark["y"]]}
            if label in issues:
                hold["code"] = HOLD+issues[label]
            else:
                proof = observations[label]
                scope = source_scope(proof,label)
                views = sightings[scope]
                declared = expected[scope]
                distinct = {v["originalSha256"] for v in views.values()}
                peer_slots = declared-views.keys()
                other = [pos for pos,p in views.items() if pos!=slot and contact_signature(proof)==contact_signature(p)]
                omitted = []
                for pos in sorted(peer_slots):
                    if (source:=roster.get(pos,{}).get(label)) and source_scope(source,label)==scope:
                        if verified:=absent_view(plates[pos],label,source):
                            omitted.append({"slot":pos,**verified})
                paired = (proof["contacts"] and len(distinct)==len(views) and len(views)>=2 and len(other)==len(views)-1 and
                          views.keys()<=declared and len(omitted)==len(peer_slots) and
                          len(distinct|{p["originalSha256"] for p in omitted})==len(declared))
                if paired:
                    evidence = {"otherOriginals":[{"slot":pos,"sha256":views[pos]["originalSha256"]} for pos in other],
                                "absentViews":omitted}
                    hold.update(code=HOLD+"endpoints_ambiguous",decimalBoulderObservation={**proof,**evidence})
                else:
                    hold.update(code=HOLD+"independent_branch_coverage_unverified",decimalBoulderObservation=proof)
            new.append(hold)
        for field in ("held","sourceHolds"):
            reading[field] = new + [h for h in reading.get(field,()) if not h["code"].startswith(HOLD)]
    return sorted(updates)
