"""Locate repeated light numerals and their adjacent strokes on an aged colour photograph."""
from collections import Counter, defaultdict

import cv2
import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import dijkstra

from numbered_web_photo import ocr_discs, read_disc, topology_digit

RECIPE="repeated-numeral-photo-scan-v1"


def disc_candidates(red, luminance, footer):
    h,w=red.shape
    core=((red>43)&(luminance>110)).astype(np.uint8)
    core[footer:]=0
    size=max(3,round(w*.0035)|1)
    core=cv2.morphologyEx(core,cv2.MORPH_CLOSE,cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(size,size)))
    distance=cv2.distanceTransform(core,cv2.DIST_L2,5)
    width=max(7,round(w*.014)|1)
    peaks=(distance==cv2.dilate(distance,np.ones((width,width),np.uint8))) & (distance>w*.0056)
    _,_,_,centres=cv2.connectedComponentsWithStats(peaks.astype(np.uint8))
    return [(x,y,round(distance[y,x])) for cx,cy in centres[1:] for x,y in [(round(cx),round(cy))]
            if distance[y,x]<.013*w and min(x,y,w-x,footer-y)>.015*w]


def digit_observations(rgb, centres, labels):
    radius=round(np.median([r for _,_,r in centres])*1.15)
    yy,xx=np.ogrid[-radius:radius+1,-radius:radius+1]
    circle=xx*xx+yy*yy<(.90*radius)**2
    readings=defaultdict(list)
    for offset in (-10,0,10,20):
        bits=[]
        for x,y,_ in centres:
            tile=rgb[y-radius:y+radius+1,x-radius:x+radius+1,1]
            threshold=cv2.threshold(tile[circle],0,255,cv2.THRESH_BINARY+cv2.THRESH_OTSU)[0]
            bits.append(((tile>threshold+offset)&circle).astype(np.uint8))
        ocr=ocr_discs(bits)
        for i,b in enumerate(bits):
            word,conf=ocr.get(i,(None,0))
            glyph=read_disc(b)
            shape=read_disc(b,topology_digit)
            readings[i].append(dict(ocr=word,confidence=conf,glyph=glyph,contour=shape))
    marks=[]
    for i,(x,y,r) in enumerate(centres):
        votes=Counter(v["ocr"] for v in readings[i] if v["ocr"] in labels and v["confidence"]>=65)
        if len(votes)>1:
            continue
        label=next(iter(votes),None)
        if not label:
            continue
        agrees=[v for v in readings[i] if v["ocr"]==label]
        glyph=any(v["glyph"] and v["glyph"][0]==label for v in readings[i])
        if max(v["confidence"] for v in agrees)<78 or (votes[label]<2 and not glyph):
            continue
        rival=any(v["contour"] and v["contour"][0] in labels-{label} and
                  v["glyph"] and v["glyph"][0]==v["contour"][0] and v["ocr"]!=label for v in readings[i])
        competing=Counter(v["glyph"][0] for v in readings[i] if v["glyph"] and v["glyph"][0] in labels-{label})
        if rival or max(competing.values(),default=0)>=2:
            continue
        marks.append(dict(x=x/rgb.shape[1],y=y/rgb.shape[0],radiusPixels=r,label=label,colour="red",
                          scanNumeral={"recipe":RECIPE,"observations":readings[i]}))
    return marks


def adjacent_stroke(red, mark, position, evidence=None):
    """Find a longitudinal stroke beside the disc, with observed ink above/below it."""
    h,w=red.shape
    x,y=round(mark["x"]*w),round(mark["y"]*h)
    r=mark["radiusPixels"]
    # On a footer-side start the stroke leaves upward; at the top it arrives from below.
    side=-1 if position=="foot" else 1
    offsets=range(round(1.05*r),round(3.35*r))
    shifts=np.r_[np.arange(-round(2.5*r),-round(.76*r)),np.arange(round(.76*r),round(2.5*r)+1)]
    slopes=np.arange(-.65,.66,.13)
    distances=np.array([direction*d for direction in ((1,-1) if position=="middle" else (side,)) for d in offsets])
    columns=np.rint(x+shifts[:,None,None]+slopes[None,:,None]*distances).astype(int)
    columns=columns.clip(1,w-2)
    rows=(y+distances).clip(0,h-1)
    strengths=np.maximum.reduce([red[rows,columns+j] for j in (-1,0,1)])
    supported=(strengths>13).mean(axis=-1)>=.70
    scores=np.clip(strengths,0,85).mean(axis=-1)-.14*np.abs(shifts[:,None])
    candidates=[(scores[i,j],int(shifts[i]),slopes[j]) for i,j in zip(*np.nonzero(supported))]
    if not candidates:
        return None
    candidates.sort(reverse=True)
    score,dx,slope=candidates[0]
    rivals=[item for item in candidates[1:] if item[0]>.86*score and abs(item[1]-dx)>1.5*r]
    if evidence is not None:
        # Keep the short pieces beside the numeral. They establish a choice of leaders,
        # without implying either line continues to another station.
        rays=[]
        for strength,shift,angle in [candidates[0],*rivals[:1]]:
            run=[int(distances.min()),int(distances.max())] if position=="middle" else [0,int(distances[-1])]
            rays.append(dict(points=[[round(float((x+shift+angle*d)/w),7),round(float((y+d)/h),7)] for d in run],
                             meanContrast=round(float(strength),2)))
        evidence.append(dict(point=[mark["x"],mark["y"]],position=position,leaderCandidates=rays))
    if rivals:
        return None
    if position!="middle":
        # A numeral is often a few pixels below or above the terminal ink dot.
        # Follow the adjacent stroke toward its end, within one numeral radius.
        end=(x+dx,y)
        step=-side
        for d in range(1,r+1):
            X=round(x+dx+slope*step*d);Y=y+step*d
            if red[Y,X-1:X+2].max()<17:
                break
            end=(X,Y)
        return end
    return (x+dx,y)


def pigment_path(cost, reachable, start, end):
    """Shortest eight-connected pigment path within the measured gap limit."""
    yy,xx=np.nonzero(reachable)
    if not reachable[start] or not reachable[end] or not len(xx):
        return None
    ids=np.full(cost.shape,-1,dtype=np.int32)
    ids[yy,xx]=np.arange(len(xx),dtype=np.int32)
    a=[];b=[];weights=[]
    for dy,dx in ((0,1),(1,-1),(1,0),(1,1)):
        y=yy+dy;x=xx+dx
        inside=(y<cost.shape[0])&(x>=0)&(x<cost.shape[1])
        before=np.flatnonzero(inside)
        after=ids[y[inside],x[inside]]
        keep=after>=0
        left=before[keep];right=after[keep]
        a.append(left);b.append(right)
        weights.append(.5*np.hypot(dy,dx)*(cost[yy[left],xx[left]]+cost[yy[right],xx[right]]))
    graph=coo_matrix((np.concatenate(weights),(np.concatenate(a),np.concatenate(b))),
                     shape=(len(xx),len(xx))).tocsr()
    _,previous=dijkstra(graph,directed=False,indices=ids[start],return_predecessors=True)
    chain=[ids[end]]
    while chain[-1]!=ids[start]:
        predecessor=previous[chain[-1]]
        if predecessor<0:
            return None
        chain.append(predecessor)
    chain.reverse()
    return np.stack((xx[chain],yy[chain]),axis=1)


def route_path(red, marks, all_centres, footer, rival_strokes, evidence=None):
    """Follow pigment through successive independently read numerals. Competing strokes remain pending."""
    if len(marks)<3:
        return None,"insufficient_repeated_numerals"
    h,w=red.shape
    marks=sorted(marks,key=lambda m:-m["y"])
    if marks[0]["y"]-marks[-1]["y"]<.26*footer/h:
        return None,"insufficient_numbered_extent"
    anchors=[adjacent_stroke(red,m,"foot" if i==0 else "finish" if i==len(marks)-1 else "middle",evidence)
             for i,m in enumerate(marks)]
    if not all(anchors):
        return None,"ambiguous_numeral_leader"
    # Thin dark red lines survive a scan even where the bright disc pigment clipped.
    pigment=(red>=13).astype(np.uint8)
    pigment[footer:]=0
    for x,y,r in all_centres:
        cv2.circle(pigment,(x,y),round(1.10*r),0,-1)
    distance=cv2.distanceTransform(1-pigment,cv2.DIST_L2,5)
    costs=1+2*np.minimum(distance,12)**1.5+1.6*(1-np.clip(red/80,0,1))
    for (cx,cy,r),neighbours in zip(all_centres,rival_strokes):
        if any(np.linalg.norm(np.array([m["x"]*w,m["y"]*h])-[cx,cy])<r for m in marks):
            continue
        for neighbour in neighbours:
            cv2.circle(costs,neighbour,round(2.4*r),1400,-1)
    paths=[]
    for a,b in zip(anchors,anchors[1:]):
        x0=max(0,min(a[0],b[0])-round(w*.12));x1=min(w,max(a[0],b[0])+round(w*.12)+1)
        y0=max(0,b[1]-round(w*.021));y1=min(footer,a[1]+round(w*.021)+1)
        if b[1]>=a[1] or (x1-x0)*(y1-y0)>1_500_000:
            return None,"ambiguous_number_order"
        region=costs[y0:y1,x0:x1]
        start=(a[1]-y0,a[0]-x0);end=(b[1]-y0,b[0]-x0)
        curve=pigment_path(region,distance[y0:y1,x0:x1]<=w*.006,start,end)
        if curve is None or len(curve)<6:
            return None,"insufficient_route_ink"
        curve=curve+[x0,y0]
        gap=distance[curve[:,1],curve[:,0]]
        if np.percentile(gap,98)>2.8 or gap.max()>w*.006:
            return None,"discontinuous_scanned_route_ink"
        paths.extend(curve.tolist() if not paths else curve[1:].tolist())
    curve=cv2.approxPolyDP(np.float32(paths),1.25,False).reshape(-1,2)
    return dict(points=(curve/[w,h]).round(7).tolist(),strokeAnchors=(np.array(anchors)/[w,h]).round(7).tolist()),None


def read_scan(rgb, key):
    h,w=rgb.shape[:2]
    frame=rgb.astype(np.int16)
    red=frame[:,:,0]-np.maximum(frame[:,:,1],frame[:,:,2])
    centres=disc_candidates(red,rgb[:,:,0],key["footerTop"])
    if not 3<=len(centres)<=150:
        return {}
    marks=digit_observations(rgb,centres,{r["label"] for r in key["rows"]})
    # The blue shadow can overwhelm red ink in the blue channel. Two independent
    # local contrasts must support the same path after excluding neighbouring labels.
    red_green=frame[:,:,0]-frame[:,:,1]
    chroma=(frame[:,:,0]-.75*frame[:,:,1]-.25*frame[:,:,2]).astype(np.float32)
    local=np.maximum(red,chroma-cv2.GaussianBlur(chroma,(0,0),5))
    def rivals(contrast):
        return [{p for direction in ("middle","foot","finish") if
                (p:=adjacent_stroke(contrast,dict(x=x/w,y=y/h,radiusPixels=r),direction))}
                for x,y,r in centres]
    rivals_a,rivals_b=rivals(local),rivals(red_green)
    held=[];lines=[]
    from scipy.spatial import cKDTree
    def samples(points):
        vertices=np.array(points)*[w,h]
        arc=np.r_[0,np.cumsum(np.linalg.norm(np.diff(vertices,axis=0),axis=1))]
        steps=np.arange(0,arc[-1]+1,1.5)
        return np.stack([np.interp(steps,arc,c) for c in vertices.T],axis=1)
    for row in key["rows"]:
        label=row["label"]
        numbered=[m for m in marks if m["label"]==label]
        local_leaders=[];channel_leaders=[];paths={}
        path,reason=route_path(local,numbered,centres,key["footerTop"],rivals_a,local_leaders)
        if path:
            paths["localChroma"]=path["points"]
            second,reason=route_path(red_green,numbered,centres,key["footerTop"],rivals_b,channel_leaders)
            if second:
                paths["redMinusGreen"]=second["points"]
                a,b=samples(path["points"]),samples(second["points"])
                disagreement=max(cKDTree(a).query(b)[0].max(),cKDTree(b).query(a)[0].max())
                if disagreement>w*.008:
                    reason="competing_scanned_route_corridors"
                else:
                    path["nativeCorridorErrorPixels"]=round(float(disagreement),3)
        if reason:
            held.append(dict(label=label,code=reason,originalSha256=key["originalSha256"],legendBox=row["box"],
                             numberedAnchors=[[m["x"],m["y"]] for m in numbered],
                             leaders={"localChroma":local_leaders,"redMinusGreen":channel_leaders},
                             candidatePaths=paths))
        else:
            lines.append(dict(**path,label=label,colour="red",recipe=RECIPE,originalSha256=key["originalSha256"]))
    return dict(embeddedKey=key,marks=marks,lines=lines,detectorRecipe=RECIPE,reading="embedded_numbered_photo_key",
                held=held,sourceHolds=held,printing=[])



def native_crops(image, sha, boxes, save):
    """Retain the actual original pixels of each cited box at native resolution."""
    import io
    from PIL import Image
    if not isinstance(image,Image.Image):
        image=Image.fromarray(image)
    w,h=image.size
    result=[]
    for kind,normalized in boxes:
        x,y,X,Y=normalized
        bounds=[max(0,int(np.floor(x*w))),max(0,int(np.floor(y*h))),
                min(w,int(np.ceil(X*w))),min(h,int(np.ceil(Y*h)))]
        if bounds[2]<=bounds[0] or bounds[3]<=bounds[1]:
            continue
        out=io.BytesIO()
        image.crop(bounds).save(out,"PNG")
        result.append(dict(kind=kind,sourceOriginalSha256=sha,sourcePixelBox=bounds,sha256=save(out.getvalue())))
    return result


def mark_boxes(points,shape):
    h,w=shape[:2]
    radius=min(96,max(24,round(w*.041)))
    return [("numbered_stroke",[x-radius/w,y-radius/h,x+radius/w,y+radius/h]) for x,y in points]


def retain_holds(reading,rgb,save):
    from PIL import Image
    image=Image.fromarray(rgb)
    for hold in reading.get("held",[]):
        boxes=[("printed_key",hold["legendBox"]),*mark_boxes(hold["numberedAnchors"],rgb.shape)]
        row=next(row for row in reading["embeddedKey"]["rows"] if row["label"]==hold["label"])
        if row.get("annotationBox"):
            boxes.append(("unresolved_annotation",row["annotationBox"]))
        hold["sourceCrops"]=native_crops(image,hold["originalSha256"],boxes,save)
        hold["crop"]=next((c for c in hold["sourceCrops"] if c["kind"]=="numbered_stroke"),hold["sourceCrops"][0])


def clean_scan(rgb, reading, drawings):
    """Repair localized pigment on the photograph and clear printing on its paper margin."""
    import io
    from PIL import Image
    key=reading["embeddedKey"]; h,w=rgb.shape[:2];top=key["footerTop"]
    if reading["pixels"]!=[w,h] or key["originalSha256"]!=reading["originalSha256"]:
        raise ValueError("Scanned photograph and traced page use different frames")
    if len(drawings)!=len({line["label"] for line in drawings}):
        raise ValueError("Duplicate route on the scanned photograph")
    frame=rgb.astype(np.int16);red=frame[:,:,0]-np.maximum(frame[:,:,1],frame[:,:,2])
    centres=disc_candidates(red,rgb[:,:,0],top)
    chroma=(frame[:,:,0]-.75*frame[:,:,1]-.25*frame[:,:,2]).astype(np.float32)
    ridge=chroma-cv2.GaussianBlur(chroma,(0,0),5)
    vivid=((red>27)&(frame[:,:,0]>80)).astype(np.uint8)
    pale=((ridge>11)&(frame[:,:,0]-frame[:,:,1]>8)).astype(np.uint8)
    pigment=vivid|pale
    pigment[top:]=0
    connected=cv2.dilate(pigment,np.ones((3,3),np.uint8))
    _,labels,stats,_=cv2.connectedComponentsWithStats(connected)
    keep=np.zeros(len(stats),bool)
    for i,(x,y,W,H,area) in enumerate(stats[1:],1):
        region=np.s_[y:y+H,x:x+W]
        if max(W,H)>.017*w and np.count_nonzero(vivid[region] & (labels[region]==i))>=6:
            keep[i]=True
    mask=(keep[labels]&pigment.astype(bool)).astype(np.uint8)*255
    for x,y,r in centres:
        cv2.circle(mask,(x,y),round(1.7*r),255,-1)
    for drawing in drawings:
        line,=[v for v in reading["lines"] if v["label"]==drawing["label"]]
        points=np.array([[p["x"],p["y"]] for p in drawing["points"]])
        if points.shape!=np.shape(line["points"]) or not np.allclose(points,line["points"],rtol=0,atol=.00001):
            raise ValueError("Stored scan route differs from the original measurement")
        corridor=np.zeros_like(mask)
        cv2.polylines(corridor,[np.rint(points*[w,h]).astype(np.int32)],False,255,max(5,round(.008*w)))
        mask|=cv2.bitwise_and(pigment*255,corridor)
    mask=cv2.dilate(mask,cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(5,5)))
    if not .002<(mask[:top]!=0).mean()<.16:
        raise ValueError("Aged ink could not be separated from neighbouring rock")
    repaired=cv2.inpaint(rgb,mask,4,cv2.INPAINT_TELEA)
    if np.mean(rgb[top:].min(axis=2)>210)<.80:
        raise ValueError("Scanned legend margin contains photograph texture")
    # Keep the original frame and coordinates. Only paper extends below the photograph.
    repaired[top:]=np.median(rgb[top:][rgb[top:].min(axis=2)>225],axis=0).astype(np.uint8)
    encoded=io.BytesIO();Image.fromarray(repaired).save(encoded,"JPEG",quality=96,subsampling=0)
    data=encoded.getvalue()
    with Image.open(io.BytesIO(data)) as im:
        decoded=np.asarray(im.convert("RGB")).astype(np.int16)
    clear=cv2.dilate(mask,np.ones((9,9),np.uint8))[:top]==0
    if np.abs(decoded[:top]-frame[:top])[clear].mean()>3.5:
        raise ValueError("Decoded scan changed outside the pigment repair")
    repaired_red=decoded[:,:,0]-np.maximum(decoded[:,:,1],decoded[:,:,2])
    printed=(vivid!=0)&(mask!=0)
    if not printed.any() or (repaired_red[printed]>27).mean()>.095:
        raise ValueError("Scanned route pigment remained after repair")
    return data,{"printedPigmentRemaining":round(float((repaired_red[printed]>27).mean()),5),
                 "panelFractionRepaired":round(float((mask[:top]!=0).mean()),5)}


def secondary_markers(frame, reading, numbers):
    """Independently read non-primary pigment numerals, preserving decimal variants."""
    from numbered_web_photo import disc_centres, glyph_bitmap
    from website_panorama import paint_core
    h,w=frame.shape[:2];found=defaultdict(list)
    for pigment,swatch in reading["panorama"]["pigments"].items():
        if not pigment.startswith("pigment-"):
            continue
        centres=disc_centres(paint_core(frame,swatch))
        bitmaps=[glyph_bitmap(frame,x,y,r) for x,y,r in centres]
        optical=ocr_discs(bitmaps)
        for i,(x,y,r) in enumerate(centres):
            text,confidence=optical.get(i,(None,0))
            glyph=read_disc(bitmaps[i])
            if text in numbers and confidence>=70 and glyph and glyph[0]==text:
                found[text].append(dict(label=text,x=round(x/w,7),y=round(y/h,7),pigment=swatch,
                                        confidence=confidence,glyphScore=glyph[1]))
    return dict(found)
