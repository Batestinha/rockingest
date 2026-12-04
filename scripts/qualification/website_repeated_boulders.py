"""Verify boulder paths anchored by two occurrences of the printed number."""
from collections import defaultdict
import re

import cv2
import numpy as np

from climbing_ingest_worker.numbered_topo import (
    GRAPH_LIMITS, MAX_SEARCH, disc_ink, exits, outward, stroke_network,
)
from climbing_ingest_worker.topo_extraction import simplify_path
from numbered_web_photo import verified_number
from rockingest_engine.project_grades import is_project_marker
from solid_web_lines import continues_behind
from rockingest_engine.web_sector_reading import normalized
from website_boulder_exits import (
    FONT, MAX_COMPONENT_PIXELS, clearance, follow_limb, foreign_numbers, numbered_ink, published_boulders,
)
from website_printed_grades import ANNOTATION, grade_key, paired_annotations
from website_repeated_pitches import direction


RECIPE = "repeated-integer-boulder-path-v1"
INTERIOR_RECIPE = "repeated-integer-boulder-shared-foot-v1"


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

def disambiguated_turn(edges, neighbours, node, incoming, onward, radius):
    """The selected arms must oppose at two scales outside the joint's merged pixels."""
    arms=neighbours[node]
    for distance in (.62*radius,.94*radius):
        def tangent(key):
            arm=np.asarray(outward(edges[key],node))
            beyond=np.flatnonzero(np.linalg.norm(arm-node,axis=1)>=distance)
            return direction(np.asarray(node),arm[beyond[0]]) if len(beyond) else None
        directions={key:tangent(key) for key in arms}
        if any(value is None for value in directions.values()):
            return False
        ordered=sorted((float(np.dot(directions[incoming],directions[key])),key)
                       for key in arms if key!=incoming)
        if ordered[0][1]!=onward or ordered[0][0]>-.79 or ordered[1][0]-ordered[0][0]<.07:
            return False
    return True


def downhill_terminal(edges, neighbours, lower, toward_upper, radius):
    """Walk to the original lower terminal without taking the other route at any crossing."""
    here=lower
    previous=toward_upper
    seen={lower}
    path=[np.asarray(lower)]
    crossings=[]
    while True:
        arms=neighbours[here]
        if len(arms)==1 and len(seen)>1:
            return (np.asarray(path),here,crossings),None
        candidates=[key for key in arms if key!=previous]
        if len(arms)==4:
            candidates=exits(edges,neighbours,here,previous)
            if len(candidates)!=1 or not disambiguated_turn(edges,neighbours,here,previous,candidates[0],radius):
                return None,"lower_crossing_unverified"
            crossings.append(here)
        if len(candidates)!=1 or len(crossings)>1:
            return None,"lower_terminal_ambiguous"
        key,=candidates
        branch=np.asarray(outward(edges[key],here))
        next_node=tuple(branch[-1])
        if (next_node in seen or branch[:,1].min()<here[1]-.65*radius or
                next_node[1]<=here[1]+.4*radius or branch[:,1].max()>next_node[1]+.65*radius):
            return None,"lower_terminal_direction_unverified"
        path.extend(branch[1:])
        seen.add(next_node)
        here,previous=next_node,key


def upper_word(path, printing, frame, origin, radius, expected, other_edges):
    """A grade belongs to the measured upper stroke, away from the top and the upper disc."""
    distance=np.r_[0.,np.linalg.norm(np.diff(path,axis=0),axis=1).cumsum()]
    interior=path[(distance>=1.15*radius)&(distance<=distance[-1]-radius)]
    if not len(interior):
        return None
    matches=[]
    for word in printing:
        if not word.get("recognized") or not (ANNOTATION.fullmatch(grade_key(word["text"])) or word["text"]=="?"):
            continue
        lo,hi=np.asarray(word["box"]).reshape(2,2)*frame-origin
        gaps=np.linalg.norm(np.maximum(0,np.maximum(lo-interior,interior-hi)),axis=1)
        near=interior[int(gaps.argmin())]
        if gaps.min()<=.58*radius and np.linalg.norm(near-(lo+hi)/2)<=2.6*radius:
            matches.append(word)
    if len(matches)==1 and grade_key(matches[0]["text"]).casefold()==grade_key(expected).casefold():
        word,=matches
        own=clearance(word,interior,frame,origin)
        if all(clearance(word,np.asarray(edge),frame,origin)>own+.55*radius for edge in other_edges):
            return {"grade":word["text"],"box":word["box"]}
    return None


def interior_path(graph, anchors, pair, numbered, frame, origin, mask, printing, expected, possible_feet, target):
    edges,neighbours=graph
    (_,radius,mark),(_,upper_radius,upper_mark)=pair
    lower,upper=(anchors.get(m["index"]) for m in (mark,upper_mark))
    if lower is None or upper is None or len(numbered[lower])!=1 or len(numbered[upper])!=1:
        return None,"number_anchors_unverified"
    if len(neighbours[lower])!=2 or len(neighbours[upper])!=2 or lower[1]-upper[1]<3*radius:
        return None,"interior_numbers_unverified"
    approach,issue=between_numbers(edges,neighbours,lower,upper,radius)
    if issue:
        return None,issue
    vertices,span=approach
    # The two verified numerals select the interior limb even when other
    # routes join this stroke. A real four-way contact still needs its own
    # locally distinct opposing direction before the selected arm can count.
    junctions=[point for point in vertices[1:-1] if len(neighbours[point])==4]
    if len(junctions)>1 or any(point in numbered for point in vertices[1:-1]):
        return None,"interior_branch_unverified"

    def edge_between(a,b):
        keys=[key for key in neighbours[a] if tuple(outward(edges[key],a)[-1])==b]
        return keys[0] if len(keys)==1 else None

    for a,c,b in zip(vertices,vertices[1:],vertices[2:]):
        if c in junctions:
            former,later=edge_between(c,a),edge_between(c,b)
            if former is None or later is None or not disambiguated_turn(edges,neighbours,c,former,later,radius):
                return None,"interior_crossing_unverified"
    before=edge_between(lower,vertices[1])
    after=edge_between(upper,vertices[-2])
    if before is None or after is None:
        return None,"interior_branch_unverified"
    bottom,issue=downhill_terminal(edges,neighbours,lower,before,radius)
    if issue:
        return None,issue
    stem,foot,crossings=bottom
    peers=numbered.get(foot,[])
    if len(peers)!=1 or not verified_number(peers[0]):
        return None,"shared_foot_number_unverified"
    observed=peers[0]
    partner=possible_feet.get(observed["label"])
    other=[(node,records[0]) for node,records in numbered.items() if node!=foot and len(records)==1 and
           records[0]["label"]==observed["label"] and verified_number(records[0]) and node[1]<lower[1]-radius]
    if (observed["label"]==mark["label"] or not observed["label"].isdigit() or len(other)!=1 or not partner or
            partner["sourceRowId"]==target["sourceRowId"] or partner["place"]!=target["place"] or
            cited_pages(partner["tableCitations"])!=cited_pages(target["tableCitations"])):
        return None,"shared_foot_roster_unverified"
    foot_centre=np.array([observed["x"],observed["y"]])*frame
    own_radius=observed["radiusPixels"]*radius/mark["radiusPixels"]
    if (foot[1]-lower[1]<2*radius or other[0][0] in vertices or
            any(np.linalg.norm(stem-node,axis=1).min()<.67*radius for node in numbered if node not in (foot,lower)) or
            np.linalg.norm(foot+origin-foot_centre)>.65*own_radius):
        return None,"shared_foot_direction_unverified"
    higher,issue=follow_limb(edges,neighbours,upper,upper_radius,True,incoming=after)
    if issue:
        return None,"upper_"+issue
    tail,ends=higher
    if tail[0,1]-tail[-1,1]<3*upper_radius or any(point in numbered for point in ends[1:]) or set(vertices[:-1]).intersection(ends):
        return None,"upper_bare_tip_unverified"
    own_edges={edge_between(a,b) for a,b in zip(ends,ends[1:])}
    grade=upper_word(tail,printing,frame,origin,upper_radius,expected,
                     [edge for key,edge in edges.items() if key not in own_edges])
    if not grade:
        return None,"upper_printing_unverified"
    endpoints=np.asarray([foot,tail[-1]])+origin
    if np.min(np.minimum(endpoints,frame-1-endpoints))<radius:
        return None,"clipped_endpoint"
    complete=np.vstack((stem[::-1],span[1:],tail[1:]))+origin
    if continues_behind(complete,mask,(*np.rint(foot_centre).astype(int),round(own_radius))):
        return None,"ink_continues_behind_shared_foot"
    points=(np.asarray(simplify_path(complete.tolist(),epsilon_pixels=.85))/frame).round(7).tolist()

    def position(p):
        return ((np.asarray(p)+origin)/frame).round(7).tolist()

    return {"points":points,"foot":points[0],"finish":points[-1],"photographedGrade":grade,
            "crossings":[position(point) for point in crossings],"interiorContacts":[position(point) for point in junctions],
            "sharedFoot":{**partner,"number":observed["label"],"numeral":observable_mark(observed),
                          "otherNumeral":observable_mark(other[0][1])}},None


def observable_mark(mark):
    return {k:v for k,v in mark.items() if k!="index"}


def observe(rgb, reading, roster, possible_feet=None):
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
            if (issue=="lower_number_is_not_a_foot" and len(possible_feet or {})>1 and
                    FONT.fullmatch(grade_key(roster[label]["grade"]))):
                result,issue=interior_path(graph,anchors,pair,numbered,frame,origin,mask,reading["printing"],
                                           roster[label]["grade"],possible_feet,roster[label])
            if issue:
                held[label] = issue
                continue
            order = sorted(marks,key=lambda mark:-mark["y"])
            recipe=INTERIOR_RECIPE if result.get("sharedFoot") else RECIPE
            proof = {**roster[label],**result,"recipe":recipe,"number":label,"numerals":order,"pixels":reading["pixels"],
                     "originalSha256":reading["originalSha256"]}
            candidates[label] = {"label":label,"colour":colour,"points":result["points"],"recipe":recipe,
                                 "originalSha256":reading["originalSha256"],"sourceAnchors":[[m["x"],m["y"]] for m in order],
                                 "repeatedBoulderProof":proof}
    return candidates,held


def independent_view(a, b):
    if a["originalSha256"]==b["originalSha256"]:
        return False
    foot_a,foot_b=a.get("sharedFoot"),b.get("sharedFoot")
    if foot_a or foot_b:
        if not (foot_a and foot_b and foot_identity(foot_a)==foot_identity(foot_b)
                and len(a["crossings"])==len(b["crossings"])):
            return False
    elif a["crossings"] and b["crossings"]:
        return False
    def anchor_spacing(view):
        foot,upper = view["numerals"]
        displacement = np.asarray([upper["x"]-foot["x"],upper["y"]-foot["y"]])*view["pixels"]
        return np.linalg.norm(displacement)/np.mean([foot["radiusPixels"],upper["radiusPixels"]])
    # Moving, rotating or uniformly resizing the same overlay preserves spacing in numeral radii.
    return bool(abs(anchor_spacing(a)-anchor_spacing(b))>2)

def cited_pages(citations):
    return sorted([c["language"],c["sourceUrl"],c["sourceSha256"]] for c in citations)


def foot_identity(foot):
    return [foot["number"],foot["sourceRowId"],foot["place"],cited_pages(foot["tableCitations"])]


def staged_shared_foot(proof, reading, ref, colour):
    """Rebind the saved paired proof to the original and the selected citation."""
    foot,peer=proof["sharedFoot"],proof["otherOriginal"]
    first,second=foot["numeral"],foot["otherNumeral"]
    originals={(item["slot"],item["originalSha256"]) for item in proof["galleryCoverage"] if item["visibility"]=="drawn"}
    frame=np.asarray(reading["pixels"])
    return (foot["number"].isdigit() and foot["number"]!=proof["number"] and
            foot["sourceRowId"]!=proof["sourceRowId"] and foot["place"]==proof["place"] and
            cited_pages(foot["tableCitations"])==cited_pages(proof["tableCitations"]) and
            cited_pages(foot["captionCitations"])==cited_pages(proof["captionCitations"]) and
            foot_identity(foot)==peer.get("sharedFootIdentity") and
            len(proof["crossings"])==len(peer["crossings"]) and
            {(ref["slot"],reading["originalSha256"]),(peer["slot"],peer["sha256"])}<=originals and
            first!=second and first["y"]>proof["numerals"][0]["y"]>second["y"] and
            all(m in reading["marks"] and verified_number(m) and m["label"]==foot["number"] and
                m["colour"]==colour for m in (first,second)) and
            np.linalg.norm((np.asarray(proof["foot"])-[first["x"],first["y"]])*frame)<=.65*first["radiusPixels"])


def source_scope(row, number):
    return row["sourceRowId"],row["place"],number,row["grade"],tuple(sorted(c["sourceSha256"] for c in row["tableCitations"]))


def absent_view(plate, label, scope):
    """Use the complete original paint census, never absence from a caption alone."""
    reading=plate["reading"]
    census=reading.get("visibleRoster") or {}
    marks=reading.get("marks",())
    digest=reading.get("originalSha256")
    image=plate.get("original") or {}
    if (census.get("recipe")!="numbered-paint-census-v1" or census.get("originalSha256")!=digest or
            not re.fullmatch(r"[0-9a-f]{64}",digest or "") or image.get("original")!=digest or
            not re.fullmatch(r"[0-9a-f]{64}",image.get("image") or "") or not marks or
            census.get("discCount")!=len(marks) or not all(verified_number(mark) for mark in marks) or
            set(census.get("labels",()))!={mark["label"] for mark in marks} or label in census["labels"] or
            not re.fullmatch(r"[0-9a-f]{64}",census.get("paintMaskSha256","")) or
            any(line["label"]==label for line in reading.get("lines",()))):
        return None
    return {"originalSha256":digest,"visibility":"absent","census":census,
            "receiverOriginalSha256":image["image"],"captionCitations":scope["captionCitations"]}


def gallery_coverage(views, slots, scopes, plates, label):
    if not slots or not slots<=plates.keys() or not all(p["repeatedBoulderProof"].get("sharedFoot") for _,p in views):
        return None
    seen={slot:line["repeatedBoulderProof"] for slot,line in views}
    if len(seen)!=len(views) or not seen.keys()<=slots:
        return None
    captions={plates[slot]["gallery"]["caption"] for slot in seen}
    slots=slots|{slot for slot,plate in plates.items() if plate["gallery"]["caption"] in captions}
    originals={proof["originalSha256"] for proof in seen.values()}
    if len(originals)!=len(views):
        return None
    coverage=[]
    for slot in sorted(slots):
        if slot not in scopes:
            return None
        if slot in seen:
            digest=seen[slot]["originalSha256"]
            original=plates[slot].get("original") or {}
            if not re.fullmatch(r"[0-9a-f]{64}",digest or "") or original.get("original")!=digest:
                return None
            coverage.append({"slot":slot,"originalSha256":digest,"visibility":"drawn"})
        else:
            witness=absent_view(plates[slot],label,scopes[slot])
            if not witness or witness["originalSha256"] in originals:
                return None
            originals.add(witness["originalSha256"])
            coverage.append({"slot":slot,**witness})
    return coverage


def recover_repeated_boulders(entries, plates, original_rgb):
    """Require a second original of the same publisher row before staging either appearance."""
    observations = defaultdict(list)
    updates = {}
    physical=published_boulders(entries,plates,supported=bool)
    scopes=defaultdict(dict)
    for slot,records in physical.items():
        for label,record in records.items():
            scopes[source_scope(record,label)][slot]=record
    declared=defaultdict(set)
    for entry in entries:
        if not entry["table"]:
            continue
        record=entry["table"][0].get("publisherRecord") or {}
        key=(record.get("sourceRowId"),normalized(entry["place"]),entry["label"],entry["table"][0]["fields"]["Grade"],
             tuple(sorted(t["citation"]["sourceSha256"] for t in entry["table"])))
        declared[key].update(ref["slot"] for ref in entry["legends"])
    for slot,by_label in sorted(physical.items()):
        records={label:record for label,record in by_label.items() if grade_supported(grade_key(record["grade"]).casefold())}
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
        candidates,issues = observe(original_rgb(slot),reading,selected,by_label)
        updates[slot] = (selected,issues,[])
        for label,line in candidates.items():
            proof = line["repeatedBoulderProof"]
            observations[source_scope(proof,label)].append((slot,line))
    for key,views in observations.items():
        label=key[2]
        proofs={slot:line["repeatedBoulderProof"] for slot,line in views}
        interior=any(proof.get("sharedFoot") for proof in proofs.values())
        coverage=gallery_coverage(views,declared[key],scopes[key],plates,label) if interior else None
        if interior and not coverage:
            for slot,_ in views:
                updates[slot][1][label]="gallery_scope_unverified"
            continue
        peers={slot:[(pos,other) for pos,other in proofs.items() if independent_view(proof,other)]
               for slot,proof in proofs.items()}
        first=next(iter(proofs.values()))
        if interior and (not all(peers.values()) or
                         any(foot_identity(p["sharedFoot"])!=foot_identity(first["sharedFoot"]) for p in proofs.values())):
            for slot in proofs:
                updates[slot][1][label]="independent_original_unverified"
            continue
        for slot,line in views:
            proof=proofs[slot]
            _,issues,accepted = updates[slot]
            if not peers[slot]:
                issues[line["label"]] = "independent_original_unverified"
                continue
            other,peer = min(peers[slot],key=lambda view:(bool(view[1]["crossings"]),view[0]))
            proof["otherOriginal"] = {"slot":other,"sha256":peer["originalSha256"],"crossings":peer["crossings"],
                                      "numberCentres":[[m["x"],m["y"]] for m in peer["numerals"]]}
            if interior:
                proof["otherOriginal"]["sharedFootIdentity"]=foot_identity(peer["sharedFoot"])
                proof["galleryCoverage"]=coverage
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
        interior_solved={line["label"] for line in accepted if line["recipe"]==INTERIOR_RECIPE}
        for field in ("held","sourceHolds"):
            reading[field] = [
                h for h in reading.get(field,[])
                if not (h.get("label") in records and h["code"].startswith("repeated_boulder_"))
                and not (h.get("label") in solved and h["code"] in
                         ("ambiguous_junction","numbered_span_disconnected_or_ambiguous"))
                and not (h.get("label") in interior_solved and h["code"] in
                         ("different_number_at_terminal","boulder_common_exit_number_anchor_unverified"))
            ]
            for label,issue in sorted(issues.items()):
                points = [[mark["x"],mark["y"]] for mark in sorted(marks[label],key=lambda m:-m["y"])]
                reading[field].append({"code":"repeated_boulder_"+issue,"label":label,
                                       "originalSha256":reading["originalSha256"],"point":points[0],
                                       "numberCentres":points[:3],"roster":records[label]})
    return sorted(updates)
