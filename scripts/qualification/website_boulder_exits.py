"""Verify two independently numbered boulder limbs that share a single uphill exit."""
from collections import Counter, defaultdict
import re

import cv2
import numpy as np

from climbing_ingest_worker.numbered_topo import GRAPH_LIMITS, disc_ink, outward, stroke_network
from climbing_ingest_worker.topo_extraction import simplify_path
from numbered_web_photo import verified_number
from rockingest_engine.web_sector_reading import caption_rows, normalized
from website_printed_grades import grade_key
from website_repeated_pitches import direction, stroke_words


RECIPE = "numbered-boulder-common-exit-v1"
FONT = re.compile(r"[1-9][abc][+-]?", re.I)
MAX_MARKS = 64
MAX_COMPONENT_PIXELS = 120_000


def published_boulders(entries, plates, *, supported=FONT.fullmatch):
    """Bind the matching table row and each language's caption in this exact placement."""
    by_slot = defaultdict(lambda: defaultdict(list))
    for entry in entries:
        rows = entry["table"]
        if len(rows)<2 or entry.get("identityHold"):
            continue
        label = entry["label"]
        name = normalized(entry.get("name") or "")
        place = normalized(entry["place"])
        grade = rows[0]["fields"]["Grade"]
        key = grade_key(grade).casefold()
        if not supported(key) or not re.fullmatch(r"\d+(?:\.\d+)?",label):
            continue
        if any(row["fields"].get("#")!=label or normalized(row["fields"].get("Sub Sector",""))!=place or
               normalized(row["fields"].get("Route Name",""))!=name or row["fields"]["Type"].strip().casefold()!="boulder"
               or grade_key(row["fields"]["Grade"]).casefold()!=key for row in rows):
            continue

        def page(cite):
            return cite["language"],cite["sourceUrl"],cite["sourceSha256"]

        tables = [row["citation"] for row in rows]
        scope = {page(c) for c in tables}
        row_ids = {row.get("publisherRecord",{}).get("sourceRowId") for row in rows}
        if (len(scope)!=len(tables) or len({p[0] for p in scope})!=len(scope) or
                len({p[2] for p in scope})!=len(scope) or len(row_ids)!=1 or None in row_ids):
            continue
        refs = defaultdict(list)
        for ref in entry["legends"]:
            refs[ref["slot"]].append(ref)
        for slot, related in refs.items():
            if slot not in plates or plates[slot].get("renumbered"):
                continue
            gallery = plates[slot]["gallery"]
            if (len(related)!=len(scope) or {page(ref["citation"]) for ref in related}!=scope or
                    any(ref.get("embeddedKey") or ref["label"]!=label or ref["slug"]!=gallery["slug"] or
                        normalized(ref.get("name") or "")!=name or grade_key(ref["grade"]).casefold()!=key for ref in related)):
                continue
            words = [r for r in caption_rows(gallery["caption"]) if r["label"]==label]
            if (len(words)==1 and normalized(words[0]["name"] or "")==name and
                    grade_key(words[0]["grade"]).casefold()==key):
                by_slot[slot][label].append({"place":place,"sourceRowId":next(iter(row_ids)),"grade":grade,
                                             "tableCitations":tables,"captionCitations":[r["citation"] for r in related]})
    return {slot:{label:rows[0] for label,rows in members.items() if len(rows)==1}
            for slot,members in by_slot.items()}


def follow_limb(edges, neighbours, node, radius, uphill, *, incoming=None):
    """Walk one unique direction; a downhill arm never supplies the uphill continuation."""
    sign = -1 if uphill else 1
    points = [node]
    visited = {node}
    vertices = [node]
    previous = incoming
    while True:
        arms = neighbours[node]
        if len(arms)>=4:
            return None,"crossing"
        choices = []
        level = False
        for key in arms:
            if key==previous:
                continue
            part = np.asarray(outward(edges[key],node))
            advance = sign*(part[:,1]-node[1])
            if advance[-1]>.22*radius and advance.min()>=-.58*radius and advance.max()<=advance[-1]+.58*radius:
                choices.append((key,part))
            elif abs(advance[-1])<=.22*radius and np.linalg.norm(part[-1]-node)>radius:
                level = True
        if level:
            return None,"level_branch"
        if len(choices)!=1:
            if not choices and len(arms)==1 and previous is not None:
                return (np.asarray(points),vertices),None
            return None,"competing_exits" if len(choices)>1 else "disconnected_or_level"
        previous,part = choices[0]
        node = tuple(part[-1])
        if node in visited:
            return None,"cycle"
        visited.add(node)
        vertices.append(node)
        points.extend(part[1:])


def common_suffix(a, b, neighbours, radius):
    """The two ascending limbs must join at a real Y and retain the same upper ink."""
    shared = []
    for A,B in zip(reversed(a),reversed(b)):
        if A!=B:
            break
        shared.append(A)
    if len(shared)<2 or len(shared)>=min(len(a),len(b)):
        return None
    join = shared[-1]
    if len(neighbours[join])!=3 or join[1]-shared[0][1]<4*radius:
        return None
    if min(a[0][1],b[0][1])-join[1]<2*radius:
        return None
    return join


def foreign_numbers(path, vertices, own, numbered, neighbours, radius):
    """A numeral can overprint through ink, but cannot select a branch for another route."""
    crossed = []
    for node in vertices:
        if node not in numbered or node==own:
            continue
        if len(neighbours[node])!=2 or len(numbered[node])!=1 or not verified_number(numbered[node][0]):
            return None
        gaps = np.linalg.norm(path-node,axis=1)
        at = int(gaps.argmin())
        before = np.flatnonzero(gaps[:at]>=1.3*radius)
        after = np.flatnonzero(gaps[at:]>=1.3*radius)
        if not len(before) or not len(after) or np.dot(
                direction(path[before[-1]],path[at]),direction(path[at],path[at+after[0]]))<.8:
            return None
        crossed.append(numbered[node][0])
    return crossed


def clearance(word, path, frame, origin):
    low,high = np.array(word["box"]).reshape(2,2)*frame-origin
    return np.linalg.norm(np.maximum(0,np.maximum(low-path,path-high)),axis=1).min()


def evidence_on_component(rgb, frame, origin, component, discs, roster, printing):
    """Return local ink proof and precise failures for eligible discs on this component."""
    words = [(word,np.array(word["box"]).reshape(2,2)*frame-origin) for word in printing]
    edges, neighbours, anchors = stroke_network(component,discs)
    numbered = defaultdict(list)
    for _,_,mark in discs:
        if mark["index"] in anchors:
            numbered[anchors[mark["index"]]].append(mark)

    described, held = defaultdict(list), {}
    for _,radius,mark in discs:
        label = mark["label"]
        if label not in roster:
            continue
        node = anchors.get(mark["index"])
        if node is None or len(numbered[node])!=1:
            held[label] = "number_anchor_unverified"
            continue
        lower, reason = follow_limb(edges,neighbours,node,radius,False)
        if reason:
            held[label] = "foot_"+reason
            continue
        foot, low = lower
        if foot[-1,1]-node[1]<2*radius or any(p in numbered for p in low[1:]):
            held[label] = "independent_foot_unverified"
            continue
        [word] = stroke_words(rgb,[foot],words,radius)
        if not word or grade_key(word["grade"]).casefold()!=grade_key(roster[label]["grade"]).casefold():
            held[label] = "foot_grade_unverified"
            continue
        higher, reason = follow_limb(edges,neighbours,node,radius,True)
        if reason:
            held[label] = "upper_"+reason
            continue
        upper, high = higher
        crossed = foreign_numbers(upper,high,node,numbered,neighbours,radius)
        if crossed is None:
            held[label] = "foreign_number_or_crossing"
            continue
        tips = np.array([foot[-1],upper[-1]])+origin
        if np.min(np.minimum(tips,frame-1-tips))<radius:
            held[label] = "clipped_endpoint"
            continue
        described[(roster[label]["place"],high[-1])].append((label,mark,radius,word,foot[::-1],upper,high,crossed))
    return described, held, neighbours


def numbered_ink(rgb, reading):
    h,w = rgb.shape[:2]
    scale = min(1.,1400/max(w,h))
    frame = np.array([round(w*scale),round(h*scale)])
    if np.prod(frame)>2_000_000 or len(reading["marks"])>MAX_MARKS:
        return None
    small = cv2.resize(rgb,tuple(frame),interpolation=cv2.INTER_AREA)
    discs = defaultdict(list)
    for i,mark in enumerate(reading["marks"]):
        x,y = np.rint(np.array([mark["x"],mark["y"]])*frame).astype(int)
        r = round(mark["radiusPixels"]*scale)
        if 3<=r<=36 and r<=x<frame[0]-r and r<=y<frame[1]-r:
            discs[mark["colour"]].append(((x,y),r,{**mark,"index":i}))
    return small,frame,discs


def read_common_exits(rgb, reading, roster):
    lattice = numbered_ink(rgb,reading)
    if lattice is None:
        return [],{label:"observation_limit" for label in roster}
    small,frame,discs = lattice
    counts = Counter(mark["label"] for mark in reading["marks"])
    verified = {mark["label"] for mark in reading["marks"] if verified_number(mark)}
    held = {label:"number_anchor_unverified" for label in roster if counts[label] and (
        counts[label]!=1 or label not in verified)}
    roster = {label:proof for label,proof in roster.items() if counts[label]==1 and label in verified}
    admitted = []
    for members in discs.values():
        if len({m["label"] for _,_,m in members if m["label"] in roster})<2:
            continue
        mask = disc_ink(small,members)
        _,ids,stats,_ = cv2.connectedComponentsWithStats(mask)
        groups = defaultdict(list)
        for (x,y),r,mark in members:
            groups[int(ids[y,x])].append(((x,y),r,mark))
        for cc,group in groups.items():
            labels = {mark["label"] for _,_,mark in group if mark["label"] in roster}
            if not labels:
                continue
            if not cc or len(labels)<2:
                held.update(dict.fromkeys(labels,"separate_or_disconnected_ink"))
                continue
            x,y,bw,bh,area = map(int,stats[cc])
            if area>MAX_COMPONENT_PIXELS:
                held.update(dict.fromkeys(labels,"observation_limit"))
                continue
            # Keep full-frame coordinates for independent grade boxes, while
            # thinning only the bounded component.
            origin = np.array([x,y])
            local = [((a-x,b-y),r,mark) for (a,b),r,mark in group]
            try:
                traced,issues,neighbours = evidence_on_component(
                    rgb,frame,origin,ids[y:y+bh,x:x+bw]==cc,local,roster,reading["printing"])
            except ValueError as exc:
                if str(exc) not in GRAPH_LIMITS:
                    raise
                held.update(dict.fromkeys(labels,"observation_limit"))
                continue
            held.update(issues)
            for paths in traced.values():
                if len(paths)!=2:
                    held.update(dict.fromkeys((p[0] for p in paths),"common_end_unverified" if len(paths)==1 else "competing_members"))
                    continue
                (a,ma,ra,ga,fa,ua,va,ca),(b,mb,rb,gb,fb,ub,vb,cb) = paths
                radius = max(ra,rb)
                join = common_suffix(va,vb,neighbours,radius)
                if (not join or ga["box"]==gb["box"] or roster[a]["sourceRowId"]==roster[b]["sourceRowId"] or
                        min(clearance(ga,fb,frame,origin),clearance(gb,fa,frame,origin))<radius):
                    held.update(dict.fromkeys((a,b),"distinct_limbs_unverified"))
                    continue

                def split(upper, point):
                    at = int(np.linalg.norm(upper-point,axis=1).argmin())
                    return upper[:at+1],upper[at:]

                def coordinates(points):
                    return ((np.asarray(simplify_path(points.tolist(),epsilon_pixels=.85))+origin)/frame).round(7).tolist()

                # The junction itself is a cluster of pixels. Measure the
                # unambiguous common stem just beyond that cluster.
                _, tail = split(ua,join)
                start = tail[np.flatnonzero(np.linalg.norm(tail-join,axis=1)>=.6*radius)[0]]
                _, tail = split(ua,start)
                shared = coordinates(tail)
                for label,mark,word,foot,upper,crossing,peer in (
                        (a,ma,ga,fa,ua,ca,b),(b,mb,gb,fb,ub,cb,a)):
                    approach,_ = split(upper,start)
                    own = coordinates(np.vstack((foot,approach[1:])))
                    proof = {**roster[label],"recipe":RECIPE,"originalSha256":reading["originalSha256"],"number":label,
                             "ownPoints":own,"sharedPoints":shared,"photographedGrade":word,"peerNumber":peer,
                             "junction":((np.asarray(join)+origin)/frame).round(7).tolist(),
                             "passThroughNumbers":[m["label"] for m in crossing]}
                    admitted.append({"label":label,"colour":mark["colour"],"points":own+shared[1:],
                                     "recipe":RECIPE,"originalSha256":reading["originalSha256"],
                                     "sourceAnchors":[[mark["x"],mark["y"]]],"commonExitProof":proof})
    return admitted,held


def recover_common_exits(entries, plates, original_rgb):
    """Keep earlier claims and attach the new proof to each evidenced appearance."""
    bounds = published_boulders(entries,plates)
    updated = []
    for slot,records in sorted(bounds.items()):
        reading = plates[slot]["reading"]
        if not reading.get("marks") or not reading.get("printing") or reading.get("panorama"):
            continue
        existing = {line["label"] for line in reading["lines"]}
        counts = Counter(mark["label"] for mark in reading["marks"])
        visible = {mark["label"] for mark in reading["marks"] if counts[mark["label"]]==1 and verified_number(mark)}
        if len((set(records)-existing)&visible)<2:
            continue
        candidates,issues = read_common_exits(original_rgb(slot),reading,{
            number:record for number,record in records.items() if number not in existing})
        from website_printed_grades import paired_annotations
        grades = dict(reading["locatedGrades"] if "locatedGrades" in reading else paired_annotations(reading))
        conflicts = {c["label"] for c in candidates if c["label"] in grades and grade_key(
            grades[c["label"]]["grade"]).casefold()!=grade_key(c["commonExitProof"]["photographedGrade"]["grade"]).casefold()}
        admitted = []
        for line in candidates:
            proof = line["commonExitProof"]
            if line["label"] in conflicts or proof["peerNumber"] in conflicts:
                issues[line["label"]] = "foot_grade_conflict"
                continue
            grades.setdefault(line["label"],proof["photographedGrade"])
            admitted.append(line)
        solved = {line["label"] for line in admitted}
        reading["lines"].extend(admitted)
        if admitted:
            reading["locatedGrades"] = grades
        marks = {m["label"]:m for m in reading["marks"] if verified_number(m)}
        holds = [{"code":"boulder_common_exit_"+reason,"label":label,"originalSha256":reading["originalSha256"],
                  "point":[marks[label]["x"],marks[label]["y"]],"roster":records[label]}
                 for label,reason in sorted(issues.items()) if label in marks and label not in solved]
        for field in ("held","sourceHolds"):
            reading[field] = [h for h in reading.get(field,[]) if
                              h.get("label") not in solved or h["code"]!="ambiguous_junction"]+holds
        if admitted or holds:
            updated.append(slot)
    return updated
