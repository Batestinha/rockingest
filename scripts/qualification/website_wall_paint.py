"""Read the destination's own numbered paint, independently of camera registration."""
from collections import Counter, defaultdict
from subprocess import TimeoutExpired
from time import monotonic

import cv2
import numpy as np

from climbing_ingest_worker.numbered_topo import GRAPH_LIMITS, exits, outward, stroke_network
from climbing_ingest_worker.topo_extraction import simplify_path
from numbered_web_photo import ocr_discs
from website_panorama import GRADE, paint_core, source_ink
from website_single_pitch import stations
from website_swatch_numbers import bitmap_crops, placed_disc, same_disc, shape_read

MAX_MARKS = 36


def numbered_marks(rgb, box, pigment, colour, radius, atlas):
    left,top,right,bottom=map(int,box)
    tile=rgb[top:bottom,left:right]
    core=paint_core(tile,pigment)
    proposals=[]
    for scale in (.39,.60,.83,1.05):
        width=2*max(2,round(scale*radius/2))+1
        filled=cv2.morphologyEx(core,cv2.MORPH_CLOSE,cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(width,width)))
        distance=cv2.distanceTransform(filled,cv2.DIST_L2,5)
        peak=(distance==cv2.dilate(distance,np.ones((13,13),np.uint8)))&(.58*radius<=distance)&(distance<=1.45*radius)
        _,_,_,centers=cv2.connectedComponentsWithStats(np.uint8(peak))
        for x,y in centers[1:]:
            X,Y=map(round,(x,y))
            size=float(distance[Y,X])
            proposal={"centre":[X+left,Y+top],"radiusPixels":size}
            if any(same_disc(proposal,item[0]) for item in proposals):
                continue
            fit=placed_disc(rgb,pigment,X+left,Y+top,size)
            if not fit:
                continue
            x,y,r,inner,outer,arms=fit
            if len(arms)!=1:
                continue
            data=list(bitmap_crops(rgb,x,y,r))
            shapes=[(level,value,ink) for level,ink,pieces in data if (value:=shape_read(pieces,atlas))]
            digits=Counter(value[0] for _,value,_ in shapes)
            if not digits or len(digits)!=1 or max(digits.values())<2:
                continue
            best=max(shapes,key=lambda result:result[1][1])
            label=best[1][0]
            if not label.isdigit() or label.startswith('0'):
                continue
            mark={"label":label,"colour":colour,"centre":[x,y],"radiusPixels":r,"glyph":label,"glyphScore":best[1][1],
                  "rimAgreement":inner,"outerPaintFraction":outer,"inkContinuations":arms,
                  "x":round(x/rgb.shape[1],7),"y":round(y/rgb.shape[0],7)}
            proposals.append((mark,best[2]))
            if len(proposals)>MAX_MARKS:
                return []
    try:
        readings=ocr_discs([ink for _,ink in proposals],deadline=monotonic()+14)
    except TimeoutExpired:
        return []
    return [{**mark,"ocr":reading[0],"ocrConfidence":reading[1]} for i,(mark,_) in enumerate(proposals)
            if (reading:=readings.get(i)) and reading[0]==mark['label'] and reading[1]>=75]


def paths_to_finish(edges,neighbours,foot,ends,numbered,radius):
    active=[(foot,None,[],{foot})]
    found=[]
    examined=0
    while active:
        current,previous,path,seen=active.pop()
        examined+=1
        if examined>384:
            return []
        if current in ends and path and foot[1]-current[1]>4*radius:
            points=np.vstack([path[0],*(p[1:] for p in path[1:])])
            found.append((current,points))
            if len(found)>1:
                return []
            continue
        for key in exits(edges,neighbours,current,previous):
            if key==previous:
                continue
            part=np.asarray(outward(edges[key],current))
            target=tuple(part[-1])
            if (target in seen or target in numbered or part[:,1].max()>current[1]+.5*radius or
                    target[1]>current[1]+.15*radius):
                continue
            active.append((target,key,[*path,part],seen|{target}))
    return found


def native_paths(rgb, box, pigment, colour, marks):
    left,top,right,bottom=map(int,box)
    tile=rgb[top:bottom,left:right]
    h,w=tile.shape[:2]
    if not marks:
        return {}
    origin=np.array([left,top])
    bounds=np.array([w,h])
    radii=np.median([m['radiusPixels'] for m in marks])
    localized=[{**m,'x':(m['centre'][0]-left)/w,'y':(m['centre'][1]-top)/h} for m in marks]
    finish=stations(tile,tile,colour,localized,radii,[])
    ink=source_ink(tile,{colour:pigment},radii,w)
    kernel=2*max(1,round(.09*radii))+1
    support=cv2.morphologyEx(ink,cv2.MORPH_CLOSE,cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(kernel,kernel)))
    # The numbers and empty belay symbols are independently measured before
    # filling their interiors for the stroke skeleton.
    candidates=[(np.asarray(m['centre'])-origin,m['radiusPixels'],m) for m in marks]
    candidates.extend((center,r,{'finishKind':kind}) for center,r,kind in finish)
    anchors=[]
    for index,(point,r,kind) in enumerate(candidates):
        x,y=np.rint(point).astype(int)
        if min(x,y,w-x-1,h-y-1)<r+1:
            continue
        cv2.circle(support,(x,y),round(.83*r),255,-1)
        anchors.append(((x,y),r,{**kind,'index':index}))
    _, ids, stats, _=cv2.connectedComponentsWithStats(support)
    groups=defaultdict(list)
    for (x,y),r,data in anchors:
        groups[ids[y,x]].append(((x,y),r,data))
    result=defaultdict(list)
    for k,members in groups.items():
        if not k or not any('finishKind' in a[2] for a in members) or not any('label' in a[2] for a in members):
            continue
        x,y,bw,bh,area=map(int,stats[k])
        if area>110000 or bw*bh>3_000_000:
            continue
        offset=np.array([x,y])
        nearby=[((a-x,b-y),r,m) for (a,b),r,m in members]
        try:
            edges,neighbours,nodes=stroke_network(ids[y:y+bh,x:x+bw]==k,nearby)
        except ValueError as exc:
            if str(exc) not in GRAPH_LIMITS:
                raise
            continue
        marked=defaultdict(list)
        finishes=defaultdict(list)
        for point,r,data in nearby:
            if (node:=nodes.get(data['index'])) is not None:
                (finishes if 'finishKind' in data else marked)[node].append((point,r,data))
        for start,items in marked.items():
            if len(items)!=1 or start in finishes:
                continue
            first,r,mark=items[0]
            route=paths_to_finish(edges,neighbours,start,finishes,marked,r)
            if len(route)!=1:
                continue
            (end,points),=route
            if len(finishes[end])!=1:
                continue
            terminal,tr,kind=finishes[end][0]
            # Snap to the measured circles without changing the interstitial ink.
            dense=np.vstack((first,points,terminal))+origin+offset
            simple=np.asarray(simplify_path(dense.tolist(),epsilon_pixels=1.35))
            result[mark['label']].append({'mark':mark,'points':simple,'dense':dense,
                'finish':{'point':(np.asarray(terminal)+origin+offset).astype(int).tolist(),
                          'radiusPixels':round(float(tr),3),'kind':kind['finishKind']}})
    return {label:paths[0] for label,paths in result.items() if len(paths)==1}


def printed_grades(paths, printing, frame):
    assigned=defaultdict(list)
    for word in printing:
        text=word['text']
        if not word.get('recognized') or not GRADE.fullmatch(text):
            continue
        low,high=np.asarray(word['box']).reshape(2,2)*frame
        ranking=[]
        for label,source in paths.items():
            dense=source['dense']
            margin=np.linalg.norm(np.maximum(0,np.maximum(low-dense,dense-high)),axis=1).min()
            center=np.linalg.norm(dense-(low+high)/2,axis=1).min()
            ranking.append((float(margin),float(center),label))
        ranking.sort()
        if not ranking:
            continue
        distance,center,label=ranking[0]
        radius=paths[label]['mark']['radiusPixels']
        if distance<=.95*radius and center<=1.9*radius and (len(ranking)<2 or ranking[1][0]>distance+.34*radius):
            assigned[label].append({'grade':text,'box':word['box']})
    return {label:items[0] for label,items in assigned.items() if len(items)==1}
