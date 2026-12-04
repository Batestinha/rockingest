"""Localize digital paint and printed type on panoramic, multi-pitch route plates."""
import base64
import csv
import hashlib
import io
import re
import subprocess

import cv2
import numpy as np

from numbered_web_photo import verified_number

RECIPE = "numbered-pitch-panorama-v1"
INTERVAL_CLEANUP_RECIPE = "numbered-pitch-panorama-verified-interval-text-v2"
GRADE = re.compile(r"(?:[1-9][abc][+-]?|[IVX]+[+-]?|A[0-5][+-]?)", re.I)


def pitch_plate(legend, marks):
    return len(marks) >= 8 and sum("," in row["grade"] for row in legend) >= 2


def paint_core(rgb, sample):
    """Bound the RGB distance and saturation of the opaque ink of one pigment."""
    sample = np.array(sample, dtype=int)
    lo = np.clip(sample-36, 0, 255).astype(np.uint8)
    hi = np.clip(sample+36, 0, 255).astype(np.uint8)
    close = cv2.inRange(rgb, lo, hi)
    lead, tail = int(sample.argmax()), int(sample.argmin())
    contrast = cv2.subtract(rgb[...,lead], rgb[...,tail])
    return close & (contrast >= max(63, .64*(sample[lead]-sample[tail]))).astype(np.uint8)*255


def blended_pigment(hsv, hue, saturation, brightness):
    delta = cv2.absdiff(hsv[:,:,0],int(hue))
    return ((np.minimum(delta,180-delta)<=9)&(hsv[:,:,1]>=max(85,saturation*.42))&
            (hsv[:,:,2]>=max(60,brightness*.51)))


def palette(rgb, marks, original_width):
    h,w = rgb.shape[:2]
    hsv = cv2.cvtColor(rgb,cv2.COLOR_RGB2HSV)
    colours = {}
    for mark in marks:
        x,y = round(mark["x"]*w),round(mark["y"]*h)
        radius = max(2,round(.68*mark["radiusPixels"]*w/original_width))
        patch = rgb[y-radius:y+radius+1,x-radius:x+radius+1]
        sat = hsv[y-radius:y+radius+1,x-radius:x+radius+1,1]
        if patch.shape[:2] != (2*radius+1,2*radius+1):
            continue
        solid = patch[sat>=max(130,np.quantile(sat,.55))]
        if len(solid)>radius:
            colours.setdefault(mark["colour"],[]).append(np.median(solid,axis=0))
    pigments = {name:np.median(samples,axis=0).astype(int).tolist() for name,samples in colours.items()}
    # Other colours can identify belays or an approach. Locate small groups of
    # near-uniform, highly saturated ink before accounting for those colours.
    vivid = (hsv[:,:,1]>=200)&(hsv[:,:,2]>=185)
    histogram = np.bincount(hsv[:,:,0][vivid],minlength=180)
    neighbours = np.roll(histogram,1)+histogram+np.roll(histogram,-1)
    radius = np.median([m["radiusPixels"] for m in marks])*w/original_width
    for hue in np.argsort(-neighbours):
        if neighbours[hue] < max(14, radius*2):
            break
        distance = np.abs(hsv[:,:,0].astype(np.int16)-int(hue))
        region = vivid & (np.minimum(distance,180-distance)<=2)
        if not region.any():
            continue
        colour = np.median(rgb[region],axis=0).astype(int)
        if any(np.max(np.abs(colour-v))<50 for v in pigments.values()):
            continue
        core = paint_core(rgb,colour)
        if np.mean(core>0)>.055:
            continue
        _,_,stats,_ = cv2.connectedComponentsWithStats(core)
        geometric = [s for s in stats[1:] if s[4]>=max(3,radius*.5) and
                     max(s[2],s[3])>=.38*radius and min(s[2],s[3])<=3.4*radius]
        if len(geometric)>=3 and sum(s[4] for s in geometric)>=radius*2:
            pigments["pigment-"+str(int(hue))] = colour.tolist()
    return pigments


def paint_mask(rgb, pigments):
    core = np.zeros(rgb.shape[:2],np.uint8)
    for value in pigments.values():
        core |= paint_core(rgb,value)
    return core


def source_ink(rgb, pigments, radius, width):
    """Recover antialiased edges in the original before resizing thins the ink."""
    h,w = rgb.shape[:2]
    margin = max(3,round(.62*radius))
    kernel = ellipse(margin)
    output = np.zeros((h,w),np.uint8)
    colours = [(value,cv2.cvtColor(np.uint8([[value]]),cv2.COLOR_RGB2HSV)[0,0].astype(int))
               for value in pigments.values()]
    for y in range(0,h,320):
        top,bottom = max(0,y-margin),min(h,y+320+margin)
        band = rgb[top:bottom]
        hsv = cv2.cvtColor(band,cv2.COLOR_RGB2HSV)
        for value,(hue,saturation,brightness) in colours:
            strict = paint_core(band,value)
            weak = blended_pigment(hsv,hue,saturation,brightness)
            supported = weak & (cv2.dilate(strict,kernel)!=0)
            output[y:min(h,y+320)] |= supported[y-top:min(h,y+320)-top].astype(np.uint8)*255
    resized = cv2.resize(output,(width,round(h*width/w)),interpolation=cv2.INTER_AREA)
    return (resized>16).astype(np.uint8)*255


def type_boxes(rgb, marks, small_paint):
    """Measure letter groups at native resolution in strips around source ink."""
    h,w = rgb.shape[:2]
    numbers = [m for m in marks if verified_number(m)]
    r = float(np.median([m["radiusPixels"] for m in numbers or marks]))
    # Confirm the colour of printed white from the lettering inside numbered
    # discs on this original. Pale terrain can have a glyph-like silhouette.
    levels = []
    for m in numbers:
        x,y = round(m["x"]*w),round(m["y"]*h)
        rad = max(2,round(m["radiusPixels"]*.7))
        tile = rgb[max(0,y-rad):y+rad+1,max(0,x-rad):x+rad+1]
        white = tile.min(2)
        samples = white[(white>=191)&(np.ptp(tile,axis=2)<37)]
        if len(samples)>=5:
            levels.append(np.percentile(samples,85))
    core_level = max(191,np.median(levels)-22) if levels else None
    step = max(128,round(r*15))
    overlap = max(16,round(r*3))
    sh,sw = small_paint.shape
    reach = max(2,round(3*r*sw/w))
    near = cv2.dilate(small_paint,cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(2*reach+1,2*reach+1)))
    result = []
    for top in range(0,h,step):
        a,b = max(0,top-overlap), min(h,top+step+overlap)
        strip = rgb[a:b]
        # Map original rows to the working frame without resetting the pixel origin.
        inside = near[np.minimum(sh-1,np.arange(a,b)*sh//h)][:,np.arange(w)*sw//w]
        white = cv2.inRange(strip,(191,191,191),(255,255,255)) & inside
        white[np.ptp(strip,axis=2)>=37] = 0
        for m in marks:
            x,y,rad = round(m["x"]*w),round(m["y"]*h),round(m["radiusPixels"]*1.09)
            if a-rad <= y < b+rad:
                cv2.circle(white,(x,y-a),rad,0,-1)
        n,ids,stats,_ = cv2.connectedComponentsWithStats(white)
        keep = ((stats[:,4]>=max(3,.012*r*r)) & (stats[:,3]>=.18*r)&(stats[:,3]<=1.8*r)&
                (stats[:,2]>=.065*r)&(stats[:,2]<=1.85*r))
        if core_level is not None:
            core_counts = np.bincount(ids[strip.min(2)>=core_level],minlength=n)
            keep &= core_counts >= np.maximum(2,.08*stats[:,4])
        keep[0] = False
        strokes = keep[ids].astype(np.uint8)
        join = cv2.dilate(strokes,np.ones((max(1,round(.14*r)),max(3,round(.47*r))),np.uint8))
        _,groups,boxes,_ = cv2.connectedComponentsWithStats(join)
        for i,(x,y,bw,bh,_) in enumerate(boxes[1:],1):
            if not .43*r <= bh <= 2.2*r or not .37*r <= bw <= 14*r:
                continue
            selected = (groups[y:y+bh,x:x+bw]==i)&(strokes[y:y+bh,x:x+bw]!=0)
            yy,xx = np.nonzero(selected)
            if not len(yy):
                continue
            x0,y0,x1,y1 = int(xx.min()),int(yy.min()),int(xx.max()+1),int(yy.max()+1)
            center_y = a+y+(y0+y1)/2
            if not top<=center_y<top+step:
                continue
            labels = np.unique(ids[y:y+bh,x:x+bw][selected])
            heights = stats[labels,3]
            glyph = selected[y0:y1,x0:x1].astype(np.uint8)
            if max(heights)<.47*r or not .08 < glyph.mean() < .88:
                continue
            box = [(x+x0)/w,(a+y+y0)/h,(x+x1)/w,(a+y+y1)/h]
            result.append((box,glyph))
    return result


def read_words(locations):
    """OCR measured glyphs in batches. The recognizer receives no source legend."""
    annotations = []
    for i in range(0,len(locations),20):
        chunk = locations[i:i+20]
        sheet = np.full((80*len(chunk),620),255,np.uint8)
        for k,(_,glyph) in enumerate(chunk):
            target = min(585,max(1,round(48*glyph.shape[1]/glyph.shape[0])))
            sheet[80*k+15:80*k+63,15:15+target] = cv2.resize((1-glyph)*255,(target,48),interpolation=cv2.INTER_CUBIC)
        data = cv2.imencode(".png",sheet)[1].tobytes()
        call = subprocess.run(["tesseract","stdin","stdout","--psm","6","tsv"],input=data,capture_output=True,check=True,timeout=25)
        rows = [[] for _ in chunk]
        for word in csv.DictReader(io.StringIO(call.stdout.decode()),delimiter="\t"):
            if word["level"]=="5" and word["text"].strip():
                row = min(len(chunk)-1,(int(word["top"])+int(word["height"])//2)//80)
                rows[row].append(word["text"].strip())
        for (box,_),words in zip(chunk,rows,strict=True):
            text = "".join(words)
            annotations.append({"box":box,"text":text,"recognized":bool(GRADE.fullmatch(text))})
    return annotations


def single_grade(glyph):
    field = cv2.resize((1-glyph)*255,(max(1,round(54*glyph.shape[1]/glyph.shape[0])),54),interpolation=cv2.INTER_CUBIC)
    field = cv2.copyMakeBorder(field,12,12,12,12,cv2.BORDER_CONSTANT,value=255)
    data = cv2.imencode(".png",field)[1].tobytes()
    run = subprocess.run(["tesseract","stdin","stdout","--psm","7","-c",
                          "tessedit_char_whitelist=123456789abcABCIVX+-"],input=data,capture_output=True,check=True,timeout=10)
    return run.stdout.decode().strip()


def join_grade_fragments(words, locations, size, *, accept=None):
    """Reassemble adjacent OCR fragments on one baseline in their original pixel positions."""
    if not words:
        return words, locations
    pixels = np.rint(np.asarray([w["box"] for w in words])*np.tile(size,2)).astype(int)
    combined, consumed = {}, set()
    for i in sorted(range(len(words)), key=lambda k:pixels[k,0]):
        if i in consumed:
            continue
        token = words[i]["text"]
        indices = [i]
        if re.fullmatch(r"[3-9](?:[abcABC])?",token):
            x,y,u,v = pixels[i]
            height = v-y
            for pattern in ([r"[abcABC]",r"[+-]"] if len(token)==1 else [r"[+-]"]):
                matches = [j for j in np.flatnonzero((pixels[:,0]>=u) & (pixels[:,0]-u<=.46*height) &
                           (np.abs(pixels[:,3]-v)<=.22*height) & (pixels[:,1]>=y-.18*height))
                           if j not in consumed and re.fullmatch(pattern,words[j]["text"])]
                if len(matches)!=1:
                    break
                j, = matches
                indices.append(j)
                u = pixels[j,2]
        if len(indices)==1:
            continue
        x,y = pixels[indices,:2].min(axis=0)
        u,v = pixels[indices,2:].max(axis=0)
        glyph = np.zeros((v-y,u-x),np.uint8)
        for j in indices:
            left,top = pixels[j,:2]-[x,y]
            part = locations[j][1]
            glyph[top:top+part.shape[0], left:left+part.shape[1]] |= part
        box = ([x,y,u,v]/np.tile(size,2)).tolist()
        token = "".join(words[j]["text"] for j in indices)
        combined_word = {"box":box,"text":token,"recognized":True,"fragments":[words[j]["text"] for j in indices]}
        if accept:
            combined_word = accept(words[i],combined_word,glyph)
            if combined_word is None:
                continue
        combined[i] = (combined_word,(box,glyph))
        consumed.update(indices[1:])
    items = [combined.get(i,pair) for i,pair in enumerate(zip(words,locations,strict=True)) if i not in consumed]
    return [word for word,_ in items], [location for _,location in items]


def complete_specimen(actual, specimen):
    """Require each glyph, including a suffix, to be visible at the new location."""
    n,ids,stats,_ = cv2.connectedComponentsWithStats(specimen)
    parts = [i for i in range(1,n) if stats[i,4]>=max(2,specimen.sum()*.035)]
    if len(parts)<2:
        return False
    far = cv2.distanceTransform((1-actual).astype(np.uint8),cv2.DIST_L2,3)
    near = cv2.distanceTransform((1-specimen).astype(np.uint8),cv2.DIST_L2,3)
    limit = max(1.,.085*specimen.shape[0])
    return (all(np.mean(far[ids==i]<=limit)>=.90 for i in parts) and actual.any() and
            np.mean(near[actual!=0]<=limit)>=.89 and .76<=actual.sum()/max(1,specimen.sum())<=1.32)


def recover_leading_digit(tile, template, value, suffix):
    if len(value)<2 or not value[0].isdigit() or suffix.casefold()!=value[1:].casefold():
        return False
    _,_,stats,_ = cv2.connectedComponentsWithStats(template)
    letters = sorted((v for v in stats[1:] if v[4]>=max(2,.035*template.sum())),key=lambda v:v[0])
    if len(letters)<2:
        return False
    a = letters[0]
    h,w = tile.shape[:2]
    tw,th = template.shape[1],template.shape[0]
    bounds = [max(0,round((a[0]-1)*w/tw)),max(0,round((a[1]-1)*h/th)),
              min(w,round((a[0]+a[2]+1)*w/tw)),min(h,round((a[1]+a[3]+1)*h/th))]
    x0,y0,x1,y1 = bounds
    gray = tile[y0:y1,x0:x1].min(axis=2)
    if gray.size<10:
        return False
    _,ink = cv2.threshold(gray,0,255,cv2.THRESH_BINARY|cv2.THRESH_OTSU)
    field = cv2.resize(255-ink,(max(1,round(58*ink.shape[1]/ink.shape[0])),58),interpolation=cv2.INTER_CUBIC)
    field = cv2.copyMakeBorder(field,12,12,12,12,cv2.BORDER_CONSTANT,value=255)
    png = cv2.imencode(".png",field)[1].tobytes()
    read = subprocess.run(["tesseract","stdin","stdout","--psm","10","-c","tessedit_char_whitelist=0123456789"],
                          input=png,capture_output=True,timeout=10,check=True)
    return read.stdout.decode().strip()==value[0]


def word_owner(box, lines, labels, size, radius):
    """A wide word may cross its stroke near the first or last character."""
    lower,upper = np.asarray(box[:2])*size,np.asarray(box[2:])*size
    center = (lower+upper)/2
    choices = []
    for line in lines:
        if line["label"] not in labels:
            continue
        points = np.asarray(line["points"])*size
        pieces = [a+(b-a)*np.linspace(0,1,max(2,int(np.linalg.norm(b-a)/max(2,radius*.25))+1))[:,None]
                  for a,b in zip(points,points[1:])]
        if not pieces:
            continue
        pts = np.concatenate(pieces)
        gap = np.linalg.norm(np.maximum(0,np.maximum(lower-pts,pts-upper)),axis=1).min()/radius
        middle = np.linalg.norm(pts-center,axis=1).min()/radius
        if gap<=.52 and middle<=2.2:
            choices.append((gap,middle,line["label"]))
    choices.sort()
    if len(choices)==1 or (len(choices)>1 and choices[1][0]-choices[0][0]>.40):
        return choices[0][2]
    return None


def repeated_grade(rgb, line, radius, atlas):
    """Locate a previously transcribed type specimen anew on a different stroke."""
    if not atlas:
        return None
    h,w = rgb.shape[:2]
    points = np.asarray(line["points"])*[w,h]
    offset = np.maximum(0,np.floor(points.min(0)-2.8*radius).astype(int))
    end = np.minimum([w,h],np.ceil(points.max(0)+2.8*radius).astype(int))
    if np.any(end<=offset):
        return None
    patch = rgb[offset[1]:end[1],offset[0]:end[0]]
    scale = min(1.,27/radius)
    patch = cv2.resize(patch,None,fx=scale,fy=scale,interpolation=cv2.INTER_AREA)
    brightness, chroma = patch.min(axis=2), np.ptp(patch,axis=2)
    corridor = np.zeros(brightness.shape,np.uint8)
    pts = np.round((points-offset)*scale).astype(np.int32)
    cv2.polylines(corridor,[pts],False,1,max(3,round(4.6*radius*scale)))
    results = []
    for threshold in (158,175,193,213):
        white = ((brightness>=threshold)&(chroma<39)).astype(np.uint8)
        for value,(glyph,original_radius) in atlas.items():
            for ratio in (.56,.68,.8,.9,1.,1.1,1.24,1.4,1.65):
                zoom = scale*radius/original_radius*ratio
                tw,th = round(glyph.shape[1]*zoom),round(glyph.shape[0]*zoom)
                pad = max(2,round(.16*th))
                if tw<8 or th<5 or tw+2*pad>=white.shape[1] or th+2*pad>=white.shape[0]:
                    continue
                template = cv2.resize(glyph,(tw,th),interpolation=cv2.INTER_NEAREST)
                template = cv2.copyMakeBorder(template,pad,pad,pad,pad,cv2.BORDER_CONSTANT,value=0)
                scores = cv2.matchTemplate(white,template,cv2.TM_CCOEFF_NORMED)
                dx,dy = tw//2+pad,th//2+pad
                scores[corridor[dy:dy+scores.shape[0],dx:dx+scores.shape[1]]==0] = -1
                _,score,_,(x,y) = cv2.minMaxLoc(scores)
                if score<.69:
                    continue
                bounds = (np.array([x+pad,y+pad,x+pad+tw,y+pad+th])/scale+np.tile(offset,2)).round().astype(int)
                x0,y0,x1,y1 = bounds
                tile = rgb[y0:y1,x0:x1]
                # Transcribe the actual candidate pixels in a fresh segmentation.
                # A match alone must not copy an exemplar's grade onto a new route.
                bitmap = ((tile.min(axis=2)>=threshold)&(np.ptp(tile,axis=2)<39)).astype(np.uint8)
                observed = cv2.resize(bitmap,(tw,th),interpolation=cv2.INTER_NEAREST)
                inside = template[pad:pad+th,pad:pad+tw]
                fresh = single_grade(bitmap) if bitmap.size else ""
                # Independent crop OCR may abstain on textured pixels. A complete
                # shape match still has to identify the tail of the printed word.
                left = white[y+pad:y+pad+th,max(0,x-pad):x+pad]
                right = white[y+pad:y+pad+th,x+pad+tw:x+3*pad+tw]
                whole = (left.size and right.size and left.mean()<.13 and right.mean()<.13 and
                         score>=.72 and complete_specimen(observed,inside))
                leading = (score>=.71 and left.size and right.size and left.mean()<.13 and right.mean()<.13 and
                           recover_leading_digit(tile,inside,value,fresh))
                if fresh.casefold()==value.casefold() or leading or (whole and not GRADE.fullmatch(fresh)):
                    box = (bounds/np.array([w,h,w,h])).tolist()
                    method = "crop OCR" if fresh.casefold()==value.casefold() else (
                        "separate numeral and suffix OCR" if leading else "complete printed shape")
                    results.append((score,value,box,method))
    # A cropped prefix can read cleanly inside a longer word. Suppress it only
    # when the longer, independently measured word occupies the same baseline.
    full = []
    for hit in results:
        _,value,(x0,y0,x1,y1),_ = hit
        prefix = any(v.casefold() in (value.casefold()+"+",value.casefold()+"-") and
                     abs(b[0]-x0)<.18*(x1-x0) and abs(b[1]-y0)<.23*(y1-y0) and b[2]>x1 and
                     abs(b[3]-y1)<.23*(y1-y0) for _,v,b,_ in results)
        if not prefix:
            full.append(hit)
    if not full or len({v[1].casefold() for v in full})!=1:
        return None
    score,value,box,method = max(full)
    return {"box":box,"text":value,"recognized":True,"printedLabel":line["label"],
            "specimenCorrelation":round(score,3),"method":method}


def read_panorama(rgb, reading, legend, atlas=None, *, single_pitch_labels=(), original_sha=None):
    h,w = rgb.shape[:2]
    width = min(2200,w)
    small = cv2.resize(rgb,(width,round(h*width/w)),interpolation=cv2.INTER_AREA)
    pigments = palette(small,reading["marks"],w)
    if single_pitch_labels and original_sha:
        from website_station_forks import shared_station_lines
        missing = set(single_pitch_labels) - {line["label"] for line in reading["lines"]}
        forks = shared_station_lines(rgb, reading["marks"], pigments, missing, original_sha)
        if forks:
            solved = {line["label"] for line in forks}
            reading["lines"].extend(forks)
            reading["held"] = [issue for issue in reading["held"] if issue.get("label") not in solved]
    radius = float(np.median([m["radiusPixels"] for m in reading["marks"]]))
    core = source_ink(rgb,pigments,radius,width)
    locations = type_boxes(rgb,reading["marks"],core)
    words,locations = join_grade_fragments(read_words(locations),locations,np.array([w,h]))
    atlas = {} if atlas is None else atlas
    labels = {m["label"] for m in reading["marks"] if verified_number(m)}
    single = {v["label"] for v in legend if "," not in v["grade"]}
    lines = reading["lines"]
    by_label = {line["label"]:line for line in lines}
    for word,(_,glyph) in zip(words,locations,strict=True):
        label = word_owner(word["box"],lines,labels,np.array([w,h]),radius)
        if label not in single:
            continue
        # Require the matching pigment to reach the printed word itself.
        x0,y0,x1,y1 = [round(v*n) for v,n in zip(word["box"],(w,h,w,h))]
        margin = max(2,round(.4*radius))
        patch = rgb[max(0,y0-margin):y1+margin+1,max(0,x0-margin):x1+margin+1]
        pigment = pigments.get(by_label[label]["colour"])
        if not pigment or not np.any(paint_core(patch,pigment)):
            continue
        value = single_grade(glyph)
        if GRADE.fullmatch(value) and (not word["recognized"] or value.casefold()==word["text"].casefold()):
            if word["recognized"] and value not in atlas:
                atlas[value] = (glyph.copy(),radius)
            if word.get("fragments") and label in single_pitch_labels and re.fullmatch(r"[3-9][abc][+-]?",value,re.I):
                value = value.lower()
            word.update(text=value,recognized=True,printedLabel=label)
    def confirm_join(prefix, combined, glyph):
        label = prefix.get("printedLabel")
        if (label not in single_pitch_labels or combined["fragments"][-1] not in ("+","-")
                or word_owner(combined["box"],lines,labels,np.array([w,h]),radius)!=label):
            return None
        # A crop of the bare prefix can read clearly even when batch OCR garbles
        # its last letter. Check the full word again on the original pixels.
        x,y,u,v = np.rint(np.asarray(combined["box"])*[w,h,w,h]).astype(int)
        patch = rgb[y:v,x:u]
        original_glyph = ((patch.min(axis=2)>=191)&(np.ptp(patch,axis=2)<37)).astype(np.uint8)
        value = single_grade(original_glyph)
        if not re.fullmatch(r"[3-9][abc][+-]",value,re.I) or value.casefold()!=combined["text"].casefold():
            return None
        atlas[value.lower()] = (original_glyph,radius)
        return {**combined,"text":value.lower(),"printedLabel":label}

    words,_ = join_grade_fragments(words,locations,np.array([w,h]),accept=confirm_join)
    for label in sorted(single & labels & by_label.keys()):
        if not any(word.get("printedLabel")==label for word in words):
            candidate = repeated_grade(rgb,by_label[label],radius,atlas)
            if candidate:
                if word_owner(candidate["box"],lines,labels,np.array([w,h]),radius)==label:
                    words.append(candidate)
    encoded = cv2.imencode(".png",core)[1].tobytes()
    return {"printing":words,"panorama":{"recipe":RECIPE,"pigments":pigments,
            "inkMask":base64.b64encode(encoded).decode(),"maskSha256":hashlib.sha256(encoded).hexdigest()}}


def attributed_grades(reading):
    by_label = {}
    for word in reading["printing"]:
        if word.get("printedLabel"):
            by_label.setdefault(word["printedLabel"],[]).append(word)
    return {label:{"grade":words[0]["text"],"box":words[0]["box"],
                   **({"fragments":words[0]["fragments"]} if words[0].get("fragments") else {})} for label,words in by_label.items()
            if len(words)==1}


def ellipse(radius):
    return cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(2*radius+1,2*radius+1))


def word_pixels(rgb, box, radius):
    h,w = rgb.shape[:2]
    x0,y0,x1,y1 = [round(t*n) for t,n in zip(box,(w,h,w,h))]
    margin = max(2,round(.15*radius))
    x0,y0,x1,y1 = max(0,x0-margin),max(0,y0-margin),min(w,x1+margin),min(h,y1+margin)
    tile = rgb[y0:y1,x0:x1]
    high = np.min(tile,axis=2)
    bright = ((high>=178)&(np.ptp(tile,axis=2)<43)).astype(np.uint8)
    return np.s_[y0:y1,x0:x1],bright



def aid_grade_words(reading):
    result=[]
    for line in reading.get("lines",()):
        if not (proof:=line.get("aidStationProof")) or proof["originalSha256"]!=reading.get("originalSha256"):
            continue
        if pitch_words:=proof.get("photographedPitchWords"):
            result.extend({**word,"recognized":True} for words in pitch_words for word in words)
        elif word:=proof.get("upperPhotographedGrade"):
            result.append({**word,"recognized":True})
    return result


def named_exit_words(reading):
    for line in reading.get("lines",()):
        proof=line.get("namedExitProof")
        if not proof or proof["originalSha256"]!=reading.get("originalSha256"):
            continue
        for pitch in proof["pitchObservations"]:
            grade=pitch["photographedGrade"]
            yield {**grade,"recognized":True}
            if heading:=grade.get("aidHeading"):
                yield {**heading,"recognized":True}


def additional_interval_words(reading):
    """Include source-attributed pitch words whose full outline was lost by batch OCR."""
    existing = [word["box"] for word in reading["printing"]]
    result = {}
    for line in reading.get("lines",()):
        proof = line.get("gradeIntervalProof")
        if (not proof or proof["originalSha256"]!=reading.get("originalSha256") or
                proof["number"]!=line["label"]):
            continue
        for interval in proof["intervals"]:
            word = interval["photographedGrade"]
            x,y,X,Y = word["box"]
            if not (0<=x<X<=1 and 0<=y<Y<=1):
                raise ValueError("Verified panorama interval text has an invalid source region")
            if not any(a<=x and b<=y and X<=c and Y<=d for a,b,c,d in existing):
                result[x,y,X,Y] = {**word,"recognized":True}
    return list(result.values())


def panorama_mask(rgb, reading, requested, *, original_support=None):
    h,w = rgb.shape[:2]
    marks = reading["marks"]
    radius = np.median([m["radiusPixels"] for m in marks])*w/reading["pixels"][0]
    pigments = reading["panorama"]["pigments"]
    core = paint_mask(rgb,pigments)
    if not .001 < np.mean(core!=0) < .12:
        raise ValueError("Panorama pigment area exceeds the bounds of a printed overlay")
    pad = max(2,round(.24*radius))
    encoded = base64.b64decode(reading["panorama"]["inkMask"],validate=True)
    if hashlib.sha256(encoded).hexdigest()!=reading["panorama"]["maskSha256"]:
        raise ValueError("Panorama source pigment mask changed before cleanup")
    source = cv2.imdecode(np.frombuffer(encoded,np.uint8),cv2.IMREAD_GRAYSCALE)
    source = cv2.resize(source,(w,h),interpolation=cv2.INTER_NEAREST)
    mask = cv2.dilate(core|source,ellipse(pad))
    for m in marks:
        x,y = round(m["x"]*w),round(m["y"]*h)
        r = max(2,round(m["radiusPixels"]*w/reading["pixels"][0]))
        sample = rgb[max(0,y-r):y+r+1,max(0,x-r):x+r+1]
        if np.mean(paint_core(sample,pigments[m["colour"]])>0) < .19:
            raise ValueError("Numbered disc pigment is absent from the native photo")
        cv2.circle(mask,(x,y),round(r*1.13),255,-1)
    # White numeral holes and the interiors of printed belay rings can be
    # enclosed by the pigment without appearing in OCR.
    contours,links = cv2.findContours(mask,cv2.RETR_CCOMP,cv2.CHAIN_APPROX_SIMPLE)
    if links is not None:
        for contour,link in zip(contours,links[0],strict=True):
            if link[3]>=0 and cv2.contourArea(contour)<=2.8*radius**2:
                cv2.drawContours(mask,[contour],0,255,-1)
    repeated = [word for line in reading.get("lines",()) if (proof := line.get("repeatedPitchProof")) and
                proof["originalSha256"]==reading.get("originalSha256") for word in proof["photographedGrades"]]
    for line in reading.get("lines",()):
        if not (proof:=line.get("namedExitProof")) or proof["originalSha256"]!=reading.get("originalSha256"):
            continue
        if occlusion:=proof.get("middlePitchOcclusion"):
            x,y=np.rint(np.asarray(occlusion["centre"])*np.array([w,h])/reading["pixels"]).astype(int)
            r=round(occlusion["radiusPixels"]*w/reading["pixels"][0])
            sample=rgb[max(0,y-r):y+r+1,max(0,x-r):x+r+1]
            if np.mean(paint_core(sample,occlusion["swatch"])!=0)<.30:
                raise ValueError("Measured foreign numeral is absent from the source image")
            cv2.circle(mask,(x,y),round(1.05*r),255,-1)
    for word in [*reading["printing"],*repeated,*aid_grade_words(reading),*named_exit_words(reading),
                 *additional_interval_words(reading)]:
        region, bright = word_pixels(rgb,word["box"],radius)
        mask[region] |= cv2.dilate(bright*255,ellipse(max(2,round(.22*radius))))
    matched = {l["label"]:l for l in reading["lines"]}
    if not requested or len(set(requested))!=len(requested) or not set(requested)<=matched.keys():
        raise ValueError("Panorama publication lacks unique source traces")
    for number in requested:
        line = matched[number]
        path = np.zeros_like(mask)
        points = np.round(np.array(line["points"])*[w,h]).astype(np.int32)
        cv2.polylines(path,[points],False,255,1)
        pigment = pigments[line["colour"]]
        hue = cv2.cvtColor(np.uint8([[pigment]]),cv2.COLOR_RGB2HSV)[0,0].astype(int)
        native = blended_pigment(cv2.cvtColor(rgb,cv2.COLOR_RGB2HSV),*hue)
        # Both the original and the owner's compressed rendition must carry ink.
        # A JPEG need not reproduce the opaque swatch of a one-pixel-wide line.
        registered = native & (cv2.dilate(source,ellipse(2))!=0)
        covered = cv2.dilate(registered.astype(np.uint8),ellipse(max(3,round(.7*radius))))
        direct = np.mean(covered[path!=0]!=0)
        if line.get("namedExitProof",{}).get("middlePitchOcclusion"):
            # The exact JPEG projection can attenuate narrow strokes. Check
            # each pitch against the native source and the actual repair mask.
            for segment in line["pitchSegments"]:
                path.fill(0)
                pitch=np.rint(np.asarray(segment)*[w,h]).astype(np.int32)
                cv2.polylines(path,[pitch],False,255,1)
                if np.mean(mask[path!=0]!=0)<.98:
                    raise ValueError("Repair mask does not cover the measured occluded path for route "+number)
            if not original_support or not original_support(line,pigment):
                raise ValueError("Cannot reproduce the occluded path from the exact publisher original for route "+number)
            continue
        if line.get("aidStationProof"):
            # Some printed discs cross this stroke and hide its own pigment.
            # Verify the exact original path again and keep the rendition in
            # the measured repair region even across those discs and letters.
            if (direct>=.68 and np.mean(mask[path!=0]!=0)>=.96 and original_support and
                    original_support(line,pigment)):
                continue
            raise ValueError("Measured aid path leaves its original or cleanup region for " + number)
        if direct>=.94:
            continue
        # A registered source path must still be inside the actual repair region.
        if (not original_support or np.mean(mask[path!=0]!=0)<.98 or
                not original_support(line, pigment)):
            raise ValueError("Measured path leaves the source pigment for " + number)
    return mask


def verify_clean(rgb, decoded, mask, reading):
    pigments = reading["panorama"]["pigments"]
    residual = {}
    for name,value in pigments.items():
        before = paint_core(rgb,value)!=0
        after = paint_core(decoded,value)!=0
        remaining = np.count_nonzero(after & before)/max(1,np.count_nonzero(before))
        residual[name] = round(remaining,5)
        if remaining>.035:
            raise ValueError("Printed panorama pigment remains after cleanup: " + name)
    radius = np.median([m["radiusPixels"] for m in reading["marks"]])*rgb.shape[1]/reading["pixels"][0]
    gray = rgb.min(axis=2)
    new_gray = decoded.min(axis=2)
    for word in [*reading["printing"],*aid_grade_words(reading),*named_exit_words(reading),
                 *additional_interval_words(reading)]:
        if not (word["recognized"] or word.get("printedLabel")):
            continue
        region, bright = word_pixels(rgb,word["box"],radius)
        old = gray[region].astype(float)
        new = new_gray[region].astype(float)
        detail = bright.astype(bool) & (old>=196)
        if np.count_nonzero(detail)<3:
            continue
        exterior = (mask[region]==0)
        if not exterior.any():
            continue
        background = np.median(new[exterior])
        before = np.median(old[detail])-background
        after = np.median(new[detail])-background
        if before>=30 and after>max(15,.48*before):
            raise ValueError("Printed lettering remains in panorama crop " + str(word["box"]))
    return residual
