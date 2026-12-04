"""Read an anchored two-pitch aid line through independently painted stations."""
from collections import defaultdict
import re
import subprocess

import cv2
import numpy as np

from numbered_web_photo import verified_number
from rockingest_engine import roped_grades
from website_panorama import paint_core, source_ink
from website_pitch_topo import ink_graph, pitch_grades, simplified, station_rings
from website_repeated_pitches import arc, at_arc, direct_leg, direction
from website_station_spans import through_directions
from website_swatch_numbers import RECIPE as SWATCH_RECIPE


RECIPE = "numbered-aid-stations-v1"
AID = re.compile(r"A[0-5][+-]?", re.I)
MAX_OBSERVATIONS = 8
MAX_WORD_BOXES = 4
MAX_LOCAL_WORDS = 4


def aid_sequence(text):
    grades = pitch_grades(text)
    if len(grades)==2 and roped_grades.aid_only(grades[1]) and (
            roped_grades.aid_only(grades[0]) or roped_grades.free_and_aid(grades[0])):
        return grades
    return []


def closed_rim(ink, x, y, radius):
    yy,xx = np.ogrid[-2*radius:2*radius+1,-2*radius:2*radius+1]
    local = ink[y-2*radius:y+2*radius+1,x-2*radius:x+2*radius+1]
    if local.shape!=(len(yy),xx.size):
        return False
    depth,angle = np.hypot(xx,yy), np.arctan2(yy,xx)
    rim = (depth>=.72*radius)&(depth<=1.19*radius)
    sectors = np.mod(np.floor((angle+np.pi)*(4/np.pi)).astype(int),8)
    fills = np.bincount(sectors[rim & local],minlength=8)/np.maximum(1,np.bincount(sectors[rim],minlength=8))
    return np.count_nonzero(fills>=.35)>=7


def visible_rings(plate, masks, colour, radius, discs, corridor):
    distance = cv2.distanceTransform((~masks[colour]).astype(np.uint8),cv2.DIST_L2,5)
    rings = []
    for key,ink in masks.items():
        for x,y,r in station_rings(plate,ink,radius):
            if (distance[y,x]>1.45*r or not closed_rim(ink,x,y,r) or
                    any(np.hypot(x-a,y-b)<1.12*s for a,b,s,_,_ in discs)):
                continue
            if key!=colour:
                h,w=corridor.shape
                below=corridor[y+r:min(h,y+3*r),max(0,x-2*r):min(w,x+2*r+1)]
                above=corridor[max(0,y-3*r):y-r,max(0,x-2*r):min(w,x+2*r+1)]
                if min(np.count_nonzero(above),np.count_nonzero(below))>=r:
                    continue
            rings.append((x,y,r,key))
    distinct = []
    for ring in sorted(rings,key=lambda n:(n[3]!=colour,-n[2])):
        x,y,r,_=ring
        if not any(np.hypot(x-u,y-v)<=max(r,d) for u,v,d,_ in distinct):
            distinct.append(ring)
    return distinct


def bracketed_gaps(ink, occluded, radius):
    """Only close straight narrow strokes, and only inside observed occluders."""
    painted = ink.astype(np.uint8)
    joined = np.zeros(ink.shape,bool)
    reach = round(1.34*radius)
    for theta in np.arange(24)*np.pi/24:
        x,y = np.rint(reach*np.array([np.cos(theta),np.sin(theta)])).astype(int)
        brush = np.zeros((2*reach+1,2*reach+1),np.uint8)
        cv2.line(brush,(reach-x,reach-y),(reach+x,reach+y),1)
        tangent=np.zeros_like(brush)
        dx,dy=round(x*.34),round(y*.34)
        cv2.line(tangent,(reach-dx,reach-dy),(reach+dx,reach+dy),1)
        directional = cv2.morphologyEx(painted,cv2.MORPH_OPEN,tangent)
        joined |= cv2.morphologyEx(directional,cv2.MORPH_CLOSE,brush)!=0
    return joined & occluded & ~ink


def optical_boxes(rgb, words, discs, colour, radius):
    height,width=rgb.shape[:2]
    printed=np.zeros((height,width),np.uint8)
    for word,box in words:
        (x,y),(u,v)=np.rint(box).astype(int)
        if u-x>6*radius or v-y>2*radius:
            continue
        patch=rgb[y:v+1,x:u+1]
        pale=(patch.min(axis=2)>=190)&(np.ptp(patch,axis=2)<53)
        if pale.any() and pale.mean()>=.09:
            cv2.rectangle(printed,(x-2,y-2),(u+2,v+2),1,-1)
    foreign=np.zeros((height,width),np.uint8)
    for x,y,r,_,key in discs:
        if key!=colour:
            cv2.circle(foreign,(x,y),round(1.12*r),1,-1)
    return (printed|foreign)!=0


def endpoint(path, ring, ink, radius):
    """The pigment meets this ring and stops in the measured approach direction."""
    x,y,r,_ = ring
    centre = np.asarray([x,y])
    length = arc(path)
    near = at_arc(path,length,length[-1]-r*1.6)
    past = at_arc(path,length,length[-1]-r*2.7)
    approach = direction(near,centre)
    if np.dot(direction(past,near),approach)<.72:
        return False
    h,w=ink.shape
    yy,xx=np.ogrid[max(0,y-round(3*r)):min(h,y+round(3*r+1)),max(0,x-round(3*r)):min(w,x+round(3*r+1))]
    depth=np.hypot(xx-x,yy-y)
    projection=(xx-x)*approach[0]+(yy-y)*approach[1]
    next_ink = ink[yy,xx] & (projection>=1.15*r) & (depth<=2.5*r) & (projection>=.78*depth)
    return np.count_nonzero(next_ink)<=max(2,.032*r*radius)



def exits_on_paint(path, ring, nearby, radius):
    """A different stroke cannot borrow a hollow station through overprinted type."""
    length=arc(path)
    outside=(length>=ring[2]+2)&(length<=ring[2]+max(5.,radius))
    x,y=path[outside].T
    return len(x)>=4 and nearby[y,x].mean()>=.65


def itinerary(net, rings, label, colour, own):
    number, = net[1][label]
    x,y,r = net[0][number]
    feet,mids,ends = [],[],[]
    for j,ring in enumerate(rings):
        if ring[1]>y+1.6*r:
            path,ambiguous=direct_leg(net,j,number,minimum_check_span=3)
            if path is not None and endpoint(path[::-1],ring,own,r):
                feet.append((j,path,ambiguous))
        if ring[1]<y-1.6*r:
            if ring[3]==colour:
                path,ambiguous=direct_leg(net,number,j,minimum_check_span=3)
                if path is not None:
                    mids.append((j,path,ambiguous))
            ends.append(j)
    details={"footCandidates":[rings[j][:2] for j,_,_ in feet],"intermediateCandidates":[rings[j][:2] for j,_,_ in mids]}
    if len(feet)!=1 or len(mids)!=1 or any(v[2] for v in feet+mids):
        return None,"aid_station_lower_itinerary_unresolved",details
    foot,lower,_=feet[0]
    mid,upper,_=mids[0]
    if not through_directions(lower[::-1],upper,r):
        return None,"aid_station_numeral_corridor_unresolved",details
    terminal=[]
    nearby=cv2.dilate(own.astype(np.uint8),np.ones((3,3),np.uint8))
    for j in ends:
        if rings[j][1]>=rings[mid][1]-3*r:
            continue
        path,ambiguous=direct_leg(net,mid,j,minimum_check_span=3)
        if (path is not None and exits_on_paint(path,rings[mid],nearby,r) and
                endpoint(path,rings[j],own,r)):
            terminal.append((j,path,ambiguous))
    details["terminalCandidates"]=[rings[j][:2] for j,_,_ in terminal]
    if len(terminal)!=1 or terminal[0][2]:
        return None,"aid_station_upper_itinerary_unresolved",details
    finish,tops,_=terminal[0]
    rays = [direction(v[0],at_arc(v,arc(v),2.6*r)) for v in (upper[::-1],tops)]
    if np.dot(*rays)>-.25:
        return None,"aid_station_intermediate_corridor_unresolved",details
    return ((foot,mid,finish),(np.vstack((lower,upper[1:])),tops)),None,details


def read_path(rgb, reading, numeral, grades, sha):
    pigments=reading["panorama"]["pigments"]
    colour=numeral["colour"]
    size=np.array(rgb.shape[1::-1]); radius=numeral["radiusPixels"]
    centre=np.array([numeral["x"],numeral["y"]])*size
    evidence={"recipe":RECIPE,"number":numeral["label"],"originalSha256":sha,"numeral":numeral,"captionGrades":grades}
    if not 6<=radius<=90 or colour not in pigments:
        return None,"aid_station_pigment_unverified",evidence
    lo=np.maximum(0,np.rint(centre-np.array([16,34])*radius).astype(int))
    hi=np.minimum(size,np.rint(centre+np.array([16,16])*radius).astype(int))
    span=hi-lo
    if np.min(span)<40 or np.prod(span)>7_000_000:
        return None,"aid_station_frame_unverified",evidence
    frame=np.rint(span*min(1.,11/radius)).astype(int)
    frame[1]=round(span[1]*frame[0]/span[0]); scale=frame/span
    if np.min(frame)<40:
        return None,"aid_station_frame_unverified",evidence
    tile=rgb[lo[1]:hi[1],lo[0]:hi[0]]
    plate=cv2.resize(tile,tuple(frame),interpolation=cv2.INTER_AREA)
    local_radius=float(radius*scale.mean())

    def local(points):
        return (np.asarray(points)*size-lo)*scale

    def original(point):
        return ((point/scale+lo)/size).round(7).tolist()

    evidence["sourcePixelBox"]=[*lo.tolist(),*hi.tolist()]
    discs=[]
    marks=[m for m in reading["marks"] if verified_number(m) or m["colour"]!=colour]
    marks.extend(m for m in reading.get("swatchNumerals",()) if m.get("originalSha256")==sha)
    for mark in marks:
        x,y=np.rint(local([mark["x"],mark["y"]])).astype(int)
        r=max(2,round(mark["radiusPixels"]*scale.mean()))
        if r<x<frame[0]-r and r<y<frame[1]-r:
            discs.append((x,y,r,mark["label"],mark["colour"]))
    words=[(word,local(np.asarray(word["box"]).reshape(2,2))) for word in reading.get("printing",())]
    words=[(word,box) for word,box in words if (box>=0).all() and (box<frame).all()]
    masks={key:source_ink(tile,{key:value},radius,int(frame[0]))!=0 for key,value in pigments.items()}
    core=cv2.resize(paint_core(tile,pigments[colour]),tuple(frame),interpolation=cv2.INTER_AREA)>8
    edge=cv2.dilate(core.astype(np.uint8),np.ones((5,5),np.uint8))!=0
    own=masks[colour] & edge
    occluded=optical_boxes(plate,words,discs,colour,local_radius)
    bridged=bracketed_gaps(own,occluded,local_radius)
    rings=visible_rings(plate,masks,colour,local_radius,discs,own | bridged)
    if not 3<=len(rings)<=40:
        return None,"aid_station_rings_unverified",evidence
    numbers=[(x,y,r,n) for x,y,r,n,key in discs if key==colour]
    net=ink_graph(plate,colour,numbers,observed_ink=own|bridged,stations=[r[:3] for r in rings],station_margin=2)
    if net is None or len(net[1].get(numeral["label"],()))!=1:
        return None,"aid_station_numeral_unbound",evidence
    selected,issue,details=itinerary(net,rings,numeral["label"],colour,own)
    if issue:
        return None,issue,{**evidence,**{k:[original(p) for p in v] for k,v in details.items()}}
    indices,paths=selected
    distance=cv2.distanceTransform((~own).astype(np.uint8),cv2.DIST_L2,5)
    symbols=np.zeros(own.shape,np.uint8)
    nx,ny,nr=net[0][net[1][numeral["label"]][0]]
    cv2.circle(symbols,(nx,ny),nr+2,1,-1)
    for j in indices:
        x,y,r,_=rings[j]
        cv2.circle(symbols,(x,y),r+3,1,-1)
    seen=[]
    for path in paths:
        x,y=path.T
        observed=distance[y,x]<=1.43
        evidenced=observed | (symbols[y,x]!=0) | (occluded[y,x] & bridged[y,x])
        missing=np.flatnonzero(~evidenced)
        gaps=np.split(missing,np.flatnonzero(np.diff(missing)>1)+1)
        if observed.mean()<.68 or len(missing)>.08*len(path) or max(map(len,gaps))>max(3,.5*local_radius):
            return None,"aid_station_ink_gap_unverified",evidence
        seen.append(round(float(observed.mean()),5))
    evidence["directInkFractions"]=seen
    grade_words=[(word,box) for word,box in words if word.get("printedLabel") in (None,numeral["label"])]
    evidence["upperPhotographedGrade"]=aid_word(paths[1],grade_words,local_radius,
                                                 original=rgb,native_radius=radius,to_local=local)
    segments=[[original(p) for p in np.rint(np.asarray(simplified(path,frame))*frame)] for path in paths]
    evidence["stations"]=[{"point":original(np.asarray(rings[j][:2])),"pigment":rings[j][3],
                           "radiusPixels":round(float(rings[j][2]/scale.mean()),3)} for j in indices]
    return {"label":numeral["label"],"colour":colour,"points":segments[0]+segments[1][1:],"recipe":RECIPE,
            "sourceAnchors":[[numeral["x"],numeral["y"]]],"originalSha256":sha,
            "pitchSegments":segments,"printedPitchGrades":grades,"aidStationProof":evidence},None,{}


def glyph_groups(tile, radius, threshold):
    """Keep whole adjacent glyphs on one baseline in the actual white pixels."""
    light=((tile.min(axis=2)>=threshold)&(np.ptp(tile,axis=2)<44)).astype(np.uint8)
    _,ids,stats,_=cv2.connectedComponentsWithStats(light)
    shapes=[(i,x,y,w,h) for i,(x,y,w,h,area) in enumerate(stats[1:],1)
            if area>=max(4,.017*radius**2) and w>=.06*radius and h>=.10*radius]
    tall=[part for part in shapes if .47*radius<=part[4]<=1.65*radius and .23*part[4]<=part[3]<=1.1*part[4]]
    if len(shapes)>36 or len(tall)>16:
        return []
    results=[]
    for i,x,y,w,h in tall:
        same=[(j,a,b,v,t) for j,a,b,v,t in shapes if j!=i and
              abs((b+t)-(y+h))<=.16*h and b<=y+.24*h and t>=.57*h]
        if any(-.12*h<=x-(a+v)<=.39*h and y+.12*h<=b+.5*t<=y+1.02*h
               for j,a,b,v,t in shapes if j!=i):
            continue
        following=[q for q in same if -.08*h<=q[1]-(x+w)<=.39*h]
        if len(following)!=1 or following[0] not in tall:
            continue
        j,a,b,v,t=following[0]
        if not .76*h<=t<=1.24*h or abs(b-y)>.18*h:
            continue
        right=a+v
        # Any close glyph at this height belongs to the same word. Permit one
        # possible sign, but never silently read a clipped longer annotation.
        adjoining=[q for q in shapes if q[0] not in (i,j) and
                   -.04*h<=q[1]-right<=.36*h and
                   y+.12*h<=q[2]+.5*q[4]<=y+1.02*h]
        if len(adjoining)>1 or (adjoining and (adjoining[0][4]>.72*h or adjoining[0][3]>.65*h)):
            continue
        parts=[(i,x,y,w,h),(j,a,b,v,t),*adjoining]
        lo=np.min([(part[1],part[2]) for part in parts],axis=0)
        hi=np.max([(part[1]+part[3],part[2]+part[4]) for part in parts],axis=0)
        if (lo<max(2,.12*h)).any() or (hi>np.array(tile.shape[1::-1])-max(2,.12*h)).any():
            continue
        glyph=np.isin(ids[lo[1]:hi[1],lo[0]:hi[0]],[part[0] for part in parts]).astype(np.uint8)
        results.append((np.r_[lo,hi],glyph,len(parts)))
    return results


def optical_aid_words(rgb, box, radius):
    """Re-read isolated, physically complete source words, with no expected grade input."""
    size=np.array(rgb.shape[1::-1]); measured=np.rint(np.asarray(box).reshape(2,2)*size).astype(int)
    span=measured[1]-measured[0]
    if not (.45*radius<=span[1]<=2.0*radius and .65*radius<=span[0]<=7*radius):
        return []
    padding=round(.32*radius)
    lo=np.maximum(0,measured[0]-padding)
    hi=np.minimum(size,measured[1]+padding)
    tile=rgb[lo[1]:hi[1],lo[0]:hi[0]]
    bands=[glyph_groups(tile,radius,threshold) for threshold in (191,212)]
    if not all(bands) or max(map(len,bands))>MAX_LOCAL_WORDS:
        return []
    result=[]
    for bounds,glyph,count in bands[0]:
        candidate=bounds.reshape(2,2)+lo
        if (candidate[0]<measured[0]-.12*radius).any() or (candidate[1]>measured[1]+.12*radius).any():
            continue
        matched=[other for other in bands[1] if other[2]==count and np.max(np.abs(bounds-other[0]))<=.14*radius]
        if len(matched)!=1:
            continue
        texts=[]
        try:
            for mode,mask in zip(("7","13"),(glyph,matched[0][1]),strict=True):
                rendered=cv2.resize((1-mask)*255,(round(60*mask.shape[1]/mask.shape[0]),60),interpolation=cv2.INTER_CUBIC)
                data=cv2.imencode(".png",cv2.copyMakeBorder(rendered,18,18,18,18,cv2.BORDER_CONSTANT,value=255))[1]
                read=subprocess.run(["tesseract","stdin","stdout","--psm",mode],input=data.tobytes(),
                                    capture_output=True,check=True,timeout=3)
                texts.append(read.stdout.decode().strip())
        except (subprocess.TimeoutExpired,subprocess.CalledProcessError):
            return []
        if texts[0]==texts[1] and AID.fullmatch(texts[0]) and len(texts[0])==count:
            word_box=(candidate/size).reshape(-1).tolist()
            result.append({"grade":texts[0],"box":word_box})
    return result


def aid_word(path, words, radius, *, original=None, native_radius=None, to_local=None):
    """Use a complete, independently read aid word lying on the interior stroke."""
    length=arc(path)
    inside=path[(length>=radius)&(length<=length[-1]-radius)]
    if not len(inside):
        return None

    def touches(box):
        lo,hi=box
        gap=np.maximum(0,np.maximum(lo-inside,inside-hi))
        # The word must touch the ink corridor in its own vertical extent.
        return np.count_nonzero((gap[:,0]<=.13*radius)&(gap[:,1]==0))>=max(2,.25*radius)

    candidates=[{"grade":word["text"],"box":word["box"]} for word,box in words
                if word.get("recognized") and AID.fullmatch(word["text"]) and touches(box)]
    if not candidates and original is not None:
        unresolved=[word["box"] for word,box in words if not word.get("recognized") and touches(box)]
        if len(unresolved)<=MAX_WORD_BOXES:
            for box in unresolved:
                for word in optical_aid_words(original,box,native_radius):
                    if touches(to_local(np.asarray(word["box"]).reshape(2,2))) and word not in candidates:
                        candidates.append(word)
    return candidates[0] if len(candidates)==1 else None


def same_swatch(mark, row, sha):
    return (mark.get("recipe")==SWATCH_RECIPE and mark.get("originalSha256")==sha and
            len(mark.get("inkContinuations",()))==2 and mark.get("legend")==
            {key:row[key] for key in ("label","name","grade")})


def observe_aid_paths(rgb, reading, legend, sha):
    roster=defaultdict(list)
    for row in legend:
        roster[row["label"]].append(row)
    # Existing paths remain authoritative under their own rules. A swatch
    # observation must already carry an independent glyph and caption reading.
    legacy=[m for m in reading["marks"] if verified_number(m)]
    swatches=[m for m in reading.get("swatchNumerals",()) if len(roster[m["label"]])==1 and
              same_swatch(m,roster[m["label"]][0],sha)]
    admitted={line["label"] for line in reading["lines"]}
    groups=defaultdict(list)
    for mark in legacy+swatches:
        groups[mark["label"]].append(mark)
    local=[]
    for label, marks in sorted(groups.items()):
        if label in admitted or len(roster[label])!=1 or not roster[label][0]["name"]:
            continue
        if not (grades:=aid_sequence(roster[label][0]["grade"])):
            continue
        local.append((label,marks,grades))
    lines=[]
    for index,(label,marks,grades) in enumerate(local):
        numeral=marks[0]
        if index>=MAX_OBSERVATIONS or len(marks)!=1:
            line=None
            issue="aid_station_observation_limit" if index>=MAX_OBSERVATIONS else "aid_station_numeral_ambiguous"
            proof={"numerals":marks[:4]}
        else:
            line,issue,proof=read_path(rgb,reading,numeral,grades,sha)
        if issue:
            reading["held"].append({"code":issue,"label":label,"originalSha256":sha,
                                    "point":[numeral["x"],numeral["y"]],**proof})
        else:
            lines.append(line)
    if lines:
        reading["aidStationCandidates"]=lines


def register_aid_paths(entries, plates):
    """Bind independent views to one translated row and separate caption placements."""
    from website_grade_intervals import published_views

    bindings=[]
    claims=defaultdict(int)
    for entry in entries:
        if (not entry.get("table") or not aid_sequence(entry["table"][0]["fields"].get("Grade","")) or
                not (views:=published_views(entry,plates,grammar=aid_sequence))):
            continue
        bindings.append((entry["label"],views))
        for slot in views:
            claims[slot,entry["label"]]+=1
    observed={}
    for slot,plate in plates.items():
        reading=plate["reading"]
        existing={line["label"] for line in reading.get("lines",())}
        for line in reading.pop("aidStationCandidates",()):
            if line["label"] not in existing:
                observed[slot,line["label"]]=line
    resolved=set()
    reasons={key:"aid_station_table_caption_unbound" for key in observed}
    for label,views in bindings:
        peers=[]
        for slot,source in views.items():
            key=slot,label
            if claims[key]!=1 or key not in observed:
                continue
            line=observed[key]
            proof=line["aidStationProof"]
            if (proof["captionGrades"]!=source["catalogueGrades"] or
                    line["originalSha256"]!=plates[slot]["reading"]["originalSha256"]):
                continue
            peers.append((slot,line,source))
            reasons[key]="aid_station_paired_original_unverified"
        if len({line["originalSha256"] for _,line,_ in peers})<2:
            continue
        expected=peers[0][1]["aidStationProof"]["captionGrades"][1].casefold()
        cited=[{"slot":slot,"originalSha256":line["originalSha256"],**refs,
                "upperPhotographedGrade":line["aidStationProof"]["upperPhotographedGrade"]}
               for slot,line,refs in sorted(peers)]
        if any((word:=item["upperPhotographedGrade"]) and word["grade"].casefold()!=expected for item in cited):
            reasons.update({(slot,label):"aid_station_upper_printed_grade_conflict" for slot,_,_ in peers})
            continue
        for (slot,line,_),own in zip(sorted(peers),cited,strict=True):
            proof=line["aidStationProof"]
            other=min((item for item in cited if item["originalSha256"]!=own["originalSha256"]),
                      key=lambda item:(item["upperPhotographedGrade"] is None,item["slot"]))
            pair=sorted([own,other],key=lambda item:item["slot"])
            if not any(item["upperPhotographedGrade"] for item in pair):
                reasons[slot,label]="aid_station_upper_printed_grade_unbound"
                # Preserve the measured route and literal grades. The owner
                # pitch records need an independent witness of the upper word.
            reading=plates[slot]["reading"]
            reading["lines"].append({**line,"aidStationProof":{**proof,"pairedViews":pair}})
            resolved.add((slot,label))
    for (slot,label),line in observed.items():
        reading=plates[slot]["reading"]
        for field in ("held","sourceHolds"):
            if (slot,label) in resolved:
                reading[field]=[item for item in reading.get(field,()) if item.get("label")!=label or item["code"] not in (
                    "panorama_swatch_trace_unverified","unresolved_pitch_sequence","disconnected_numbered_markers")]
                if reasons[slot,label]!="aid_station_upper_printed_grade_unbound":
                    continue
            reading.setdefault(field,[]).append({"code":reasons[slot,label],"label":label,
                "originalSha256":line["originalSha256"],"point":line["sourceAnchors"][0],
                "stations":line["aidStationProof"]["stations"]})
    return sorted({slot for slot,_ in resolved})
