"""Follow an ascending single-pitch stroke from a crowded, independently read start to its station."""
import cv2
import numpy as np

from climbing_ingest_worker.numbered_topo import disc_ink
from numbered_web_photo import verified_number
from website_single_pitch import stations


def spans(mask, y, x, reach, limit):
    left=max(0,int(np.floor(x-reach)))
    right=min(mask.shape[1],int(np.ceil(x+reach))+1)
    if not 0<=y<mask.shape[0] or left>=right:
        return []
    painted=np.flatnonzero(mask[y,left:right])+left
    if not len(painted):
        return []
    groups=np.split(painted,np.flatnonzero(np.diff(painted)>1)+1)
    return [float((g[0]+g[-1])/2) for g in groups if len(g)<=limit and
            (g[0]>left or left==0) and (g[-1]<right-1 or right==mask.shape[1])]


def upward_fork(mask, x, y, radius):
    """Follow all touching paint upwards, including arms outside the predicted tangent."""
    reach=round(2.5*radius)
    left,right=max(0,round(x)-reach),min(mask.shape[1],round(x)+reach+1)
    live=np.zeros(right-left,bool)
    live[max(0,round(x)-left-1):round(x)-left+2]=True
    for row in mask[max(0,y-round(1.7*radius)):y,left:right][::-1]:
        live=(live | np.r_[False,live[:-1]] | np.r_[live[1:],False]) & (row!=0)
        columns=np.flatnonzero(live)
        if not len(columns):
            return False
        if np.any(np.diff(columns)>max(2,.42*radius)):
            return True
    return False


def ascending_stroke(mask, center, radius, ends, others, *, terminal_rim=False):
    x,y=center
    # A start owns its exit only if the thin stroke leaves its disc on top and
    # no stroke leaves it below. This excludes mid-line numbers.
    def exits(sign):
        yy=y+sign*round(1.13*radius)
        candidates=spans(mask,yy,x,1.45*radius,.65*radius)
        return [(a,yy) for a in candidates if abs(a-x)<.91*radius and
                all(np.hypot(a-b,yy-c)>np.hypot(a-x,yy-y)+.12*radius for (b,c),_ in others)]
    top=exits(-1)
    if len(top)!=1 or exits(1):
        return None
    samples=[top[0]]
    gaps=[]
    # Work in original raster rows. A merged stem is usable when it has a
    # single upward continuation. A fork that separates upwards stays held.
    for _ in range(mask.shape[0]):
        px,py=samples[-1]
        previous=next((p for p in reversed(samples[:-1]) if p[1]-py>=.55*radius),samples[0])
        slope=(px-previous[0])/max(1,previous[1]-py)
        if abs(slope)>1.9:
            return None
        reachable=[]
        for stop,r,kind in ends:
            dx,dy=stop[0]-px,py-stop[1]
            if 0<=dy<=1.28*r and np.hypot(dx,dy)<=1.44*r and abs(dx-slope*dy)<=.62*r:
                reachable.append((stop,r,kind))
        if reachable:
            if len(reachable)!=1 or y-py<5*radius:
                return None
            stop,_,kind=reachable[0]
            points=np.asarray([center,*samples,stop],np.float32)
            return cv2.approxPolyDP(points,.65,False).reshape(-1,2),kind,gaps
        if len(samples)%max(2,round(.50*radius))==1 and upward_fork(mask,px,py,radius):
            return None
        next_point=None
        for step in range(1,round(1.35*radius)+1):
            yy=py-step
            if yy<0:
                return None
            prediction=px+slope*step
            allowance=2.3 if step==1 else min(.45*radius,2.1+.19*step)
            options=[a for a in spans(mask,yy,prediction,allowance+.70*radius,.62*radius)
                     if abs(a-prediction)<=allowance]
            if len(options)>1:
                return None
            if options:
                next_point=(options[0],yy)
                if step>2:
                    if upward_fork(mask,px,py,radius):
                        return None
                    # Check the landing tangent above the gap independently.
                    delta=max(2,round(.33*radius))
                    ahead=spans(mask,yy-delta,options[0]+slope*delta,1.1*radius,.62*radius)
                    if sum(abs(z-options[0]-slope*delta)<=max(2,.25*radius) for z in ahead)!=1:
                        if not terminal_rim:
                            return None
                        # The last dash can land directly on a station rim. The
                        # rim is wider than a stroke. Check its measured centre
                        # and tangent here, then let the ordinary stop test finish.
                        rims=[end for end,r,_ in ends if 0<yy-end[1]<=1.15*r
                              and np.hypot(options[0]-end[0],yy-end[1])<=1.19*r
                              and abs(end[0]-options[0]-slope*(yy-end[1]))<=.60*r]
                        if ahead or len(rims)!=1:
                            return None
                    gaps.append([samples[-1],next_point])
                break
        if next_point is None or any(np.hypot(next_point[0]-b,next_point[1]-c)<.91*r for (b,c),r in others):
            return None
        samples.append(next_point)
    return None


def recover_stations(rgb, reading, *, new_numbers=None):
    check=reading.get("singlePitchCheck",{})
    existing={line["label"] for line in reading["lines"]}
    eligible={v["label"] for v in reading.get("sourceHolds",[])+reading.get("held",[]) if
              v.get("code") in ("trace_does_not_start_at_its_numeral","ambiguous_junction","unresolved_route_branch")}
    wanted=(set(check.get("labels",[])) & eligible)-existing
    if new_numbers is not None:
        wanted&=new_numbers
    if not wanted or check.get("originalSha256")!=reading["originalSha256"]:
        return
    oh,ow=rgb.shape[:2]
    scale=min(1.,1400/max(ow,oh))
    w,h=round(ow*scale),round(oh*scale)
    small=cv2.resize(rgb,(w,h),interpolation=cv2.INTER_AREA)
    marks=reading["marks"]
    frame=np.array([w,h])
    recovered=set()
    for colour in sorted({m["colour"] for m in marks if verified_number(m) and m["label"] in wanted}):
        discs=[((round(m["x"]*w),round(m["y"]*h)),round(m["radiusPixels"]*scale),m)
               for m in marks if m["colour"]==colour]
        mask=disc_ink(small,discs)
        radius=float(np.median([r for _,r,_ in discs]))
        ends=stations(rgb,small,colour,marks,radius,check["secondarySymbols"])
        for i,(center,r,m) in enumerate(discs):
            number=m["label"]
            if not verified_number(m) or number not in wanted or sum(n["label"]==number for _,_,n in discs)!=1:
                continue
            others=[(c,rr) for j,(c,rr,_) in enumerate(discs) if j!=i]
            if not any(np.linalg.norm(np.subtract(center,c))<2.8*r for c,_ in others):
                continue
            route=ascending_stroke(mask,center,r,ends,others,terminal_rim=new_numbers is not None)
            if route is None:
                continue
            points,kind,gaps=route
            points=(points/frame).round(7).tolist()
            recipe="numbered-ascending-station-v1"
            proof={"recipe":check["recipe"],"tracingRecipe":recipe,"originalSha256":reading["originalSha256"],"number":number,"start":points[0],
                   "finish":points[-1],"finishKind":kind,"paintGaps":(np.asarray(gaps)/frame).round(7).tolist() if gaps else []}
            reading["lines"].append({"label":number,"colour":colour,"points":points,"originalSha256":reading["originalSha256"],
                                     "recipe":recipe,"stationProof":proof})
            recovered.add(number)
    for field in ("held","sourceHolds"):
        if recovered and field in reading:
            reading[field]=[v for v in reading[field] if v.get("label") not in recovered]


def printed_coverage(rgb, line, reading):
    """Measure the original paint between the independently located ends of printed dashes."""
    from website_photo_sources import ink_coverage
    points=line["points"]
    colour=line["colour"]
    proof=line.get("stationProof",{})
    gaps=proof.get("paintGaps",[])
    if not gaps or proof.get("tracingRecipe")!="numbered-ascending-station-v1":
        return ink_coverage(rgb,points,colour)
    if (proof.get("originalSha256")!=reading["originalSha256"] or proof["start"]!=points[0] or
            proof["finish"]!=points[-1] or proof["number"]!=line["label"]):
        return 0.
    h,w=rgb.shape[:2]
    frame=np.array([w,h])
    radius=np.median([m["radiusPixels"] for m in reading["marks"]])*w/reading["pixels"][0]
    path=np.asarray(points)*frame
    vectors=np.diff(path,axis=0)
    lengths=np.linalg.norm(vectors,axis=1)
    along=np.r_[0,np.cumsum(lengths)]
    running=0.
    cuts=[]
    for pair in gaps:
        offsets=[]
        for point in np.asarray(pair)*frame:
            ratios=np.clip(((point-path[:-1])*vectors).sum(1)/np.maximum(lengths**2,1e-12),0,1)
            distances=np.linalg.norm(path[:-1]+vectors*ratios[:,None]-point,axis=1)
            i=int(distances.argmin())
            if distances[i]>.25*radius:
                return 0.
            offsets.append(along[i]+ratios[i]*lengths[i])
        a,b=offsets
        if not running<=a<b<=a+1.6*radius:
            return 0.
        cuts.append((running,a))
        running=b
    cuts.append((running,along[-1]))
    painted=sum(b-a for a,b in cuts)
    if painted<.8*along[-1]:
        # A regularly dashed line can print as much blank space as paint.
        # Confirm both the period and the absence of its actual pigment inside
        # every gap. An interrupted or guessed continuation fails this check.
        if len(cuts)<7 or painted<.44*along[-1]:
            return 0.
        widths=np.array([b-a for a,b in cuts[1:-1]])
        blanks=np.array([cuts[i+1][0]-b for i,(_,b) in enumerate(cuts[:-1])])
        if any(min(series)<.55*np.median(series) or max(series)>1.5*np.median(series) for series in (widths,blanks)):
            return 0.
        mark=next((m for m in reading["marks"] if m["label"]==line["label"] and verified_number(m)),None)
        if not mark:
            return 0.
        channel={"red":0,"green":1,"blue":2}[colour]
        x,y=np.rint(np.array([mark["x"],mark["y"]])*frame).astype(int)
        pad=max(2,round(.63*radius))
        sample=rgb[max(0,y-pad):y+pad+1,max(0,x-pad):x+pad+1].astype(np.int16)
        chroma=sample[:,:,channel]-np.max(np.delete(sample,channel,axis=2),axis=2)
        if not np.any(chroma>45):
            return 0.
        pigment=np.median(sample[chroma>45],axis=0)
        pad=max(1,round(.085*radius))
        for i,(_,b) in enumerate(cuts[:-1]):
            middle=(b+cuts[i+1][0])/2
            x,y=[round(np.interp(middle,along,path[:,k])) for k in (0,1)]
            tile=rgb[max(0,y-pad):y+pad+1,max(0,x-pad):x+pad+1]
            if not tile.size or np.any(np.max(np.abs(tile-pigment),axis=2)<35):
                return 0.
    count=0.
    for a,b in cuts:
        if b<=a:
            continue
        positions=np.r_[a,along[(along>a)&(along<b)],b]
        section=np.column_stack([np.interp(positions,along,path[:,k]) for k in (0,1)])/frame
        count+=(b-a)*ink_coverage(rgb,section.tolist(),colour)
    return count/painted


def add_dashed_drawing(photo, reading, ref, marks, rgb, citation, fields):
    if "topo_line" in fields:
        return
    number=ref["label"]
    matches=[line for line in reading["lines"] if line["label"]==number]
    if len(matches)!=1:
        return
    line,=matches
    proof=line.get("stationProof",{})
    owners=[m for m in marks if verified_number(m) and m["label"]==number and m["colour"]==line["colour"]]
    if (not proof.get("paintGaps") or proof.get("tracingRecipe")!="numbered-ascending-station-v1" or
            proof.get("recipe")!=reading.get("singlePitchCheck",{}).get("recipe") or len(owners)!=1 or
            np.linalg.norm(np.asarray(line["points"][0])-[owners[0]["x"],owners[0]["y"]])>.003):
        return
    coverage=printed_coverage(rgb,line,reading)
    if coverage>=.98:
        citation["locator"].update(originalPrintedInkCoverage=round(coverage,5),singlePitchStation=proof)
        fields["topo_line"]={"imageSha256":photo["image_blob"],"meaning":reading["title"],"label":number,
                            "geometry":{"type":"polyline","points":[{"x":x,"y":y} for x,y in line["points"]]}}

