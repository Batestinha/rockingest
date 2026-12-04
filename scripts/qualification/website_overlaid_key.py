"""Read small swatch keys printed on a photograph, without tracing their routes."""
from collections import Counter, defaultdict
import csv
from io import BytesIO, StringIO
import os
import re
import subprocess
from subprocess import TimeoutExpired
from time import monotonic

import cv2
import numpy as np
from PIL import Image

from rockingest_engine.web_sector_reading import normalized
from website_composite_panels import box_match, colour_contrasts, numeral_tiles
from website_description_sheets import source_languages, words

RECIPE = "overlaid-photo-swatch-key-v2"
ROW = re.compile(r"([0-9]{1,3}|[A-Z])\s*[-–—.)]\s*([^\W\d_].*)")
NUMBER = re.compile(r"[1-9][0-9]{0,2}")


def pigments(rgb):
    fields = colour_contrasts(rgb)
    fields["magenta"] = np.minimum(rgb[:,:,0],rgb[:,:,2]).astype(np.int16)-rgb[:,:,1]
    return fields


def swatch_column(rgb, gray, crop):
    """Find repeated, evenly pitched coloured bullets independent of their text."""
    left, top, right, bottom = crop
    tile = gray[top:bottom,left:right]
    tile_rgb = rgb[top:bottom,left:right]
    h,w = gray.shape
    detail = cv2.morphologyEx(tile,cv2.MORPH_TOPHAT,np.ones((7,11),np.uint8))
    _,_,stats,_ = cv2.connectedComponentsWithStats(np.uint8((np.ptp(tile_rgb,axis=2)>55)&(detail>12)))
    parts=[(int(x+left),int(y+top),int(x+a+left),int(y+b+top)) for x,y,a,b,size in stats[1:]
           if 2<=a<=max(8,round(.009*w)) and 2<=b<=max(6,round(.007*h)) and 4<=size<=.72*a*b+7]
    if len(parts)>240:
        return None
    chains=set()
    tolerance=max(2,round(.0025*w))
    for x in {p[0] for p in parts}:
        aligned=sorted((p for p in parts if abs(p[0]-x)<=tolerance),key=lambda p:p[1])
        y=np.array([(p[1]+p[3])/2 for p in aligned])
        gaps=np.diff(y)
        for step in {round(gap,1) for gap in gaps if .009*h<=gap<=.034*h}:
            chain=[]
            for i,part in enumerate(aligned):
                if chain and not any(abs(gaps[i-1]-n*step)<=.22*step for n in (1,2)):
                    if 5<=len(chain)<=32:
                        chains.add(tuple(chain))
                    chain=[]
                chain.append(part)
            if 5<=len(chain)<=32:
                chains.add(tuple(chain))
    if not chains:
        return None
    ranked=sorted(chains,key=lambda p:(-len(p),p))
    bullets=ranked[0]
    if any(len(x)==len(bullets) and len(set(x)&set(bullets))<len(bullets)-1 for x in ranked[1:]):
        return None
    ys=np.array([(box[1]+box[3])/2 for box in bullets])
    spacing=float(np.median(np.diff(ys)))
    text_left=max(box[2] for box in bullets)-1
    bounds=[text_left,max(top,int(ys[0]-.9*spacing)),right,min(bottom,int(ys[-1]+.8*spacing)+1)]
    if bounds[2]-bounds[0]<3*spacing:
        return None
    return bounds,bullets,ys,spacing


def optical_words(image, mode, language, deadline):
    remaining=deadline-monotonic()
    if remaining<=0:
        raise TimeoutExpired("overlaid photo key",0)
    return words(image,mode,language,timeout=min(3,remaining))


def native_row_frame(bounds, ys, index, spacing):
    left,top,right,bottom=bounds
    y=ys[index]
    upper=round(y-.61*spacing)
    lower=round(y+.39*spacing)
    if index:
        upper=max(upper,round((ys[index-1]+y)/2-.11*spacing))
    if index+1<len(ys):
        lower=min(lower,round((y+ys[index+1])/2-.11*spacing))
    return [left,max(top,upper),min(right,round(left+9.1*spacing)),min(bottom,lower)]


def row_page(tile, resize):
    raster=cv2.resize(255-tile,None,fx=resize,fy=resize,interpolation=cv2.INTER_CUBIC)
    panel=cv2.copyMakeBorder(raster,5,6,12,12,cv2.BORDER_CONSTANT,value=240)
    # Text-block recognition handles tiny, blurred lettering better than a
    # single-line page. All text in this page comes from this one native row.
    return Image.fromarray(np.concatenate([panel]*4))


def isolated_pages(pages, deadline):
    buffer=BytesIO()
    pages[0].save(buffer,format="TIFF",save_all=True,append_images=pages[1:],compression="tiff_deflate")
    # Each row variant is an independent page. Disable document and
    # classifier learning so an edited row cannot affect another page's OCR.
    result=subprocess.run(["tesseract","stdin","stdout","-l",source_languages(),"--psm","6",
                           "-c","classify_enable_learning=0","-c","classify_enable_adaptive_matcher=0",
                           "-c","tessedit_enable_doc_dict=0","tsv"],input=buffer.getvalue(),
                          capture_output=True,check=True,timeout=max(0,deadline-monotonic()),
                          env={**os.environ,"OMP_THREAD_LIMIT":"1"})
    recorded=defaultdict(list)
    for word in csv.DictReader(StringIO(result.stdout.decode()),delimiter="\t",quoting=csv.QUOTE_NONE):
        if word["level"]=="5" and word["text"].strip():
            recorded[int(word["page_num"])-1].append({"text":word["text"],"confidence":float(word["conf"]),
                            "x":int(word["left"]),"y":int(word["top"]),"w":int(word["width"]),"h":int(word["height"])})
    return recorded


def row_observation(tokens, frame, spacing, method, resize, panel_height):
    observations=defaultdict(list)
    for token in tokens:
        row=(token["y"]+token["h"]//2)//panel_height
        top=token["y"]-row*panel_height-5
        if 0<=row<4:
            observations[row].append({**token,"x":token["x"]-12,"y":top})
    left,top,right,bottom=frame
    candidates=defaultdict(list)
    for tokens in observations.values():
        line=[]
        for token in sorted(tokens,key=lambda value:value["x"]):
            if line and token["x"]-line[-1]["x"]-line[-1]["w"]>spacing*resize:
                break
            if normalized(token["text"]):
                line.append(token)
        if not line or line[0]["x"]>.75*spacing*resize or line[0]["confidence"]<42:
            continue
        text=" ".join(v["text"] for v in line)
        match=ROW.fullmatch(re.sub(r"^[^\w]+", "",text))
        if not match:
            continue
        label,name=match.groups()
        if not normalized(name) or (label.isdecimal() and not NUMBER.fullmatch(label)):
            continue
        box=[max(left,left+min(v["x"] for v in line)//resize),max(top,top+min(v["y"] for v in line)//resize),
             left+int(np.ceil(max(v["x"]+v["w"] for v in line)/resize)),
             min(bottom,top+int(np.ceil(max(v["y"]+v["h"] for v in line)/resize)))]
        if box[2]>right-.4*spacing:
            continue
        candidates[label,normalized(name)].append({"label":label,"name":name,"text":text,"box":box,"method":method})
    agreed=[v[0] for v in candidates.values() if len(v)>=2 or len(observations)==1]
    return agreed[0] if len(agreed)==1 else None


def read_column(gray, bounds, bullets, ys, spacing, fields, deadline):
    frames=[native_row_frame(bounds,ys,index,spacing) for index in range(len(bullets))]
    pages,methods=[],[]
    for index,(left,top,right,bottom) in enumerate(frames):
        tile=gray[top:bottom,left:right]
        if not tile.size:
            continue
        detail=cv2.morphologyEx(tile,cv2.MORPH_TOPHAT,np.ones((7,11),np.uint8))
        frame=frames[index]
        shift=max(1,round(.23*spacing))
        shifted=[left+shift,top,right,bottom]
        variants=[("inverted-3x",3,tile,frame),("inverted-4x",4,tile,frame),
                  ("local-light-3x",3,detail,frame),("local-light-4x",4,detail,frame),
                  ("inverted-trimmed-3x",3,tile[:,shift:],shifted),
                  ("local-light-trimmed-4x",4,detail[:,shift:],shifted)]
        for method,scale,raster,own_frame in variants:
            page=row_page(raster,scale)
            pages.append(page)
            methods.append((index,method,scale,own_frame,page.height//4))
    tokens=isolated_pages(pages,deadline) if pages else {}
    grouped=defaultdict(list)
    for page,(index,method,scale,frame,panel_height) in enumerate(methods):
        if obs:=row_observation(tokens.get(page,()),frame,spacing,method,scale,panel_height):
            grouped[index].append(obs)
    rows,unread=[],[]
    for index,(a,b,A,B) in enumerate(bullets):
        frame=frames[index]
        samples=grouped[index]
        readings=defaultdict(list)
        for obs in samples:
            readings[obs["label"],normalized(obs["name"])].append(obs)
        agreed=[v for v in readings.values() if len(v)>=2 and all(box_match(v[0]["box"],a["box"]) for a in v[1:])]
        if len(agreed)!=1:
            unread.append({"swatchBox":[a,b,A,B],"nativeRowBox":frame,"observations":samples})
            continue
        confirmed,=agreed
        reading=confirmed[0]
        label=reading["label"]
        measures=sorted((float(np.quantile(field[b:B,a:A],.8)),paint) for paint,field in fields.items())
        strength,pigment=measures[-1]
        rows.append({**{k:reading[k] for k in ("label","name","box")},
                     "namespace":"number" if label.isdecimal() else "letter","swatchBox":[a,b,A,B],
                     "nativeRowBox":frame,"pigment":pigment if strength>=40 and strength-measures[-2][0]>=15 else None,
                     "observations":confirmed})
    return rows,unread


def photo_numerals(fields, gray, columns, deadline):
    """Independently read lower-frame pigment glyphs outside every key column."""
    h,w=gray.shape
    allowed=np.zeros_like(gray,dtype=bool)
    allowed[int(.5*h):int(.975*h)] = True
    for col in columns:
        left,top,right,bottom=col["box"]
        allowed[max(0,top-5):bottom+5,max(0,left-12):right]=False
    targets=defaultdict(set)
    for col in columns:
        for row in col["rows"]:
            if row["namespace"]=="number" and row["pigment"]:
                targets[row["pigment"]].add(row["label"])
    result=[]
    for paint,numbers in sorted(targets.items()):
        contrast=fields[paint]
        spec=np.uint8((contrast>=19)&allowed&(gray>=40))
        tiles=numeral_tiles(spec,(max(5,round(.010*h)),max(10,round(.025*h)))) or ()
        # Textures and continuous strokes must not expand the OCR work without bound.
        tight=[box for box,_ in tiles if box[2]-box[0]>=.33*(box[3]-box[1])]
        if len(tight)>24:
            continue
        for x,y,X,Y in tight:
            # Never certify a clipped prefix of a longer on-photo glyph.
            # Adjacent paint in its baseline band can be a decimal or suffix.
            margin=max(3,round(.67*(Y-y)))
            lateral=np.count_nonzero(spec[y:Y,max(0,x-margin):x])+np.count_nonzero(spec[y:Y,X:X+margin])
            if lateral>=max(3,round(.30*(Y-y))):
                continue
            patch=contrast[y:Y,x:X]
            samples=[]
            for mode,threshold in ((7,19),(8,24)):
                pixels=np.where(patch>=threshold,0,255).astype(np.uint8)
                enlarged=cv2.resize(pixels,None,fx=6,fy=6,interpolation=cv2.INTER_NEAREST)
                raster=cv2.copyMakeBorder(enlarged,12,12,12,12,cv2.BORDER_CONSTANT,value=255)
                values=optical_words(raster,mode,"eng",deadline)
                if len(values)!=1 or values[0]["confidence"]<72 or not NUMBER.fullmatch(values[0]["text"]):
                    break
                samples.append({"text":values[0]["text"],"confidence":values[0]["confidence"],
                                "contrastThreshold":threshold,"segmentationMode":mode})
            if len(samples)==2 and samples[0]["text"]==samples[1]["text"] and samples[0]["text"] in numbers:
                result.append({"namespace":"number","label":samples[0]["text"],"pigment":paint,
                               "box":[x,y,X,Y],"observations":samples})
    return result


def read(rgb, sha):
    """Recognize corner swatch legends on bounded, single-frame photographs."""
    h,w=rgb.shape[:2]
    if not (360<=w<=1800 and 280<=h<=1450 and .85<=w/h<=2.4):
        return None
    gray=cv2.cvtColor(rgb,cv2.COLOR_RGB2GRAY)
    top,bottom=round(.59*h),round(.98*h)
    corners=[(round(a*w),top,round(b*w),bottom) for a,b in ((.01,.18),(.82,.99))]
    candidates=[(corner,col) for corner in corners if (col:=swatch_column(rgb,gray,corner))]
    if not candidates:
        return None
    fields=pigments(rgb)
    deadline=monotonic()+26
    columns=[]
    for corner,(bounds,bullets,ys,spacing) in candidates:
        try:
            rows,unread=read_column(gray,bounds,bullets,ys,spacing,fields,deadline)
        except TimeoutExpired:
            rows,unread=[],[{"swatchBox":box,"reason":"optical_timeout"} for box in bullets]
        counts=Counter(row["namespace"] for row in rows)
        column={"box":[corner[0],bounds[1],bounds[2],bounds[3]],"rows":[],"unreadRows":unread}
        families=counts.most_common()
        if families and families[0][1]>=3 and (len(families)==1 or families[0][1]>=2*families[1][1]):
            column["namespace"]=families[0][0]
        for row in rows:
            if row["namespace"]==column.get("namespace"):
                column["rows"].append(row)
            else:
                unread.append({"swatchBox":row["swatchBox"],"observations":row["observations"],
                               "reason":"key_namespace_unverified"})
        columns.append(column)
    try:
        numerals=photo_numerals(fields,gray,columns,deadline)
        photo_issue=None
    except TimeoutExpired:
        numerals,photo_issue=[],"overlaid_photo_numeral_timeout"
    return {"recipe":RECIPE,"originalSha256":sha,"pixels":[w,h],"columns":columns,"numerals":numerals,
            **({"numeralIssue":photo_issue} if photo_issue else {})}
