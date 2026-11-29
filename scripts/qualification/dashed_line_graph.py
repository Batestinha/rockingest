"""Follow printed dashes across shared ink without turning onto the crossing route."""
import cv2
import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import dijkstra


def unlabelled_ink(rgb, labels):
    mask = cv2.inRange(cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV), (20, 111, 165), (38, 255, 255))
    for label in labels:
        x, y, end, bottom = (label[k] for k in ("x", "y", "right", "bottom"))
        if label["number"].endswith("'"):
            end += round((bottom-y)*.43)
        mask[max(0,y-1):bottom+1, max(0,x-1):end+1] = 0
    return mask


def segments(mask, em):
    _, cc, stats, _ = cv2.connectedComponentsWithStats(mask)
    simple, crossings = [], []
    for i, (x,y,w,h,area) in enumerate(stats[1:], 1):
        if area < max(7, em*em*.024) or max(w,h) < em*.23:
            continue
        ys, xs = np.nonzero(cc[y:y+h, x:x+w] == i)
        points = np.column_stack((xs+x, ys+y)).astype(float)
        centre = points.mean(axis=0)
        vals, axes = np.linalg.eigh(np.cov(points.T))
        axis = axes[:, -1]
        offset = (points-centre) @ axis
        length = offset.max()-offset.min()
        # A regular dash has two unambiguous ends. Intersections often have a
        # strong principal axis too, but exceed the printed dash length or width.
        if length > em*1.52 or (length > em*.57 and (vals[1]<vals[0]*3.8 or vals[0]**.5>em*.14)):
            crossings.append(points)
        elif length >= em*.21:
            simple.extend([centre+offset.min()*axis, centre+offset.max()*axis])
    return np.asarray(simple), crossings


def connect(ends, crossings, em):
    direction = ends - ends[np.arange(len(ends)) ^ 1]
    direction /= np.maximum(.01, np.linalg.norm(direction,axis=1))[:,None]
    branches = np.concatenate(crossings) if crossings else np.empty((0,2))
    candidates = []
    for i, p in enumerate(ends):
        delta = ends[i+1:] - p
        lengths = np.linalg.norm(delta, axis=1)
        for idx in np.flatnonzero((lengths>0) & (lengths<=em*3.5)):
            j = i+1+int(idx)
            if j == (i ^ 1):
                continue
            gap = lengths[idx]
            unit = delta[idx]/gap
            left, right = unit@direction[i], -unit@direction[j]
            if min(left,right) < .18 or -direction[i]@direction[j] < .10:
                continue
            distance_cost = gap/em
            if gap > em*1.05:
                # Skip a merged dash only when actual crossing ink occupies the bridge.
                pos = (branches-p)@unit
                across = np.abs((branches[:,0]-p[0])*unit[1]-(branches[:,1]-p[1])*unit[0])
                covered = pos[(pos>0)&(pos<gap)&(across<em*.24)]
                if len(covered)<em*.35 or covered.max()-covered.min()<min(gap*.18,em*.43):
                    continue
                # This span contains a source dash and two normal printing gaps.
                # Compare its mean blank gap to that of a neighbouring pair.
                distance_cost = (gap - (covered.max()-covered.min()))/(2*em)
            cost = distance_cost + (2-left-right)*1.8 + (1+direction[i]@direction[j])*2.2
            candidates.append((cost,i,j))
    joins = {}
    for _, i, j in sorted(candidates):
        if i not in joins and j not in joins:
            joins[i], joins[j] = j, i
    return direction, joins


def terminal(point, outward, crossings, em):
    """A line may terminate on a branch of a dash that also belongs to another route."""
    choices = []
    for pixels in crossings:
        delta = pixels-point
        forward = delta@outward
        lateral = np.abs(delta[:,0]*outward[1]-delta[:,1]*outward[0])
        if np.linalg.norm(delta,axis=1).min()>em*1.06:
            continue
        within = (forward>0)&(forward<em*2.5)&(lateral < em*.30 + forward*.30)
        if within.any():
            # Stop at the centre of the far tip, keeping the centreline inside this fork.
            extent = forward[within].max()
            edge = pixels[within & (forward >= extent-1.5)].mean(axis=0)
            choices.append((extent, edge))
    return max(choices,key=lambda x:x[0])[1] if choices else None


def refine_ends(rgb,labels,routes,em):
    """Thinning can stop inside an end dash. Restore its photographed tip."""
    mask=unlabelled_ink(rgb,labels)
    _,cc,stats,_=cv2.connectedComponentsWithStats(mask)
    for route in routes:
        points=np.array(route["points"],dtype=float)
        for i,other in ((0,1),(-1,-2)):
            point=points[i]
            v=point-points[other]
            length=np.linalg.norm(v)
            if length<1:
                continue
            v/=length
            x,y=np.rint(point).astype(int)
            radius=round(em*.35)
            y0,x0=max(0,y-radius),max(0,x-radius)
            ys,xs=np.nonzero(mask[y0:y+radius+1,x0:x+radius+1])
            if not len(xs):
                continue
            nearest=np.argmin((xs+x0-x)**2+(ys+y0-y)**2)
            group=cc[ys[nearest]+y0,xs[nearest]+x0]
            left,top,w,h,area=stats[group]
            if area<em*.5 or max(w,h)>em*1.55:
                continue
            ys,xs=np.nonzero(cc[top:top+h,left:left+w]==group)
            pixels=np.column_stack((xs+left,ys+top))
            offset=pixels-point
            forward=offset@v
            across=abs(offset[:,0]*v[1]-offset[:,1]*v[0])
            if across.max()>em*.44 or not em*.05<forward.max()<em*1.24:
                continue
            tip=pixels[forward>=forward.max()-1.4].mean(axis=0)
            points[i]=tip
        route["points"]=points.tolist()
    return routes


def route_graph(rgb, labels):
    if not labels:
        return []
    em = float(np.median([g["bottom"]-g["y"] for g in labels]))
    ends, crossings = segments(unlabelled_ink(rgb,labels),em)
    if not len(ends):
        return []
    direction, joins = connect(ends,crossings,em)
    free = [i for i in range(len(ends)) if i not in joins]
    results = []
    for g in labels:
        label = np.array([(g["x"]+g["right"])/2,(g["y"]+g["bottom"])/2])
        if not free:
            continue
        i = min(free,key=lambda k:np.linalg.norm(ends[k]-label))
        if np.linalg.norm(ends[i]-label)>em*2.4:
            continue
        points, seen = [], set()
        while i//2 not in seen:
            seen.add(i//2)
            points.extend([ends[i],ends[i^1]])
            tip = i^1
            if tip not in joins:
                extra = terminal(ends[tip],direction[tip],crossings,em)
                if extra is not None:
                    points.append(extra)
                break
            i = joins[tip]
        if len(seen)<2:
            continue
        poly = cv2.approxPolyDP(np.asarray(points,np.float32),.9,False).reshape(-1,2)
        results.append(dict(number=g["number"], glyphScore=g["score"],label=label.tolist(),points=poly.tolist()))
    return results


def centreline(mask):
    """Zhang-Suen thinning preserves forks and four-way intersections."""
    pixels=np.pad((mask!=0).astype(np.uint8),1)
    middle=pixels[1:-1,1:-1]
    adjacent=[pixels[:-2,1:-1],pixels[:-2,2:],pixels[1:-1,2:],pixels[2:,2:],
              pixels[2:,1:-1],pixels[2:,:-2],pixels[1:-1,:-2],pixels[:-2,:-2]]
    for _ in range(64):
        removed=0
        for first,second in (((0,2,4),(2,4,6)),((0,2,6),(0,4,6))):
            total=sum(adjacent)
            transitions=sum((a==0)&(b!=0) for a,b in zip(adjacent,adjacent[1:]+adjacent[:1]))
            def occupied(triplet):
                a,b,c=triplet
                return adjacent[a]*adjacent[b]*adjacent[c]
            split=occupied(first) | occupied(second)
            erase=(middle!=0)&(total>=2)&(total<=6)&(transitions==1)&(split==0)
            removed+=erase.sum()
            middle[erase]=0
        if not removed:
            break
    return middle


def ink_graph(rgb,labels,em,gap_radius):
    mask=unlabelled_ink(rgb,labels)
    _,islands,stats,_=cv2.connectedComponentsWithStats(mask)
    red,green,blue=rgb.transpose(2,0,1)
    core=(mask!=0)&(red>205)&(green>200)&(blue<98)
    use=np.bincount(islands[core],minlength=len(stats))>0
    use &= (stats[:,4]>=max(8,em*em*.025)) & (np.maximum(stats[:,2],stats[:,3])>=em*.22)
    radius=max(2,round(em*gap_radius))
    disk=cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(radius*2+1,radius*2+1))
    skel=centreline(cv2.dilate(use[islands].astype(np.uint8),disk))
    ys,xs=np.nonzero(skel)
    if len(xs)<4 or len(xs)>16000:
        return None
    height,width=skel.shape
    index=np.full(skel.shape,-1,np.int32)
    index[ys,xs]=np.arange(len(xs))
    edges=[]
    for dx,dy in ((1,0),(0,1),(1,1),(-1,1)):
        x,y=xs+dx,ys+dy
        ok=(x>=0)&(x<width)&(y<height)
        p=np.flatnonzero(ok)
        connected=skel[y[p],x[p]]!=0
        if dx and dy:
            connected &= (skel[ys[p],x[p]]==0)&(skel[y[p],xs[p]]==0)
        p=p[connected]
        edges.append((p,index[y[p],x[p]],np.full(len(p),np.hypot(dx,dy))))
    u,v,cost=(np.concatenate(part) for part in zip(*edges))
    graph=coo_matrix((np.r_[cost,cost],(np.r_[u,v],np.r_[v,u])),shape=(len(xs),len(xs))).tocsr()
    tips=np.flatnonzero(graph.getnnz(axis=1)==1)
    if not 2<=len(tips)<=48:
        return None
    points=np.column_stack((xs,ys))
    return mask,points,graph,tips


def entire_branches(rgb, labels, em, gap_radius=.35):
    """Trace between real free ends. Several numbered lines can share a stem."""
    opened=ink_graph(rgb,labels,em,gap_radius)
    if opened is None:
        return [],[]
    _,points,graph,tips=opened
    nodes=tips
    paths=[]
    distances,previous=dijkstra(graph,indices=nodes,return_predecessors=True)
    for i,start in enumerate(nodes):
        for end in nodes[:i]:
            length=distances[i,end]
            if not np.isfinite(length) or length<em*2:
                continue
            k=end; chain=[end]
            while k!=start:
                k=previous[i,k]
                chain.append(k)
            coords=points[chain]
            if coords[0,1]<coords[-1,1]:
                coords=coords[::-1]
            # Two neighbouring starting holds can lead up to a junction. The
            # path from one starting hold back down to the other is no exit.
            if (coords[:,1].min()<min(coords[0,1],coords[-1,1])-em*1.6 or
                    coords[:,1].max()>max(coords[0,1],coords[-1,1])+em*1.6):
                continue
            poly=cv2.approxPolyDP(coords.astype(np.float32),1.5,False).reshape(-1,2)
            paths.append((coords,poly.tolist()))
    results=[]
    for g in labels:
        marker=np.array([(g["x"]+g["right"])/2,(g["y"]+g["bottom"])/2])
        for coords,poly in paths:
            near=np.linalg.norm(coords-marker,axis=1)
            if near.min()>em*1.9:
                continue
            results.append(dict(number=g["number"],glyphScore=g["score"],label=marker.tolist(),points=poly))
    return results,points[tips]
