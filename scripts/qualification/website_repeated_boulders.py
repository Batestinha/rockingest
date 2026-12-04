"""Verify a boulder path whose second printed number selects its exit."""
from collections import defaultdict
import re

import cv2
import numpy as np

from climbing_ingest_worker.numbered_topo import (
    GRAPH_LIMITS, MAX_SEARCH, disc_ink, outward, stroke_network,
)
from climbing_ingest_worker.topo_extraction import simplify_path
from numbered_web_photo import verified_number
from rockingest_engine.project_grades import is_project_marker
from solid_web_lines import continues_behind
from website_boulder_exits import (
    FONT, MAX_COMPONENT_PIXELS, follow_limb, foreign_numbers, numbered_ink, published_boulders,
)
from website_printed_grades import ANNOTATION, grade_key, paired_annotations


RECIPE = "repeated-integer-boulder-path-v1"


def grade_supported(value):
    return bool(FONT.fullmatch(value) or is_project_marker(value))


def between_numbers(edges, neighbours, foot, upper, radius):
    """Keep the one bounded ascending path joining the two independently read anchors."""
    queue = [(foot,[foot],[],foot[1])]
    accepted = []
    examined = 0
    while queue:
        node,vertices,parts,highest = queue.pop()
        examined += 1
        if examined>MAX_SEARCH:
            return None,"anchor_search_limit"
        if node==upper:
            accepted.append((vertices,np.vstack([parts[0],*(p[1:] for p in parts[1:])])))
            if len(accepted)>1:
                return None,"competing_paths_between_numbers"
            continue
        if len(neighbours[node])>4:
            continue
        for key in neighbours[node]:
            part = np.asarray(outward(edges[key],node))
            dest = tuple(part[-1])
            if dest in vertices or part[:,1].min()<upper[1]-1.55*radius:
                continue
            ridge = np.minimum.accumulate(np.r_[highest,part[:,1]])[1:]
            # A traverse can dip modestly before its printed anchor.
            if np.max(part[:,1]-ridge)>1.55*radius:
                continue
            queue.append((dest,[*vertices,dest],[*parts,part],ridge[-1]))
    if not accepted:
        return None,"directed_anchor_connection_unverified"
    return accepted[0],None


def foot_word(points, printing, frame, origin, radius, expected):
    """The original must place an independently read grade or project token by the foot."""
    distance = np.r_[0.,np.linalg.norm(np.diff(points,axis=0),axis=1).cumsum()]
    foot = points[distance<=8*radius]
    matches = []
    for word in printing:
        key = grade_key(word["text"])
        if not word["recognized"] or not (grade_supported(key) or ANNOTATION.fullmatch(key) or key=="?"):
            continue
        low,high = np.array(word["box"]).reshape(2,2)*frame-origin
        gaps = np.linalg.norm(np.maximum(0,np.maximum(low-foot,foot-high)),axis=1)
        i = int(gaps.argmin())
        if radius<=distance[i]<=8*radius and gaps[i]<=.6*radius and np.linalg.norm(foot[i]-(low+high)/2)<=1.9*radius:
            matches.append(word)
    if len(matches)==1 and grade_key(matches[0]["text"]).casefold()==grade_key(expected).casefold():
        return {"grade":matches[0]["text"],"box":matches[0]["box"]}
    return None


def numbered_path(graph, anchors, pair, numbered, frame, origin, mask, printing, expected):
    edges,neighbours = graph
    (centre,radius,lower),(_,upper_radius,upper) = pair
    foot,second = (anchors.get(mark["index"]) for mark in (lower,upper))
    if foot is None or second is None or len(numbered[foot])!=1 or len(numbered[second])!=1:
        return None,"number_anchors_unverified"
    if (len(neighbours[foot])!=1 or np.linalg.norm(np.asarray(foot)+origin-centre)>.65*radius):
        return None,"lower_number_is_not_a_foot"
    if len(neighbours[second])!=2 or foot[1]-second[1]<3*radius:
        return None,"upper_number_direction_unverified"
    approach,issue = between_numbers(edges,neighbours,foot,second,radius)
    if issue:
        return None,issue
    visited,prefix = approach
    crossings = [point for point in visited if len(neighbours[point])==4]
    if len(crossings)>1:
        return None,"multiple_crossings_before_upper_number"
    attached = foreign_numbers(prefix,visited[:-1],foot,numbered,neighbours,radius)
    if attached is None:
        return None,"foreign_number_interrupts_approach"
    word = foot_word(prefix,printing,frame,origin,radius,expected)
    if word is None:
        return None,"foot_printing_unverified"
    incoming = [key for key in neighbours[second] if outward(edges[key],second)[-1]==visited[-2]]
    if len(incoming)!=1:
        return None,"upper_number_direction_unverified"
    higher,issue = follow_limb(edges,neighbours,second,upper_radius,True,incoming=incoming[0])
    if issue:
        return None,"upper_"+issue
    tail,exits = higher
    if tail[0,1]-tail[-1,1]<3*upper_radius or set(visited[:-1]).intersection(exits):
        return None,"upper_tip_unverified"
    if any(point in numbered for point in exits[1:]):
        return None,"foreign_number_after_second_anchor"
    endpoints = np.array([prefix[0],tail[-1]])+origin
    if np.min(np.minimum(endpoints,frame-1-endpoints))<radius:
        return None,"clipped_endpoint"
    complete = np.vstack((prefix,tail[1:]))+origin
    if continues_behind(complete,mask,(*centre,radius)):
        return None,"ink_continues_behind_lower_number"
    points = (np.asarray(simplify_path(complete.tolist(),epsilon_pixels=.85))/frame).round(7).tolist()
    return {"points":points,"foot":points[0],"finish":points[-1],
            "photographedGrade":word,"crossings":[((np.asarray(p)+origin)/frame).round(7).tolist() for p in crossings],
            "passThroughNumbers":[m["label"] for m in attached]},None


def observe(rgb, reading, roster):
    """Read each appearance independently from its original numbered paint."""
    wanted = defaultdict(list)
    for mark in reading["marks"]:
        if mark["label"] in roster:
            wanted[mark["label"]].append(mark)
    repeated = {label:marks for label,marks in wanted.items() if len(marks)>1}
    if not repeated:
        return {},{}
    lattice = numbered_ink(rgb,reading)
    if lattice is None:
        return {},dict.fromkeys(repeated,"observation_limit")
    image,frame,by_colour = lattice
    candidates,held = {},{}
    for colour,discs in by_colour.items():
        labels = {mark["label"] for _,_,mark in discs if mark["label"] in repeated}
        if not labels:
            continue
        mask = disc_ink(image,discs)
        _,ids,stats,_ = cv2.connectedComponentsWithStats(mask)
        components = {}
        for label in sorted(labels):
            marks = repeated[label]
            pair = sorted((disc for disc in discs if disc[2]["label"]==label),key=lambda d:-d[0][1])
            if len(marks)!=2 or len(pair)!=2 or not all(verified_number(mark) for mark in marks):
                held[label] = "number_anchors_unverified"
                continue
            cc,other = (ids[y,x] for (x,y),_,_ in pair)
            if not cc or cc!=other:
                held[label] = "disconnected_number_anchors"
                continue
            x,y,bw,bh,area = map(int,stats[cc])
            if area>MAX_COMPONENT_PIXELS:
                held[label] = "observation_limit"
                continue
            origin = np.array([x,y])
            if cc not in components:
                local = [((a-x,b-y),r,mark) for (a,b),r,mark in discs if ids[b,a]==cc]
                try:
                    edges,neighbours,anchors = stroke_network(ids[y:y+bh,x:x+bw]==cc,local)
                except ValueError as exc:
                    if str(exc) not in GRAPH_LIMITS:
                        raise
                    held[label] = "observation_limit"
                    continue
                numbered = defaultdict(list)
                for _,_,mark in local:
                    if mark["index"] in anchors:
                        numbered[anchors[mark["index"]]].append(mark)
                components[cc] = ((edges,neighbours),anchors,numbered)
            graph,anchors,numbered = components[cc]
            result,issue = numbered_path(graph,anchors,pair,numbered,frame,origin,mask,reading["printing"],roster[label]["grade"])
            if issue:
                held[label] = issue
                continue
            order = sorted(marks,key=lambda mark:-mark["y"])
            proof = {**roster[label],**result,"recipe":RECIPE,"number":label,"numerals":order,"pixels":reading["pixels"],
                     "originalSha256":reading["originalSha256"]}
            candidates[label] = {"label":label,"colour":colour,"points":result["points"],"recipe":RECIPE,
                                 "originalSha256":reading["originalSha256"],"sourceAnchors":[[m["x"],m["y"]] for m in order],
                                 "repeatedBoulderProof":proof}
    return candidates,held


def independent_view(a, b):
    if a["originalSha256"]==b["originalSha256"] or (a["crossings"] and b["crossings"]):
        return False
    def anchor_spacing(view):
        foot,upper = view["numerals"]
        displacement = np.asarray([upper["x"]-foot["x"],upper["y"]-foot["y"]])*view["pixels"]
        return np.linalg.norm(displacement)/np.mean([foot["radiusPixels"],upper["radiusPixels"]])
    # Moving, rotating or uniformly resizing the same overlay preserves spacing in numeral radii.
    return bool(abs(anchor_spacing(a)-anchor_spacing(b))>2)


def recover_repeated_boulders(entries, plates, original_rgb):
    """Require a second original of the same publisher row before staging either appearance."""
    observations = defaultdict(list)
    updates = {}
    for slot,records in sorted(published_boulders(entries,plates,supported=grade_supported).items()):
        reading = plates[slot]["reading"]
        if not reading.get("marks") or not reading.get("printing") or reading.get("panorama"):
            continue
        existing = {line["label"] for line in reading["lines"]}
        counts = defaultdict(int)
        for mark in reading["marks"]:
            counts[mark["label"]] += 1
        selected = {label:record for label,record in records.items()
                    if label not in existing and label.isdigit() and counts[label]>1}
        if not selected:
            continue
        candidates,issues = observe(original_rgb(slot),reading,selected)
        updates[slot] = (selected,issues,[])
        for label,line in candidates.items():
            proof = line["repeatedBoulderProof"]
            pages = tuple(sorted(c["sourceSha256"] for c in proof["tableCitations"]))
            observations[(proof["sourceRowId"],proof["place"],label,proof["grade"],pages)].append((slot,line))
    for views in observations.values():
        for slot,line in views:
            proof = line["repeatedBoulderProof"]
            peers = [(pos,p["repeatedBoulderProof"]) for pos,p in views
                     if independent_view(proof,p["repeatedBoulderProof"])]
            _,issues,accepted = updates[slot]
            if not peers:
                issues[line["label"]] = "independent_original_unverified"
                continue
            other,peer = min(peers,key=lambda view:(bool(view[1]["crossings"]),view[0]))
            proof["otherOriginal"] = {"slot":other,"sha256":peer["originalSha256"],"crossings":peer["crossings"],
                                      "numberCentres":[[m["x"],m["y"]] for m in peer["numerals"]]}
            accepted.append(line)
    for slot,(records,issues,accepted) in updates.items():
        reading = plates[slot]["reading"]
        marks = defaultdict(list)
        for mark in reading["marks"]:
            marks[mark["label"]].append(mark)
        reading["lines"].extend(accepted)
        if accepted:
            grades = dict(reading["locatedGrades"] if "locatedGrades" in reading else paired_annotations(reading))
            grades.update({line["label"]:line["repeatedBoulderProof"]["photographedGrade"] for line in accepted})
            reading["locatedGrades"] = grades
        solved = {line["label"] for line in accepted}
        for field in ("held","sourceHolds"):
            reading[field] = [
                h for h in reading.get(field,[])
                if not (h.get("label") in records and h["code"].startswith("repeated_boulder_"))
                and not (h.get("label") in solved and h["code"] in
                         ("ambiguous_junction","numbered_span_disconnected_or_ambiguous"))
            ]
            for label,issue in sorted(issues.items()):
                points = [[mark["x"],mark["y"]] for mark in sorted(marks[label],key=lambda m:-m["y"])]
                reading[field].append({"code":"repeated_boulder_"+issue,"label":label,
                                       "originalSha256":reading["originalSha256"],"point":points[0],
                                       "numberCentres":points[:3],"roster":records[label]})
    return sorted(updates)
