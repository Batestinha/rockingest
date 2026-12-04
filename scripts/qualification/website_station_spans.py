"""Verify a numbered, graded ink span bounded by two stations on one original."""
from collections import defaultdict

import cv2
import numpy as np

from numbered_web_photo import verified_number
from website_panorama import GRADE, source_ink
from website_pitch_topo import ink_graph, segment_options, simplified
from website_printed_grades import grade_key
from website_repeated_pitches import arc, at_arc, clean_ascent, direct_leg, direction, grade_recheck, stroke_words


RECIPE = "numbered-station-span-v1"
MAX_SPANS = 12
MAX_RINGS_PER_SIDE = 8


def through_directions(lower,upper,radius):
    """Look outside the disc to distinguish through ink from a switch at the numeral."""
    rays = [direction(leg[0],at_arc(leg,arc(leg),2.6*radius)) for leg in (lower,upper)]
    return np.dot(*rays)<=-.72


def span_paths(net, label, height, other_numbers):
    nodes,starts = net[:2]
    [number] = starts[label]
    radius = nodes[number][2]

    def clear(path,descending):
        return clean_ascent(path[::-1] if descending else path,radius) and not any(
            np.linalg.norm(path-centre,axis=1).min()<.65*r for centre,r in other_numbers)

    return tuple([(station,path) for station,path in segment_options(net,number,height,descending=descending)
                  if clear(path,descending)] for descending in (True,False))


def read_span(rgb, reading, numeral, other_marks, legend_grade, original_sha):
    colour = numeral["colour"]
    pigments = reading["panorama"]["pigments"]
    size = np.array(rgb.shape[1::-1])
    radius = float(numeral["radiusPixels"])
    evidence = {"number":numeral["label"],"numeral":numeral,"originalSha256":original_sha,
                "captionGrade":legend_grade,"recipe":RECIPE}
    if not 6<=radius<=90 or colour not in pigments:
        return None,"station_span_pigment_unverified",evidence
    centre = np.array([numeral["x"],numeral["y"]])*size
    reach = np.array([12,15])*radius
    lo = np.maximum(0,np.rint(centre-reach).astype(int))
    hi = np.minimum(size,np.rint(centre+reach).astype(int))
    span = hi-lo
    if np.min(span)<40 or np.prod(span)>7_000_000:
        return None,"station_span_frame_unverified",evidence
    frame = np.rint(span*min(1.,10/radius)).astype(int)
    frame[1] = round(span[1]*frame[0]/span[0])
    if np.min(frame)<40:
        return None,"station_span_frame_unverified",evidence
    scale = frame/span
    tile = rgb[lo[1]:hi[1],lo[0]:hi[0]]
    plate = cv2.resize(tile,tuple(frame),interpolation=cv2.INTER_AREA)
    evidence["sourcePixelBox"] = [*lo.tolist(),*hi.tolist()]

    def local(points):
        return (np.asarray(points)*size-lo)*scale

    def original(point):
        return ((point/scale+lo)/size).round(7).tolist()

    discs, foreign = [], []
    for mark in [numeral,*other_marks]:
        point = np.rint(local([mark["x"],mark["y"]])).astype(int)
        r = max(2,round(mark["radiusPixels"]*scale.mean()))
        if not ((point>=r).all() and (point<frame-r).all()):
            continue
        if mark["colour"]==colour:
            discs.append((*point,r,mark["label"]))
        if mark is not numeral:
            foreign.append((point,r))
    words = [(word,local(np.array(word["box"]).reshape(2,2))) for word in reading.get("printing",())]
    words = [(word,box) for word,box in words if (box>=0).all() and (box<frame).all()]
    printing = [{"box":(box/frame).reshape(-1).tolist()} for _,box in words]
    graded = [(word,box) for word,box in words if word.get("recognized") and GRADE.fullmatch(word["text"])]
    ink = source_ink(tile,{colour:pigments[colour]},radius,int(frame[0]))!=0
    others = {key:value for key,value in pigments.items() if key!=colour}
    overprint = source_ink(tile,others,radius,int(frame[0]))!=0 if others else None
    # A slash inside a station is sometimes read as a single Roman glyph.
    # Multi-glyph grade words can exclude apparent rings in the lettering.
    net = ink_graph(plate,colour,discs,printing=printing,observed_ink=ink,observed_overprint=overprint,
                    grade_boxes=[box for word,box in graded if len(grade_key(word["text"]))>1])
    label = numeral["label"]
    if net is None or len(net[1].get(label,()))!=1:
        return None,"station_span_bounding_rings_unverified",evidence
    nodes, starts = net[:2]
    [number] = starts[label]
    local_radius = nodes[number][2]
    lower,upper = span_paths(net,label,frame[1],foreign)

    def ring(station):
        x,y,r = nodes[station]
        return {"point":original(np.array([x,y])),"radiusPixels":round(float(r/scale.mean()),2)}

    evidence["candidateStations"] = {"lower":[ring(station) for station,_ in lower[:MAX_RINGS_PER_SIDE]],
                                     "upper":[ring(station) for station,_ in upper[:MAX_RINGS_PER_SIDE]]}
    if not lower or not upper:
        side = "lower" if not lower else "upper"
        return None,f"station_span_{side}_ring_unverified",evidence
    if max(len(lower),len(upper))>MAX_RINGS_PER_SIDE:
        return None,"station_span_station_choices_ambiguous",evidence

    possible = [(start,end,np.vstack((bottom[::-1],top[1:]))) for start,bottom in lower for end,top in upper
                if through_directions(bottom,top,local_radius)]
    if not possible:
        return None,"station_span_ink_through_numeral_unverified",evidence
    expected = grade_key(legend_grade).casefold()

    def matches(recheck=None):
        candidates = []
        for start,end,path in possible:
            [word] = stroke_words(rgb,[path],graded,local_radius,recheck=recheck)
            if word and grade_key(word["grade"]).casefold()==expected:
                candidates.append((start,end,path,word))
        return candidates

    candidates = matches() or matches(grade_recheck(rgb,words))
    if not candidates:
        return None,"station_span_printed_grade_unbound",evidence
    if len(candidates)!=1:
        return None,"station_span_station_choices_ambiguous",evidence
    [(start,end,path,word)] = candidates
    for a,b in ((start,number),(number,end)):
        leg,ambiguous = direct_leg(net,a,b,minimum_check_span=4)
        if leg is None or ambiguous:
            return None,"station_span_ink_path_ambiguous" if ambiguous else "station_span_ink_disconnected",evidence

    points = [original(point) for point in np.rint(np.asarray(simplified(path,frame))*frame)]
    evidence.update(stations=[ring(start),ring(end)],photographedGrade=word)
    return {"label":label,"colour":colour,"points":points,"recipe":RECIPE,
            "originalSha256":original_sha,"sourceAnchors":[[numeral["x"],numeral["y"]]],
            "stationSpanProof":evidence},None,{}


def observe_station_spans(rgb, reading, legend, original_sha):
    """Extend direct swatch observations only when the publisher prints one exact grade."""
    roster, by_number = defaultdict(list), defaultdict(list)
    for row in legend:
        roster[row["label"]].append(row)
    for mark in reading.get("swatchNumerals",()):
        if mark.get("originalSha256")==original_sha:
            by_number[mark["label"]].append(mark)
    legacy = [mark for mark in reading["marks"] if verified_number(mark)]
    all_marks = [*legacy,*(mark for group in by_number.values() for mark in group)]
    solved = {line["label"] for line in reading["lines"]}
    measured,holds = [],[]
    attempted = 0
    for label, marks in sorted(by_number.items()):
        rows = roster[label]
        if label in solved or len(rows)!=1 or not rows[0].get("name") or not GRADE.fullmatch(rows[0]["grade"]):
            continue
        expected = {key:rows[0][key] for key in ("label","name","grade")}
        if any(mark["legend"]!=expected for mark in marks):
            continue
        attempted += 1
        mark = marks[0]
        if attempted>MAX_SPANS:
            line,issue,evidence = None,"station_span_observation_limit",{}
        elif len(marks)!=1 or any(other["label"]==label for other in legacy):
            line,issue,evidence = None,"station_span_numeral_ambiguous",{"numerals":marks[:4]}
        else:
            line,issue,evidence = read_span(rgb,reading,mark,[m for m in all_marks if m is not mark],
                                            expected["grade"],original_sha)
        if line:
            measured.append(line)
        else:
            holds.append({"code":issue,"label":label,"point":[mark["x"],mark["y"]],"originalSha256":original_sha,**evidence})
    return {"lines":measured,"holds":holds}


def admit_station_spans(reading, eligible):
    """Keep earlier verified paths and use the measured spans for remaining numbers."""
    candidates = reading.pop("stationSpanCandidates",None)
    if not candidates or not any(candidates.values()):
        return False
    solved = {line["label"] for line in reading["lines"]}
    allowed = eligible-solved
    lines = [line for line in candidates["lines"] if line["label"] in allowed]
    holds = [hold for hold in candidates["holds"] if hold["label"] in allowed]
    replaced = {item["label"] for item in [*lines,*holds]}
    reading["lines"].extend(lines)
    reading["held"] = [h for h in reading["held"]
                       if h.get("label") not in replaced or h["code"]!="panorama_swatch_trace_unverified"] + holds
    if "sourceHolds" in reading:
        admitted = {line["label"] for line in lines}
        reading["sourceHolds"] = [h for h in reading["sourceHolds"] if not (
            h.get("label") in replaced and h["code"]=="panorama_swatch_trace_unverified" or
            h.get("label") in admitted and h["code"].startswith("graded_join_") or
            h.get("label") not in allowed and h["code"].startswith("station_span_"))]
    return True


def register_station_spans(entries, plates):
    """Admit each original independently after the bilingual table and captions agree."""
    from website_graded_joins import ROPED_TYPES, roster_entries

    sources = roster_entries(entries)
    updated = []
    for slot,plate in plates.items():
        eligible = {number for number,(grade,kind,_) in sources.get(slot,{}).items()
                    if kind in ROPED_TYPES and GRADE.fullmatch(grade)}
        if admit_station_spans(plate["reading"],set() if plate.get("renumbered") else eligible):
            updated.append(slot)
    return updated
