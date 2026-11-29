"""Bind a stated common start or finish to a continuous line in the source photograph."""
from collections import defaultdict
from contextlib import closing
from functools import lru_cache
import hashlib
import json
import re
from io import BytesIO

import cv2
import numpy as np
from PIL import Image
import pypdfium2 as pdfium

from dashed_line_graph import ink_graph, route_graph, unlabelled_ink
from numbered_photo_lines import ink_parts,open_dash_chains
from source_route_graph import joint_paths, start_phrase
from rockingest_engine.source_topos import _image_bytes

POLICY="documented-full-route-v2"


def line_digest(photo,line):
    data=[photo,line["number"],line["label"],line["points"]]
    return hashlib.sha256(json.dumps(data,separators=(",",":"),allow_nan=False).encode()).hexdigest()


def bound_proof(photo,line,proof):
    return (proof.get("policy")==POLICY and proof.get("photograph")==photo
            and proof.get("lineSha256")==line_digest(photo,line))


def sample(points,step=1.5):
    points=np.asarray(points,float)
    arc=np.r_[0,np.linalg.norm(np.diff(points,axis=0),axis=1).cumsum()]
    at=np.r_[np.arange(0,arc[-1],step),arc[-1]]
    return np.column_stack([np.interp(at,arc,v) for v in points.T])


def local(panel,size,points):
    l,t,r,b=panel["frame"]
    return (np.asarray(points)-[l,t])*size/[r-l,b-t]


def on_page(panel,size,points):
    l,t,r,b=panel["frame"]
    return (np.asarray(points)/size*[r-l,b-t]+[l,t]).round(6).tolist()


def landmarks(rgb):
    hsv=cv2.cvtColor(rgb,cv2.COLOR_RGB2HSV)
    overlay=cv2.inRange(hsv,(17,85,120),(40,255,255))
    ground=255-cv2.dilate(overlay,np.ones((11,11),np.uint8))
    detector=cv2.SIFT_create(nfeatures=2200)
    points,features=detector.detectAndCompute(cv2.cvtColor(rgb,cv2.COLOR_RGB2GRAY),ground)
    return np.float32([p.pt for p in points]),features


def register_views(first,second,size):
    a,af=first;b,bf=second
    if af is None or bf is None or min(len(a),len(b))<15:
        return None
    matcher=cv2.BFMatcher(cv2.NORM_L2)
    def good(x,y):
        return {(m.queryIdx,m.trainIdx) for m,n in matcher.knnMatch(x,y,k=2) if m.distance<n.distance*.73}
    reverse=good(bf,af)
    pairs=sorted((i,j) for i,j in good(af,bf) if (j,i) in reverse)
    if len(pairs)<12:
        return None
    left,right=np.float32([a[i] for i,j in pairs]),np.float32([b[j] for i,j in pairs])
    matrix,mask=cv2.findHomography(left,right,cv2.RANSAC,2.8,maxIters=3500,confidence=.999)
    if matrix is None or mask is None:
        return None
    keep=mask.ravel()>0
    if keep.sum()<12 or keep.mean()<.62:
        return None
    lh=cv2.convexHull(left[keep]);rh=cv2.convexHull(right[keep])
    if min(cv2.contourArea(lh),cv2.contourArea(rh))<size[0]*size[1]*.035:
        return None
    projected=cv2.perspectiveTransform(left[keep,None,:],matrix)[:,0]
    error=np.linalg.norm(projected-right[keep],axis=1)
    if not np.isfinite(matrix).all() or np.quantile(error,.9)>2.8:
        return None
    return matrix,rh,dict(rockLandmarks=int(keep.sum()),p90RegistrationPixels=round(float(np.quantile(error,.9)),2))


def join(own,related,part,distances,em,hull=None):
    """Both arrays are in this photograph. Follow the related line from the junction."""
    reverse=part=="start"
    a=sample(own[::-1] if reverse else own)
    b=sample(related[::-1] if reverse else related)
    if min(len(a),len(b))<2:
        return None
    # The last source dashes lead into the partner. An intersection elsewhere
    # on the boulder cannot authorize a connection.
    tail=a[-max(3,round(em*1.6/1.5)):]
    d=np.linalg.norm(tail[:,None,:]-b[None,:,:],axis=2)
    near=np.flatnonzero(d.min(axis=1)<em*.40)
    if not len(near):
        return None
    end=len(a)-len(tail)+int(near[-1])
    at=int(np.argmin(d[near[-1]]))
    if np.linalg.norm(a[-1]-a[end])>em*1.05:
        return None
    suffix=b[at:]
    if hull is not None and any(cv2.pointPolygonTest(hull,(float(x),float(y)),True)<-em*.35 for x,y in suffix):
        return None
    combined=np.vstack([a[:end+1],suffix])
    # Two routes may share their last hold, every dash above a fork, or
    # neither. Measure back from the endpoint on the completed path.
    separation=np.linalg.norm(b[:,None,:]-combined[None,:,:],axis=2)
    split=np.flatnonzero(separation.min(axis=1)>em*.42)
    if not len(split) or separation.min(axis=0).max()<em*.6:
        return None
    common=b[split[-1]+1:]
    if len(common)<2:
        return None
    shared_arc=float(np.linalg.norm(np.diff(common,axis=0),axis=1).sum())
    if shared_arc<em*.7:
        return None
    if reverse:
        combined=combined[::-1]
    h,w=distances.shape
    route=sample(combined)
    xy=np.rint(route).astype(int)
    if (xy<0).any() or (xy[:,0]>=w).any() or (xy[:,1]>=h).any():
        return None
    if distances[xy[:,1],xy[:,0]].max()>max(6,em*.61):
        return None
    poly=cv2.approxPolyDP(combined.astype(np.float32),.85,False).reshape(-1,2)
    return poly,dict(junctionPixels=np.round(common[0],1).tolist(),
                     partnerEndpointPixels=np.round(b[-1],1).tolist(),
                     commonArcPixels=round(shared_arc,1),
                     appendedArcPixels=round(float(np.linalg.norm(np.diff(suffix,axis=0),axis=1).sum()),1))


def separation(a,b):
    x,y=sample(a),sample(b)
    distances=np.linalg.norm(x[:,None,:]-y[None,:,:],axis=2)
    return float(distances.min(axis=1).max()),float(distances.min(axis=0).max())


def same_view_extent(own,other,part,em,hull):
    # Different overlays of the same photograph can place the ink a few
    # pixels apart. Keep the dashes actually printed in this overlay.
    a=sample(own[::-1] if part=="start" else own)
    b=sample(other[::-1] if part=="start" else other)
    d=np.linalg.norm(a[:,None,:]-b[None,:,:],axis=2)
    limit=em*.82
    different=np.flatnonzero(d.min(axis=1)>limit)
    if not len(different) or d.min(axis=0).max()<em or np.linalg.norm(a[-1]-b[-1])>limit:
        return None
    common=a[different[-1]+1:]
    if len(common)<2 or any(cv2.pointPolygonTest(hull,(float(x),float(y)),True)<-em*.35 for x,y in common):
        return None
    arc=float(np.linalg.norm(np.diff(common,axis=0),axis=1).sum())
    if arc<em*1.5:
        return None
    return own,dict(junctionPixels=common[0].round(1).tolist(),partnerEndpointPixels=b[-1].round(1).tolist(),
                    viewEndpointPixels=a[-1].round(1).tolist(),commonArcPixels=round(arc,1),appendedArcPixels=0.)


def resolve_panel(panel,rgb,size,em,entries,only=None,*,printed_starts=False):
    glyphs,_=ink_parts(rgb)
    if not em or not glyphs:
        return
    reads=[joint_paths(rgb,glyphs,entries,em,radius) for radius in (.35,.47)]
    tangents={v["number"]:v["points"] for v in route_graph(rgb,glyphs)}
    bound={e["number"] for e in entries.values() if e["sharedSections"]}
    bound.update(v["target"] for e in entries.values() for v in e["sharedSections"])
    for line in panel["lines"]:
        number=line["number"]
        if only is not None and number not in only:
            continue
        if not all(number in reading for reading in reads):
            continue
        common=reads[0][number].get("printedStart")
        if printed_starts and not (common and reads[1][number].get("printedStart")==common):
            continue
        points=reads[0][number]["points"]
        disagreement=max(separation(points,reads[1][number]["points"]))
        if disagreement>em*.55:
            continue
        old=local(panel,size,line["points"])
        if number not in bound and number in tangents and max(separation(old,tangents[number]))<em*.32:
            # A long shared extension requires a source claim. A separately
            # tracked single stroke that already ends on a neighbour keeps its tip.
            old_to_new,new_to_old=separation(old,points)
            if old_to_new<em*.42 and new_to_old>em*1.4:
                points=old
        line["points"]=on_page(panel,size,points)
        line["graphAgreementPixels"]=round(disagreement,2)
        if common and reads[1][number].get("printedStart")==common:
            line["visibleCommonStart"]=np.round(points[0],1).tolist()
            line["printedStart"]=common
        optional=entries[number].get("optionalFinish")
        if optional:
            points=sample(points)
            graph=ink_graph(rgb,glyphs,em,.35)
            if graph is None:
                continue
            _,pixels,_,tips=graph
            tip_distance=np.linalg.norm(pixels[tips]-points[-1],axis=1).min()
            exit_section=points[max(0,len(points)-round(em*2.5/1.5)):]
            rise=exit_section[0,1]-points[-1,1]
            horizontal=points[-1,0]-exit_section[0,0]
            side=optional["side"]
            if (tip_distance<em*.75 and rise>em and points[-1,1]<points[0,1]-em*2
                    and (not side or horizontal*(1 if side=="right" else -1)>em*.12)):
                line["optionalFinishProof"]={"quote":optional["quote"],"upperEndpointPixels":points[-1].round(1).tolist(),
                    "distanceToTerminalInkPixels":round(float(tip_distance),2),"side":side,
                    "photograph":panel["originalPhotoSha256"],"method":"two source-ink reconstructions to an upper terminal dash"}


def finish_at_hold(panel,entries,size,em,gaps):
    # A trace may break at a junction before the hold described as its
    # destination. Find that hold where the guide describes a different climb
    # reaching it and continuing, and a third printed trace ends there.
    lines={v["number"]:v for v in panel["lines"]}
    for n,line in lines.items():
        text=(entries.get(n,{}).get("description") or "").lower()
        goal=re.search(r"\b(?:throw|reach) to (?:the |a |an )?(?:left |right )?(jug|pocket|shelf|ledge)(?:[.!]|$)",text)
        if not goal or line.get("sharedSectionProofs") or entries[n].get("optionalFinish"):
            continue
        through=[v for k,v in lines.items() if k!=n and re.search(r"\b(?:throw|reach) to (?:the |a |an )?(?:left |right )?"+
                 goal[1]+r"\s+and\s+\w+",entries.get(k,{}).get("description") or "",re.I)]
        if len(through)!=1:
            continue
        reference=through[0]
        target=sample(local(panel,size,reference["points"]))
        own=local(panel,size,line["points"])
        choices=[]
        for k,other in lines.items():
            if k==n or other is reference:
                continue
            partner=local(panel,size,other["points"])
            if np.linalg.norm(target-partner[-1],axis=1).min()>em*.44:
                continue
            outcome=join(own,partner,"finish",gaps,em)
            if outcome and outcome[1]["appendedArcPixels"]>em*1.5:
                choices.append((k,outcome))
        if len(choices)==1:
            partner,(poly,proof)=choices[0]
            line["points"]=on_page(panel,size,poly)
            line["terminalHoldProof"]={"hold":goal[1],"sourceText":goal[0],"passingRoute":reference["number"],
                                       "endingRoute":partner,**proof}


def common_start_chains(path,strokes,em):
    """Match separate printed runs at a fork, following each outward to its actual tip."""
    candidates=open_dash_chains(strokes)
    ordered=[chain for part in candidates for chain in (part,part[::-1])]
    source=sample(path)
    joins=[]
    for start in ordered:
        if np.linalg.norm(start[0]-path[0])>em*.55 or len(start)<6:
            continue
        for end in ordered:
            if (len(end)<6 or np.linalg.norm(end[-1]-path[-1])>em*1.1
                    or np.linalg.norm(start[-1]-end[0])>em*1.15):
                continue
            near_start=np.linalg.norm(source-start[-1],axis=1)
            near_end=np.linalg.norm(source-end[0],axis=1)
            left,right=int(np.argmin(near_start)),int(np.argmin(near_end))
            if left>=right or max(near_start[left],near_end[right])>em*.68:
                continue
            joined=np.concatenate((start,source[left:right+1],end))
            a,b=sample(joined),source
            distances=np.linalg.norm(a[:,None,:]-b[None,:,:],axis=2)
            errors=np.r_[distances.min(axis=0),distances.min(axis=1)]
            if errors.max()<em*1.1 and np.percentile(errors,95)<em*.48:
                joins.append(joined)
    return joins[0] if len(joins)==1 else None


def refine_common_start(panel,entries,rgb,size,em):
    _,strokes=ink_parts(rgb)
    for line in panel["lines"]:
        phrase=start_phrase(entries[line["number"]]["description"])
        if not phrase:
            continue
        path=local(panel,size,line["points"])
        other=any(v["number"]!=line["number"] and start_phrase(entries[v["number"]]["description"])==phrase
                  and np.linalg.norm(local(panel,size,v["points"])[0]-path[0])<em*.55 for v in panel["lines"])
        if not other:
            continue
        joined=common_start_chains(path,strokes,em)
        if joined is None:
            continue
        poly=cv2.approxPolyDP(np.float32(joined),.85,False).reshape(-1,2)
        line["points"]=on_page(panel,size,poly)
        line["printedStart"]=phrase
        line["visibleCommonStart"]=poly[0].round(1).tolist()
        line["printedDashChains"]={"sharedStart":phrase,"photograph":panel["originalPhotoSha256"],
                                  "lineSha256":line_digest(panel["originalPhotoSha256"],line),"policy":POLICY}


def two_routes_one_start(panel,entries,rgb,size,em):
    if len(panel["lines"])!=2 or not all(re.match(r"sit start\b",entries.get(v["number"],{}).get("description") or "",re.I)
                                         for v in panel["lines"]):
        return
    labels,_=ink_parts(rgb)
    opened=ink_graph(rgb,labels,em,.35)
    if opened is None:
        return
    _,pixels,_,tips=opened
    if len(tips)!=3:
        return
    ends=sorted(pixels[tips],key=lambda tip:tip[1])
    if ends[2][1]-ends[1][1]<em*3:
        return
    trial={**panel,"lines":[dict(v) for v in panel["lines"]]}
    resolve_panel(trial,rgb,size,em,entries)
    paths=[local(panel,size,v["points"]) for v in trial["lines"]]
    if not all("graphAgreementPixels" in v for v in trial["lines"]):
        return
    if not all(np.linalg.norm(ends[2]-p[0])<em*.62 for p in paths):
        return
    if np.linalg.norm(paths[0][-1]-paths[1][-1])<em*1.7:
        return
    for original,candidate in zip(panel["lines"],trial["lines"],strict=True):
        original.update(candidate,visibleCommonStart=ends[2].tolist())


def extend(path,source):
    entries={(e["rock"],e["number"]):e for e in source["problems"]}
    views=defaultdict(list)
    by_sha={p["originalPhotoSha256"]:p for p in source["photos"]}
    for p in source["photos"]:
        for line in p["lines"]:
            views[p["rock"],line["number"]].append((p,line))
    counts={"documented":sum(len(e["sharedSections"]) for e in entries.values()),"verifiedAppearances":0,"holds":[]}
    with pdfium.PdfDocument(str(path)) as document:
        @lru_cache(maxsize=12)
        def pixels(sha):
            p=by_sha[sha]
            with closing(document[p["page"]-1]) as sheet:
                obj=sorted((o for o in sheet.get_objects(filter=[pdfium.raw.FPDF_PAGEOBJ_IMAGE]) if o.get_px_size()[0]>=300),
                           key=lambda o:-o.get_bounds()[3])[p["panel"]-1]
                data=_image_bytes(obj)
            if hashlib.sha256(data).hexdigest()!=sha:
                raise ValueError("shared-route photograph changed")
            with Image.open(BytesIO(data)) as im:
                rgb=np.asarray(im.convert("RGB"))
            glyphs,_=ink_parts(rgb)
            em=float(np.median([g["bottom"]-g["y"] for g in glyphs])) if glyphs else 0
            gaps=cv2.distanceTransform(255-unlabelled_ink(rgb,glyphs),cv2.DIST_L2,5)
            return rgb,np.array([rgb.shape[1],rgb.shape[0]]),em,gaps

        @lru_cache(maxsize=12)
        def features(sha):
            return landmarks(pixels(sha)[0])

        @lru_cache(maxsize=30)
        def alignment(a,b):
            return register_views(features(a),features(b),pixels(b)[1])

        for p in source["photos"]:
            rock={n:entry for (r,n),entry in entries.items() if r==p["rock"]}
            pictured=[rock[line["number"]] for line in p["lines"] if line["number"] in rock]
            common=any(e["sharedSections"] for e in pictured)
            optional=any(e.get("optionalFinish") for e in pictured)
            hold=any(re.search(r"\b(?:throw|reach) to\b",e["description"] or "",re.I) for e in pictured)
            sits=len(pictured)==2 and all(re.match(r"sit start\b",e["description"] or "",re.I) for e in pictured)
            starts=[s for e in pictured if (s:=start_phrase(e["description"]))]
            repeated=len(starts)>len(set(starts))
            if common or optional or hold or sits or repeated:
                rgb,size,em,gaps=pixels(p["originalPhotoSha256"])
            if common or optional:
                selected=None if common else {e["number"] for e in pictured if e.get("optionalFinish")
                    or re.search(r"\btop\s+(?:right|left)\b",e["description"] or "",re.I)}
                resolve_panel(p,rgb,size,em,rock,selected)
            elif repeated:
                resolve_panel(p,rgb,size,em,rock,printed_starts=True)
                refine_common_start(p,rock,rgb,size,em)
            if hold:
                finish_at_hold(p,rock,size,em,gaps)
            if sits and not (common or optional):
                two_routes_one_start(p,rock,rgb,size,em)

        completed={}
        def endpoint(p,line,part,visiting):
            sha=p["originalPhotoSha256"];number=line["number"];key=(sha,number,part)
            if key in completed:
                return completed[key]
            _,size,em,gaps=pixels(sha)
            original=local(p,size,line["points"])
            entry=entries.get((p["rock"],number))
            if not entry or len(original)<2:
                return None,None
            matches=[v for v in entry["sharedSections"] if v["part"]==part]
            if not matches:
                return original,None
            if key in visiting or len(matches)!=1 or not matches[0]["target"] or not em:
                return None,None
            target=matches[0]["target"]
            peers=views[p["rock"],target]
            same=[v for v in peers if v[0]["originalPhotoSha256"]==sha]
            choices=[]
            for other,peer in same or peers:
                other_sha=other["originalPhotoSha256"]
                route,_=endpoint(other,peer,part,visiting|{key})
                if route is None:
                    continue
                hull=None;registration={}
                if other_sha!=sha:
                    fit=alignment(other_sha,sha)
                    if fit is None:
                        continue
                    transform,hull,registration=fit
                    route=cv2.perspectiveTransform(np.float32(route)[:,None,:],transform)[:,0]
                outcome=same_view_extent(original,route,part,em,hull) if hull is not None else None
                if outcome is None:
                    outcome=join(original,route,part,gaps,em,hull)
                if outcome:
                    poly,witness=outcome
                    choices.append((poly,dict(policy=POLICY,part=part,target=target,quote=matches[0]["quote"],
                                              photograph=sha,targetPhotograph=other_sha,**registration,**witness)))
            if not choices and not same and len(peers)==1 and "graphAgreementPixels" in line:
                # Two different faces may show no registerable texture. Two
                # numbered lines independently naming the same start/finish
                # can still show its continuous fork together on this face.
                target_photo,target_line=peers[0]
                if "graphAgreementPixels" in target_line:
                    for neighbor in p["lines"]:
                        if neighbor is line or "graphAgreementPixels" not in neighbor:
                            continue
                        clauses=entries.get((p["rock"],neighbor["number"]),{}).get("sharedSections",[])
                        if not any(v["part"]==part and v["target"]==target for v in clauses):
                            continue
                        outcome=join(original,local(p,size,neighbor["points"]),part,gaps,em)
                        if outcome:
                            poly,witness=outcome
                            choices.append((poly,dict(policy=POLICY,part=part,target=target,quote=matches[0]["quote"],
                                photograph=sha,targetPhotograph=target_photo["originalPhotoSha256"],viewWitness=neighbor["number"],
                                method="shared numbered fork in a second view",**witness)))
            if len(choices)!=1:
                return None,None
            completed[key]=choices[0]
            return choices[0]

        changes=[]
        for (rock,number),appearances in views.items():
            relations=entries.get((rock,number),{}).get("sharedSections",[])
            if not relations:
                continue
            for p,line in appearances:
                sha=p["originalPhotoSha256"];_,size,em,gaps=pixels(sha)
                full=local(p,size,line["points"]);proofs=[]
                for part in ("start","finish"):
                    if not any(v["part"]==part for v in relations):
                        continue
                    resolved,witness=endpoint(p,line,part,set())
                    if resolved is None:
                        continue
                    if not proofs:
                        full=resolved
                    else:
                        raw=sample(local(p,size,line["points"]))
                        middle=raw[len(raw)//2]
                        a,b=sample(full),sample(resolved)
                        first=int(np.argmin(np.linalg.norm(a-middle,axis=1)))
                        last=int(np.argmin(np.linalg.norm(b-middle,axis=1)))
                        if np.linalg.norm(a[first]-b[last])>em*.35:
                            continue
                        full=np.vstack([a[:first+1],b[last:]])
                        full=cv2.approxPolyDP(np.float32(full),.75,False).reshape(-1,2)
                    proofs.append(witness)
                valid=len(proofs)==len(relations)
                changes.append((line,on_page(p,size,full),proofs,valid))
                if valid:
                    counts["verifiedAppearances"]+=1
                else:
                    counts["holds"].append(dict(rock=rock,number=number,page=p["page"],panel=p["panel"],
                        missing=[v for v in relations if v["part"] not in {p["part"] for p in proofs}]))
        for line,points,witness,valid in changes:
            line.update(points=points,sharedSectionProofs=witness,documentedExtentVerified=valid)
        for panel in source["photos"]:
            sha=panel["originalPhotoSha256"]
            for line in panel["lines"]:
                proofs=list(line.get("sharedSectionProofs",[]))
                if finish:=line.get("optionalFinishProof"):
                    proofs.append(finish)
                for proof in proofs:
                    proof.update(policy=POLICY,lineSha256=line_digest(sha,line))
    return counts
