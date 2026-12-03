"""Register independently labelled pitch plates and remeasure each segment on the destination ink."""
from collections import defaultdict

import cv2
import numpy as np
from scipy.spatial import cKDTree
from scipy.sparse.csgraph import dijkstra

from numbered_web_photo import colour_mask, disc_centres, glyph_bitmap, ocr_discs, read_disc, verified_number
from website_pitch_topo import ink_graph


def registration(source,target,pins):
    """Estimate camera correspondence from natural features and corroborated printed landmarks."""
    def features(rgb):
        mask=(np.ptp(rgb,axis=2)<105).astype(np.uint8)*255
        return cv2.SIFT_create(11000).detectAndCompute(cv2.cvtColor(rgb,cv2.COLOR_RGB2GRAY),mask)
    a,x=features(source);b,y=features(target)
    if x is None or y is None:
        return None
    hits=[p for p,q in cv2.BFMatcher().knnMatch(x,y,k=2) if p.distance<.72*q.distance]
    if len(hits)<12:
        return None
    a=np.float32([a[m.queryIdx].pt for m in hits]);b=np.float32([b[m.trainIdx].pt for m in hits])
    h,mask=cv2.findHomography(a,b,cv2.USAC_MAGSAC,5)
    if h is None or int(mask.sum())<10:
        return None
    def project(p):
        return cv2.perspectiveTransform(np.float32(p).reshape(1,-1,2),h)[0]
    # A different viewpoint of a three-dimensional cliff needs local controls.
    # Only use independently read matching route-foot numerals near the estimated location.
    good=mask.ravel().astype(bool)
    strong=int(good.sum())>=65
    pa,pb=[],[]
    for before,after in pins:
        if np.linalg.norm(project([before])[0]-after) < (10 if strong else 85):
            pa.append(before);pb.append(after)
    if not strong and len(pa)<5:
        return None
    if not strong:
        # Perspective and relief move patches of a second camera view by
        # different amounts. Recover locally consistent, reciprocal terrain
        # matches before interpolating their measured displacements.
        residuals=b-project(a)
        plausible=np.flatnonzero(np.linalg.norm(residuals,axis=1)<90)
        local=cKDTree(a[plausible])
        for i,neighbours in enumerate(local.query_ball_point(a[plausible],105)):
            peers=plausible[neighbours]
            peers=peers[np.linalg.norm(residuals[peers]-residuals[plausible[i]],axis=1)<7]
            if len(peers)>=4 and np.ptp(a[peers],axis=0).min()>9:
                good[plausible[i]]=True
    a=np.vstack([a[good],np.array(pa).reshape(-1,2)])
    b=np.vstack([b[good],np.array(pb).reshape(-1,2)])
    tree=cKDTree(a);res=b-project(a)
    def warp(p):
        d,idx=tree.query(p,k=min(5,len(a)))
        weights=1/np.maximum(d,1)**2
        return project(p)+(res[idx]*weights[:,:,None]).sum(1)/weights.sum(1)[:,None]
    return warp, strong


def foot(reading,label):
    marks=[m for m in reading["marks"] if m.get("label")==label and verified_number(m)]
    return max(marks,key=lambda m:m["y"]) if marks else None


def original_frame(rgb):
    h,w=rgb.shape[:2]
    return cv2.resize(rgb,(min(1560,w),round(h*min(1560,w)/w)),interpolation=cv2.INTER_AREA)


def glyph_shape(bitmap):
    if bitmap is None or not bitmap.any():
        return None
    y,x=np.where(bitmap)
    b=bitmap[y.min():y.max()+1,x.min():x.max()+1]
    h,w=b.shape
    canvas=np.zeros((56,56),np.uint8)
    scale=48/max(h,w)
    sized=cv2.resize(b,(max(1,round(w*scale)),max(1,round(h*scale))),interpolation=cv2.INTER_NEAREST)
    h,w=sized.shape
    canvas[(56-h)//2:(56-h)//2+h,(56-w)//2:(56-w)//2+w]=sized
    return canvas


def read_registered_number(bitmap, label):
    whole=ocr_discs([bitmap],single=True).get(0)
    if whole:
        return (whole,"disc") if whole[0]==label and whole[1]>=60 else None
    # Closely spaced numerals can be rejected as a word even when each digit
    # is legible. Require separate aligned glyphs and a matching whole shape.
    shape=read_disc(bitmap)
    if not label.isdigit() or len(label)<2 or not shape or shape[0]!=label or shape[1]<.80:
        return None
    _,indices,stats,_=cv2.connectedComponentsWithStats(bitmap)
    r=bitmap.shape[0]//2
    parts=sorted((x,y,w,h,i) for i,(x,y,w,h,area) in enumerate(stats[1:],1) if area>=max(2,r*r*.008))
    if len(parts)!=len(label):
        return None
    height=max(p[3] for p in parts)
    digits=[]
    for index,(x,y,w,h,i) in enumerate(parts):
        if h<.80*height or abs(y-parts[0][1])>.2*height or index and x<parts[index-1][0]+parts[index-1][2]:
            return None
        glyph=(indices[y:y+h,x:x+w]==i).astype(np.uint8)
        digit=ocr_discs([glyph],single=True).get(0)
        if not digit or digit[0]!=label[index] or digit[1]<65:
            return None
        digits.append(digit[1])
    return (label,min(digits)),"individualDigits"


def corroborate_foot(source,dest,line,label,warp,src_frame,target_frame,read_original,target_slot,source_slot):
    """Read a missed foot on the original using its area and separately witnessed numeral."""
    predicted=warp([np.asarray(line["points"][0])*src_frame])[0]
    old=foot(dest,label)
    if old and np.linalg.norm(target_frame*[old["x"],old["y"]]-predicted)<22:
        return False
    # A featured plate can renumber the climb. Read the target's numeral
    # against a different, independently legible disc in the target alphabet.
    if label==line["label"]:
        witness, specimen_slot, prior = source, source_slot, foot(source,label)
    else:
        witness, specimen_slot, prior = dest, target_slot, old
    if not prior:
        return False
    rgb=read_original(specimen_slot);sh,sw=rgb.shape[:2]
    example=glyph_shape(glyph_bitmap(rgb,prior["x"]*sw,prior["y"]*sh,prior["radiusPixels"]))
    del rgb
    if example is None:
        return False
    rgb=read_original(target_slot);h,w=rgb.shape[:2]
    ratio=w/target_frame[0];cx,cy=np.round(predicted*ratio).astype(int)
    span=round(48*ratio)
    x0,y0=max(0,cx-span),max(0,cy-span)
    tile=rgb[y0:min(h,cy+span+1),x0:min(w,cx+span+1)]
    if not tile.size:
        return False
    large=cv2.resize(tile,None,fx=1.5/ratio,fy=1.5/ratio,interpolation=cv2.INTER_AREA)
    mask=colour_mask(cv2.cvtColor(large,cv2.COLOR_RGB2HSV),line["colour"])
    candidates=[]
    for x,y,r in disc_centres(mask):
        px,py=x0+x*ratio/1.5,y0+y*ratio/1.5
        radius=r*ratio/1.5
        bitmap=glyph_bitmap(rgb,px,py,radius)
        shape=glyph_shape(bitmap)
        if shape is None:
            continue
        score=float((shape&example).sum()/max(1,(shape|example).sum()))
        if score>=.72:
            candidates.append((score,px,py,radius,bitmap))
    candidates.sort(key=lambda x:-x[0])
    if not candidates or len(candidates)>1 and candidates[0][0]-candidates[1][0]<.08:
        return False
    score,x,y,r,bitmap=candidates[0]
    verified=read_registered_number(bitmap,label)
    if not verified:
        return False
    ocr,method=verified
    mark={"label":label,"colour":line["colour"],"x":x/w,"y":y/h,"radiusPixels":r,
          "singleOcr":ocr[0],"singleOcrConfidence":ocr[1],"registeredGlyph":label,"registeredOcrMethod":method,
          "specimenIoU":round(score,4),"specimenOriginalSha256":witness["originalSha256"],
          "specimenPoint":[prior["x"],prior["y"]]}
    nearby=[m for m in dest["marks"] if np.linalg.norm((np.array([m["x"],m["y"]])-[x/w,y/h])*[w,h])<r*.6]
    if any(verified_number(m) and m["label"]!=label for m in nearby):
        return False
    if nearby:
        nearby[0].update(mark)
    else:
        dest["marks"].append(mark)
    return True


def ink_departure(rgb, marker):
    """Follow the connected printed stroke out of a numbered disc until its first break or fork."""
    h,w=rgb.shape[:2]
    x,y=round(marker["x"]*w),round(marker["y"]*h)
    radius=marker["radiusPixels"]
    span=round(radius*10)+3
    a,b=max(0,x-span),max(0,y-span)
    tile=rgb[b:min(h,y+span+1),a:min(w,x+span+1)]
    ink=colour_mask(cv2.cvtColor(tile,cv2.COLOR_RGB2HSV),marker["colour"])>0
    yy,xx=np.ogrid[b:b+tile.shape[0],a:a+tile.shape[1]]
    radial=np.hypot(xx-x,yy-y)
    points=[[x/w,y/h]]
    for ring in np.arange(1.55,10,.65)*radius:
        _,pieces=cv2.connectedComponents((ink&(radial<=ring+1)).astype(np.uint8))
        inside=pieces[ink&(radial<radius*.75)]
        if not len(inside):
            break
        disc=np.bincount(inside).argmax()
        sy,sx=np.where((pieces==disc)&(radial>=ring-2))
        if not len(sx) or np.hypot(np.ptp(sx),np.ptp(sy))>radius:
            break
        points.append([(a+np.median(sx))/w,(b+np.median(sy))/h])
    return np.array(points)


def transfer(line,reading,net,warp,strong,src_frame,frame,label,source=None,departure=None,*,allow_traverses=False):
    nodes,starts,centers,xx,yy,zones,graph=net
    marker=foot(reading,label)
    if not marker or label not in starts:
        return None
    guides=[warp(np.array(segment)*src_frame) for segment in line["pitchSegments"]]
    if min(len(p) for p in guides)<2:
        return None
    first=guides[0][0];start=min(starts[label],key=lambda i:np.linalg.norm(first-nodes[i][:2]))
    if np.linalg.norm(first-nodes[start][:2])>(18 if strong else 42):
        return None
    numbered={n for g in starts.values() for n in g}
    stations=[i for i in range(len(nodes)) if i not in numbered]
    parts=[];support=[]
    for index,reference in enumerate(guides):
        guess=reference[-1]
        across=allow_traverses and abs(guess[1]-reference[0][1]) < .5*abs(guess[0]-reference[0][0])
        nearest=sorted((np.linalg.norm(np.asarray(nodes[i][:2])-guess),i) for i in stations if i!=start and
                       (nodes[i][1]<nodes[start][1]-10 or across))
        if not nearest or nearest[0][0]>(14 if strong else 48):
            return None
        # Score every plausible local station against its original ink. Measure
        # the whole printed segment before accepting a projected correspondence.
        fits=[]
        for err,goal in nearest[:4]:
            if err>nearest[0][0]+(5 if strong else 24):
                break
            delta0=np.asarray(nodes[start][:2])-reference[0];delta1=np.asarray(nodes[goal][:2])-reference[-1]
            lengths=np.r_[0,np.cumsum(np.linalg.norm(np.diff(reference,axis=0),axis=1))]
            if lengths[-1]<20:
                continue
            f=(lengths/lengths[-1])[:,None]
            adjusted=reference+(1-f)*delta0+f*delta1
            if index==0 and departure is not None and len(departure)>=3:
                first_ink=departure*frame
                near=np.linalg.norm(adjusted-first_ink[0],axis=1)
                end=np.flatnonzero(near>np.linalg.norm(first_ink[-1]-first_ink[0]))
                if len(end):
                    j=end[0]
                    # The observed stroke also measures local parallax. Carry
                    # that displacement toward the next established station.
                    fraction=(lengths[j:]-lengths[j])/max(1,lengths[-1]-lengths[j])
                    tail=adjusted[j:]+(1-fraction[:,None])*(first_ink[-1]-adjusted[j])
                    adjusted=np.vstack([first_ink,tail[1:]])
            path=np.zeros((int(frame[1]),int(frame[0])),np.uint8)
            cv2.polylines(path,[np.round(adjusted).astype(np.int32)],False,255,1)
            distance=cv2.distanceTransform(255-path,cv2.DIST_L2,3)[yy,xx]
            bound=8 if strong else 21
            adjusted_graph=graph.copy()
            penalties=1+np.minimum(distance,bound*2)**2*(.12 if strong else .025)
            if source and label==line["label"]:
                # In panoramas with the same numbering, an unrelated route's
                # disc cannot serve as a shortcut to a neighbouring branch.
                original=np.array(line["pitchSegments"][index])*src_frame
                for other,ids in starts.items():
                    if other==label:
                        continue
                    corroboration=[m for m in source["marks"] if m.get("label")==other and verified_number(m)]
                    if not corroboration:
                        continue
                    d=np.diff(original,axis=0)
                    def hits(m):
                        offset=np.array([m["x"],m["y"]])*src_frame-original[:-1]
                        k=np.clip((offset*d).sum(axis=1)/np.maximum((d*d).sum(axis=1),1e-9),0,1)
                        return np.linalg.norm(offset-k[:,None]*d,axis=1).min()<m["radiusPixels"]*src_frame[0]/source["pixels"][0]*1.5
                    if not any(hits(m) for m in corroboration):
                        penalties[np.isin(zones,ids)]+=90
            adjusted_graph.data*=penalties[adjusted_graph.indices]
            costs,back=dijkstra(adjusted_graph,indices=centers[start],return_predecessors=True)
            if not np.isfinite(costs[centers[goal]]):
                continue
            at=centers[goal];chain=[]
            while at!=centers[start] and at>=0 and len(chain)<5500:
                chain.append(at);at=back[at]
            if at!=centers[start]:
                continue
            chain.append(at);chain=chain[::-1]
            deviations=distance[chain]
            deviation95=float(np.percentile(deviations,95))
            if deviation95>bound or deviations.max()>bound*1.7:
                continue
            curve=np.stack((xx[chain],yy[chain]),axis=1)
            # A nearby alternative belay can share most of the route before
            # diverging. Include the sustained off-line section in the ranking.
            # Different perspectives leave a local registration offset. A
            # candidate branching away from the offset at the measured start
            # needs more support than its projected endpoint alone supplies.
            drift=np.linalg.norm(delta1-delta0) if not strong and nearest[0][0]>bound else 0
            score=err+np.mean(deviations)+deviation95+drift
            fits.append((score,goal,curve,deviation95))
        fits.sort(key=lambda v:v[0])
        if not fits or len(fits)>1 and fits[1][0]-fits[0][0]<(3 if strong else 6):
            return None
        _,start,path,error=fits[0]
        parts.append((cv2.approxPolyDP(path.astype(np.float32),.85,False).reshape(-1,2)/frame).round(7).tolist())
        support.append(round(error,2))
    points=parts[0]+[p for part in parts[1:] for p in part[1:]]
    return {**line,"label":label,"points":points,"sourceAnchors":[points[0]],"pitchSegments":parts,
            "originalSha256":reading["originalSha256"],"registration":{"supportingOriginalSha256":line["originalSha256"],
            "segmentInkDeviation95":support}}


def register_pitch_views(entries,plates,read_rgb,*,source_recipe=None):
    from rockingest_engine.web_sector_reading import normalized
    labels=defaultdict(dict)
    for entry in entries:
        if not entry.get("name"):
            continue
        langs={r["citation"]["language"] for r in entry["table"]}
        identity=(entry["place"],entry["label"])
        by_view=defaultdict(list)
        for link in entry["legends"]:
            if link.get("name") and normalized(link["name"])==normalized(entry["name"]):
                by_view[(link["slot"],link["label"])].append(link)
        for (slot,number),links in by_view.items():
            if slot in plates and {x["citation"]["language"] for x in links}==langs:
                labels[slot][identity]=number
    featured=[slot for slot,m in labels.items() if any(k[1]!=v for k,v in m.items()) and
              any(l.get("pitchSegments") for l in plates[slot]["reading"].get("lines",[]))]
    frames={};nets={}
    def frame(slot):
        if slot not in frames:
            frames[slot]=original_frame(read_rgb(slot))
        return frames[slot]
    registered = []
    for slot in [*featured, *[v for v in labels if v not in featured]]:
        source=plates[slot]["reading"]
        if slot not in featured and slot not in registered:
            continue
        for target,other in labels.items():
            shared=labels[slot].keys()&other.keys()
            if target==slot or target in featured or len(shared)<3 or not plates[target]["reading"].get("panorama"):
                continue
            if source_recipe and not any(l.get("recipe")==source_recipe and l["label"] in
                    {labels[slot][key] for key in shared} for l in source.get("lines",())):
                continue
            dest=plates[target]["reading"]; live={l["label"]:l for l in dest["lines"]}
            src_size=np.array(frame(slot).shape[1::-1]);size=np.array(frame(target).shape[1::-1])
            pins=[(src_size*[a["x"],a["y"]],size*[b["x"],b["y"]]) for key in shared
                  if (a:=foot(source,labels[slot][key])) and (b:=foot(dest,other[key]))]
            match=registration(frame(slot),frame(target),pins)
            for key in sorted(shared):
                label=other[key]
                line=next((l for l in source["lines"] if l["label"]==labels[slot][key] and l.get("pitchSegments")),None)
                # The repeated numbers and their grade boxes are evidence on a
                # single original, and cannot be carried across registration.
                if not line or line.get("repeatedPitchProof") or live.get(label,{}).get("repeatedPitchProof"):
                    continue
                if source_recipe and line.get("recipe")!=source_recipe:
                    continue
                if slot not in featured and (not line.get("registration") or live.get(label,{}).get("registration")):
                    continue
                previous=live.get(label,{})
                candidate=previous.get("pitchSegments") and not previous.get("registration")
                if candidate:
                    # Preserve the measured local candidate while its cross-view
                    # check is outstanding. A failed transfer cannot replace a
                    # trace already corroborated on this original.
                    del live[label]
                if not match:
                    if candidate:
                        dest.setdefault("registrationHolds",[]).append({"label":label,"code":"unregistered_pitch_photographs",
                            "point":previous["points"][0],"candidate":previous,"supportingOriginalSha256":source["originalSha256"]})
                    continue
                colour=line["colour"]; cache=(target,colour)
                if corroborate_foot(source,dest,line,label,match[0],src_size,size,read_rgb,target,slot):
                    nets.pop(cache,None)
                if cache not in nets:
                    marks=[(round(m["x"]*size[0]),round(m["y"]*size[1]),max(2,round(m["radiusPixels"]*size[0]/dest["pixels"][0])),m["label"])
                           for m in dest["marks"] if m["colour"]==colour and verified_number(m)]
                    nets[cache]=ink_graph(frame(target),colour,marks) if marks else None
                marker=foot(dest,label)
                departure=ink_departure(read_rgb(target),marker) if nets[cache] and marker and not match[1] else None
                if nets[cache] and (found:=transfer(line,dest,nets[cache],*match,src_size,size,label,source,departure,
                                                    allow_traverses=bool(source_recipe))):
                    live[label]=found
                    registered.append(target)
                elif candidate:
                    dest.setdefault("registrationHolds",[]).append({"label":label,"code":"no_unique_pitch_path_on_target_ink",
                        "point":previous["points"][0],"candidate":previous,"supportingOriginalSha256":source["originalSha256"]})
            dest["lines"]=list(live.values())
