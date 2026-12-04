"""Read a side key on a drawn topo without assigning any drawn branch."""
from collections import Counter
import re
from subprocess import TimeoutExpired
from time import monotonic

import cv2
import numpy as np

from rockingest_engine.web_sector_reading import normalized
from website_description_sheets import GRADE, source_languages, words

RECIPE = "outlined-number-side-legend-v1"
MAX_ROWS = 32
PARTICLES = {"a", "as", "o", "os", "e", "de", "da", "das", "do", "dos"}
NOMINAL_ENDING = re.compile(r"(?:[aeo]s?|at[ao]s?)$")


def name_tokens(text):
    # Account for particles and the printed pre-reform -cção spelling, while
    # requiring the same ordered substantive words in both sources.
    return tuple(re.sub(r"cc(a[ou]|oes)$", r"c\1", w) for w in normalized(text).split() if w not in PARTICLES)


def matching_nominal_forms(printed, catalogue):
    if len(printed)!=len(catalogue):
        return False
    words=list(zip(printed,catalogue,strict=True))
    changed=[(a,b) for a,b in words if a!=b]
    if len(changed)!=1 or not any(a==b and len(a)>=6 for a,b in words):
        return False
    a,b=changed[0]
    stem=NOMINAL_ENDING.sub("",a)
    return len(stem)>=8 and stem!=a and stem!=b and NOMINAL_ENDING.sub("",b)==stem


def identity_method(printed, entry):
    name=normalized(printed["name"])
    code=name_tokens(printed["name"])
    rows=entry["table"]
    names=[row["fields"].get("Route Name","") for row in rows]
    if len(code)<2 or not all(names) or any(row["fields"].get("#")!=entry["label"] for row in rows):
        return None
    if all(normalized(value)==name for value in [entry["name"],*names]):
        return "exact_named_key_row"
    grade=printed.get("grade")
    tokens={name_tokens(value) for value in [entry["name"],*names]}
    if (len(tokens)!=1 or not grade or any(re.sub(r"\s+","",row["fields"].get("Grade","")).casefold()!=grade.casefold()
                                           for row in rows)):
        return None
    catalogue,=tokens
    if catalogue==code:
        return "ordered_substantive_words_and_printed_grade"
    if matching_nominal_forms(code,catalogue):
        return "nominal_ending_with_exact_word_and_printed_grade"
    return None


def outlined_circles(gray):
    span=min(gray.shape)
    window=max(15,round(span*.029)//2*2+1)
    ink=cv2.adaptiveThreshold(gray,255,cv2.ADAPTIVE_THRESH_GAUSSIAN_C,cv2.THRESH_BINARY_INV,window,9)
    outlines,relations=cv2.findContours(ink,cv2.RETR_CCOMP,cv2.CHAIN_APPROX_SIMPLE)
    if relations is None:
        return []
    circles=[]
    for outline, relation in zip(outlines,relations[0],strict=True):
        x,y,w,h=cv2.boundingRect(outline)
        if (relation[2]<0 or not .009*span<=min(w,h)<=.051*span or not .78<w/h<1.24 or
                not .63<cv2.contourArea(outline)/(w*h)<.88 or
                not .30<cv2.contourArea(outlines[relation[2]])/(w*h)<.74):
            continue
        circles.append((x+w/2,y+h/2,(w+h)/2))
    return circles


def key_columns(gray, circles):
    h,w=gray.shape
    columns={}
    for x,_,diameter in circles:
        if not (x<.24*w or .70*w<x<.90*w):
            continue
        cluster=sorted(j for j,(other,_,d) in enumerate(circles)
                       if abs(other-x)<.25*diameter and .77*diameter<=d<=1.27*diameter)
        if len(cluster)<4:
            continue
        height=sorted(circles[j][1] for j in cluster)
        if height[-1]-height[0]<3.2*diameter or min(np.diff(height))<.79*diameter:
            continue
        outside=[cx for cx,cy,d in circles if abs(cx-x)>.11*w and .75*diameter<d<1.26*diameter]
        if len(outside)<3 or max(outside)-min(outside)<.15*w:
            continue
        columns[tuple(cluster)]=(x,height,float(np.median([circles[j][2] for j in cluster])))
    for ids,(x,height,diameter) in columns.items():
        if any(set(ids)<set(other) for other in columns):
            continue
        a,b=max(0,round(x-1.10*diameter)),min(w,round(x+1.10*diameter))
        y,z=max(0,round(height[0]-1.5*diameter)),min(h,round(height[-1]+1.6*diameter))
        found=cv2.HoughCircles(cv2.medianBlur(gray[y:z,a:b],3),cv2.HOUGH_GRADIENT,1,.76*diameter,param1=75,param2=16,
                              minRadius=round(.36*diameter),maxRadius=round(.60*diameter))
        if found is None:
            continue
        rings=sorted([(round(u+a),round(v+y)) for u,v,_ in found[0] if abs(u+a-x)<.32*diameter],key=lambda p:p[1])
        if (len(rings)<len(ids) or any(min(abs(v-cy) for _,v in rings)>.23*diameter for cy in height) or
                any(step>2.25*diameter for step in np.diff([v for _,v in rings]))):
            continue
        yield rings,diameter,w if x>.5*w else round(.40*w)


def ocr(tile, mode, language, deadline):
    remaining=deadline-monotonic()
    if remaining<=0:
        raise TimeoutExpired("side-legend OCR",0)
    padded=cv2.copyMakeBorder(tile,14,14,14,14,cv2.BORDER_CONSTANT,value=255)
    return words(padded,mode,language,timeout=min(2.5,remaining))


def read_text(tile, deadline):
    _,bw=cv2.threshold(tile,0,255,cv2.THRESH_BINARY|cv2.THRESH_OTSU)
    bw=cv2.resize(bw,None,fx=1.5,fy=1.5,interpolation=cv2.INTER_CUBIC)
    enhanced=cv2.createCLAHE(clipLimit=1.6,tileGridSize=(4,2)).apply(tile)
    enhanced=cv2.resize(enhanced,None,fx=1.5,fy=1.5,interpolation=cv2.INTER_CUBIC)
    votes=Counter()
    observations=[]
    for method,image,layout in (("binary-block",bw,6),("binary-words",bw,11),("local-contrast",enhanced,11)):
        found=ocr(image,layout,source_languages(),deadline)
        text=" ".join(word["text"] for word in sorted(found,key=lambda w:(w["line"],w["x"]))).strip(" |")
        observations.append({"method":method,"text":text})
        name,separator,grade=text.rpartition(":")
        grade=re.sub(r"\s+","",grade)
        if separator and len(name_tokens(name))>=2 and GRADE.fullmatch(grade):
            votes[normalized(name),grade.casefold()]+=1
            observations[-1].update(name=name.strip(),grade=grade,rawGrade=text.rpartition(":")[2].strip())
    if len(votes)==1 and max(votes.values())>=2:
        return next(v for v in observations if "grade" in v),observations
    return None,observations


def hooked_stem(ink):
    """The printed digit 1 has a top-left flag and one upright lower stem."""
    h,w=ink.shape
    if not .30<w/h<.64 or h<9:
        return False
    rows=[np.flatnonzero(row) for row in ink]
    if any(not len(row) for row in rows):
        return False
    lower=rows[round(.47*h):]
    return (min(r[-1] for r in lower)>=.61*w and np.ptp([r.mean() for r in lower])<=.23*w and
            max(len(row) for row in lower)<=.55*w and any(row[0]<=.15*w for row in rows[:round(.46*h)]) and
            rows[0][0]>.24*w)


def read_numeral(gray, x, y, diameter, deadline):
    radius=max(3,round(.46*diameter))
    if min(x,y)<radius or x+radius>=gray.shape[1] or y+radius>=gray.shape[0]:
        return None,[]
    tile=gray[y-radius:y+radius+1,x-radius:x+radius+1]
    yy,xx=np.ogrid[-radius:radius+1,-radius:radius+1]
    inside=np.hypot(xx,yy)<=.41*diameter
    background=np.percentile(tile[inside],85)
    readings=[]
    for fraction in (.405,.435,.465):
        _,ids,stats,_=cv2.connectedComponentsWithStats(np.uint8(inside&(tile<background*fraction)))
        parts=sorted((a,b,w,h,j) for j,(a,b,w,h,n) in enumerate(stats[1:],1)
                     if n>=.005*diameter**2 and .33*diameter<=h<=.74*diameter)
        if not 1<=len(parts)<=3:
            continue
        digits=[]
        for a,b,w,h,j in parts:
            glyph=ids[b:b+h,a:a+w]==j
            if hooked_stem(glyph):
                digits.append("1")
                continue
            bitmap=cv2.resize(np.uint8(~glyph)*255,None,fx=4,fy=4,interpolation=cv2.INTER_NEAREST)
            def digit(layout):
                return {v["text"] for v in ocr(bitmap,layout,"eng",deadline)
                        if re.fullmatch(r"[0-9]",v["text"]) and v["confidence"]>=65}
            same=digit(8) or digit(10)
            if len(same)!=1:
                break
            digits.append(next(iter(same)))
        else:
            readings.append({"contrast":fraction,"digits":"".join(digits)})
    identities=Counter(item["digits"] for item in readings)
    return (next(iter(identities)) if len(identities)==1 and max(identities.values())>=2 else None),readings


def drawing_grades(gray, left, right, deadline):
    tile=gray[:,left:right]
    scale=min(1.,2200/max(tile.shape))
    if scale<1:
        tile=cv2.resize(tile,None,fx=scale,fy=scale,interpolation=cv2.INTER_AREA)
    _,binary=cv2.threshold(tile,0,255,cv2.THRESH_BINARY|cv2.THRESH_OTSU)
    passes=[]
    for raster,mode in ((tile,12),(binary,11)):
        remaining=deadline-monotonic()
        if remaining<=0:
            raise TimeoutExpired("drawing-grade OCR",0)
        passes.append([v for v in words(raster,mode,source_languages(),timeout=min(3,remaining))
                       if v["confidence"]>=58 and GRADE.fullmatch(v["text"]) and v["text"]!="?"])
    result=[]
    for v in passes[0]:
        if not any(other["text"].casefold()==v["text"].casefold() and
                   max(abs(v["x"]-other["x"]),abs(v["y"]-other["y"]))<=.35*v["h"] for other in passes[1]):
            continue
        x,y=v["x"],v["y"]
        result.append({"text":v["text"],"box":[left+round(x/scale),round(y/scale),
                       left+round((x+v["w"])/scale),round((y+v["h"])/scale)]})
    return result


def read(rgb, sha):
    h,w=rgb.shape[:2]
    if not (min(w,h)>=350 and w*h<=22_000_000 and 1.16<=w/h<=2.6):
        return None
    gray=cv2.cvtColor(rgb,cv2.COLOR_RGB2GRAY)
    scale=min(1.,1800/w)
    analysis=cv2.resize(gray,None,fx=scale,fy=scale,interpolation=cv2.INTER_AREA) if scale<1 else gray
    circles=outlined_circles(analysis)
    if len(circles)>350:
        return None
    candidates=list(key_columns(analysis,circles))
    if not candidates:
        return None
    base={"recipe":RECIPE,"originalSha256":sha,"pixels":[w,h]}
    if len(candidates)!=1:
        return {**base,"rows":[],"issue":"historical_side_legend_column_ambiguous"}
    rings,diameter,right=candidates[0]
    if len(rings)>MAX_ROWS:
        return {**base,"rows":[],"issue":"historical_side_legend_row_limit","rowCount":len(rings)}
    deadline=monotonic()+20
    found=[]

    def to_native(bounds):
        return [round(coord/scale) for coord in bounds]

    for i,(x,y) in enumerate(rings):
        top=max(0,round(y-.54*diameter))
        next_top=rings[i+1][1]-.52*diameter if i+1<len(rings) else y+.83*diameter
        left=round(x+.65*diameter)
        bottom=min(analysis.shape[0],round(min(next_top,y+1.15*diameter)))
        if right-left<3*diameter or bottom-top<.70*diameter:
            continue
        X,Y,Z,W=to_native((left,top,right,bottom))
        glyph_box=to_native((x-.51*diameter,y-.51*diameter,x+.51*diameter,y+.51*diameter))
        try:
            text,observations=read_text(gray[Y:W,X:Z],deadline)
            numeral,numeric=read_numeral(analysis,x,y,diameter,deadline)
        except TimeoutExpired:
            return {**base,"rows":found,"issue":"historical_side_legend_ocr_timeout"}
        found.append({"rowBox":[X,Y,Z,W],"outlineBox":glyph_box,"observations":observations,
                      "number":numeral,"numericObservations":numeric,
                      **({k:text[k] for k in ("name","grade","rawGrade","text")} if text else {})})
    if not any(row.get("name") for row in found):
        if sum(any(obs.get("grade") not in (None,"?") for obs in row["observations"]) for row in found)>=2:
            return {**base,"rows":found,"issue":"historical_side_legend_key_text_unverified"}
        return None
    # Labels in the artwork remain unassigned. They may disagree with the
    # nearby printed key and cannot establish a route without its full stroke.
    left,right=to_native((0,min(x for x,_ in rings)-.55*diameter) if right==analysis.shape[1]
                         else (right,analysis.shape[1]))
    try:
        grades=drawing_grades(gray,left,right,monotonic()+6)
    except TimeoutExpired:
        return {**base,"rows":found,"drawingGradeIssue":"historical_drawing_grade_ocr_timeout"}
    return {**base,"rows":found,"unassignedDrawingGrades":grades[:32],
            **({"unassignedDrawingGradeCount":len(grades)} if len(grades)>32 else {})}
