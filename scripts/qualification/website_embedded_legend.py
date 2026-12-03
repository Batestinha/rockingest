"""Read a numbered printed key beneath a photographed topo, in the coordinates of the sealed scan."""
import re
from collections import Counter, defaultdict
from itertools import groupby

import cv2
import numpy as np

from rockingest_engine.web_sector_reading import cited, normalized
from website_description_sheets import source_languages, words

RECIPE = "photographed-numbered-key-v1"
ROW = re.compile(r"^\s*(\d{1,3})\s*[-–.:)]\s*(.+)")
GRADE_START = re.compile(r"\s+(?:-\s*)?(?=[1-9][abc°º]|[1-9]\s*[º°]|[IVX]+(?:[+-]|\s|$)|A[0-5]|\?)", re.I)
ONE_GRADE = r"(?:[3-9][abc][+-]?|[IVX]+[+-]?|A[0-5][+-]?)"
GRADE = re.compile(ONE_GRADE + r"(?:\s*/\s*" + ONE_GRADE + r")*", re.I)
ORDINAL = re.compile(r"(?<!\w)(\d+)\s*[º°]\s*", re.I)


def photo_footer(rgb):
    """Require a substantial textured colour panel followed by a band of light paper."""
    h, w = rgb.shape[:2]
    if min(h, w) < 280:
        return None
    small = cv2.resize(rgb, (256, min(600, round(h*256/w))), interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(small, cv2.COLOR_RGB2GRAY)
    dense = np.flatnonzero((gray < 190).mean(axis=1) > .43)
    if not len(dense):
        return None
    stop = int(dense[-1])+1
    if not .34*len(gray) < stop < .91*len(gray):
        return None
    panel = small[max(0, stop//5):stop]
    if np.mean(np.ptp(panel, axis=2)>28) < .20 or np.mean(gray[stop:]>210)<.80:
        return None
    clear = np.flatnonzero((gray[stop:] < 190).mean(axis=1)<.015)
    if not len(clear) or clear[0] > .035*len(gray):
        return None
    return round((stop+int(clear[0])+1)*h/len(gray))


def printed_grade(text):
    text = text.strip().replace("°", "º")
    if text.startswith("?"):
        return "?"
    if GRADE.fullmatch(text):
        return re.sub(r"\s+", "", text)
    parts = list(ORDINAL.finditer(text))
    if not parts or parts[0].start() or [int(m[1]) for m in parts] != list(range(1, len(parts)+1)):
        return None
    grades = [text[m.end():parts[i+1].start() if i+1<len(parts) else len(text)].strip(" /")
              for i, m in enumerate(parts)]
    if not all(GRADE.fullmatch(g) for g in grades):
        return None
    return " / ".join(f"{i}º {g}" for i, g in enumerate(grades, 1))


def split_print(text):
    if not (match := ROW.fullmatch(text)):
        return None
    number, body = match.groups()
    divided = re.split(r"\s*[-–]\s*(?=\S)", body, maxsplit=1)
    if len(divided) == 1 and (m := GRADE_START.search(body)):
        divided = [body[:m.start()], body[m.start():].strip(" -")]
    if len(divided) != 2 or not re.fullmatch(r"[^\W\d_][^\d]*", divided[0].strip()):
        return None
    return number, divided[0].strip(" «»–-"), divided[1].strip()


def read_key(rgb, sha):
    top = photo_footer(rgb)
    if top is None:
        return None
    h, w = rgb.shape[:2]
    gray = cv2.cvtColor(rgb[top:], cv2.COLOR_RGB2GRAY)
    # Align the words for OCR only. Invert this transform for every citation.
    scale = min(1., 1650/w)
    gray = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    height, width = gray.shape
    binary = (gray < 138).astype(np.uint8)
    def rotation(angle):
        return cv2.getRotationMatrix2D((width/2,height/2), float(angle), 1)
    def concentration(angle):
        ink = cv2.warpAffine(binary, rotation(angle), (width,height), flags=cv2.INTER_NEAREST)
        return np.square(ink.sum(axis=1,dtype=float)).sum()
    m = rotation(max(np.arange(-3,3.01,.25), key=concentration))
    inverse = cv2.invertAffineTransform(m)
    aligned = cv2.warpAffine(gray, m, (width,height), borderValue=255)
    def bounds(group, factor):
        x=min(v["x"] for v in group)/factor; y=min(v["y"] for v in group)/factor
        X=max(v["x"]+v["w"] for v in group)/factor; Y=max(v["y"]+v["h"] for v in group)/factor
        corners=cv2.transform(np.float32([[[x,y],[X,y],[x,Y],[X,Y]]]), inverse)[0]/scale
        corners[:,1]+=top
        return [round(float(n),7) for n in np.clip(np.r_[corners.min(axis=0),corners.max(axis=0)]/[w,h,w,h],0,1)]
    variants=defaultdict(list)
    languages=source_languages()
    for factor, source, lang in ((2,aligned,languages),(3,aligned,languages),(2,np.where(aligned<157,0,255).astype(np.uint8),languages),
                                 (2,aligned,languages.split("+")[0])):
        records=words(cv2.resize(source,None,fx=factor,fy=factor,interpolation=cv2.INTER_CUBIC),6,lang)
        for _, seq in groupby(records,key=lambda item:item["line"]):
            line=list(seq)
            raw=" ".join(v["text"] for v in line)
            if not (parsed:=split_print(raw)):
                continue
            number,name,grade=parsed
            # A handwritten postscript following an explicit '?' is a separate observation.
            key_end = next((i+1 for i,v in enumerate(line) if "?" in v["text"]),len(line))
            variants[number].append(dict(name=name,raw=raw,grade=printed_grade(grade),box=bounds(line[:key_end],factor),
                                         annotationBox=bounds(line[key_end:],factor) if key_end<len(line) else None))
    result=[]
    for number,samples in variants.items():
        names=Counter(normalized(v["name"]) for v in samples)
        if names.most_common(1)[0][1]<2:
            continue
        agreed=[v for v in samples if normalized(v["name"])==names.most_common(1)[0][0]]
        grades=Counter(v["grade"] for v in agreed if v["grade"])
        value=grades.most_common(1)[0][0] if len(grades)==1 else None
        row=dict(label=number,name=max((v["name"] for v in agreed),key=lambda name:sum(ord(c)>127 for c in name)),grade=value,box=agreed[0]["box"],
                 sourceOriginalSha256=sha,transcriptions=list(dict.fromkeys(v["raw"] for v in agreed)))
        if not value:
            row["gradeHold"]="unresolved_printed_grade"
        if annotation:=next((v["annotationBox"] for v in agreed if v["annotationBox"]),None):
            row.update(annotationBox=annotation,annotationHold="unresolved_handwriting")
        result.append(row)
    result.sort(key=lambda v:v["box"][1])
    numbers=[int(r["label"]) for r in result]
    if len(numbers)<3 or numbers!=list(range(numbers[0],numbers[0]+len(numbers))):
        return None
    return dict(recipe=RECIPE,originalSha256=sha,footerTop=top,rows=result)


def bind_keys(docs, entries, plates, original_rgb, *, version=None):
    """A same-name row at one place binds the local key, independently of numbering and grade."""
    from rockingest_engine.source_imports import module_revision
    from website_photo_sources import stored_reading, retain_reading
    from website_scan_traces import read_scan, retain_holds
    from rockingest_engine import blobs
    unresolved=[]
    places={e["place"] for e in entries}
    for slot,plate in plates.items():
        gallery=plate["gallery"]
        if plate["reading"]["reading"]!="no_numbered_text_legend":
            continue
        title=" "+normalized(gallery["title"])+" "
        scope=[p for p in places if " "+normalized(p)+" " in title]
        if len(scope)!=1:
            continue
        sources=[]
        for doc in docs:
            blocks=[b for b in doc["blocks"] if (g:=b.get("galleryItem")) and
                    all(g.get(k)==gallery.get(k) for k in ("index","slug","assetUrl"))]
            if len(blocks)==1:
                sources.append(cited(blocks[0],doc))
        if not sources or len(sources)!=len(docs) or len({s["language"] for s in sources})!=len(docs):
            continue
        sha=plate["reading"]["originalSha256"]
        basis={"originalSha256":sha,"reader":module_revision(("website_embedded_legend","website_scan_traces",
               "website_description_sheets","numbered_web_photo","climbing_ingest_worker.numbered_topo"))} if version else {}
        data=stored_reading(version,"source_embedded_photo_key",basis) if version else None
        if data is None:
            rgb=original_rgb(slot)
            key=read_key(rgb,sha)
            data=read_scan(rgb,key) if key else {}
            if version:
                if data:
                    retain_holds(data,rgb,blobs.put)
                retain_reading(version,"source_embedded_photo_key",basis,data)
        if not data:
            continue
        plate["reading"].update(data)
        rows=data["embeddedKey"]["rows"]
        for row in rows:
            same_name=lambda name: normalized(name or "")==normalized(row["name"])
            matches=[e for e in entries if e["place"]==scope[0] and same_name(e["name"])]
            refs=[dict(slot=slot,slug=gallery["slug"],label=row["label"],name=row["name"],grade=row["grade"] or "",
                       quote=row["transcriptions"][0],citation={**source,"sourceOriginalSha256":sha,
                       "printedNumber":row["label"],"legendBox":row["box"]},embeddedKey=row) for source in sources]
            if (len(matches)==1 and sum(same_name(r["name"]) for r in rows)==1 and
                    {r["citation"]["sourceUrl"] for r in matches[0]["table"]}=={s["sourceUrl"] for s in sources}):
                matches[0]["legends"].extend(refs)
            else:
                unresolved.append({**refs[0],"code":"unresolved_embedded_legend_identity"})
    return unresolved


def additional_views(entry, plates, primary, languages, existing):
    from numbered_web_photo import verified_number
    from website_pitch_variants import RECIPE as VARIANT_RECIPE, sequence
    grouped=defaultdict(list)
    for ref in entry["legends"]:
        grouped[ref["slot"],ref["label"]].append(ref)
    result=[]
    occupied={(s,r["label"]) for s,r,_ in existing}
    for (slot,label),refs in grouped.items():
        if slot not in plates or (slot,label) in occupied or {r["citation"]["language"] for r in refs}!=languages:
            continue
        ref=next((r for r in refs if r["citation"]["sourceUrl"]==primary),None)
        if not ref or not ref.get("name") or normalized(ref["name"])!=normalized(entry["name"] or ""):
            continue
        reading=plates[slot]["reading"]
        lines=[l for l in reading.get("lines",[]) if l["label"]==label and l.get("originalSha256")==reading["originalSha256"]]
        if len(lines)!=1:
            continue
        line=lines[0]
        if evidence:=ref.get("embeddedKey"):
            if evidence["sourceOriginalSha256"]!=reading["originalSha256"] or evidence not in reading["embeddedKey"]["rows"]:
                continue
            marks=[m for m in reading["marks"] if m["label"]==label and m.get("scanNumeral")]
            if len(marks)>=3 and line.get("strokeAnchors"):
                result.append((slot,ref,marks))
        elif (line.get("recipe")==VARIANT_RECIPE and (parsed:=sequence(ref["grade"])) and
              parsed[0]==line["printedPitchGrades"] and line.get("sourceLegend")==ref["quote"]):
            marks=[m for m in reading["marks"] if m["label"]==label and verified_number(m)
                   and np.linalg.norm(np.array([m["x"],m["y"]])-line["sourceAnchors"][0])<.002]
            if marks:
                result.append((slot,ref,marks))
    return result


def scan_fields(photo, plate, ref, marks):
    from rockingest_engine import semantics
    reading=plate["reading"]; row=ref["embeddedKey"]
    line,=[v for v in reading["lines"] if v["label"]==ref["label"]]
    if line["originalSha256"]!=photo["sha256"] or row["sourceOriginalSha256"]!=photo["sha256"]:
        raise ValueError("Printed key and stroke do not cite the same original")
    x,y,X,Y=row["box"]
    cite=semantics.citation(photo,ref["quote"],dict(x=x,y=y,width=X-x,height=Y-y))
    cite["locator"].update(plate.get("supplementReceipt") or {})
    cite["locator"].update(gallerySlot=ref["slot"],printedLabel=ref["label"],sourceOriginalSha256=photo["sha256"],
                           sourceBlock=ref["citation"],embeddedPhotoKey=row,numeralEvidence=marks,
                           parserRecipe=line["recipe"],strokeAnchors=line["strokeAnchors"])
    value=dict(imageSha256=photo["image_blob"],meaning=reading["title"],label=ref["label"])
    return cite,dict(rock_photo={**value,"geometry":{"type":"box","points":[{"x":0,"y":0},{"x":1,"y":1}]}},
                     topo_line={**value,"geometry":{"type":"polyline","points":[{"x":x,"y":y} for x,y in line["points"]]}})


def register_scans(entries, plates, read_rgb, *, version=None):
    """Check the old camera against independently numbered modern originals, including unsolved rows."""
    from numbered_web_photo import verified_number
    from rockingest_engine.db import digest
    from rockingest_engine.source_imports import module_revision
    from website_photo_sources import stored_reading,retain_reading
    from website_pitch_views import original_frame,registration
    from website_scan_traces import secondary_markers, native_crops, mark_boxes
    from rockingest_engine import blobs
    for slot,scan in plates.items():
        key=scan["reading"].get("embeddedKey")
        if not key:
            continue
        by_target=defaultdict(dict)
        for e in entries:
            historic={r["label"] for r in e["legends"] if r["slot"]==slot and r.get("embeddedKey")}
            if len(historic)!=1:
                continue
            for ref in e["legends"]:
                target=plates.get(ref["slot"],{}).get("reading",{})
                if (target.get("panorama") and ref.get("name") and normalized(e["name"])==normalized(ref["name"])):
                    by_target[ref["slot"]][e["label"]]=(next(iter(historic)),ref["label"])
        for target,links in by_target.items():
            dest=plates[target]["reading"]
            basis=dict(scan=key["originalSha256"],original=dest["originalSha256"],labels=links,
                       observation=digest([scan["reading"]["marks"],dest["marks"]]),
                       reader=module_revision(("website_embedded_legend","website_scan_traces","website_pitch_views",
                                              "website_panorama","numbered_web_photo"))) if version else {}
            proof=stored_reading(version,"source_scan_registration",basis) if version else None
            if proof is None:
                a=original_frame(read_rgb(slot));b=original_frame(read_rgb(target))
                sa=np.array(a.shape[1::-1]);sb=np.array(b.shape[1::-1])
                secondary=secondary_markers(b,dest,set(modern for _,modern in links.values()))
                controls={}
                for catalogue,(old,modern) in links.items():
                    source_marks=[m for m in scan["reading"]["marks"] if m["label"]==old]
                    target_marks=[m for m in dest["marks"] if m.get("label")==modern and verified_number(m)]
                    target_marks+=secondary.get(modern,[])
                    if len(source_marks)<2 or not target_marks:
                        continue
                    u=max(source_marks,key=lambda m:m["y"]);v=max(target_marks,key=lambda m:m["y"])
                    controls[catalogue]=([u["x"],u["y"]],[v["x"],v["y"]])
                pins=[(sa*u,sb*v) for u,v in controls.values()]
                fit=registration(a,b,pins) if len(controls)>=3 else None
                errors={n:round(float(np.linalg.norm(fit[0](np.array([u])*sa)[0]-sb*v)*1000/sb[0]),2)
                        for n,(u,v) in controls.items()} if fit else {}
                proof=dict(sourceOriginalSha256=key["originalSha256"],targetOriginalSha256=dest["originalSha256"],
                           links=links,landmarks=controls,secondaryNumerals=secondary,landmarkErrors=errors,
                           status="registered" if len(errors)>=3 and max(errors.values())<=9 else
                           "terrain_registration_unverified" if len(controls)>=3 else "insufficient_independent_landmarks")
                if version:
                    if secondary:
                        original=read_rgb(target)
                        proof["secondaryCrops"]={number:native_crops(original,dest["originalSha256"],
                            mark_boxes([(m["x"],m["y"]) for m in observations],original.shape),blobs.put)
                            for number,observations in secondary.items()}
                    retain_reading(version,"source_scan_registration",basis,proof)
            scan["reading"].setdefault("registrations",{})[str(target)]=proof
            for catalogue,(_,modern) in links.items():
                markers=proof["secondaryNumerals"].get(modern)
                if markers and not any(l["label"]==modern for l in dest["lines"]):
                    dest["sourceHolds"].append(dict(code="numbered_pigment_continuation_unverified",label=modern,
                        originalSha256=dest["originalSha256"],markers=markers,scanRegistration=proof["status"],
                        sourceCrops=proof.get("secondaryCrops",{}).get(modern,[])))
