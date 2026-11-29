"""Trace both alternatives when photographed routes fork and then rejoin."""
from collections import defaultdict
from itertools import pairwise
import re

import cv2
import numpy as np

from dashed_line_graph import ink_graph, refine_ends, unlabelled_ink


def continuous_paths(rgb,labels,em,radius):
    opened=ink_graph(rgb,labels,em,radius)
    if opened is None:
        return []
    mask,points,graph,tips=opened
    degree=graph.getnnz(axis=1)
    xs,ys=points.T
    branches=np.zeros_like(mask)
    branches[ys[degree>2],xs[degree>2]]=255
    branches=cv2.dilate(branches,np.ones((5,5),np.uint8))
    _,islands=cv2.connectedComponents(branches)
    groups=islands[ys,xs].copy()
    next_id=int(groups.max())+1
    for i,node in enumerate(tips,next_id):
        groups[node]=i
    terminals=set(groups[tips].tolist())
    nodes=set(groups)-{0}
    if len(nodes)>40:
        return []
    incident=defaultdict(list)
    walked=set()
    for index in np.flatnonzero(groups):
        node=groups[index]
        for j in graph.indices[graph.indptr[index]:graph.indptr[index+1]]:
            edge=(min(index,j),max(index,j))
            if edge in walked or groups[j]==node:
                continue
            chain=[index,j]
            while not groups[chain[-1]]:
                prev,at=chain[-2:]
                neighbours=graph.indices[graph.indptr[at]:graph.indptr[at+1]]
                if len(neighbours)!=2:
                    break
                chain.append(neighbours[1] if neighbours[0]==prev else neighbours[0])
            walked.update((min(a,b),max(a,b)) for a,b in pairwise(chain))
            target=groups[chain[-1]]
            if not target or target==node:
                continue
            incident[node].append((target,chain))
            incident[target].append((node,chain[::-1]))
    result=[]
    seen=0
    for start in nodes:
        stack=[(start,{start},[])]
        while stack:
            node,visited,walk=stack.pop()
            for dest,edge in incident[node]:
                if dest in visited:
                    continue
                seen+=1
                if seen>12000:
                    return []
                path=walk+edge
                stack.append((dest,visited|{dest},path))
                if dest<start or len(path)<em*1.65:
                    continue
                xy=points[path]
                if xy[:,1].min()<min(xy[0,1],xy[-1,1])-em*1.65 or xy[:,1].max()>max(xy[0,1],xy[-1,1])+em*1.65:
                    continue
                poly=cv2.approxPolyDP(np.float32(xy),1.35,False).reshape(-1,2)
                if len(poly)<2:
                    continue
                for a,b,coords in ((start,dest,poly),(dest,start,poly[::-1])):
                    if coords[-1,1]-coords[0,1]>em*.8:
                        continue
                    result.append(dict(points=coords,start=int(a),end=int(b),startTip=a in terminals,endTip=b in terminals))
    return result


def start_phrase(text):
    match=re.match(r"((?:sit|stand|crouch|low) start (?:from|with|on) .+?)(?=,|[.;!?]| and "
                   r"(?:(?:straight|then) )?(?:exit|traverse|throw|climb|go|follow|grab|reach|make)\b|$)",text or "",re.I)
    return match[1].casefold() if match else None


def joint_paths(rgb,labels,entries,em,radius):
    from numbered_photo_lines import turning_cost
    paths=continuous_paths(rgb,labels,em,radius)
    if not paths or len(labels)>9 or len({g["number"] for g in labels})!=len(labels):
        return {}
    ink=unlabelled_ink(rgb,labels)
    red,green,blue=rgb.transpose(2,0,1)
    ys,xs=np.nonzero((ink>0)&(red>205)&(green>200)&(blue<98))
    step=max(2,round(em*.32))
    _,take=np.unique((ys//step)*rgb.shape[1]+xs//step,return_index=True)
    ys,xs=ys[take],xs[take]
    if not len(xs):
        return {}
    for path in paths:
        mask=np.zeros(ink.shape,np.uint8)
        cv2.polylines(mask,[np.rint(path["points"]).astype(np.int32)],False,255,1)
        distance=cv2.distanceTransform(255-mask,cv2.DIST_L2,5)
        covered=distance[ys,xs]<em*.44
        path["ink"]=int.from_bytes(np.packbits(covered).tobytes(),"big")
        path["bend"]=turning_cost(path["points"],em)/em
        path["near"]={g["number"]:float(distance[(g["y"]+g["bottom"])//2,(g["x"]+g["right"])//2])/em for g in labels}
    choices={}
    same={}
    anchors=defaultdict(list)
    tips={p["start"]:p["points"][0] for p in paths if p["startTip"]}
    for g in labels:
        n=g["number"]
        phrase=start_phrase(entries.get(n,{}).get("description"))
        marker=np.array([(g["x"]+g["right"])/2,(g["y"]+g["bottom"])/2])
        nearby=sorted((float(np.linalg.norm(tip-marker)),k) for k,tip in tips.items() if tip[1]>=marker[1]-em*.7)
        if phrase and nearby and nearby[0][0]<em*7 and (len(nearby)==1 or nearby[1][0]-nearby[0][0]>em*1.8):
            anchors[phrase,nearby[0][1]].append(n)
    physical_start={n:tip for (_,tip),nums in anchors.items() if len(nums)>1 for n in nums}
    for glyph in labels:
        n=glyph["number"]
        if n not in entries:
            return {}
        entry=entries[n]
        prose=entry["description"] or ""
        marker=np.array([(glyph["x"]+glyph["right"])/2,(glyph["y"]+glyph["bottom"])/2])
        same[n]={p["part"]:p["target"] for p in entry["sharedSections"] if p["target"]}
        if n in physical_start and "start" not in same[n]:
            same[n]["start"]=("photo",physical_start[n])
        horizontal=re.search(r"\b(?:traverse|exit)\s+(?:a bit\s+)?(?:to\s+the\s+)?(left|right)\b",prose,re.I)
        if not horizontal and n in physical_start and not entry.get("optionalFinish"):
            horizontal=re.search(r"\btraverse\s+diagonally\s+to\s+the\s+(left|right)\b",prose,re.I)
        exit_stated=bool(re.search(r"\b(?:exit|finish|top)\b",prose,re.I))
        options=[]
        for path in paths:
            if n in physical_start and path["start"]!=physical_start[n]:
                continue
            xy=path["points"]
            near=path["near"][n]
            if near>3.5:
                continue
            start=float(np.linalg.norm(marker-xy[0])/em)
            score=near*1.35+min(start,12)*(.12 if "start" in same[n] else .62)
            score+=path["bend"]*.44
            score+=0 if path["startTip"] else .75
            score+=0 if path["endTip"] else (3.4 if exit_stated else .95)
            if horizontal:
                sign=1 if horizontal[1].lower()=="right" else -1
                travel=(xy[:,0]-xy[0,0])*sign/em
                score+=max(0,2.75-float(travel.max()))*1.4
                if not exit_stated:
                    score+=max(0,abs(xy[-1,1]-xy[0,1])/em-travel[-1])*.52
                    score+=max(0,float(travel.max())-travel[-1]-.6)*1.3
            if re.search(r"\bstraight\s+exit\b",prose,re.I):
                score+=(xy[:,0].max()-xy[:,0].min())/em*.35
            options.append((float(score),path))
        if not options:
            return {}
        choices[n]=sorted(options,key=lambda o:o[0])[:45]
    def related(a,b,part):
        return same[a].get(part,a)==same[b].get(part,b)
    # Try assignments jointly. Ink already explained by one route cannot
    # select a second, unrelated route. Explicit shared ends constrain both.
    states=[(0.,0.,0,{})]
    for n in sorted(choices,key=lambda n:len(choices[n])):
        stage=[]
        for _,cost,covered,chosen in states:
            for local,path in choices[n]:
                extra=0.
                for other,peer in chosen.items():
                    if related(n,other,"start") and path["start"]!=peer["start"]:
                        break
                    if related(n,other,"finish") and path["end"]!=peer["end"]:
                        break
                    union=(path["ink"]|peer["ink"]).bit_count()
                    overlap=(path["ink"]&peer["ink"]).bit_count()
                    if union and overlap/union>.88:
                        break
                    if not any(related(n,other,s) for s in ("start","finish")):
                        extra+=overlap/max(1,min(path["ink"].bit_count(),peer["ink"].bit_count()))*2.6
                else:
                    union=covered|path["ink"]
                    loss=cost+local+extra
                    rank=loss-union.bit_count()/len(xs)*55
                    stage.append((rank,loss,union,{**chosen,n:path}))
        states=sorted(stage,key=lambda state:state[0])[:420]
        if not states:
            return {}
    _,_,_,winner=states[0]
    out=[]
    for glyph in labels:
        n=glyph["number"]
        line=dict(number=n,glyphScore=glyph["score"],label=[(glyph["x"]+glyph["right"])/2,(glyph["y"]+glyph["bottom"])/2],
                  points=winner[n]["points"].tolist())
        if n in physical_start:
            line["printedStart"]=start_phrase(entries[n]["description"])
        out.append(line)
    return {v["number"]:v for v in refine_ends(rgb,labels,out,em)}
