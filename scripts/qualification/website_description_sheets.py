"""Read the publisher's numbered route lists from gallery images and bind their own numbering."""
import csv
import io
import re
import subprocess
from collections import defaultdict
from functools import lru_cache

import cv2
import numpy as np

from rockingest_engine.web_sector_reading import normalized
from website_rock_faces import titled_place

GRADE = re.compile(r"(?:[1-9][abcABC][+-]?|[IVX]+[+-]?|\?)")
LIST_ROW = re.compile(r"^(\d{1,3})[.)]?\s+([^:]{2,90}):\s*(.*)")
LEADING_GRADE = re.compile("("+GRADE.pattern+r")(?=[.,\s]|$)[.,]?\s*(.*)")
DESCRIPTION = re.compile(r"\b(?:descricao das vias|route descriptions?)\b")


def words(gray, mode, language, *, digits=False, timeout=35):
    encoded = cv2.imencode(".png", gray)[1].tobytes()
    config=["-c","tessedit_char_whitelist=0123456789"] if digits else []
    run = subprocess.run(["tesseract", "stdin", "stdout", "-l", language, "--psm", str(mode), *config, "tsv"],
                         input=encoded, capture_output=True, timeout=timeout, check=True)
    records = csv.DictReader(io.StringIO(run.stdout.decode()), delimiter="\t", quoting=csv.QUOTE_NONE)
    return [dict(text=r["text"], confidence=float(r["conf"]), line=(r["block_num"], r["par_num"], r["line_num"]),
                 x=int(r["left"]), y=int(r["top"]), w=int(r["width"]), h=int(r["height"]))
            for r in records if r["level"] == "5" and r["text"].strip()]


@lru_cache(maxsize=1)
def source_languages():
    langs=subprocess.run(["tesseract","--list-langs"],capture_output=True,check=True,timeout=5).stdout.decode().splitlines()
    return "por+eng" if "por" in langs else "eng"


def glyph_overlap(a,b):
    """Same-size printing can shift one pixel relative to the raster."""
    h,w=a.shape
    H,W=b.shape
    if max(abs(h-H),abs(w-W))>2:
        return 0.
    canvas=np.zeros((max(h,H)+4,max(w,W)+4),bool)
    canvas[2:2+h,2:2+w]=a
    count=int(a.sum()+b.sum())
    overlap=max(np.logical_and(canvas[y:y+H,x:x+W],b).sum() for y in (1,2,3) for x in (1,2,3))
    return float(overlap/max(1,count-overlap))


def printed_grade_cells(gray, xs, ys, texts):
    """Resolve rejected OCR from repeated glyphs of the same typeface in this column."""
    glyphs={}
    examples=defaultdict(list)
    for i,raw in enumerate(texts[1:],1):
        tile=gray[ys[i]+3:ys[i+1]-1,xs[2]+3:xs[3]-1]
        _,ids,stats,_=cv2.connectedComponentsWithStats((tile<150).astype(np.uint8))
        parts=sorted((x,y,w,h,n) for n,(x,y,w,h,size) in enumerate(stats[1:],1) if size>=4)
        if not 1<=len(parts)<=6 or any(x<1 or y<1 or x+w>=tile.shape[1] for x,y,w,h,_ in parts):
            continue
        glyphs[i]=[ids[y:y+h,x:x+w]==n for x,y,w,h,n in parts]
        if GRADE.fullmatch(raw) and len(raw)==len(parts):
            for letter,shape in zip(raw,glyphs[i]):
                examples[letter].append(shape)
    recovered={}
    for i,parts in glyphs.items():
        if GRADE.fullmatch(texts[i]):
            continue
        result=[]
        for shape in parts:
            scores=[]
            for char,samples in examples.items():
                overlaps=sorted((glyph_overlap(shape,s) for s in samples),reverse=True)
                scores.append((overlaps[0],overlaps[1] if len(overlaps)>1 else 0,char))
            scores.sort(reverse=True)
            if not scores or scores[0][0]<.85 or scores[0][1]<.78 or (len(scores)>1 and scores[0][0]-scores[1][0]<.12):
                break
            result.append(scores[0][2])
        else:
            value="".join(result)
            if GRADE.fullmatch(value):
                recovered[i]=value
    return recovered


def ruled_rows(gray, place):
    h,w = gray.shape
    ink = (gray < 150).astype(np.uint8)
    def rules(horizontal):
        kernel = np.ones((1,max(2,w//4)) if horizontal else (max(2,h//4),1), np.uint8)
        mask = cv2.morphologyEx(ink, cv2.MORPH_OPEN, kernel)
        _,_,stats,_ = cv2.connectedComponentsWithStats(mask)
        return sorted(int(x if not horizontal else y) for x,y,bw,bh,_ in stats[1:]
                      if (bw >= .65*w and bh <= .01*h if horizontal else bh >= .4*h and bw <= .01*w))
    xs,ys = rules(False),rules(True)
    if len(xs)!=5 or not 4<=len(ys)<=125 or min(np.diff(xs))<.035*w or min(np.diff(ys))<8:
        return None
    heading=defaultdict(list)
    for word in words(gray[:ys[0]],6,"eng"):
        heading[word["line"]].append(word["text"])
    if not any(titled_place(" ".join(line),place) for line in heading.values()):
        return []
    cols=[]
    for column,(left,right) in enumerate(zip(xs,xs[1:])):
        crop = gray[ys[0]:ys[-1],left+3:right-1].copy()
        for edge in ys:
            index=edge-ys[0]
            crop[max(0,index-2):index+4] = 255
        data=words(crop,6,source_languages() if column==1 else "eng")
        numeric=words(crop,6,"eng",digits=True) if column==0 else []
        col=[]
        for i,(top,bottom) in enumerate(zip(ys,ys[1:])):
            def at_height(items):
                return " ".join(v["text"] for v in items if top<=ys[0]+v["y"]+v["h"]/2<bottom)
            cell=at_height(data)
            if column==0 and i:
                num=at_height(numeric)
                cell=num if num.isdigit() and (not cell.isdigit() or cell==num) else ""
            col.append(cell)
        cols.append(col)
    headers=[normalized(c[0]) for c in cols]
    if cols[0][0].strip()!="#" or headers[1:3]!=["route name","grade"] or not any(s in headers[3] for s in ("details","description")):
        return []
    recovered=printed_grade_cells(gray,xs,ys,cols[2])
    # A bad grade glyph does not erase the numbered row. An unread grade
    # cannot confirm or contradict a catalogue or photographic grade.
    return [dict(number=n.strip(), name=name.strip(), grade=g.strip() if GRADE.fullmatch(g.strip()) else recovered.get(i),
                 gradeMethod="same-sheet glyphs" if i in recovered else "column OCR",rawGrade=g.strip(), description=desc,
                 box=[xs[0]/w,ys[i]/h,xs[-1]/w,ys[i+1]/h])
            for i,(n,name,g,desc) in enumerate(zip(*cols)) if i and n.strip().isdigit() and name.strip()]


def list_rows(gray, place):
    h,w=gray.shape
    by_line=defaultdict(list)
    # eng is present in every reader image. Use Portuguese accents when the language is installed.
    for word in words(gray,6,source_languages()):
        by_line[word["line"]].append(word)
    rows=[]
    in_section=False
    for line in by_line.values():
        text=" ".join(v["text"] for v in line)
        if titled_place(text,place):
            if in_section:
                return []
            in_section=True
            continue
        if not in_section:
            continue
        box=[min(v["x"] for v in line)/w,min(v["y"] for v in line)/h,
             max(v["x"]+v["w"] for v in line)/w,max(v["y"]+v["h"] for v in line)/h]
        match=LIST_ROW.match(text)
        if match:
            number,name,body=match.groups()
            grade=LEADING_GRADE.match(body)
            rows.append(dict(number=number,name=name,grade=grade[1] if grade else None,
                             rawGrade=(body.split() or [""])[0].rstrip(".,"),
                             description=grade[2] if grade else body,box=box))
        elif rows:
            if re.match(r"^\d+[.)]?\s+",text) or text.isupper():
                break
            rows[-1]["description"]+=" "+text
            rows[-1]["box"]=[min(a,b) if i<2 else max(a,b) for i,(a,b) in enumerate(zip(rows[-1]["box"],box))]
    return rows


def read_rows(rgb, place):
    gray=cv2.cvtColor(rgb,cv2.COLOR_RGB2GRAY)
    rows=ruled_rows(gray,place)
    if rows is None:
        rows=list_rows(gray,place)
    numbers=[int(r["number"]) for r in rows]
    if len(numbers)<2 or numbers!=sorted(set(numbers)):
        return []
    return rows


def name_key(text):
    return "".join(normalized(text or "").split())


def bind_sheets(docs, entries, plates, original_rgb, *, version=None):
    """Retain the printed sheet number. A bijective name within the place supplies the catalogue number."""
    from rockingest_engine.source_imports import module_revision
    from website_photo_sources import stored_reading,retain_reading
    editions=[{b["galleryItem"]["index"]+1:b["galleryItem"] for b in d["blocks"] if b.get("galleryItem")} for d in docs]
    urls={d["url"] for d in docs}
    if {d["language"] for d in docs}!={"pt","en"}:
        return {}
    places={e["place"] for e in entries}
    bindings=defaultdict(list)
    for slot,plate in plates.items():
        gallery=plate["gallery"]
        if not DESCRIPTION.search(normalized(gallery["title"])) or any(
                any(p.get(slot,{}).get(k)!=gallery[k] for k in ("slug","title","caption")) for p in editions):
            continue
        scope=[p for p in places if titled_place(gallery["title"],p)]
        if len(scope)!=1:
            continue
        place,=scope
        original=plate["reading"]["originalSha256"]
        basis=dict(originalSha256=original,place=place,reader=module_revision(("website_description_sheets",
                   "website_rock_faces","rockingest_engine.web_sector_reading"))) if version else {}
        rows=stored_reading(version,"source_description_sheet",basis) if version else None
        if rows is None:
            rows=read_rows(original_rgb(slot),place)
            if version:
                retain_reading(version,"source_description_sheet",basis,rows)
        plate["reading"]["descriptionRows"]=rows
        catalog=defaultdict(list)
        for e in entries:
            if e["place"]==place and e["name"]:
                catalog[name_key(e["name"])].append(e)
        for row in rows:
            key=name_key(row["name"])
            matches=catalog.get(key,[])
            if len(matches)!=1 or sum(name_key(r["name"])==key for r in rows)!=1:
                continue
            entry,=matches
            if (not entry.get("table") or {r["citation"]["sourceUrl"] for r in entry["table"]}!=urls or
                    len({r["publisherRecord"]["sourceRowId"] for r in entry["table"]})!=1):
                continue
            bindings[place,entry["label"]].append(dict(**row,slot=slot,originalSha256=original,
                       catalogueNumber=entry["label"],sourceRowId=entry["table"][0]["publisherRecord"]["sourceRowId"]))
    return dict(bindings)
