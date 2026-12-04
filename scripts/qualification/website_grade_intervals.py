"""Read a numbered photograph's graded intervals without assigning catalogue pitches."""
from collections import defaultdict
from itertools import product

import cv2
import numpy as np

from numbered_web_photo import verified_number
from rockingest_engine.web_sector_reading import caption_rows, normalized
from website_panorama import GRADE, source_ink
from website_pitch_topo import ink_graph, pitch_grades, segment_options, simplified
from website_printed_grades import grade_key
from website_repeated_pitches import direct_leg, grade_recheck, stroke_words
from website_station_spans import through_directions


RECIPE = "numbered-photographic-grade-intervals-v1"
MAX_READINGS = 8
MAX_INTERVALS = 5
MAX_OPTIONS = 64
MAX_STATIONS_PER_SIDE = 8


def catalogue_grades(text):
    grades = pitch_grades(text)
    if 2 <= len(grades) < MAX_INTERVALS and all(GRADE.fullmatch(grade) for grade in grades):
        return grades
    return []


def grade_alignment(observed, catalogue):
    """Only one ordered insertion is supported. A repeated grade can make its position unknowable."""
    seen = [grade_key(g).casefold() for g in observed]
    listed = [grade_key(g).casefold() for g in catalogue]
    if len(seen) != len(listed)+1:
        return None
    matches = [i for i in range(len(seen)) if seen[:i]+seen[i+1:]==listed]
    return matches[0]+1 if len(matches)==1 else None


def station_options(rgb, net, number, height, words, foreign, recheck=None):
    nodes = net[0]
    radius = nodes[number][2]
    stations = [[station for station,_ in segment_options(net,number,height,descending=descending)]
                for descending in (True,False)]
    if max(map(len,stations))>MAX_STATIONS_PER_SIDE:
        return None
    sides = []
    for descending,nearby in zip((True,False),stations,strict=True):
        admitted = []
        for station in nearby:
            a,b = (station,number) if descending else (number,station)
            path,_ = direct_leg(net,a,b,check_ambiguity=False)
            if path is not None and not any(np.linalg.norm(path-centre,axis=1).min()<.65*r for centre,r in foreign):
                admitted.append((station,path[::-1] if descending else path))
        sides.append(admitted)
    lower,upper = sides
    result = []
    for (start,bottom),(finish,top) in product(lower,upper):
        if not through_directions(bottom,top,radius):
            continue
        path = np.vstack((bottom[::-1],top[1:]))
        [word] = stroke_words(rgb,[path],words,radius,recheck=recheck)
        if word:
            result.append((start,finish,path,word))
    return result


def sequence(options, catalogue):
    """Join adjacent intervals at the same measured station before comparing the words."""
    runs = [[]]
    for choices in options:
        joined = []
        for path,interval in product(runs,choices):
            if not path or path[-1][1]==interval[0]:
                joined.append([*path,interval])
                if len(joined)>MAX_OPTIONS:
                    return None,"grade_intervals_station_sequence_ambiguous"
        runs = joined
    if not runs:
        return None,"grade_intervals_station_sequence_disconnected"
    matched = [(run,unlisted) for run in runs
               if len({tuple(v[3]["box"]) for v in run})==len(run) and
               (unlisted:=grade_alignment([v[3]["grade"] for v in run],catalogue)) is not None]
    if len(matched)!=1:
        return None,("grade_intervals_station_sequence_ambiguous" if matched else "grade_intervals_catalogue_alignment_unverified")
    return matched[0],None


def read_intervals(rgb, reading, marks, numerals, catalogue, original_sha):
    label, colour = numerals[0]["label"],numerals[0]["colour"]
    pigments = reading["panorama"]["pigments"]
    size = np.array(rgb.shape[1::-1])
    radius = float(np.median([mark["radiusPixels"] for mark in numerals]))
    proof = {"recipe":RECIPE,"originalSha256":original_sha,"number":label,
             "numerals":numerals,"catalogueGrades":catalogue}
    if not 6<=radius<=90 or colour not in pigments:
        return None,"grade_intervals_pigment_unverified",proof
    anchors = np.array([[m["x"],m["y"]] for m in numerals])*size
    reach = np.array([14,18])*radius
    lo = np.maximum(0,np.rint(anchors.min(0)-reach).astype(int))
    hi = np.minimum(size,np.rint(anchors.max(0)+reach).astype(int))
    span = hi-lo
    frame = np.rint(span*min(1.,10/radius)).astype(int)
    if np.min(frame)<40 or np.prod(span)>7_000_000 or np.prod(frame)>900_000:
        return None,"grade_intervals_frame_unverified",proof
    frame[1] = round(span[1]*frame[0]/span[0])
    scale = frame/span
    tile = rgb[lo[1]:hi[1],lo[0]:hi[0]]
    plate = cv2.resize(tile,tuple(frame),interpolation=cv2.INTER_AREA)
    proof["sourcePixelBox"] = [*lo.tolist(),*hi.tolist()]

    def local(points):
        return (np.asarray(points)*size-lo)*scale

    def original(point):
        return ((point/scale+lo)/size).round(7).tolist()

    discs, foreign = [], []
    for mark in marks:
        point = np.rint(local([mark["x"],mark["y"]])).astype(int)
        r = max(2,round(mark["radiusPixels"]*scale.mean()))
        if (point>=r).all() and (point<frame-r).all():
            if mark["colour"]==colour:
                discs.append((*point,r,mark["label"]))
            if mark not in numerals:
                foreign.append((point,r))
    words = [(word,local(np.array(word["box"]).reshape(2,2))) for word in reading.get("printing",())]
    words = [(word,box) for word,box in words if (box>=0).all() and (box<frame).all()]
    printing = [{"box":(box/frame).reshape(-1).tolist()} for _,box in words]
    ink = source_ink(tile,{colour:pigments[colour]},radius,int(frame[0]))!=0
    other = {key:value for key,value in pigments.items() if key!=colour}
    overprint = source_ink(tile,other,radius,int(frame[0]))!=0 if other else None
    net = ink_graph(plate,colour,discs,printing=printing,observed_ink=ink,observed_overprint=overprint,
                    grade_boxes=[box for word,box in words if word.get("recognized") and len(grade_key(word["text"]))>1
                                 and GRADE.fullmatch(word["text"])])
    if not net or len(net[1].get(label,()))!=len(numerals):
        return None,"grade_intervals_stations_unverified",proof
    nodes, starts = net[:2]
    ordered = sorted(starts[label],key=lambda index:-nodes[index][1])
    choices = [station_options(rgb,net,number,frame[1],words,foreign) for number in ordered]
    if any(option is None for option in choices):
        return None,"grade_intervals_station_sequence_ambiguous",proof
    if not all(choices):
        recheck = grade_recheck(rgb,words)
        choices = [option or station_options(rgb,net,number,frame[1],words,foreign,recheck)
                   for number,option in zip(ordered,choices,strict=True)]
    if not all(choices):
        return None,"grade_intervals_station_or_grade_unverified",{
            **proof,"unverifiedIntervalOrdinals":[i for i,options in enumerate(choices,1) if not options]}
    matched,issue = sequence(choices,catalogue)
    if issue:
        return None,issue,proof
    run,unlisted = matched
    intervals = []
    for number,(start,finish,path,word) in zip(ordered,run,strict=True):
        for a,b in ((start,number),(number,finish)):
            leg,ambiguous = direct_leg(net,a,b,minimum_check_span=4)
            if leg is None or ambiguous:
                return None,("grade_intervals_ink_ambiguous" if ambiguous else "grade_intervals_ink_disconnected"),proof
        intervals.append({"points":[original(point) for point in np.rint(np.asarray(simplified(path,frame))*frame)],
                          "photographedGrade":word})
    points = stitch(intervals)
    proof.update(intervals=intervals,unlistedIntervalOrdinal=unlisted)
    return {"label":label,"colour":colour,"points":points,"recipe":RECIPE,"originalSha256":original_sha,
            "sourceAnchors":[[mark["x"],mark["y"]] for mark in numerals],"gradeIntervalProof":proof},None,{}


def stitch(intervals):
    return intervals[0]["points"]+[p for interval in intervals[1:] for p in interval["points"][1:]]


def observe_intervals(rgb, reading, legend, original_sha):
    """Record evidence on one original; only the publisher's paired views can admit the parent line."""
    roster, by_number = defaultdict(list), defaultdict(list)
    for row in legend:
        roster[row["label"]].append(row)
    marks = [m for m in reading["marks"] if verified_number(m)]
    marks.extend(m for m in reading.get("swatchNumerals",()) if m.get("originalSha256")==original_sha)
    for mark in marks:
        by_number[mark["label"]].append(mark)
    existing = {line["label"] for line in reading["lines"]}
    candidates, holds, examined = [], [], 0
    for label, rows in sorted(roster.items()):
        if len(rows)!=1 or not rows[0].get("name") or label in existing:
            continue
        listed = catalogue_grades(rows[0]["grade"])
        numerals = sorted(by_number[label],key=lambda m:-m["y"])
        if not listed or len(numerals)<=len(listed):
            continue
        examined += 1
        evidence = {"number":label,"originalSha256":original_sha,"numerals":numerals[:MAX_INTERVALS]}
        if examined>MAX_READINGS:
            line,issue = None,"grade_intervals_observation_limit"
        elif len(numerals)!=len(listed)+1 or len({m["colour"] for m in numerals})!=1:
            line,issue = None,"grade_intervals_numeral_order_unverified"
        else:
            line,issue,evidence = read_intervals(rgb,reading,marks,numerals,listed,original_sha)
        if line:
            candidates.append(line)
        else:
            holds.append({"label":label,"code":issue,"point":[numerals[0]["x"],numerals[0]["y"]],**evidence})
    return {"lines":candidates,"holds":holds}


def published_views(entry, plates):
    """Bind the same number, name and ordered key to the original in every table language."""
    tables = entry["table"]
    if len(tables)<2 or not entry.get("name"):
        return {}
    listed = catalogue_grades(tables[0]["fields"]["Grade"])
    name = normalized(entry["name"])
    if not listed or any(catalogue_grades(t["fields"]["Grade"])!=listed or
                         t["fields"]["Type"].strip().casefold()!="multipitch" or
                         t["fields"].get("#")!=entry["label"] or
                         normalized(t["fields"].get("Route Name") or "")!=name for t in tables):
        return {}
    def page(item):
        c = item["citation"]
        return c["language"],c["sourceUrl"],c["sourceSha256"]

    scope = {page(t) for t in tables}
    if (len(scope)!=len(tables) or len({p[0] for p in scope})!=len(scope) or
            len({p[1] for p in scope})!=len(scope) or len({p[2] for p in scope})!=len(scope)):
        return {}
    refs = defaultdict(list)
    for ref in entry["legends"]:
        refs[ref["slot"]].append(ref)
    bound = {}
    for slot, related in refs.items():
        if slot not in plates or plates[slot].get("renumbered"):
            continue
        gallery = plates[slot]["gallery"]
        if (len(related)!=len(scope) or {page(ref) for ref in related}!=scope or
                any(ref.get("embeddedKey") or ref["label"]!=entry["label"] or ref["slug"]!=gallery["slug"] or
                    normalized(ref.get("name") or "")!=name or
                    catalogue_grades(ref["grade"])!=listed for ref in related)):
            continue
        caption = [row for row in caption_rows(gallery["caption"]) if row["label"]==entry["label"]]
        if (len(caption)==1 and normalized(caption[0]["name"] or "")==name
                and catalogue_grades(caption[0]["grade"])==listed):
            bound[slot] = {"captions":[ref["citation"] for ref in related],"tables":[t["citation"] for t in tables],
                           "catalogueGrades":listed,"catalogueText":tables[0]["fields"]["Grade"]}
    return bound


def register_grade_intervals(entries, plates):
    """Require independent original views of the same discrepant sequence before admitting either line."""
    by_place = {}
    placements = defaultdict(int)
    for index,entry in enumerate(entries):
        views = published_views(entry,plates)
        if views:
            by_place[index] = views
        for slot in views:
            placements[slot,entry["label"]] += 1
    observed = {}
    for slot,plate in plates.items():
        reading = plate["reading"]
        candidates = reading.pop("gradeIntervalCandidates",{})
        existing = {line["label"] for line in reading.get("lines",())}
        observed[slot] = {line["label"]:line for line in candidates.get("lines",()) if line["label"] not in existing}
    accepted = set()
    bound = set()
    for index,views in by_place.items():
        label = entries[index]["label"]
        peers = [(slot,observed[slot][label]) for slot in views
                 if placements[slot,label]==1 and label in observed[slot]]
        bound.update((slot,label) for slot,_ in peers)
        originals = {line["originalSha256"] for _,line in peers}
        signatures = set()
        for _,line in peers:
            proof = line["gradeIntervalProof"]
            grades = tuple(grade_key(v["photographedGrade"]["grade"]).casefold() for v in proof["intervals"])
            signatures.add((grades,proof["unlistedIntervalOrdinal"]))
        if (len(originals)<2 or len(signatures)!=1 or
                any(line["gradeIntervalProof"]["catalogueGrades"]!=views[slot]["catalogueGrades"]
                    or line["originalSha256"]!=plates[slot]["reading"]["originalSha256"] for slot,line in peers)):
            continue
        # All matching views retain their own glyphs and station locations.
        cited = [{"slot":slot,"originalSha256":line["originalSha256"],**views[slot]} for slot,line in sorted(peers)]
        for slot,line in peers:
            proof = line["gradeIntervalProof"]
            other = next(v for v in cited if v["originalSha256"]!=line["originalSha256"])
            own = next(v for v in cited if v["slot"]==slot)
            paired = sorted([own,other],key=lambda v:v["slot"])
            reading = plates[slot]["reading"]
            reading["lines"].append({**line,"gradeIntervalProof":{
                **proof,"catalogueText":own["catalogueText"],"pairedViews":paired}})
            accepted.add((slot,label))
    for slot,lines in observed.items():
        reading = plates[slot]["reading"]
        for label,line in lines.items():
            if (slot,label) not in accepted:
                reason = "grade_intervals_paired_original_unverified" if (slot,label) in bound else "grade_intervals_roster_unverified"
                hold = {"code":reason,"label":label,"originalSha256":line["originalSha256"],
                        "point":line["sourceAnchors"][0],"photographedIntervals":line["gradeIntervalProof"]["intervals"]}
                reading.setdefault("held",[]).append(hold)
                reading.setdefault("sourceHolds",[]).append(hold)
        for field in ("held","sourceHolds"):
            if field in reading:
                reading[field] = [h for h in reading[field] if (slot,h.get("label")) not in accepted or
                                  h["code"] not in ("disconnected_numbered_markers","unresolved_pitch_sequence",
                                      "panorama_swatch_trace_unverified","repeated_pitch_numerals_ambiguous",
                                      "repeated_pitch_grade_identity_conflict")]
    return sorted({slot for slot,_ in accepted})


def stage_interval_grades(db, version, unit, entity, subject, photo, ref, proof, counts, fields_for):
    """Keep local image readings and an owner-visible discrepancy on the root record."""
    from rockingest_engine import semantics

    intervals = proof["intervals"]
    printed = [v["photographedGrade"]["grade"] for v in intervals]
    witness = [{"ordinal":i,"grade":v["photographedGrade"],"stations":[v["points"][0],v["points"][-1]]}
               for i,v in enumerate(intervals,1)]
    source = {"gallerySlot":ref["slot"],"printedLabel":ref["label"],
              "sourceOriginalSha256":photo["sha256"],"gradeIntervalRecipe":RECIPE}
    def citation(text, box, **details):
        left,top,right,bottom = box
        cite = semantics.citation(photo,text,{"x":left,"y":top,"width":right-left,"height":bottom-top})
        cite["locator"].update(source,**details)
        cite["evidenceSha256"] = semantics.digest({k:v for k,v in cite.items() if k!="evidenceSha256"})
        return cite

    for item in witness:
        word = item["grade"]
        cite = citation(word["grade"],word["box"],photographedGradeInterval=item)
        fields_for(db,version,unit,entity,subject,cite,{"source_photo_grade":word["grade"]},counts,
                   placement=f'{photo["sha256"]}:interval:{item["ordinal"]}')
    image_sequence = ", ".join(printed)
    boxes = np.array([item["grade"]["box"] for item in witness])
    region = [*boxes[:,:2].min(axis=0),*boxes[:,2:].max(axis=0)]
    cite = citation(image_sequence,region,photographedGradeIntervals=witness,
                    intervalWithoutCatalogueMatch=proof["unlistedIntervalOrdinal"],pairedViews=proof["pairedViews"])
    fields_for(db,version,unit,entity,subject,cite,{"source_grade_finding":{
        "kind":"unclear","printed":image_sequence,"entryGrade":proof["catalogueText"],
        "page":photo["number"]}},counts,placement=photo["sha256"])
    return {"slot":ref["slot"],"subject":subject,"label":ref["label"],"photoGrade":image_sequence,
            "legendGrade":ref["grade"],"originalSha256":photo["sha256"],"photographedGradeIntervals":witness}
