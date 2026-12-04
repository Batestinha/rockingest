"""Read crowded start numerals and bind a sheet grade to the actual lettering on the route photo."""
import re
from collections import defaultdict

import cv2
import numpy as np

from numbered_web_photo import glyph_bitmap, verified_number
from rockingest_engine.web_sector_reading import cited
from website_ascending_stations import recover_stations
from website_description_sheets import words
from website_pitch_views import glyph_shape
from website_printed_grades import grade_key, paired_annotations


def digit_parts(rgb, mark):
    h,w=rgb.shape[:2]
    radius=mark["radiusPixels"]
    data=glyph_bitmap(rgb,mark["x"]*w,mark["y"]*h,radius)
    if data is None:
        return []
    _,labels,stats,_=cv2.connectedComponentsWithStats(data)
    parts=sorted((x,y,bw,bh,i) for i,(x,y,bw,bh,area) in enumerate(stats[1:],1)
                 if area>=max(2,.008*radius**2))
    if not parts or any(not .65*radius<=bh<=1.55*radius or
                        abs(y-parts[0][1])>.16*bh or (j and x<parts[j-1][0]+parts[j-1][2])
                        for j,(x,y,bw,bh,_) in enumerate(parts)):
        return []
    return [(labels[y:y+bh,x:x+bw]==i).astype(np.uint8) for x,y,bw,bh,i in parts]


def digit_ocr(part):
    glyph=cv2.resize((1-part)*255,None,fx=1.6,fy=1.6,interpolation=cv2.INTER_CUBIC)
    crop=cv2.copyMakeBorder(glyph,15,15,15,15,cv2.BORDER_CONSTANT,value=255)
    data=words(crop,13,"eng",digits=True)
    return (data[0]["text"],data[0]["confidence"]) if len(data)==1 else ("",0)


def crowded_number(rgb, reading, mark, eligible):
    label=mark.get("glyph") or ""
    if (verified_number(mark) or not re.fullmatch(r"\d{2,3}",label) or label not in eligible or
            mark.get("contourGlyph")!=label or min(mark["glyphScore"],mark["contourScore"])<.8):
        return None
    samples=defaultdict(list)
    for m in reading["marks"]:
        n=m.get("label") or ""
        if m["colour"]==mark["colour"] and verified_number(m) and len(n)==1:
            parts=digit_parts(rgb,m)
            if len(parts)==1:
                samples[n].append((glyph_shape(parts[0]),[m["x"],m["y"]]))
    crops=digit_parts(rgb,mark)
    if len(crops)!=len(label) or any(m.get("label")==label for m in reading["marks"]):
        return None
    evidence=[]
    for letter,crop in zip(label,crops):
        ocr,conf=digit_ocr(crop)
        if ocr!=letter or conf<70 or len(samples[letter])!=1:
            return None
        shape=glyph_shape(crop)
        scores=sorted(((float(np.minimum(shape,ref).sum()/max(1,np.maximum(shape,ref).sum())),n,point)
                       for n,refs in samples.items() for ref,point in refs),reverse=True)
        if scores[0][1]!=letter or scores[0][0]<.86 or (len(scores)>1 and scores[0][0]-scores[1][0]<.08):
            return None
        evidence.append(dict(digit=ocr,confidence=round(conf,2),iou=round(scores[0][0],4),specimen=scores[0][2]))
    return dict(label=label,registeredGlyph=label,singleOcr=label,singleOcrConfidence=min(p["confidence"] for p in evidence),
                specimenIoU=min(p["iou"] for p in evidence),specimenOriginalSha256=reading["originalSha256"],
                registeredOcrMethod="aligned photo digits",wholeNumberOcr=mark.get("singleOcr"),digitEvidence=evidence)


def stroke_distances(reading,box):
    w,h=reading["pixels"]
    mid=(np.array(box[:2])+box[2:])*[w/2,h/2]
    radius=np.median([m["radiusPixels"] for m in reading["marks"]])
    distances=[]
    for line in reading["lines"]:
        points=np.asarray(line["points"])*[w,h]
        if len(points)<2:
            continue
        vector=np.diff(points,axis=0)
        t=np.clip(np.sum((mid-points[:-1])*vector,axis=1)/np.maximum(1e-8,np.sum(vector*vector,axis=1)),0,1)
        nearest=points[:-1]+t[:,None]*vector
        distances.append((float(np.linalg.norm(mid-nearest,axis=1).min()/radius),line["label"]))
    return sorted(distances)


def apply_sheet_evidence(plates, entries, bindings, original_rgb, *, documents=(), originals=()):
    links=defaultdict(dict)
    wanted=defaultdict(set)
    for entry in entries:
        rows=bindings.get((entry["place"],entry["label"]),[])
        if len(rows)!=1 or not rows[0]["grade"]:
            continue
        for ref in entry["legends"]:
            if grade_key(ref["grade"])==grade_key(rows[0]["grade"]):
                links[ref["slot"]][ref["label"]]=rows[0]
                wanted[ref["slot"]].add(ref["slug"])
    holds=[]
    for slot,by_number in links.items():
        plate=plates.get(slot)
        if plate is None:
            placements=[]
            for doc in documents:
                for block in doc["blocks"]:
                    item=block.get("galleryItem") or {}
                    if item.get("index")==slot-1 and item.get("slug") in wanted[slot]:
                        placements.append({**cited(block,doc),"assetUrl":item.get("assetUrl")})
            urls={p["assetUrl"] for p in placements if p.get("assetUrl")}
            checksums={o["original"] for o in originals if o.get("url") in urls and o.get("original")}
            hold={"code":"description_sheet_photo_unavailable","slot":slot,
                  "reason":"The cited gallery photograph is missing from this capture. Its description sheet is retained.",
                  "placements":placements,"citedSheetRows":[{"catalogueNumber":n,"sheetNumber":row["number"],
                     "sheetSlot":row["slot"],"sheetOriginalSha256":row["originalSha256"],"box":row["box"]}
                     for n,row in sorted(by_number.items())]}
            if len(urls)==1:
                hold["imageUrl"]=next(iter(urls))
            if len(urls)==1 and len(checksums)==1:
                hold["originalSha256"]=next(iter(checksums))
            holds.append(hold)
            continue
        reading=plate["reading"]
        check=reading.get("singlePitchCheck")
        if not check or check["originalSha256"]!=reading["originalSha256"] or reading.get("panorama"):
            continue
        candidates=[m for m in reading["marks"] if not verified_number(m) and m.get("glyph") in by_number]
        if candidates:
            rgb=original_rgb(slot)
            numbers=set(check["labels"]) & by_number.keys()
            recovered=set()
            for mark in candidates:
                if proof:=crowded_number(rgb,reading,mark,numbers):
                    mark.update(proof)
                    recovered.add(mark["label"])
                    reading["held"].append(dict(label=mark["label"],code="unresolved_route_branch"))
            recover_stations(rgb,reading,new_numbers=recovered)
            if all(verified_number(m) for m in reading["marks"]):
                for key in ("held","sourceHolds"):
                    reading[key]=[v for v in reading.get(key,[]) if v.get("code")!="unverified_number"]
        marks=reading["marks"]
        roster={m["label"] for m in marks if verified_number(m)}
        if (not reading.get("printing") or len(roster)!=len(marks) or
                roster!=set(check["labels"]) or roster!={l["label"] for l in reading["lines"]}):
            continue
        located=reading.setdefault("locatedGrades",{})
        for n,v in paired_annotations(reading).items():
            if n not in located and n in by_number and grade_key(v["grade"])==grade_key(by_number[n]["grade"]):
                located[n]=dict(**v,descriptionSheet=by_number[n]["originalSha256"],sheetNumber=by_number[n]["number"])
        available=defaultdict(list)
        for word in reading["printing"]:
            if not word["recognized"]:
                continue
            order=stroke_distances(reading,word["box"])
            if not order:
                continue
            distance,n=order[0]
            # A nearby line with its own independently placed, different printed
            # grade cannot account for this word. Keep all other neighbours.
            rivals=[d for d,other in order[1:] if not (other in located and other in by_number and
                    grade_key(located[other]["grade"])==grade_key(by_number[other]["grade"])!=grade_key(word["text"]))]
            if (n not in by_number or distance>3.1 or rivals and rivals[0]-distance<.70 or
                    grade_key(by_number[n]["grade"])!=grade_key(word["text"])):
                continue
            available[n].append(word)
        for n,items in available.items():
            if len(items)==1 and n not in located:
                word,=items
                located[n]=dict(grade=word["text"],box=word["box"],descriptionSheet=by_number[n]["originalSha256"],
                                sheetNumber=by_number[n]["number"])
    return holds
