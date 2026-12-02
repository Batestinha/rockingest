"""Read the white grade beside a numbered route start from the source photograph."""
import csv
import io
import math
import re
import subprocess

import cv2
import numpy as np

GRADE = re.compile(r"(?:[1-9][a-cA-C][+-]?|[IVX]+[+-]?)")
ARABIC = r"[1-9][a-c][+-]?"
ROMAN = r"(?:VIII|VII|VI|IV|IX|III|II|I|V|X)[+-]?"
ANNOTATION = re.compile(rf"(?i:{ARABIC}(?:/(?:{ARABIC}|[a-c][+-]?))?(?:\(dropoff\))?|proj\.?)|{ROMAN}")


def near_printed_colour(rgb, marks, box, radius):
    """Require pigment from a source number near an otherwise ambiguous Roman letter."""
    from numbered_web_photo import colour_mask
    h,w = rgb.shape[:2]
    x0,y0,x1,y1 = np.round(np.array(box)*[w,h,w,h]).astype(int)
    pad = max(2,round(1.7*radius))
    tile = rgb[max(0,y0-pad):min(h,y1+pad),max(0,x0-pad):min(w,x1+pad)]
    hsv = cv2.cvtColor(tile,cv2.COLOR_RGB2HSV)
    for colour in {m["colour"] for m in marks}:
        for mark in (m for m in marks if m["colour"]==colour):
            x,y = round(mark["x"]*w),round(mark["y"]*h)
            d = max(2,round(mark["radiusPixels"]*.53))
            disc = rgb[max(0,y-d):y+d+1,max(0,x-d):x+d+1]
            bits = colour_mask(cv2.cvtColor(disc,cv2.COLOR_RGB2HSV),colour)!=0
            if not bits.any():
                continue
            sample = np.median(disc[bits],axis=0)
            ink = (colour_mask(hsv,colour)!=0)&(np.max(np.abs(tile-sample),axis=2)<40)
            if np.count_nonzero(ink)>=max(3,.1*radius**2):
                return True
            break
    return False


def grade_key(value):
    """A publisher may space or hyphenate 'drop off' within the same grade."""
    return re.sub(r"drop-?off", "dropoff", re.sub(r"\s+", "", value), flags=re.I)


def unknown_annotations(rgb, marks, expected_count):
    """Read an inventory of question marks from actual white printing on the plate."""
    h,w = rgb.shape[:2]
    r = np.median([m["radiusPixels"] for m in marks])
    light = rgb.min(2)
    white = ((light>=204)&(np.ptp(rgb,axis=2)<35)).astype(np.uint8)
    for mark in marks:
        cv2.circle(white,(round(mark["x"]*w),round(mark["y"]*h)),round(1.13*mark["radiusPixels"]),0,-1)
    n,ids,stats,_ = cv2.connectedComponentsWithStats(white)
    flat = np.bincount(ids[light>=231],minlength=n)
    bright = flat>=.50*stats[:,cv2.CC_STAT_AREA]
    bright[0] = False
    _,_,widths,heights,areas = stats.T
    hooks = np.flatnonzero(bright & (.45*r<=widths) & (widths<=r) & (.6*r<=heights) & (heights<=1.18*r)
                          & (.13*r*r<=areas) & (areas<=.48*r*r))
    dots = np.flatnonzero(bright & (.16*r<=widths) & (widths<=.43*r) & (.14*r<=heights) & (heights<=.37*r)
                         & (.024*r*r<=areas) & (areas<=.09*r*r))
    if len(hooks)>80 or len(dots)>512:
        return []
    annotations = []
    attempted = 0
    for hook in hooks:
        x,y,bw,bh,_ = stats[hook]
        for dot in dots:
            dx,dy,dw,dh,_ = stats[dot]
            if not (.07*r<=dy-y-bh<=.39*r and x<=dx and dx+dw<=x+bw and abs(dx+dw/2-x-bw/2)<=.24*r):
                continue
            attempted += 1
            if attempted>2*expected_count:
                return []
            lower = dy+dh
            tile = ids[y:lower,x:x+bw]
            glyph = ((tile!=hook)&(tile!=dot)).astype(np.uint8)*255
            enlarged = cv2.resize(glyph,(max(1,round(bw*55/glyph.shape[0])),55),interpolation=cv2.INTER_CUBIC)
            field = cv2.copyMakeBorder(enlarged,18,18,18,18,cv2.BORDER_CONSTANT,value=255)
            data = cv2.imencode(".png",field)[1].tobytes()
            for mode in ("10","13"):
                run = subprocess.run(["tesseract","stdin","stdout","--psm",mode],input=data,
                                     capture_output=True,timeout=12,check=True)
                if run.stdout.decode().strip()!="?":
                    break
            else:
                annotations.append({"box":[x/w,y/h,(x+bw)/w,lower/h],"text":"?","recognized":True})
                if len(annotations)>expected_count:
                    return []
    return annotations if len(annotations)==expected_count else []


def printed_annotations(rgb, marks):
    """Locate flat white typography on a whole solid-colour numbered plate."""
    h,w = rgb.shape[:2]
    r = float(np.median([m["radiusPixels"] for m in marks]))
    light = rgb.min(axis=2)
    white = ((light >= 218) & (np.ptp(rgb,axis=2) < 28)).astype(np.uint8)
    for m in marks:
        cv2.circle(white,(round(m["x"]*w),round(m["y"]*h)),round(1.12*m["radiusPixels"]),0,-1)
    n,ids,stats,_ = cv2.connectedComponentsWithStats(white)
    flat = np.bincount(ids[light>249],minlength=n)
    keep = ((stats[:,4] >= r*r*.012) & (flat >= .22*stats[:,4]) &
            (stats[:,3] >= .09*r) & (stats[:,3] <= 1.95*r) &
            (stats[:,2] >= .05*r) & (stats[:,2] <= 1.9*r))
    keep[0] = False
    glyphs = keep[ids].astype(np.uint8)
    joined = cv2.dilate(glyphs,np.ones((max(1,round(.16*r)),max(1,round(1.22*r))),np.uint8))
    _,groups,boxes,_ = cv2.connectedComponentsWithStats(joined)
    locations = []
    for i,(x,y,bw,bh,_) in enumerate(boxes[1:],1):
        if bw < 1.3*r or bh < .55*r or bh > 2.45*r:
            continue
        crop = (groups[y:y+bh,x:x+bw] == i) & (glyphs[y:y+bh,x:x+bw] != 0)
        letters = np.unique(ids[y:y+bh,x:x+bw][crop])
        tall = sum(stats[k,3]>.49*r for k in letters)
        if not tall or (len(letters)>1 and tall<2):
            continue
        if len(locations)>=80:
            raise ValueError("numbered_photo_print_inventory_limit")
        ys,xs = np.nonzero(crop)
        x0,x1,y0,y1 = xs.min(),xs.max()+1,ys.min(),ys.max()+1
        glyph = crop[y0:y1,x0:x1].astype(np.uint8)
        box = [(x+x0)/w,(y+y0)/h,(x+x1)/w,(y+y1)/h]
        single = len(letters)==1
        if single and not near_printed_colour(rgb,marks,box,r):
            continue
        locations.append((glyph,box,single))
    annotations = []
    for glyph,box,single in locations:
        patch = cv2.resize((1-glyph)*255,(max(1,round(glyph.shape[1]*54/glyph.shape[0])),54),
                           interpolation=cv2.INTER_CUBIC)
        field = cv2.copyMakeBorder(patch,12,12,12,12,cv2.BORDER_CONSTANT,value=255)
        data = cv2.imencode(".png",field)[1].tobytes()
        run = subprocess.run(["tesseract","stdin","stdout","--psm","7"],input=data,
                             capture_output=True,timeout=12,check=True)
        text = run.stdout.decode().strip()
        if not ANNOTATION.fullmatch(grade_key(text)):
            # A second segmentation reads the printed pixels with the alphabet
            # of a grade or project annotation. It never receives a legend value.
            run = subprocess.run(["tesseract","stdin","stdout","--psm","8","-c",
                                  "tessedit_char_whitelist=0123456789abcABCIVX+-/().Projdropf "],
                                 input=data,capture_output=True,timeout=12,check=True)
            second = run.stdout.decode().strip()
            if ANNOTATION.fullmatch(grade_key(second)):
                text = second
        recognized = bool(ANNOTATION.fullmatch(grade_key(text)))
        roman = bool(re.fullmatch(ROMAN,grade_key(text)))
        if (single and not roman) or (roman and not near_printed_colour(rgb,marks,box,r)):
            continue
        annotations.append({"text":text,"recognized":recognized,"box":box})
    return annotations


def paired_annotations(reading):
    from numbered_web_photo import verified_number
    width,height = reading["pixels"]
    found = {}
    for word in reading["printing"]:
        if not word["recognized"]:
            continue
        x0,y0,x1,y1 = np.array(word["box"])*[width,height,width,height]
        options = {}
        for m in reading["marks"]:
            label = m.get("label")
            if not label or not verified_number(m):
                continue
            x,y,r = m["x"]*width,m["y"]*height,m["radiusPixels"]
            d = math.hypot(max(x0-x,x-x1,0),max(y0-y,y-y1,0))/r
            options[label] = min(d,options.get(label,math.inf))
        order = sorted((d,n) for n,d in options.items())
        if not order or order[0][0]>2.35 or (len(order)>1 and order[1][0]-order[0][0]<.65):
            # A grade can sit halfway along a stroke. Accept only a close
            # stroke with a reliable number and no competing nearby numeral.
            middle = np.array([(x0+x1)/2,(y0+y1)/2])
            radius = np.median([m["radiusPixels"] for m in reading["marks"]])
            alternatives = []
            for line in reading["lines"]:
                label = line["label"]
                if label not in options:
                    continue
                points = np.array(line["points"])*[width,height]
                v = np.diff(points,axis=0)
                t = np.clip(((middle-points[:-1])*v).sum(1)/np.maximum((v*v).sum(1),1e-12),0,1)
                nearest = points[:-1]+t[:,None]*v
                distance = np.linalg.norm(middle-nearest,axis=1).min()/radius
                # Long labels can be set alongside the stroke by their edge.
                delta = np.maximum(0,np.maximum([x0,y0]-nearest,nearest-[x1,y1]))
                gap = np.linalg.norm(delta,axis=1).min()/radius
                alternatives.append((gap,distance,label))
            alternatives.sort()
            if not alternatives:
                continue
            gap,center,label = alternatives[0]
            if (gap>1.05 or center>2.2 or (len(alternatives)>1 and alternatives[1][0]-gap<.45)
                    or any(n!=label and d<2.35 for n,d in options.items())):
                # Preserve a clear centre-based association on older plates.
                order=sorted((d,n) for _,d,n in alternatives)
                if (order[0][0]>1.5 or (len(order)>1 and order[1][0]-order[0][0]<.8)
                        or any(n!=order[0][1] and d<2.35 for n,d in options.items())):
                    continue
            else:
                order=[(gap,label)]
        found.setdefault(order[0][1],[]).append(word)
    return {label:{"grade":words[0]["text"],"box":words[0]["box"]} for label,words in found.items()
            if len({grade_key(v["text"]) for v in words})==1}


def grade_words(rgb, mark):
    height, width = rgb.shape[:2]
    x, y, r = mark["x"]*width, mark["y"]*height, mark["radiusPixels"]
    left, top = max(0, round(x-5*r)), max(0, round(y-8*r))
    right, bottom = min(width, round(x+7*r)), min(height, round(y+r))
    patch = rgb[top:bottom,left:right]
    if not patch.size:
        return []
    ink = (patch.min(axis=2) >= 218) & (np.ptp(patch, axis=2) < 28)
    yy,xx = np.ogrid[top:bottom,left:right]
    ink[(xx-x)**2+(yy-y)**2 < (1.2*r)**2] = False
    bitmap = ink.astype(np.uint8)*255
    _, ids, stats, _ = cv2.connectedComponentsWithStats(bitmap)
    valid = np.zeros_like(bitmap)
    for i, (lx,ty,w,h,area) in enumerate(stats[1:],1):
        if .24*r <= h <= 1.6*r and .10*r <= w <= 1.7*r and area >= r*r*.018:
            valid[ids == i] = 255
    joined = cv2.dilate(valid, np.ones((max(1,round(r*.13)),max(1,round(r*.48))),np.uint8))
    _,_,words,_=cv2.connectedComponentsWithStats(joined)
    results = []
    for lx,ty,w,h,area in words[1:]:
        if not (r <= w <= 5.5*r and .65*r <= h <= 1.75*r):
            continue
        original = valid[ty:ty+h,lx:lx+w]
        ys,xs = np.nonzero(original)
        if not len(xs):
            continue
        x0, y0, x1, y1 = int(xs.min()), int(ys.min()), int(xs.max()+1), int(ys.max()+1)
        glyphs = original[y0:y1,x0:x1]
        scale = 52 / glyphs.shape[0]
        field = cv2.resize(255-glyphs,(max(1,round(glyphs.shape[1]*scale)),52),interpolation=cv2.INTER_CUBIC)
        field = cv2.copyMakeBorder(field,12,12,12,12,cv2.BORDER_CONSTANT,value=255)
        ok,png = cv2.imencode(".png",field)
        if not ok:
            raise ValueError("Cannot encode grade crop")
        box=[(left+lx+x0)/width,(top+ty+y0)/height,(left+lx+x1)/width,(top+ty+y1)/height]
        readings = {}
        for mode in ("8","7"):
            run = subprocess.run(["tesseract","stdin","stdout","-l","eng","--psm",mode,"-c",
                                  "tessedit_char_whitelist=123456789abcABCIVX+-","tsv"],input=png.tobytes(),
                                 capture_output=True,timeout=12,check=True)
            for word in csv.DictReader(io.StringIO(run.stdout.decode()),delimiter="\t"):
                value=word["text"].strip()
                if word["level"] == "5" and GRADE.fullmatch(value):
                    readings[value] = max(readings.get(value,0.),float(word["conf"]))
        if len(readings) == 1:
            grade,confidence=next(iter(readings.items()))
            results.append({"grade":grade,"confidence":round(confidence,2),"box":box})
    return results


def remaining_labels(rgb, reading):
    """Resolve long grade words by elimination on a fully numbered single-pitch plate."""
    from numbered_web_photo import verified_number
    from rockingest_engine.web_sector_reading import caption_rows
    from website_clean_photo import station_interior
    known=reading.get("locatedGrades",{})
    marks=reading["marks"]
    labels={m["label"] for m in marks if verified_number(m)}
    lines={line["label"]:line for line in reading["lines"] if line.get("stationProof")}
    printed=[v["label"] for v in caption_rows(reading["caption"])]
    if not labels or len(labels)!=len(marks) or labels!=lines.keys() or sorted(labels)!=sorted(printed):
        return known
    words=[w for w in reading["printing"] if w["recognized"]]
    if (len(words)!=len(labels) or not set(known)<=labels or
            any(not station_interior(rgb,reading,w) for w in reading["printing"] if not w["recognized"])):
        return known
    owners={tuple(v["box"]) for v in known.values()}
    word_boxes={tuple(word["box"]) for word in words}
    if len(owners)!=len(known) or len(word_boxes)!=len(words) or not owners<=word_boxes:
        return known
    frame=np.asarray(reading["pixels"])
    radius=float(np.median([m["radiusPixels"] for m in marks]))
    unbound=[word for word in words if tuple(word["box"]) not in owners]
    possible={}
    for label in sorted(labels-known.keys()):
        p=np.asarray(lines[label]["points"])*frame
        vector=np.diff(p,axis=0)
        choices=set()
        for i,word in enumerate(unbound):
            low,high=np.asarray(word["box"]).reshape(2,2)*frame
            center=(low+high)/2
            t=np.clip(((center-p[:-1])*vector).sum(1)/np.maximum((vector*vector).sum(1),1e-10),0,1)
            nearest=p[:-1]+t[:,None]*vector
            gap=np.linalg.norm(np.maximum(0,np.maximum(low-nearest,nearest-high)),axis=1).min()
            if gap<=1.05*radius:
                choices.add(i)
        possible[label]=choices
    # Only a one-to-one assignment forced by the photograph may fill a gap.
    # Leave ambiguous cycles and any over-subscribed inventory unresolved.
    resolved={}
    while possible:
        singles={label:next(iter(words)) for label,words in possible.items() if len(words)==1}
        if not singles or any(not v for v in possible.values()) or len(set(singles.values()))!=len(singles):
            return known
        for label,i in singles.items():
            del possible[label]
            resolved[label]={"grade":unbound[i]["text"],"box":unbound[i]["box"]}
        for choices in possible.values():
            choices.difference_update(singles.values())
    return {**known,**resolved}


def registered_grades(raw, plate):
    """Associate one printed grade to its nearest traced route on an unambiguous plate."""
    from PIL import Image
    from rockingest_engine.web_sector_reading import caption_rows
    reading = plate["reading"]
    if "panorama" in reading:
        from website_panorama import attributed_grades
        return attributed_grades(reading)
    if "locatedGrades" in reading:
        return reading["locatedGrades"]
    if "printing" in reading:
        return paired_annotations(reading)
    lines = {line["label"]:line for line in reading.get("lines", [])}
    labels = [m["label"] for m in reading.get("marks", [])]
    if (not lines or reading.get("held") or len(set(labels)) != len(labels) or set(labels) != set(lines) or
            set(lines) != {r["label"] for r in caption_rows(plate["gallery"]["caption"])}):
        return {}
    with Image.open(io.BytesIO(raw)) as im:
        rgb = np.asarray(im.convert("RGB"))
    h,w = rgb.shape[:2]
    found = {}
    for m in reading["marks"]:
        for word in grade_words(rgb,m):
            if word["confidence"] < 65:
                continue
            x0,y0,x1,y1 = word["box"]
            centre = np.array([(x0+x1)*w/2,(y0+y1)*h/2])
            scores = []
            for label, line in lines.items():
                pts = np.array(line["points"])*[w,h]
                vec = np.diff(pts,axis=0)
                t = np.clip(np.sum((centre-pts[:-1])*vec,axis=1)/np.maximum(1e-8,np.sum(vec*vec,axis=1)),0,1)
                error = np.min(np.linalg.norm(pts[:-1]+vec*t[:,None]-centre,axis=1))
                scores.append((float(error),label))
            scores.sort()
            if scores[0][1] != m["label"] or scores[0][0] > 4*m["radiusPixels"]:
                continue
            if len(scores)>1 and scores[1][0]-scores[0][0] < m["radiusPixels"]*.4:
                continue
            found.setdefault(m["label"],[]).append(word)
    return {label:words[0] for label,words in found.items() if len(words)==1}
