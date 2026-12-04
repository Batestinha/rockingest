"""Trace a locally numbered itinerary across ring and filled-arrow stations on a photographic panorama."""
from collections import defaultdict

import cv2
import numpy as np

from numbered_web_photo import verified_number
from website_panorama import paint_core
from website_pitch_topo import ink_graph, segment_options, simplified
from website_pitch_views import original_frame
from website_pitch_variants import level_stations

RECIPE="numbered-filled-arrow-itinerary-v1"


def arrow_stations(rgb,reading,colour):
    h,w=rgb.shape[:2];width=min(w,2400);height=round(h*width/w)
    image=cv2.resize(rgb,(width,height),interpolation=cv2.INTER_AREA)
    mask=(paint_core(image,reading["panorama"]["pigments"][colour])>0).astype(np.uint8)
    numbered=[m for m in reading["marks"] if m.get("label") and m["colour"]==colour]
    if not numbered:
        return []
    radius=np.median([m["radiusPixels"] for m in numbered])*width/w
    marks=np.array([(m["x"]*width,m["y"]*height) for m in reading["marks"]])
    return filled_arrows(mask,marks,radius)


def filled_arrows(mask, marks, radius):
    """Measure repeated coloured disc-and-arrow symbols at the supplied pixel scale."""
    height,width=mask.shape
    distance=cv2.distanceTransform(mask,cv2.DIST_L2,5)
    kernel=max(5,int(radius*.7)|1)
    peaks=(distance==cv2.dilate(distance,np.ones((kernel,kernel),np.uint8)))&(distance>=radius*.39)&(distance<radius*1.1)
    _,_,_,centres=cv2.connectedComponentsWithStats(peaks.astype(np.uint8))
    _,labels=cv2.connectedComponents(mask)
    found=[]
    # A solid round station has a short elbow ending in a filled, downward triangle.
    # Require ink inside both arrow shoulders, clear outside shoulders and tip, and a
    # connected stem back to the disc. Repeated specimens distinguish it from rock.
    interior=((0,-.12),(-.21,-.47),(.21,-.47),(-.28,-.65),(.28,-.65),(0,-.9),(0,-1.15))
    exterior=((-.65,-.50),(.65,-.50),(-.32,0),(.32,0),(0,.39),(-.50,-1.1),(.50,-1.1))
    for cx,cy in centres[1:]:
        x,y=round(cx),round(cy);r=float(distance[y,x])
        if min(x,y,width-x,height-y)<5*radius or (len(marks) and np.linalg.norm(marks-[x,y],axis=1).min()<1.25*radius):
            continue
        best=None
        for sign in (-1,1):
            for dx in range(round(1.25*r),round(2.85*r)+1):
                X=x+sign*dx
                for dy in range(round(1.85*r),round(3.35*r)+1):
                    Y=y+dy
                    if labels[Y,X]!=labels[y,x]:
                        continue
                    inside=sum(int(mask[round(Y+j*r),round(X+i*r)]) for i,j in interior)
                    outside=sum(1-int(mask[round(Y+j*r),round(X+i*r)]) for i,j in exterior)
                    if inside>=6 and outside>=6 and (best is None or inside+outside>best[0]):
                        best=(inside+outside,sign,X,Y)
        if best:
            found.append(dict(centre=[x/width,y/height],tip=[best[2]/width,best[3]/height],
                              radius=r/width,direction=best[1],witnessCount=best[0]))
    return [v for v in found if any(q is not v and q["direction"]==v["direction"] and
                      .76<q["radius"]/v["radius"]<1.32 and np.linalg.norm(np.array(q["centre"])-v["centre"])>8*v["radius"]
                      for q in found)]


def local_itinerary(net, reading, label, colour, arrows, pitch_count, frame):
    nodes,starts=net[:2];marks=starts.get(label,[])
    if not 3<=len(marks)<=10 or not 2<=pitch_count<=10:
        return None
    marks=sorted(marks,key=lambda i:-nodes[i][1]);foot=marks[0]
    if any(abs(nodes[a][1]-nodes[b][1])<2*max(nodes[a][2],nodes[b][2]) for a,b in zip(marks,marks[1:])):
        return None
    centres=np.array([v["centre"] for v in arrows])*frame
    near=np.array([max(2,v["radius"]*frame[0]) for v in arrows])
    options=[([foot],[],set(),[],{})];solutions=[];cache={}
    for _ in range(pitch_count):
        following=[]
        for used,segments,labels,stops,witnesses in options:
            here=used[-1]
            if here not in cache:
                cache[here]=dict(segment_options(net,here,frame[1]))|dict(level_stations(net,here,frame[1]))
            for end,path in cache[here].items():
                if end in used:
                    continue
                witnessed={i for i in marks if np.linalg.norm(path-nodes[i][:2],axis=1).min()<nodes[i][2]*.7}
                passed=labels|witnessed
                distances=np.linalg.norm(path[:,None,:]-centres[None,:,:],axis=2)
                contact=[(int(distances[:,j].argmin()),int(j)) for j in np.flatnonzero(distances.min(axis=0)<=near*.83)]
                reached=dict(witnesses)
                for i,j in contact:
                    if 1<i<len(path)-2:
                        reached[j]=len(segments)
                new_stops=[*stops,end];parts=[*segments,path]
                count=len(new_stops)+len(reached)
                if count>pitch_count:
                    continue
                highest=nodes[marks[-1]]
                terminal=np.linalg.norm(np.array(nodes[end][:2])-highest[:2])<=4.2*highest[2]
                if count==pitch_count:
                    if reached and len(passed)==len(marks) and terminal:
                        solutions.append((parts,new_stops,reached))
                else:
                    following.append(([*used,end],parts,passed,new_stops,reached))
        if len(following)>160:
            return None
        options=following
    if len(solutions)!=1:
        return None
    parts,stops,matched=solutions[0]
    points=simplified(np.vstack([parts[0],*[part[1:] for part in parts[1:]]]),frame)
    return dict(label=label,colour=colour,points=points,recipe=RECIPE,originalSha256=reading["originalSha256"],
                sourceAnchors=[list(np.array(nodes[i][:2])/frame) for i in marks],
                stationEvidence=dict(openOrSlashed=[list(np.array(nodes[i][:2])/frame) for i in stops],
                    filledArrows=[arrows[i] for i in matched],numberedDiscs=len(marks),
                    pitchInterpretation="native itinerary; alternative pitch grades remain separately cited"))


def recover_itineraries(entries,plates,read_rgb):
    from website_pitch_variants import RECIPE as FEATURED, sequence
    work=defaultdict(dict)
    for entry in entries:
        parsed=sequence(entry["table"][0]["fields"]["Grade"]) if entry.get("table") else None
        if not parsed or not (parsed[1] or parsed[2]):
            continue
        links={(v["slot"],v["label"]) for v in entry["legends"]}
        if not any(slot in plates and any(l["label"]==lab and l.get("recipe")==FEATURED
                       for l in plates[slot]["reading"].get("lines",[])) for slot,lab in links):
            continue
        for slot,lab in links:
            if slot in plates and lab==entry["label"] and plates[slot]["reading"].get("panorama"):
                work[slot][lab]=(len(parsed[0]),entry["table"][0]["fields"]["Grade"])
    for slot,expected in work.items():
        reading=plates[slot]["reading"]
        wanted=set(expected)-{v["label"] for v in reading["lines"] if v.get("pitchSegments")}
        if not wanted:
            continue
        rgb=read_rgb(slot);small=original_frame(rgb);frame=np.array(small.shape[1::-1])
        for colour in sorted({m["colour"] for m in reading["marks"] if m.get("label") in wanted}):
            arrows=arrow_stations(rgb,reading,colour)
            if not arrows:
                continue
            marks=[(round(m["x"]*frame[0]),round(m["y"]*frame[1]),max(2,round(m["radiusPixels"]*frame[0]/rgb.shape[1])),m["label"])
                   for m in reading["marks"] if m["colour"]==colour and verified_number(m)]
            net=ink_graph(small,colour,marks)
            if not net:
                continue
            for number in sorted(wanted):
                count,grade=expected[number]
                line=local_itinerary(net,reading,number,colour,arrows,count,frame)
                if line:
                    line["stationEvidence"]["printedGradeCell"]=grade
                    reading["lines"]=[v for v in reading["lines"] if v["label"]!=number]+[line]
