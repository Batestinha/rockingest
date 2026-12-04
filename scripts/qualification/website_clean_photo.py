"""Prepare a photograph whose complete coloured route plate and grade captions have been read."""
import hashlib
import io
from collections import Counter
from functools import lru_cache

import cv2
import numpy as np
from PIL import Image

from rockingest_engine import blobs, climb_topos
from rockingest_engine.db import connect
from foreground_media import proof_unit
from numbered_web_photo import colour_mask
from website_photo_sources import ink_coverage
from website_single_pitch import RECIPE as STATION_RECIPE
from website_ascending_stations import printed_coverage


def station_interior(rgb, reading, word):
    """Separate white cavities inside a verified painted station from adjacent type."""
    h,w=rgb.shape[:2]
    x0,y0,x1,y1=np.rint(np.asarray(word["box"])*[w,h,w,h]).astype(int)
    if not (0<=x0<x1<=w and 0<=y0<y1<=h):
        return False
    for line in reading["lines"]:
        proof=line.get("stationProof",{})
        if proof.get("originalSha256")!=reading["originalSha256"] or proof.get("number")!=line["label"]:
            continue
        centers=[]
        if proof.get("startKind")=="station":
            centers.append(proof["start"])
        if proof.get("finishKind")=="printed station ring":
            centers.append(proof["finish"])
        radii=[m["radiusPixels"]*w/reading["pixels"][0] for m in reading["marks"] if m["colour"]==line["colour"]]
        if not radii:
            continue
        radius=float(np.median(radii))
        for center in centers:
            x,y=np.asarray(center)*[w,h]
            if max(np.hypot(u-x,v-y) for u in (x0,x1) for v in (y0,y1))>1.65*radius:
                continue
            pad=round(2.4*radius)
            a,b=max(0,round(x)-pad),max(0,round(y)-pad)
            tile=rgb[b:round(y)+pad+1,a:round(x)+pad+1]
            ink=colour_mask(cv2.cvtColor(tile,cv2.COLOR_RGB2HSV),line["colour"])
            _,ids=cv2.connectedComponents((ink==0).astype(np.uint8))
            outside=np.unique(np.concatenate([ids[0],ids[-1],ids[:,0],ids[:,-1],[0]]))
            white=(rgb[y0:y1,x0:x1].min(axis=2)>=218)
            holes=ids[y0-b:y1-b,x0-a:x1-a][white]
            if len(holes) and not np.isin(holes,outside).any():
                return True
    return False


def solid_plate_mask(rgb, reading, grades, group):
    """Account for the whole printed overlay even when a neighboring fork is held."""
    from rockingest_engine.web_sector_reading import caption_rows
    from website_printed_grades import GRADE, grade_key
    printing = reading.get("printing",[])
    words = [word for word in printing if word["recognized"] or not station_interior(rgb,reading,word)]
    if not words or not all(word["recognized"] or word.get("cleanupGrade") for word in words):
        raise ValueError("Unresolved printed caption on numbered photograph")
    marks = reading["marks"]
    labels = {m.get("label") for m in marks}
    printed = list(caption_rows(reading["caption"]))
    counts = Counter(v["label"] for v in printed)
    # A number can be unreadable even when the entire printed grade list is
    # independently accounted for. Only verified numbers may own drawings.
    observed = Counter(word.get("cleanupGrade") or grade_key(word["text"]) for word in words)
    # Text independently localized at one route can differ from the catalogue.
    # It is the observed text that needs removing, including a differing suffix.
    observed_boxes = {(tuple(word["box"]),grade_key(word["text"])) for word in words}
    actual = {label:grade_key(word["grade"]) for label,word in grades.items()
              if (tuple(word["box"]),grade_key(word["grade"])) in observed_boxes}
    expected = [(v["label"],actual.get(v["label"],grade_key(v["grade"]))) for v in printed]
    # Some captions put a grade at the end of the name cell and leave the
    # grade cell blank. Check that interpretation against the complete glyph
    # inventory. This test is confined to background cleanup.
    by_label={v["label"]:(v["name"] or "").split() for v in printed}
    alternatives=[(label,parts[-1] if grade=="?" and (parts:=by_label[label]) and GRADE.fullmatch(parts[-1])
                           else grade) for label,grade in expected]
    if Counter(grade for _,grade in alternatives)==observed:
        expected=alternatives
    complete = all(n==1 for n in counts.values()) and Counter(value for _,value in expected)==observed
    if not all(counts[n] == 1 for n in labels if n is not None) or (None in labels and not complete):
        raise ValueError("Unresolved number in full photograph overlay")
    required = Counter(value for label,value in expected if label in labels)
    if missing:=required-observed:
        from website_plate_evidence import grade_instances_accounted
        if (reading.get("visibleRoster",{}).get("originalSha256")!=reading.get("originalSha256")
                or not all(observed[value] and grade_instances_accounted(rgb,value,words) for value in missing)):
            raise ValueError("Incomplete printed grade inventory for full photograph")
    lines = {v["label"]:v for v in reading["lines"]}
    requested = [v.get("label") for v in group["lines"]]
    from numbered_web_photo import verified_number
    readable = {m["label"] for m in marks if verified_number(m)}
    if (len(set(requested)) != len(requested) or not set(requested) <= lines.keys() & readable or
            (not complete and not set(requested)<=grades.keys())):
        raise ValueError("Published path lacks an independently located number and grade")
    h,w = rgb.shape[:2]
    mask = np.zeros((h,w),np.uint8)
    boxes = [tuple(round(c*n) for c,n in zip(word["box"],(w,h,w,h),strict=True)) for word in printing]
    radius = max(3,round(np.median([m["radiusPixels"] for m in marks])*w/reading["pixels"][0]))
    for colour in sorted({m["colour"] for m in marks}):
        hsv = cv2.cvtColor(rgb,cv2.COLOR_RGB2HSV)
        strong = colour_mask(hsv,colour) != 0
        discs = []
        modes = []
        for m in (m for m in marks if m["colour"]==colour):
            x,y = round(m["x"]*w),round(m["y"]*h)
            r = max(3,round(m["radiusPixels"]*w/reading["pixels"][0]))
            d = max(1,r//2)
            patch = rgb[y-d:y+d+1,x-d:x+d+1][strong[y-d:y+d+1,x-d:x+d+1]]
            if len(patch) < d*d:
                raise ValueError("Photo does not contain the cited disc colour")
            modes.append(np.median(patch,axis=0))
            discs.append((x,y,r))
        mode = np.median(modes,axis=0).astype(np.int16)
        core = (strong & (np.abs(rgb.astype(np.int16)-mode).max(axis=2)<40)).astype(np.uint8)
        if not .0001 < core.mean() < .14:
            raise ValueError("Source paint cannot be isolated from the photo")
        connected = cv2.dilate(core,np.ones((3,3),np.uint8))
        for x,y,r in discs:
            cv2.circle(connected,(x,y),r,1,-1)
        for x0,y0,x1,y1 in boxes:
            cv2.rectangle(connected,(x0-2,y0-2),(x1+2,y1+2),1,-1)
        _,ids,_,_ = cv2.connectedComponentsWithStats(connected)
        selected = {ids[y,x] for x,y,_ in discs}
        accepted = np.isin(ids,list(selected))
        # Some originals have a one-pixel coloured image border. Preserve
        # unassociated boundary pixels and check all interior paint.
        extra = core & ~accepted
        if complete and np.count_nonzero(extra[2:-2,2:-2]) > radius:
            # A dashed stroke can have gaps about one numeral radius long.
            # Bridge only to check connectivity. Paint removal uses the actual
            # pigment pixels, never the bridging region.
            span = max(2,round(radius*.72))
            bridge = cv2.dilate(connected,cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(2*span+1,2*span+1)))
            _,islands = cv2.connectedComponents(bridge)
            accepted = np.isin(islands,[islands[y,x] for x,y,_ in discs])
            extra = core & ~accepted
        if np.count_nonzero(extra[2:-2,2:-2]) > radius:
            # Disconnected secondary symbols can belong to a different colour
            # than the route itself. Admit only the measured pigment within
            # boxes matched to repeated specimens on this exact original.
            for symbol in reading.get("singlePitchCheck",{}).get("secondarySymbols",[]):
                if (symbol["colour"]!=colour or symbol["originalSha256"]!=reading["originalSha256"] or
                        symbol["sourceSpecimens"]<2 or np.max(np.abs(mode-symbol["rgb"]))>45):
                    continue
                a,b,c,d=np.rint(np.array(symbol["box"])*[w,h,w,h]).astype(int)
                region=np.s_[max(0,b-2):min(h,d+2),max(0,a-2):min(w,c+2)]
                accepted[region] |= core[region]!=0
            extra=core & ~accepted
        if np.count_nonzero(extra[2:-2,2:-2]) > radius:
            raise ValueError("Coloured ink outside the numbered overlay remains unaccounted for")
        ink = cv2.dilate((core*accepted).astype(np.uint8),cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(7,7)))
        mask |= ink*255
        for x,y,r in discs:
            cv2.circle(mask,(x,y),round(r*1.15),255,-1)
        if complete:
            contours,tree = cv2.findContours(mask,cv2.RETR_CCOMP,cv2.CHAIN_APPROX_SIMPLE)
            if tree is not None:
                for contour,link in zip(contours,tree[0],strict=True):
                    if link[3]>=0 and cv2.contourArea(contour)<=2.8*radius**2:
                        cv2.drawContours(mask,[contour],0,255,-1)
    # A smaller secondary sign may have no numbered disc in its colour.
    for symbol in reading.get("singlePitchCheck",{}).get("secondarySymbols",[]):
        if symbol["originalSha256"]!=reading["originalSha256"] or symbol["sourceSpecimens"]<2:
            raise ValueError("Secondary symbol lacks same-photo specimens")
        a,b,c,d=np.rint(np.array(symbol["box"])*[w,h,w,h]).astype(int)
        region=np.s_[max(0,b-5):min(h,d+5),max(0,a-5):min(w,c+5)]
        ink=(np.abs(rgb[region].astype(np.int16)-symbol["rgb"]).max(axis=2)<47).astype(np.uint8)
        mask[region] |= cv2.dilate(ink,np.ones((7,7),np.uint8))*255
    for x0,y0,x1,y1 in boxes:
        pad = max(2,round(.15*radius))
        cv2.rectangle(mask,(x0-pad,y0-pad),(x1+pad,y1+pad),255,-1)
    for n in requested:
        if printed_coverage(rgb,lines[n],reading)<.98:
            raise ValueError("Accepted path no longer follows the printed ink")
    return mask


def specimen_residual(original, repaired, reading, line):
    """Measure the numbered disc's actual pigment along a stroke on similarly coloured rock."""
    from numbered_web_photo import verified_number
    owners=[m for m in reading["marks"] if m.get("label")==line["label"] and
            m["colour"]==line["colour"] and verified_number(m)]
    if len(owners)!=1:
        return 1.
    h,w=original.shape[:2]
    mark,=owners
    radius=max(2,round(mark["radiusPixels"]*w/reading["pixels"][0]/2))
    x,y=np.rint(np.array([mark["x"],mark["y"]])*[w,h]).astype(int)
    tile=original[y-radius:y+radius+1,x-radius:x+radius+1]
    paint=colour_mask(cv2.cvtColor(tile,cv2.COLOR_RGB2HSV),mark["colour"])!=0
    if np.count_nonzero(paint)<radius**2:
        return 1.
    specimen=np.median(tile[paint],axis=0)
    from solid_web_lines import dense_path
    step=max(2,round(max(w,h)*.0028))
    path=dense_path(np.array(line["points"])*[w,h])[::step]
    found=remaining=0
    for x,y in np.rint(path).astype(int):
        area=np.s_[max(0,y-step):y+step+1,max(0,x-step):x+step+1]
        before=np.abs(original[area]-specimen).max(axis=2)<40
        if before.any():
            found+=1
            remaining+=bool((np.abs(repaired[area]-specimen).max(axis=2)<40).any())
    return remaining/found if found>=.98*len(path) and found else 1.


def registered_original(reading, owner_sha, load_original):
    """Prove the full-frame JPEG's exact derivation before measuring finer source ink."""
    from website_panorama import ellipse, source_ink

    @lru_cache(maxsize=1)
    def frame():
        raw = load_original(reading["originalSha256"])
        if hashlib.sha256(raw).hexdigest() != reading["originalSha256"]:
            return None
        with Image.open(io.BytesIO(raw)) as image:
            if list(image.size) != reading["pixels"] or image.width*image.height > 80_000_000:
                return None
            native = image.convert("RGB")
        rendition = native.copy()
        rendition.thumbnail((2400,2400))
        encoded = io.BytesIO()
        rendition.save(encoded,"JPEG",quality=92)
        if hashlib.sha256(encoded.getvalue()).hexdigest() != owner_sha:
            return None
        return native

    def supports(line, pigment):
        span = line.get("stationSpanProof")
        aid = line.get("aidStationProof")
        named = line.get("namedExitProof")
        wall = line.get("crossViewWall")
        if not (line.get("stationBranch") or span or aid or named or wall) or line.get("originalSha256") != reading["originalSha256"]:
            return False
        native = frame()
        if native is None:
            return False
        if named:
            from website_named_exit import native_route, registered_segments
            from website_photo_sources import named_exposed_coverage
            peer=[p for p in reading["lines"] if p["label"]==named["partner"]["label"] and
                  p["originalSha256"]==named["originalSha256"] and p["colour"]==line["colour"] and
                  (p.get("stationBranch") or p.get("stationSpanProof"))]
            if len(peer)!=1:
                return False
            ground=named["ground"]
            interior=[m for m in named["suffixedNumerals"] if m!=ground]
            measured,issue=native_route(np.asarray(native),reading,ground,interior,peer[0],named["catalogueGrades"],
                                        family=named.get("middlePitchOcclusion",{}).get("companion"))
            if issue or any(measured.get(k)!=named.get(k) for k in ("middlePitchOcclusion","pitchObservations")):
                return False
            segments=registered_segments(named)
            points=[*segments[0],*(point for segment in segments[1:] for point in segment[1:])]
            if line["pitchSegments"]!=segments or line["points"]!=points:
                return False
            return all(named_exposed_coverage(np.asarray(native),{**line,"points":segment},reading)>=.98
                       for segment in segments)
        if aid:
            from website_aid_stations import read_path
            measured,_,_=read_path(np.asarray(native),reading,aid["numeral"],aid["captionGrades"],aid["originalSha256"],
                                   contact=bool(aid.get("lowerContact")))
            return (measured is not None and measured["points"]==line["points"] and
                    measured["pitchSegments"]==line["pitchSegments"] and
                    all(aid.get(k)==v for k,v in measured["aidStationProof"].items()))
        marks = [m for m in reading["marks"] if m.get("label") == line["label"] and m["colour"] == line["colour"]]
        if span:
            marks = [m for m in reading.get("swatchNumerals",()) if m == span["numeral"]]
        if wall:
            stroke=wall['stroke']
            if (wall['originalSha256']!=reading['originalSha256'] or stroke['points']!=line['points'] or
                    stroke['mark']['label']!=line['label']):
                return False
            marks=[stroke['mark']]
        if not marks:
            return False
        radius = float(np.median([m["radiusPixels"] for m in marks]))
        points = np.rint(np.asarray(line["points"])*native.size).astype(np.int32)
        margin = max(4,round(2*radius))
        lo = np.maximum(0,points.min(axis=0)-margin)
        hi = np.minimum(native.size,points.max(axis=0)+margin+1)
        tile = np.asarray(native.crop((*lo,*hi)))
        ink = source_ink(tile,{line["colour"]:pigment},radius,tile.shape[1])
        path = np.zeros_like(ink)
        cv2.polylines(path,[points-lo],False,255,1)
        nearby = cv2.dilate(ink,ellipse(max(2,round(.7*radius))))
        return np.mean(nearby[path!=0]!=0)>=.98
    return supports


def clean(original, group, plate, grades):
    reading = plate["reading"]
    lines = {line["label"]:line for line in reading["lines"]}
    marks = {m["label"]:m for m in reading["marks"]}
    for drawing in group["lines"]:
        label=drawing.get("label")
        measured=lines.get(label,{})
        if proof := measured.get("commonExitProof"):
            actual=[[p["x"],p["y"]] for p in drawing["points"]]
            if (proof["number"]!=label or proof["originalSha256"]!=reading["originalSha256"] or
                    len(actual)!=len(measured["points"]) or not np.allclose(actual,measured["points"],rtol=0,atol=.00001)):
                raise ValueError("Drawing differs from the checked common exit")
        if proof := measured.get("repeatedBoulderProof"):
            actual=[[p["x"],p["y"]] for p in drawing["points"]]
            if (proof["number"]!=label or proof["originalSha256"]!=reading["originalSha256"] or
                    len(actual)!=len(measured["points"]) or not np.allclose(actual,measured["points"],rtol=0,atol=.00001)):
                raise ValueError("Drawing differs from the checked repeated boulder path")
        if proof := measured.get("projectExitProof"):
            actual=[[p["x"],p["y"]] for p in drawing["points"]]
            if (proof["number"]!=label or proof["originalSha256"]!=reading["originalSha256"] or
                    len(actual)!=len(measured["points"]) or not np.allclose(actual,measured["points"],rtol=0,atol=.00001)):
                raise ValueError("Drawing differs from the checked project exit")
        if label not in reading.get("singlePitchCheck",{}).get("labels",[]):
            continue
        proof=measured.get("stationProof",{})
        actual=[[p["x"],p["y"]] for p in drawing["points"]]
        if (proof.get("number")!=label or proof.get("originalSha256")!=reading["originalSha256"] or
                len(actual)!=len(measured.get("points",[])) or not np.allclose(actual,measured["points"],rtol=0,atol=.00001)):
            raise ValueError("Drawing differs from the checked single-pitch route")
    solid = bool(reading.get("detectorRecipe"))
    if not solid and (reading["held"] or set(lines) != set(grades) or set(lines) != set(marks) or
            {l.get("label") for l in group["lines"]} != set(lines) or len(group["lines"]) != len(lines)):
        raise ValueError("Independent labels, complete paths and printed grade locations are required")
    with Image.open(io.BytesIO(blobs.read(original["image_blob"]))) as im:
        rgb = np.asarray(im.convert("RGB"))
    if reading.get("embeddedKey"):
        from website_scan_traces import clean_scan
        data,residual=clean_scan(rgb,reading,group["lines"])
        sha=blobs.put(data)
        h,w=rgb.shape[:2]
        return (dict(imageBlob=sha,imageSha256=sha,width=w,height=h,lines=group["lines"],attempted=True,
                     pixelCleanupRecipe="scanned-plate-pigment-repair-v1",lineTracingRecipe=reading["detectorRecipe"],
                     maskOutcome="INK_REMOVED"),
                dict(outcome="CLEANED",reason="Localized route pigment and the printed paper key were removed in the original frame.",
                     rockPhotograph=True,linesRegistered=True,remainingInk=[]),residual)
    h,w = rgb.shape[:2]
    frame = np.array([w,h])
    hsv = cv2.cvtColor(rgb,cv2.COLOR_RGB2HSV)
    panorama = "panorama" in reading
    if panorama:
        from website_panorama import INTERVAL_CLEANUP_RECIPE, additional_interval_words, panorama_mask, verify_clean
        requested = []
        for drawing in group["lines"]:
            number=drawing.get("label")
            measured=lines.get(number)
            if not measured:
                raise ValueError("Drawing has no source route")
            if measured.get("pitchSegments"):
                points=[[p["x"],p["y"]] if isinstance(p,dict) else list(p) for p in drawing["points"]]
                alternatives=[measured["points"],*measured["pitchSegments"]]
                if not any(len(path)==len(points) and np.allclose(path,points,rtol=0,atol=.00001) for path in alternatives):
                    raise ValueError("Pitch drawing differs from its measured source segment")
            else:
                if number in requested:
                    raise ValueError("Repeated drawing for a source route")
                if measured.get("stationBranch") or measured.get("stationSpanProof"):
                    points = [[p["x"],p["y"]] for p in drawing["points"]]
                    if len(points)!=len(measured["points"]) or not np.allclose(points,measured["points"],rtol=0,atol=.00001):
                        kind = "span" if measured.get("stationSpanProof") else "branch"
                        raise ValueError(f"Station {kind} differs from its measured source path")
            requested.append(number)
        mask = panorama_mask(rgb,reading,list(dict.fromkeys(requested)),
                             original_support=registered_original(reading,original["sha256"],blobs.read))
    else:
        mask = solid_plate_mask(rgb,reading,grades,group) if solid else np.zeros((h,w),np.uint8)
    for number, line in (() if solid else lines.items()):
        points = np.round(np.asarray(line["points"])*frame).astype(np.int32)
        if ink_coverage(rgb,line["points"],line["colour"]) < .98:
            raise ValueError("Native asset no longer matches the source ink")
        radius = max(3,round(marks[number]["radiusPixels"]*w/reading["pixels"][0]))
        corridor = np.zeros_like(mask)
        cv2.polylines(corridor,[points],False,255,max(6,round(radius*.9)))
        for tip in (points[0],points[-1]):
            cv2.circle(corridor,tuple(tip),round(3.4*radius),255,-1)
        coloured = cv2.bitwise_and(colour_mask(hsv,line["colour"]),corridor)
        mask |= cv2.dilate(coloured,cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(7,7)))
        for tip in (points[0],points[-1]):
            cv2.circle(mask,tuple(tip),round(radius*1.22),255,-1)
        x0,y0,x1,y1 = (round(c*n) for c,n in zip(grades[number]["box"],(w,h,w,h),strict=True))
        pad=max(2,round(.18*radius))
        cv2.rectangle(mask,(x0-pad,y0-pad),(x1+pad,y1+pad),255,-1)
    if not .0001 < np.mean(mask != 0) < .16:
        raise ValueError("The repair region does not isolate localized printed markings")
    repaired = cv2.inpaint(rgb,mask,4,cv2.INPAINT_TELEA)
    output = io.BytesIO()
    Image.fromarray(repaired).save(output,"JPEG",quality=96,subsampling=0)
    data = output.getvalue()
    with Image.open(io.BytesIO(data)) as im:
        decoded = np.asarray(im.convert("RGB"))
    region = cv2.dilate(mask,np.ones((9,9),np.uint8))==0
    if np.abs(decoded.astype(np.int16)-rgb.astype(np.int16))[region].mean() > 3.5:
        raise ValueError("The decoded photo changed outside the source markings")
    residual = verify_clean(rgb,decoded,mask,reading) if panorama else {
        n:ink_coverage(decoded,line["points"],line["colour"]) for n,line in lines.items()}
    if solid and not panorama:
        for n in residual:
            if residual[n]>.16:
                residual[n]=specimen_residual(rgb,decoded,reading,lines[n])
    if not panorama and any(v>.16 for v in residual.values()):
        raise ValueError("Coloured ink remains on a measured source route")
    if solid and not panorama:
        repaired_hsv = cv2.cvtColor(decoded,cv2.COLOR_RGB2HSV)
        for symbol in reading.get("singlePitchCheck",{}).get("secondarySymbols",[]):
            a,b,c,d=np.rint(np.array(symbol["box"])*[w,h,w,h]).astype(int)
            region=np.s_[b:d,a:c]
            swatch=np.array(symbol["rgb"])
            ink=np.max(np.abs(rgb[region].astype(int)-swatch),axis=2)<47
            remaining=np.max(np.abs(decoded[region].astype(int)-swatch),axis=2)<47
            if not ink.any() or remaining[ink].mean()>.15:
                raise ValueError("A secondary station symbol remains on the decoded photograph")
        for colour in {m["colour"] for m in reading["marks"]}:
            region = (mask!=0) & (colour_mask(hsv,colour)!=0)
            remaining = np.count_nonzero(region & (colour_mask(repaired_hsv,colour)!=0))
            if not region.any() or remaining > .06*np.count_nonzero(region):
                raise ValueError("Coloured ink remains elsewhere on the numbered photograph")
    for word in ([] if panorama else (reading["printing"] if solid else grades.values())):
        x0,y0,x1,y1 = (round(c*n) for c,n in zip(word["box"],(w,h,w,h),strict=True))
        was = np.count_nonzero(rgb[y0:y1,x0:x1].min(axis=2)>218)
        after = np.count_nonzero(decoded[y0:y1,x0:x1].min(axis=2)>218)
        if not was or after > .08*was:
            raise ValueError("A printed grade is still visible")
    if panorama:
        panorama_recipe = INTERVAL_CLEANUP_RECIPE if additional_interval_words(reading) else reading["panorama"]["recipe"]
    sha = blobs.put(data)
    result = {"imageBlob":sha,"imageSha256":sha,"width":w,"height":h,"lines":group["lines"],"attempted":True,
              "pixelCleanupRecipe":panorama_recipe if panorama else (
                  STATION_RECIPE if reading.get("singlePitchCheck") else
                  "website-whole-numbered-plate-v1" if solid else "website-coloured-plate-v1"),
              "lineTracingRecipe":reading.get("detectorRecipe","numbered-solid-web-line-v1"),
              "maskOutcome":"INK_REMOVED"}
    verdict = {"outcome":"CLEANED", "reason":"The source markings were located on the original and the decoded repair passed ink, caption and exterior pixel checks.",
               "rockPhotograph":True,"linesRegistered":True,"remainingInk":[]}
    return result,verdict,residual


def preparation_key(asset, group, reading, grades):
    basis={key:reading.get(key) for key in ("originalSha256","pixels","marks","printing","lines","held",
                                            "singlePitchCheck","caption","panorama","detectorRecipe")}
    if reading.get("panorama"):
        from website_panorama import INTERVAL_CLEANUP_RECIPE,additional_interval_words
        if additional_interval_words(reading):
            basis["repairRecipe"]=INTERVAL_CLEANUP_RECIPE
    if reading.get("embeddedKey"):
        basis["embeddedKey"]=reading["embeddedKey"]
    if reading.get("visibleRoster"):
        basis["visibleRoster"]=reading["visibleRoster"]
    recipe = ("website-clean-registered-panorama-v1" if any(line.get("stationBranch") for line in reading.get("lines",[]))
              else "website-clean-photo-v2")
    return climb_topos.wire_digest([recipe,asset,group["pages"],group["lines"],basis,grades])


def full_photo_frame(association):
    crop=association.get("originalPage",{}).get("crop")
    return not crop or tuple(crop)==(0,0,1,1)


def prepare(version, associations, plates_by_page, *, historical=None, inventory=()):
    import website_historical_photo as panels

    groups=climb_topos.groups(associations)
    historical_proofs,held=panels.identify(inventory,historical or {},groups)
    held_assets={entry["originalAsset"] for entry in held if entry.get("originalAsset")}
    finished=[]
    for asset,group in groups.items():
        if asset in held_assets:
            continue
        panel=historical_proofs.get(asset)
        if panel:
            identity={name:panel[name] for name in ("slot","panelId","sourceOriginalSha256")}
            key=climb_topos.wire_digest([panels.RECIPE,asset,group["lines"],panel])
        else:
            if (not full_photo_frame(group) or len(group["pages"])!=1
                    or group["pages"][0] not in plates_by_page):
                continue
            plate,grades=plates_by_page[group["pages"][0]]
            identity={"slot":plate["reading"]["slot"]}
            key=preparation_key(asset,group,plate["reading"],grades)
        with connect() as db:
            match=db.execute("""SELECT receipt->>'verificationId' verification FROM units WHERE version_id=%s
                AND kind='website_photo_equivalence' AND input_key=%s""",(version,key)).fetchone()
            previous=db.execute("""SELECT id,receipt FROM units WHERE version_id=%s
                AND kind='climb_topo_verify' AND (input_key=%s OR id=%s)""",(version,key,match["verification"] if match else None)).fetchone()
            if previous and climb_topos.display_ready(previous["receipt"]):
                finished.append({**identity,"originalAsset":asset,
                                 "cleanedAsset":previous["receipt"]["assetId"],
                                 "verificationId":str(previous["id"]),"reused":True})
                continue
            blocked=db.execute("""SELECT receipt FROM units WHERE version_id=%s
                AND kind='website_photo_hold' AND input_key=%s AND receipt IS NOT NULL""",(version,key)).fetchone()
            if blocked:
                held.append({**identity,"originalAsset":asset,"basis":key,**blocked["receipt"]})
                continue
            original=db.execute("SELECT * FROM climb_media_assets WHERE asset_id=%s",(asset,)).fetchone()
        try:
            result,verdict,residual=panels.clean(original,group,panel) if panel else clean(original,group,plate,grades)
        except ValueError as exc:
            report={"reason":str(exc)}
            if isinstance(exc,panels.UnverifiedPanel) and exc.boxes:
                report["panelPixelBoxes"]=exc.boxes
            with connect() as db:
                proof_unit(db,version,"website_photo_hold",key,{"assetId":asset,"originalSha256":original["sha256"],
                           "pages":group["pages"],"inputSha256":key,
                           **({"historicalPanel":panel} if panel else {})},report)
            held.append({**identity,"originalAsset":asset,"basis":key,**report})
            continue
        data={"assetId":asset,"originalSha256":original["sha256"],"imageBlob":original["image_blob"],
              "sourcePages":group["pages"],"subjectIds":group["subjects"],"lines":group["lines"]}
        if panel:
            data["historicalPanel"]=panel
        with connect() as db:
            # A new reading can prove the exact same published bytes and line set.
            # Keep its new proof basis while preserving the original native binding.
            prior=climb_topos.reusable(db,version,asset,group["lines"]) if not panel else None
            if (prior and prior["receipt"]["preparation"]["outputSha256"]==result["imageSha256"] and
                    prior["receipt"]["preparation"]["sourcePages"]==group["pages"] and
                    prior["receipt"]["lines"]==result["lines"] and
                    prior["receipt"]["preparation"]["outcome"]==verdict["outcome"]):
                verification=str(prior["id"])
                proof_unit(db,version,"website_photo_equivalence",key,{"originalAsset":asset,"basis":key},
                           {"verificationId":verification})
                finished.append({**identity,"originalAsset":asset,
                                 "cleanedAsset":prior["receipt"]["assetId"],"verificationId":verification,"reused":True})
                continue
            cleanup=proof_unit(db,version,"climb_topo_cleanup",key,data,result)
            check={**data,"cleanupId":cleanup,"result":result}
            identifier=proof_unit(db,version,"climb_topo_verify",key,check)
            receipt=climb_topos.commit(db,{"id":identifier,"version_id":version,"input":check},verdict,dispatch=False)
        finished.append({**identity,"cleanedAsset":receipt["assetId"],"originalAsset":asset,
                         "verificationId":identifier,"lines":len(group["lines"]),"remainingColourFractions":residual,"reused":False})
    return {"prepared":finished,"held":held}
