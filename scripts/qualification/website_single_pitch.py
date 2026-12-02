"""Check a single-pitch drawing from its printed start to its evidenced finish."""
from collections import defaultdict
import math

import cv2
import numpy as np

from climbing_ingest_worker.numbered_topo import disc_ink
from numbered_web_photo import colour_mask, disc_centres, glyph_bitmap, verified_number
from website_station_symbols import specimen_shapes
from solid_web_lines import branch_check, dense_path, fill_small_holes, without_attached_signs


RECIPE="numbered-single-pitch-stations-v1"


def stations(rgb, small, colour, marks, radius, symbols):
    h,w=small.shape[:2]
    oh,ow=rgb.shape[:2]
    pigment=colour_mask(cv2.cvtColor(small,cv2.COLOR_RGB2HSV),colour)
    found=[]
    # Adjacent identical hardware signs on a route can mark a shared top. The
    # letter-shaped paint itself was measured independently on this original.
    groups=defaultdict(list)
    for mark in symbols:
        x,y,u,v=np.array(mark["box"])*[w,h,w,h]
        groups[mark["colour"]].append(np.array([(x+u)/2,(y+v)/2]))
    for centers in groups.values():
        for i,a in enumerate(centers):
            close=[(j,b) for j,b in enumerate(centers) if j!=i and .55*radius<np.linalg.norm(a-b)<1.8*radius]
            if len(close)!=1:
                continue
            j,b=close[0]
            if j<i or sum(.55*radius<np.linalg.norm(b-v)<1.8*radius for v in centers)!=1:
                continue
            mid=(a+b)/2
            x,y=mid.round().astype(int)
            d=max(2,round(.55*radius))
            if pigment[max(0,y-d):y+d+1,max(0,x-d):x+d+1].any():
                found.append((mid,radius,"paired station symbols"))
    # Ring stations and stations printed over by signs are discs once their
    # enclosed unpainted interior is filled.
    for x,y,r in disc_centres(fill_small_holes(pigment,math.pi*(1.6*radius)**2)):
        if not .35*radius<=r<=1.55*radius or any(math.hypot(x-m["x"]*w,y-m["y"]*h)<1.4*radius for m in marks):
            continue
        if any(np.linalg.norm(np.array([x,y])-v[0])<=1.35*radius for v in found):
            continue
        inside=glyph_bitmap(rgb,x*ow/w,y*oh/h,r*ow/w)
        if inside is not None and inside.mean()<.035:
            found.append((np.array([x,y]),r,"printed station disc"))
        elif inside is not None and inside.mean()>=.18:
            found.append((np.array([x,y]),r,"printed station ring"))
    printed=[(float(c[0]),float(c[1]),float(r)) for c,r,k in found if k!="paired station symbols"]
    kept=set(without_attached_signs(printed))
    return [v for v in found if v[2]=="paired station symbols" or (float(v[0][0]),float(v[0][1]),float(v[1])) in kept]


def trim_at_station(points, markers, radius):
    vector=np.diff(points,axis=0)
    lengths=np.linalg.norm(vector,axis=1)
    ends=np.cumsum(lengths)
    choices=[]
    for center,r,kind in markers:
        t=np.clip(((center-points[:-1])*vector).sum(1)/np.maximum(1.e-8,lengths**2),0,1)
        offsets=np.linalg.norm(points[:-1]+t[:,None]*vector-center,axis=1)
        i=int(np.argmin(offsets))
        tail=ends[-1]-ends[i]+(1-t[i])*lengths[i]
        reach=1.20*r if kind=="paired station symbols" else .75*r
        if offsets[i]<=max(reach,.50*radius) and tail<=3*radius and np.linalg.norm(points[-1]-center)<=2.8*radius:
            fixed=np.vstack([points[:i+1],center])
            choices.append((fixed,center,r,kind))
    return choices


def plain_end(points, mask, radius):
    # Look down the last stroke for a continuation across a short unpainted gap.
    measured=dense_path(points)
    start=measured[max(0,len(measured)-round(1.7*radius)-1)]
    v=points[-1]-start
    if np.linalg.norm(v)<.6*radius:
        return False
    direction=v/np.linalg.norm(v)
    for step in np.linspace(.6*radius,3.2*radius,12):
        x,y=np.rint(points[-1]+step*direction).astype(int)
        d=max(1,round(.2*radius))
        patch=mask[max(0,y-d):y+d+1,max(0,x-d):x+d+1]
        if patch.size and np.count_nonzero(patch)>=max(2,d):
            return False
    return True


def verify_paths(rgb, reading, labels):
    """Return only drawings supported by this photo's own numbers, ink, branches and tops."""
    if not labels:
        return
    oh,ow=rgb.shape[:2]
    scale=min(1.,1400/max(ow,oh))
    w,h=round(ow*scale),round(oh*scale)
    frame=np.array([w,h])
    small=np.asarray(cv2.resize(rgb,(w,h),interpolation=cv2.INTER_AREA))
    marks=reading["marks"]
    from website_rock_faces import surface_samples
    numbered={m["label"] for m in marks if verified_number(m)}
    reading["faceSamples"]=surface_samples([ow,oh],[v for v in reading["lines"] if v["label"] in numbered])
    if reading.get("printing"):
        from website_printed_grades import paired_annotations
        # A grade alongside a measured part of a stroke can still be read
        # when the path above it has an unresolved branch or station.
        reading["locatedGrades"]=paired_annotations(reading)
    symbols=specimen_shapes(rgb,reading) if reading.get("lines") else []
    reading["singlePitchCheck"]={"recipe":RECIPE,"originalSha256":reading["originalSha256"],
                                "labels":sorted(labels),"secondarySymbols":symbols}
    result=[line for line in reading["lines"] if line["label"] not in labels]
    def hold(line,code,where):
        reading["held"].append({"code":code,"label":line["label"],"colour":line["colour"],
                                "point":(where/frame).round(7).tolist(),"originalSha256":reading["originalSha256"]})
    colours=sorted({m["colour"] for m in marks if verified_number(m)})
    all_ends={}
    for colour in colours:
        radii=[m["radiusPixels"]*scale for m in marks if m["colour"]==colour and verified_number(m)]
        all_ends[colour]=stations(rgb,small,colour,marks,float(np.median(radii)),symbols)
    for colour in sorted({v["colour"] for v in reading["lines"] if v["label"] in labels}):
        by_colour=[m for m in marks if m["colour"]==colour]
        discs=[((round(m["x"]*w),round(m["y"]*h)),max(2,round(m["radiusPixels"]*scale)),m)
               for m in by_colour if verified_number(m)]
        if not discs:
            for line in reading["lines"]:
                if line["label"] in labels and line["colour"]==colour:
                    hold(line,"unverified_start_numeral",np.array(line["points"][0])*frame)
            continue
        radius=float(np.median([r for _,r,_ in discs]))
        ends=all_ends[colour]
        other_ends=[m for col,markers in all_ends.items() if col!=colour for m in markers]
        mask=disc_ink(small,discs)
        excised=mask.copy()
        for m in by_colour:
            center=(round(m["x"]*w),round(m["y"]*h))
            cv2.circle(excised,center,round(1.25*m["radiusPixels"]*scale),0,-1)
        for center,r,_ in ends:
            cv2.circle(excised,tuple(np.rint(center).astype(int)),round(r+.65*radius),0,-1)
        _,ids,stats,_=cv2.connectedComponentsWithStats(excised)
        for line in (v for v in reading["lines"] if v["colour"]==colour and v["label"] in labels):
            points=np.array(line["points"])*frame
            starts=[np.asarray(c) for c,_,m in discs if m["label"]==line["label"]]
            below=line.get("startKind") in ("station","foot")
            if len(starts)!=1:
                hold(line,"trace_does_not_start_at_its_numeral",points[0])
                continue
            if below:
                # The number sits partway up the line. The line must pass through
                # the number and begin at a printed station or a plain foot below it.
                through=np.linalg.norm(dense_path(points)-starts[0],axis=1).min()<=max(2,.6*radius)
                if line["startKind"]=="station":
                    begun=any(np.linalg.norm(points[0]-c)<=1.2*max(r,.5*radius) for c,r,_ in ends)
                else:
                    begun=plain_end(points[::-1],mask,radius)
                if not (through and begun and points[0][1]>starts[0][1]):
                    hold(line,"trace_does_not_start_at_its_numeral",points[0])
                    continue
            elif np.linalg.norm(points[0]-starts[0])>max(2,.6*radius):
                hold(line,"trace_does_not_start_at_its_numeral",points[0])
                continue
            else:
                points[0]=starts[0]
            choices=trim_at_station(points,ends,radius)
            if len(choices)==1:
                points,top,_,kind=choices[0]
            elif ends or other_ends or not plain_end(points,mask,radius):
                hold(line,"no_unique_printed_finish",points[-1])
                continue
            else:
                top,kind=points[-1],"plain stroke tip"
            explained=[np.array(v["points"])*frame for v in reading["lines"]
                       if v["colour"]==colour and v.get("sharedInk") and v["label"]!=line["label"]]
            if not branch_check(points,ids,stats,radius,explained if line.get("sharedInk") else ()):
                hold(line,"unresolved_route_branch",points[-1])
                continue
            fixed=(points/frame).round(7).tolist()
            proof={"recipe":RECIPE, "originalSha256":reading["originalSha256"], "number":line["label"],
                   "start":fixed[0], "finish":fixed[-1], "finishKind":kind}
            if below:
                proof.update(startKind=line["startKind"], numeral=(starts[0]/frame).round(7).tolist())
            result.append({**line,"points":fixed,"stationProof":proof})
    reading["lines"]=result
    if reading.get("printing") and "caption" in reading and len(reading.get("locatedGrades",{}))<len(numbered):
        from website_printed_grades import remaining_labels
        reading["locatedGrades"]=remaining_labels(rgb,reading)


def unchecked_subjects(photos, expected, prepared):
    """Reject a retained clean asset or drawing that did not pass this run's photo check."""
    held=set()
    for item in photos:
        subject=item["subjectId"]
        media=item["media"]
        view=media.get("imageView",{})
        routes=expected.get((subject,view.get("id")))
        if routes is None or view.get("role")!="CLEANED":
            continue
        drawing=item.get("drawing")
        if media["assetId"]!=prepared.get(view["id"]):
            held.add(subject)
        elif drawing:
            points=routes.get(drawing.get("label"))
            actual=[[p["x"],p["y"]] for p in drawing["points"]]
            if not points or len(points)!=len(actual) or not np.allclose(actual,points,rtol=0,atol=.00001):
                held.add(subject)
    return held
