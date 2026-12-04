"""Verify the printed inventory of a numbered photograph independently of its route legend."""
import csv
import hashlib
import io
import re
import subprocess
from collections import Counter

import cv2
import numpy as np

from numbered_web_photo import HUES, colour_mask, disc_centres, glyph_bitmap, read_disc, verified_number
from rockingest_engine.web_sector_reading import caption_rows
from website_printed_grades import grade_key, unknown_annotations


def printed_roster(rgb, reading):
    """Match every disc-sized body of source paint to a separately read numeral."""
    marks = reading.get("marks", [])
    if len(marks) < 3 or not all(verified_number(m) for m in marks):
        return None
    colours = {m["colour"] for m in marks}
    if len(colours) != 1:
        return None
    colour, = colours
    h, w = rgb.shape[:2]
    scale = min(1., 1300 / w)
    image = cv2.resize(rgb, (round(w*scale), round(h*scale)), interpolation=cv2.INTER_AREA)
    h, w = image.shape[:2]
    radius = np.median([m["radiusPixels"]*scale for m in marks])
    if not 5 <= radius <= 30:
        return None
    hsv = cv2.cvtColor(image, cv2.COLOR_RGB2HSV)
    if any(disc_centres(colour_mask(hsv, other)) for other in HUES if other!=colour):
        return None
    for low,high in ((10,43),(89,99),(140,169)):
        other_discs=disc_centres(cv2.inRange(hsv,(low,150,65),(high,255,255)))
        for x,y,r in other_discs:
            if not .65*radius<=r<=1.55*radius:
                continue
            glyph=glyph_bitmap(image,x,y,r)
            if glyph is None or glyph.mean()<.025:
                continue
            d=max(2,r//2)
            saturation,value=np.median(hsv[y-d:y+d+1,x-d:x+d+1,1:],axis=(0,1))
            if read_disc(glyph) or (saturation>=200 and value>=140):
                return None
    pigment = colour_mask(hsv, colour) != 0
    centres = np.rint([[m["x"]*w, m["y"]*h] for m in marks]).astype(int)
    swatches = []
    for x, y in centres:
        r = max(2, round(.6 * radius))
        if x < r or y < r or x+r >= w or y+r >= h:
            return None
        ink = image[y-r:y+r+1,x-r:x+r+1][pigment[y-r:y+r+1,x-r:x+r+1]]
        if len(ink) < r*r:
            return None
        swatches.append(np.median(ink,axis=0))
    paint = np.median(swatches, axis=0).astype(np.int16)
    if np.max(np.abs(np.asarray(swatches)-paint)) > 25:
        return None
    solid = (pigment & (np.abs(image.astype(np.int16)-paint).max(2)<43)).astype(np.uint8)
    dil = max(3,round(.7*radius)|1)
    filled = cv2.morphologyEx(solid,cv2.MORPH_CLOSE,cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(dil,dil)))
    distance = cv2.distanceTransform(filled, cv2.DIST_L2, 5)
    _,_,_,cores = cv2.connectedComponentsWithStats((distance >= .56*radius).astype(np.uint8))
    if len(cores)-1 != len(centres):
        return None
    gaps = np.linalg.norm(cores[1:,None]-centres[None,:],axis=2)
    if not ((gaps < .53*radius).sum(axis=0)==1).all() or not ((gaps < .53*radius).sum(axis=1)==1).all():
        return None
    # Account for thin strokes too. A separate stroke without any numbered
    # body, or paint clipped at the border, leaves visibility unresolved.
    if any(edge.any() for edge in (solid[0],solid[-1],solid[:,0],solid[:,-1])):
        return None
    from website_station_forks import around_lettering
    connected=solid.copy()
    for cell in reading.get("printing",[]):
        x,y,X,Y=np.rint(np.asarray(cell["box"])*[w,h,w,h]).astype(int)
        pad=round(2*radius)
        region=np.s_[max(0,y-pad):min(h,Y+pad),max(0,x-pad):min(w,X+pad)]
        connected[region] |= around_lettering(solid[region],image[region],radius)
    for x,y in centres:
        cv2.circle(connected,(x,y),round(.83*radius),1,-1)
    count,labels,components,_ = cv2.connectedComponentsWithStats(cv2.dilate(connected,np.ones((3,3),np.uint8)))
    numbered = {labels[y,x] for x,y in centres}
    for k in range(1,count):
        if k not in numbered and max(components[k,2:4])>3*radius:
            return None
    return {"recipe":"numbered-paint-census-v1", "originalSha256":reading["originalSha256"],
            "labels":sorted({m["label"] for m in marks}), "discCount":len(marks),
            "paintMaskSha256":hashlib.sha256(solid.tobytes()).hexdigest()}


def type_read(region, threshold, radius, *, timeout=12):
    light = ((region.min(axis=2)>=threshold)&(np.ptp(region,axis=2)<25)).astype(np.uint8)
    _,ids,stats,_ = cv2.connectedComponentsWithStats(light)
    keep = (stats[:,4]>=.017*radius**2) & (stats[:,3]>.12*radius)
    keep[0] = False
    glyphs = np.where(keep[ids],0,255).astype(np.uint8)
    field = cv2.resize(glyphs,None,fx=2,fy=2,interpolation=cv2.INTER_CUBIC)
    field = cv2.copyMakeBorder(field,15,15,15,15,cv2.BORDER_CONSTANT,value=255)
    output = subprocess.run(["tesseract","stdin","stdout","--psm","7","tsv"],
                            input=cv2.imencode(".png",field)[1].tobytes(),capture_output=True,check=True,timeout=timeout)
    words = [r for r in csv.DictReader(io.StringIO(output.stdout.decode()),delimiter="\t")
             if r["level"]=="5" and r["text"].strip()]
    if not words:
        return None
    boxes = np.asarray([[int(r[k]) for k in ("left","top","width","height")] for r in words])
    bounds = np.r_[boxes[:,:2].min(0),(boxes[:,:2]+boxes[:,2:]).max(0)]
    return " ".join(r["text"] for r in words), (bounds-15)/2


def caption_region(rgb, word, radius, legend):
    """Locate a compound grade and its parenthetical printing for photographic cleanup."""
    h,w=rgb.shape[:2]
    dims=np.array([w,h,w,h])
    x,y,X,Y=np.rint(np.array(word["box"])*dims).astype(int)
    pad=round(.18*radius)
    a,b=max(0,x-pad),max(0,y-round(.16*radius))
    c,d=min(w,X+round(2.8*radius)),min(h,Y+round(.16*radius))
    readings=[type_read(rgb[b:d,a:c],threshold,radius) for threshold in (218,236)]
    if not all(readings):
        return None
    texts,boxes=zip(*readings)
    if np.max(np.abs(boxes[0]-boxes[1])) > .3*radius:
        return None
    # The grade stem is printed twice independently here. Interior characters
    # in the qualifier can remain unreadable and are never emitted as a grade.
    stems={grade_key(text).split("(")[0] for text in texts}
    if len(stems)!=1 or not all(re.search(r"dropoff\)$",grade_key(t),re.I) for t in texts):
        return None
    stem=stems.pop()
    candidates={grade_key(r["grade"]) for r in legend
                if grade_key(r["grade"]).startswith(stem+"(") and grade_key(r["grade"]).lower().endswith("dropoff)")}
    if len(candidates)!=1 or not re.fullmatch(r"[1-9][A-Ca-c][+-]?/[1-9][A-Ca-c][+-]?",stem):
        return None
    xy=np.minimum(boxes[0][:2],boxes[1][:2])+[a,b]
    end=np.maximum(boxes[0][2:],boxes[1][2:])+[a,b]
    return {**word,"box":(np.r_[xy,end]/dims).tolist(),"cleanupGrade":candidates.pop(),"opticalReadings":list(texts)}


def separated_grades(rgb, word, radius, legend):
    """Split two printed grades only across a full column of background wider than the glyph spacing."""
    from website_printed_grades import GRADE
    h,w=rgb.shape[:2]
    dims=np.array([w,h,w,h])
    x,y,X,Y=np.rint(np.asarray(word["box"])*dims).astype(int)
    tile=rgb[y:Y,x:X]
    if not tile.size or not 1.8*radius < X-x < 6*radius:
        return []
    approved={row["grade"] for row in legend}
    reads=[]
    for threshold in (218,236):
        white=((tile.min(2)>=threshold)&(np.ptp(tile,axis=2)<25)).astype(np.uint8)
        _,ids,stats,_=cv2.connectedComponentsWithStats(white)
        keep=(stats[:,4]>=.017*radius**2)&(stats[:,3]>.12*radius)
        keep[0]=False
        ink=keep[ids]
        columns=np.flatnonzero(ink.any(0))
        groups=np.split(columns,np.flatnonzero(np.diff(columns)>.58*radius)+1)
        if len(groups)!=2:
            return []
        found=[]
        for cols in groups:
            left,right=cols[0],cols[-1]+1
            rows=np.flatnonzero(ink[:,left:right].any(1))
            top,bottom=rows[0],rows[-1]+1
            glyph=(~ink[top:bottom,left:right]).astype(np.uint8)*255
            field=cv2.resize(glyph,None,fx=3,fy=3,interpolation=cv2.INTER_CUBIC)
            field=cv2.copyMakeBorder(field,20,20,20,20,cv2.BORDER_CONSTANT,value=255)
            data=cv2.imencode(".png",field)[1].tobytes()
            values={subprocess.run(["tesseract","stdin","stdout","--psm",mode,"-c",
                        "tessedit_char_whitelist=0123456789abcABCIVX+-"],input=data,capture_output=True,
                        check=True,timeout=12).stdout.decode().strip() for mode in ("7","13")}
            if len(values)!=1 or not GRADE.fullmatch(value:=values.pop()) or value not in approved:
                return []
            found.append((value,np.array([x+left,y+top,x+right,y+bottom])))
        reads.append(found)
    result=[]
    for (value,a),(other,b) in zip(*reads,strict=True):
        if value!=other or abs(a-b).max()>.2*radius:
            return []
        box=np.r_[np.minimum(a[:2],b[:2]),np.maximum(a[2:],b[2:])]
        result.append({"text":value,"recognized":True,"box":(box/dims).tolist()})
    return result


def project_annotation(rgb, word, radius, legend):
    """Re-read a partial project token without supplying missing letters from the caption."""
    from rockingest_engine.project_grades import is_project_marker

    caption = {grade_key(row["grade"]).casefold() for row in legend if is_project_marker(row["grade"])}
    partial = grade_key(word["text"]).casefold()
    possible = {text for text in caption if any(partial==text[:i]+text[i+1:] for i in range(len(text)))}
    if not possible:
        return None
    h,w = rgb.shape[:2]
    x,y,X,Y = np.rint(np.asarray(word["box"])*[w,h,w,h]).astype(int)
    if not (radius<X-x<=5*radius and .5*radius<Y-y<=2.4*radius):
        return None
    pad = max(2,round(.13*radius))
    a,b,c,d = max(0,x-pad),max(0,y-pad),min(w,X+pad),min(h,Y+pad)
    results = [type_read(rgb[b:d,a:c],threshold,radius) for threshold in (218,236)]
    if not all(results):
        return None
    (first,first_box),(second,second_box) = results
    if (first!=second or grade_key(first).casefold() not in possible or
            any(np.max(np.abs(box+[a,b,a,b]-[x,y,X,Y]))>.15*radius for box in (first_box,second_box))):
        return None
    return {**word,"text":first,"recognized":True,"sourceOcr":word["text"],"opticalReadings":[first,second]}


def refine_printing(rgb, reading, legend):
    from website_printed_grades import paired_annotations
    words=reading.get("printing")
    marks=reading.get("marks",[])
    if words is None or not marks:
        return
    radius=float(np.median([m["radiusPixels"] for m in marks]))
    words=[part for w in words for part in ([w] if w["recognized"] else
           separated_grades(rgb,w,radius,legend) or
           [project_annotation(rgb,w,radius,legend) or caption_region(rgb,w,radius,legend) or w])]
    wanted=sum(r["grade"]=="?" for r in legend)
    if wanted and not any(w["text"]=="?" for w in words):
        words += unknown_annotations(rgb,marks,wanted)
    reading["printing"]=words
    grades={**paired_annotations(reading),**reading.get("locatedGrades",{})}
    frame=np.array(reading["pixels"])
    for line in reading.get("lines",[]):
        label=line["label"]
        if label in grades:
            continue
        values=[grade_key(r["grade"]) for r in legend if r["label"]==label]
        if len(values)!=1 or sum(grade_key(r["grade"])==values[0] for r in legend)!=1:
            continue
        matches=[w for w in words if w["recognized"] and grade_key(w["text"])==values[0]]
        if len(matches)!=1:
            continue
        word,=matches
        lo,hi=np.asarray(word["box"]).reshape(2,2)*frame
        nearby={m["label"] for m in marks if verified_number(m) and
                np.linalg.norm(np.maximum(0,np.maximum(lo-[m["x"],m["y"]]*frame,[m["x"],m["y"]]*frame-hi)))<=1.85*radius}
        if nearby=={label}:
            grades[label]={"grade":word["text"],"box":word["box"]}
    reading["locatedGrades"]=grades


def grade_instances_accounted(rgb, grade, words):
    """Find every copy of a repeated printed word by its glyphs in the source image."""
    examples=[w for w in words if w["recognized"] and grade_key(w["text"])==grade]
    if not examples:
        return False
    h,w=rgb.shape[:2]
    scale=min(1.,1500/w)
    small=cv2.resize(rgb,(round(w*scale),round(h*scale)),interpolation=cv2.INTER_AREA)
    ink=((small.min(2)>211)&(np.ptp(small,axis=2)<30)).astype(np.uint8)
    hh,ww=ink.shape
    boxes=[np.rint(np.asarray(t["box"])*[ww,hh,ww,hh]).astype(int) for t in examples]
    for x,y,X,Y in boxes:
        glyph=ink[y:Y,x:X]
        if min(glyph.shape)<6 or X-x<1.6*(Y-y) or not .1<glyph.mean()<.78:
            return False
        scores=cv2.matchTemplate(ink,glyph,cv2.TM_CCOEFF_NORMED)
        if scores[y,x]<.96:
            return False
        for bx,by,_,_ in boxes:
            rad=max(2,round(.3*(Y-y)))
            scores[max(0,by-rad):by+rad+1,max(0,bx-rad):bx+rad+1]=0
        if scores.max()>.72:
            return False
    return True


def held_pitch_exits(rgb, reading):
    """Keep the possible continuations at the last measured belay as source evidence."""
    from website_pitch_topo import ink_graph, segment_options, simplified
    oh,ow=rgb.shape[:2]
    w=min(1560,ow)
    h=round(oh*w/ow)
    image=cv2.resize(rgb,(w,h),interpolation=cv2.INTER_AREA)
    frame=np.array([w,h])
    for hold in reading.get("sourceHolds",[]):
        prefix=hold.get("pitchSegments")
        if not prefix or hold.get("sequenceComplete") or hold.get("code")!="unresolved_traverse_continuation":
            continue
        colour=hold["colour"]
        marks=[(round(m["x"]*w),round(m["y"]*h),max(2,round(m["radiusPixels"]*w/ow)),m["label"])
               for m in reading["marks"] if m["colour"]==colour and verified_number(m)]
        if not marks or not (net:=ink_graph(image,colour,marks,printing=reading.get("printing",[]))):
            continue
        nodes=net[0]
        end=np.asarray(prefix[-1][-1])*frame
        starts=[i for i,(x,y,r) in enumerate(nodes) if np.linalg.norm(end-[x,y])<=.6*r]
        if len(starts)!=1:
            continue
        visits=np.asarray([part[0] for part in prefix])*frame
        alternatives=[]
        for i,path in segment_options(net,starts[0],h,traverses=True):
            x,y,r=nodes[i]
            if np.linalg.norm(visits-[x,y],axis=1).min()>1.1*r:
                alternatives.append(simplified(path,frame))
        if alternatives:
            hold["possibleContinuations"]=alternatives


def refine_plates(plates, original_rgb, *, version=None):
    """A gallery can repeat one catalogue roster across several different views."""
    from website_station_contact import held_station_groups, recover_contacts
    rosters={slot:tuple((r["label"],r["name"],r["grade"]) for r in caption_rows(p["gallery"]["caption"]))
             for slot,p in plates.items()}
    counts=Counter(rosters.values())
    if version:
        from rockingest_engine.db import digest
        from rockingest_engine.source_imports import module_revision
        from website_photo_sources import stored_reading, retain_reading
        revision=module_revision(("website_plate_evidence","website_station_contact","website_ascending_stations","website_single_pitch","website_station_forks","website_pitch_topo",
                                  "website_printed_grades","numbered_web_photo","climbing_ingest_worker.numbered_topo",
                                  "rockingest_engine.project_grades"))
    for slot,plate in plates.items():
        reading=plate["reading"]
        roster=rosters[slot]
        traverse=any(i.get("code")=="unresolved_traverse_continuation" and i.get("pitchSegments")
                     for i in reading.get("sourceHolds",[]))
        if not roster or (reading.get("panorama") and not traverse) or not reading.get("marks"):
            continue
        repeated=len(roster)>=3 and counts[roster]>1
        mixed=any(r[2]=="?" for r in roster) and any(r[2]!="?" for r in roster)
        unread=any(not w["recognized"] for w in reading.get("printing",[]))
        stations=bool(reading.get("singlePitchCheck") and reading.get("sourceHolds"))
        if not (repeated or mixed or unread or stations or traverse or held_station_groups(reading)):
            continue
        if version:
            basis=dict(reader=revision,source=reading["originalSha256"],observation=digest(reading),repeated=repeated)
            cached=stored_reading(version,"source_plate_refinement",basis)
            if cached is not None:
                reading.update(cached)
                continue
            watched=("visibleRoster","printing","locatedGrades","lines","held","sourceHolds","stationContactReadings")
            before={k:digest(reading.get(k)) for k in watched}
        rgb=original_rgb(slot)
        if traverse:
            held_pitch_exits(rgb,reading)
        if stations and not reading.get("panorama"):
            from website_ascending_stations import recover_stations
            recover_stations(rgb,reading)
        if reading.get("sourceHolds") and not reading.get("panorama"):
            recover_contacts(rgb,reading)
        if repeated and not reading.get("panorama") and (proof:=printed_roster(rgb,reading)):
            reading["visibleRoster"]=proof
        if (unread or mixed) and not reading.get("panorama"):
            refine_printing(rgb,reading,list(caption_rows(plate["gallery"]["caption"])))
        if version:
            changes={k:reading[k] for k in watched if k in reading and digest(reading[k])!=before[k]}
            retain_reading(version,"source_plate_refinement",basis,changes)


def standalone_boulders(docs, entries, plates):
    """A titled boulder photograph can identify a rock inside a separately catalogued sector."""
    from rockingest_engine.web_sector_reading import normalized
    if {d.get("language") for d in docs}!={"pt","en"}:
        return []
    editions=[{b["galleryItem"]["index"]+1:b for b in d["blocks"] if b.get("galleryItem")} for d in docs]
    proofs=[]
    for slot,plate in plates.items():
        gallery=plate["gallery"]
        title=gallery["title"].strip()
        if not re.fullmatch(r"(?:boulder|bloco)\s+(?:da|do|de|dos|das)\s+[\wÀ-ÿ]+",title,re.I):
            continue
        if any(slot not in pages or any(pages[slot]["galleryItem"][k]!=gallery[k] for k in ("slug","title","caption"))
               for pages in editions):
            continue
        rows=list(caption_rows(gallery["caption"]))
        if len(rows)!=1 or normalized(rows[0]["name"] or "")!=normalized(title):
            continue
        number=rows[0]["label"]
        matches=[e for e in entries if e["label"]==number and normalized(e["name"] or "")==normalized(title) and
                 {r["slot"] for r in e["legends"]}=={slot}]
        reading=plate["reading"]
        if len(matches)!=1 or [m["label"] for m in reading["marks"] if verified_number(m)]!=[number]:
            continue
        entry,=matches
        source_types={r["fields"]["Type"].casefold() for r in entry["table"]}
        if (len(source_types)!=1 or not source_types<={"boulder","single"} or
                {r["citation"]["sourceUrl"] for r in entry["table"]}!={d["url"] for d in docs} or
                not any(l["label"]==number and (l.get("stationProof",{}).get("originalSha256") or
                         l.get("originalSha256"))==reading["originalSha256"]
                        for l in reading["lines"])):
            continue
        proofs.append(dict(name=title,subsection=entry["place"],routes=[number],slot=slot,slug=gallery["slug"],
                    originalSha256=reading["originalSha256"],standaloneTitle=True,
                    climbKind="PROBLEM" if source_types=={"boulder"} else "ROUTE",
                    editions={d["url"]:pages[slot]["key"] for d,pages in zip(docs,editions,strict=True)}))
    return proofs

