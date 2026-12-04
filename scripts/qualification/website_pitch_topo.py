"""Read numbered pitch sequences from painted station rings, route ink and printed grades."""
import re

import cv2
import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import dijkstra

from numbered_web_photo import verified_number


GRADE = re.compile(r"(?:[3-9][abc][+-]?|[IVX]+[+-]?|A[0-5][+-]?)", re.I)
RECIPE = "printed-belay-sequence-v1"


def pitch_grades(text):
    """Only a catalogue sequence. A witnessed station-to-station path establishes its pitches."""
    parts = [p.strip() for p in re.split(r"[,;]", text)]
    if not 2 <= len(parts) <= 12:
        return []
    for part in parts:
        if not GRADE.search(part) or not re.fullmatch(r"[0-9a-cA-CIVXivx()+/\s-]+", part):
            return []
    return parts


def station_rings(rgb, ink, radius):
    """A white eye surrounded by circular pigment, including slashed/overprinted belay symbols."""
    white = ((np.min(rgb, axis=2) >= 182) & (np.ptp(rgb, axis=2) <= 60)).astype(np.float32)
    paint = ink.astype(np.float32)
    scores = np.zeros(ink.shape, np.float32)
    sizes = np.zeros(ink.shape, np.int16)
    for r in range(max(3, round(radius*.38)), max(5, round(radius*1.24))+1):
        side = r+2
        y,x = np.ogrid[-side:side+1,-side:side+1]
        distance = np.hypot(x,y)
        ring = ((distance>=r*.77)&(distance<=r*1.09)).astype(np.float32)
        eye = (distance<=max(1.,r*.58)).astype(np.float32)
        surround_side=round(r*1.85)
        v,u=np.ogrid[-surround_side:surround_side+1,-surround_side:surround_side+1]
        outer=np.hypot(u,v)
        surround=((outer>=r*1.3)&(outer<=r*1.8)).astype(np.float32)
        rim = cv2.filter2D(paint,-1,ring/ring.sum())
        inner = cv2.filter2D(white,-1,eye/eye.sum())
        exterior=cv2.filter2D(paint,-1,surround/surround.sum())
        score = np.minimum(rim/.46, inner/.31)
        score[(exterior>.39)|(rim-exterior<.24)]=0
        better = score>scores
        scores[better]=score[better]
        sizes[better]=r
    near = max(3,round(radius*.8))
    peaks = (scores>=1.) & (scores >= cv2.dilate(scores,np.ones((2*near+1,2*near+1),np.uint8))-.00001)
    _,_,_,centers = cv2.connectedComponentsWithStats(peaks.astype(np.uint8))
    candidates = []
    height,width = ink.shape
    for px,py in centers[1:]:
        x,y = round(px),round(py)
        r = int(sizes[y,x])
        if r<3 or x-r<0 or y-r<0 or x+r>=width or y+r>=height:
            continue
        v,u=np.ogrid[-r:r+1,-r:r+1]
        disc=u*u+v*v<=r*r
        patch=np.s_[y-r:y+r+1,x-r:x+r+1]
        if ink[patch][disc].mean()>.86 and white[patch][disc].mean()<.2:
            continue
        candidates.append((scores[y,x],x,y,r))
    result = []
    for _,x,y,r in sorted(candidates,reverse=True):
        if all(np.hypot(x-a,y-b)>max(radius*.95,r+s) for a,b,s in result):
            result.append((x,y,r))
    return result


def ink_graph(rgb, colour, marks, *, printing=(), observed_ink=None, observed_overprint=None, grade_boxes=(), stations=None, station_margin=0):
    h,w = rgb.shape[:2]
    channel = {"green":1, "red":0, "blue":2}.get(colour)
    if channel is None and observed_ink is None:
        return None
    radii = [m[2] for m in marks if m[3] is not None]
    if not radii:
        return None
    radius = np.median(radii)
    if radius<3:
        return None
    pixels = rgb.astype(np.int16)
    if observed_ink is None:
        others = [j for j in range(3) if j!=channel]
        ink = (pixels[:,:,channel]>=52)&(pixels[:,:,channel]>pixels[:,:,others[0]]+17)&(pixels[:,:,channel]>pixels[:,:,others[1]]+12)
    else:
        ink = observed_ink
    nodes = station_rings(rgb,ink,radius) if stations is None else list(stations)
    if not (2 if observed_ink is not None else 3)<=len(nodes)<=220:
        return None
    # Digit holes and arrows belong to their own painted mark. Remove duplicate
    # station detections on the numerals before bridging fine overprinted ink.
    nodes = [(x,y,r) for x,y,r in nodes if not any((x-a)**2+(y-b)**2<(s*1.12)**2 for a,b,s,label in marks if label)]
    if grade_boxes:
        nodes = [(x,y,r) for x,y,r in nodes if not any(
            lo[0]<=x<=hi[0] and lo[1]<=y<=hi[1] for lo,hi in grade_boxes)]
    ring_count = len(nodes)
    starts = {}
    for x,y,r,lab in marks:
        if lab:
            starts.setdefault(lab,[]).append(len(nodes))
            nodes.append((x,y,r))
    distance = cv2.distanceTransform((~ink).astype(np.uint8),cv2.DIST_L2,3)
    channels=np.sort(pixels,axis=2)
    overprint=(channels[:,:,2]-channels[:,:,1]>85)&(channels[:,:,2]>145)&(~ink)
    if observed_overprint is not None:
        overprint = observed_overprint & ~ink
    gap = min(8,max(3,round(.68*radius)))
    # Bolts are printed on top of the route. Only compact, saturated
    # overprints can link strokes on either side of an interrupted line.
    components,labels,stats,_=cv2.connectedComponentsWithStats(overprint.astype(np.uint8))
    compact=np.array([0<area<=12*radius**2 and max(width,height)<=radius*5
                      for _,_,width,height,area in stats]);compact[0]=False
    bridge=cv2.dilate(compact[labels].astype(np.uint8),np.ones((5,5),np.uint8))!=0
    path = (distance<=1.43) | (bridge & (distance<=gap))
    # The printer leaves a narrow clearance beside a number, and opaque bolt
    # symbols interrupt thin lines. Bridge an interruption only when pigment
    # continues in the same direction on both sides of it.
    close = (distance<=1.1)
    for theta in np.arange(16)*np.pi/16:
        dx,dy=np.cos(theta),np.sin(theta)
        for reach in (3,6,max(7,round(radius*.78))):
            candidate=(distance>1.4)&(distance<=reach)
            for sign in (-1,1):
                for extension in (0,3):
                    off=(round(sign*dy*(reach+extension)),round(sign*dx*(reach+extension)))
                    candidate &= np.roll(close,off,axis=(0,1))
            path |= candidate
    if printing:
        from website_station_forks import around_lettering
        boxes = np.zeros((h,w), np.uint8)
        for word in printing:
            x,y,u,v = np.rint(np.asarray(word["box"])*[w,h,w,h]).astype(int)
            cv2.rectangle(boxes, (x-2,y-2), (u+2,v+2), 1, -1)
        path |= (boxes != 0) & (around_lettering(ink.astype(np.uint8),rgb,radius) != 0)
    path[:2,:]=False;path[-2:,:]=False;path[:,:2]=False;path[:,-2:]=False
    zone = np.full((h,w),-1,np.int16)
    for i,(x,y,r) in enumerate(nodes):
        cv2.circle(zone,(x,y),max(2,round(r*.95)+(station_margin if i<ring_count else 0)),i,-1)
    active = path | (zone>=0)
    yy,xx = np.where(active)
    if len(xx)>550000:
        return None
    ids = np.full((h,w),-1,np.int32)
    ids[yy,xx] = np.arange(len(xx))
    starts_at = [ids[y,x] for x,y,r in nodes]
    edges, ends, weights = [],[],[]
    for dy,dx in ((0,1),(1,0),(1,1),(1,-1)):
        ny,nx = yy+dy,xx+dx
        valid=(ny>=0)&(ny<h)&(nx>=0)&(nx<w)
        source=np.flatnonzero(valid);target=ids[ny[valid],nx[valid]]
        keep=target>=0
        a,b=source[keep],target[keep]
        # Short crossings over opaque bolts are expensive. Natural rock gaps
        # outside the overprint have no edge in this graph.
        cost=np.hypot(dx,dy)*(1+np.minimum(8,distance[yy[a],xx[a]]+distance[yy[b],xx[b]])**2)
        inside=(zone[yy[a],xx[a]]>=0)&(zone[yy[a],xx[a]]==zone[yy[b],xx[b]])
        cost[inside]=np.hypot(dx,dy)
        edges.extend([a,b]);ends.extend([b,a]);weights.extend([cost+dy*.55,cost])
    graph=coo_matrix((np.concatenate(weights),(np.concatenate(edges),np.concatenate(ends))),shape=(len(xx),len(xx))).tocsr()
    return nodes,starts,np.array(starts_at),xx,yy,zone[yy,xx],graph


def segment_options(net, start, height, *, traverses=False, descending=False):
    nodes,starts,centers,xx,yy,zones,graph = net
    costs,back = dijkstra(graph, indices=centers[start],return_predecessors=True)
    numbered={n for group in starts.values() for n in group}
    result=[]
    direction = -1 if descending else 1
    for j,(ex,ey,r) in enumerate(nodes):
        x,y,_ = nodes[start]
        lateral = traverses and abs(ex-x) >= max(4*r,.035*height) and abs(ey-y) <= .55*abs(ex-x)
        if j==start or j in numbered or ((y-ey)*direction<.028*height and not lateral) or not np.isfinite(costs[centers[j]]):
            continue
        at=centers[j]; chain=[]
        while at!=centers[start] and at>=0 and len(chain)<4500:
            chain.append(at);at=back[at]
        if at!=centers[start]:
            continue
        chain.append(at);chain=chain[::-1]
        crossed={int(k) for k in zones[chain] if k>=0}
        # A different number may mark the continuation after a confluence.
        # Every hollow station on the way is a pitch boundary.
        if crossed-numbered-{start,j}:
            continue
        line=np.stack((xx[chain],yy[chain]),axis=1)
        start_y, end_y, path_y = y*direction, ey*direction, line[:,1]*direction
        if path_y.max()>max(start_y,end_y if lateral else start_y)+nodes[start][2]*1.5:
            continue
        if path_y.min()<min(start_y,end_y)-max(1.6*r,(start_y-end_y)*.09):
            continue
        result.append((j,line))
    return result


def marked_traverse(net, cache, start, label, grades, words, frame):
    """Follow repeated numbers through a traverse and keep an unresolved exit as a source hold."""
    nodes, starts = net[:2]
    markers = starts[label]
    radius = nodes[start][2]
    options = [([start], [], set(), [], [])]
    longest = []
    for grade in grades:
        allowed = {m.group().casefold() for m in GRADE.finditer(grade)}
        following = []
        for stops, parts, seen, lettering, sideways in options:
            before = stops[-1]
            if before not in cache:
                cache[before] = segment_options(net,before,frame[1],traverses=True)
            for after, line in cache[before]:
                if after in stops:
                    continue
                passed = {i for i in markers if i!=start and
                          np.linalg.norm(line-nodes[i][:2],axis=1).min() <= .9*nodes[i][2]}
                near = sorted((float(np.linalg.norm(line-p,axis=1).min()),word) for p,word in words)
                word = near[0][1] if near and near[0][0] <= max(13,2.1*radius) else None
                dx,dy = line[-1]-line[0]
                lateral = abs(dx)>=4*radius and abs(dy)<=.55*abs(dx)
                if lateral and not (passed or word in allowed):
                    continue
                following.append(([*stops,after],[*parts,line],seen|passed,
                                  [*lettering,(word,word in allowed)],[*sideways,lateral]))
                if len(following)>96:
                    return None
        if not following:
            break
        options = following
        identified = [o for o in options if any(o[4]) and o[2]]
        if identified:
            longest = identified
    if not longest:
        return None
    rank = lambda o: (len(o[2]), sum(hit for _,hit in o[3]))
    best = max(map(rank,longest))
    candidates = [o for o in longest if rank(o)==best]
    stops,parts,seen,words_on_line,lateral = candidates[0]
    # A fork beyond the last number needs its own corroboration. Record only
    # the common, identified prefix if the source cannot assign the exit.
    length = next((i for i in range(len(parts)) if any(o[0][i+1]!=stops[i+1] for o in candidates)),len(parts))
    while length and not any(np.linalg.norm(parts[length-1]-nodes[i][:2],axis=1).min()<=.9*nodes[i][2]
                             for i in seen) and not all(hit for _,hit in words_on_line[:length]):
        length -= 1
    if not length or not any(lateral[:length]):
        return None
    segments = [simplified(part,frame) for part in parts[:length]]
    return {"pitchSegments":segments, "gradeWitnesses":[word for word,_ in words_on_line[:length]],
            "sequenceComplete":length==len(grades) and len(candidates)==1 and all(hit for _,hit in words_on_line),
            "traversePitches":[i for i,v in enumerate(lateral[:length],1) if v]}


def simplified(line, frame):
    return (cv2.approxPolyDP(line.astype(np.float32),.85,False).reshape(-1,2)/frame).round(7).tolist()


def pitch_lines(rgb, reading, legend):
    sequences={v["label"]:p for v in legend if (p:=pitch_grades(v["grade"]))}
    if not sequences:
        return []
    oh,ow=rgb.shape[:2];w=min(1560,ow);h=round(oh*w/ow)
    small=cv2.resize(rgb,(w,h),interpolation=cv2.INTER_AREA)
    words=[(np.array([(a+c)*w/2,(b+d)*h/2]),v["text"].strip().lower())
           for v in reading.get("printing",[]) if v.get("recognized")
           for a,b,c,d in [v["box"]]]
    results=[]
    for colour in sorted({m["colour"] for m in reading["marks"] if m.get("label") in sequences}):
        marks=[(round(m["x"]*w),round(m["y"]*h),max(2,round(m["radiusPixels"]*w/ow)),m.get("label"))
               for m in reading["marks"] if m["colour"]==colour and verified_number(m)]
        if not marks or not (net:=ink_graph(small,colour,marks)):
            continue
        nodes,starts,*_=net;cache={}
        pending = []
        for lab,parts in sequences.items():
            if lab not in starts:
                continue
            start=max(starts[lab],key=lambda j:nodes[j][1])
            options=[(start,[],0,[])]
            for part in parts:
                steps=[]
                allowed={m.group(0).lower() for m in GRADE.finditer(part)}
                for node,segments,score,witnesses in options:
                    if node not in cache:
                        cache[node]=segment_options(net,node,h)
                    branches=cache[node]
                    for target,line in branches:
                        near=[(float(np.min(np.linalg.norm(line[::3]-p,axis=1))),word) for p,word in words]
                        hits=[(d,word) for d,word in near if word in allowed and d<max(13,nodes[start][2]*2.5)]
                        other=[d for d,word in near if word not in allowed and d<max(10,nodes[start][2]*1.55)]
                        credit=bool(hits) and (not other or min(hits)[0] < min(other))
                        steps.append((target,[*segments,line],score+int(credit),[*witnesses,min(hits)[1] if credit else None]))
                options=steps if len(steps)<=96 else []
            if not options:
                if len(starts[lab])>1:
                    pending.append(lab)
                continue
            best=max(v[2] for v in options);chosen=[v for v in options if v[2]==best]
            if len(chosen)!=1:
                if len(starts[lab])>1:
                    pending.append(lab)
                continue
            _,parts_ink,_,witness=chosen[0];frame=np.array([w,h])
            segments=[simplified(v,frame) for v in parts_ink]
            points=segments[0]+[p for segment in segments[1:] for p in segment[1:]]
            results.append({"label":lab,"colour":colour,"points":points,"recipe":RECIPE,
                            "sourceAnchors":[points[0]],"pitchSegments":segments,"printedPitchGrades":parts,
                            "gradeWitnesses":witness,"originalSha256":reading["originalSha256"]})
        if pending and (enhanced:=ink_graph(small,colour,marks,printing=reading.get("printing",()))):
            cache = {}
            frame = np.array([w,h])
            for lab in pending:
                start = max(enhanced[1][lab],key=lambda i:enhanced[0][i][1])
                observed = marked_traverse(enhanced,cache,start,lab,sequences[lab],words,frame)
                if not observed:
                    continue
                segments = observed["pitchSegments"]
                points = segments[0]+[p for segment in segments[1:] for p in segment[1:]]
                if observed["sequenceComplete"]:
                    results.append({**observed,"label":lab,"colour":colour,"points":points,
                                    "recipe":"repeated-number-traverse-v1","sourceAnchors":[points[0]],
                                    "printedPitchGrades":sequences[lab],"originalSha256":reading["originalSha256"]})
                else:
                    reading["held"].append({"label":lab,"colour":colour,"code":"unresolved_traverse_continuation",
                                      "point":points[-1],"originalSha256":reading["originalSha256"],**observed})
    return results
