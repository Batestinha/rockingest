"""Source-bound paths on photos with repeated numbered discs and solid ink."""
from collections import defaultdict
from itertools import combinations
import math
import re
from uuid import NAMESPACE_URL, uuid5

import cv2
import numpy as np

from .evidence import MAX_FEATURES, MAX_POINTS, validate_bbox
from .topo_extraction import _skeleton_graph, simplify_path, skeletonize


RECIPE = "numbered-solid-photo-v1"
MAX_EDGES = 512
MAX_SEARCH = 4096
GRAPH_LIMITS = {"numbered_photo_graph_limit", "Stroke skeleton exceeds bounded graph size",
                "Stroke thinning did not converge within its iteration bound"}


def disc_ink(rgb, discs):
    """Sample the actual printed colour inside each labelled disc."""
    hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
    samples = []
    for (x, y), r, _ in discs:
        patch = hsv[max(0,y-r//2):y+r//2+1, max(0,x-r//2):x+r//2+1]
        ink = patch[(patch[:,:,1] > 150) & (patch[:,:,2] >= 65)]
        if len(ink):
            samples.append(ink)
    if not samples:
        return np.zeros(rgb.shape[:2], np.uint8)
    values = np.concatenate(samples)
    hue = int(np.bincount(values[:,0], minlength=180).argmax())
    difference = np.abs(hsv[:,:,0].astype(np.int16) - hue)
    mask = ((np.minimum(difference, 180-difference) <= 6) &
            (hsv[:,:,1] >= max(125, np.percentile(values[:,1], 10)-50)) &
            (hsv[:,:,2] >= max(50, np.percentile(values[:,2], 10)-75))).astype(np.uint8)
    # A grade printed over a stroke interrupts its colour. Reconnect only
    # collinear supported ink inside the narrow footprint of white lettering.
    radius = int(np.median([r for _,r,_ in discs]))
    width = max(3, min(13, 2*(radius//3)+1))
    white = ((rgb.min(axis=2) >= 201) & (np.ptp(rgb,axis=2) < 45)).astype(np.uint8)
    white = cv2.dilate(white, np.ones((3,3), np.uint8))
    original = mask.copy()
    for angle in range(0,180,15):
        kernel = np.zeros((width,width), np.uint8)
        mid = width//2
        dx,dy = (round(mid*f(math.radians(angle))) for f in (math.cos,math.sin))
        cv2.line(kernel,(mid-dx,mid-dy),(mid+dx,mid+dy),1)
        mask |= cv2.morphologyEx(original, cv2.MORPH_CLOSE, kernel) & white
    for center,r,_ in discs:
        x,y = center
        yy,xx = np.ogrid[-r:r+1,-r:r+1]
        disk = xx*xx+yy*yy <= (.88*r)**2
        if mask[y-r:y+r+1,x-r:x+r+1][disk].mean() >= .58:
            cv2.circle(mask, center, r, 1, -1)
    return mask


def stroke_network(mask, discs):
    """Contract junction pixels, while preserving every long fork and cycle."""
    pixels = _skeleton_graph(skeletonize(np.pad(mask,1))[1:-1,1:-1])
    if not pixels:
        return {}, {}, {}
    vertices = np.asarray(list(pixels))
    special = {p for p, neighbors in pixels.items() if len(neighbors) != 2}
    anchors = {}
    for center,r,mark in discs:
        distances = np.sum((vertices-center)**2,axis=1)
        index = int(np.argmin(distances))
        if distances[index] <= r*r:
            point = tuple(vertices[index].tolist())
            nearby = [p for p in special if len(pixels[p]) == 1 and math.dist(p,center) <= r]
            if len(nearby) == 1:
                point = nearby[0]
            anchors[mark["index"]] = point
            special.add(point)
    # Thick crossings can thin into two very close three-way vertices.
    # Cluster along the actual skeleton and keep separate parallel strokes.
    joints = [p for p in special if len(pixels[p]) > 2]
    span = min(6, max(2, round(np.median([r for _,r,_ in discs])*.28)))
    cloud = set(joints)
    front = set(joints)
    for _ in range(span):
        front = {v for p in front for v in pixels[p]} - cloud
        cloud.update(front)
    nodes = {p:p for p in special if p not in cloud}
    while cloud:
        pending = [cloud.pop()]
        cluster = set(pending)
        while pending:
            for p in pixels[pending.pop()]:
                if p in cloud:
                    cloud.remove(p)
                    cluster.add(p)
                    pending.append(p)
        middle = np.mean(list(cluster),axis=0)
        key = min(cluster,key=lambda p: (math.dist(p,middle),p))
        nodes.update(dict.fromkeys(cluster,key))
    edges = {}
    neighbors = defaultdict(list)
    seen = set()
    for point,node in sorted(nodes.items()):
        for other in pixels[point]:
            if nodes.get(other) == node or (point,other) in seen:
                continue
            path = [point,other]
            while path[-1] not in nodes:
                a,b = path[-2:]
                path.append(next(p for p in pixels[b] if p != a))
            seen.update(((point,other),(path[-1],path[-2])))
            last = nodes[path[-1]]
            if node == last and len(path) <= 2*span+3:
                continue
            if len(edges) >= MAX_EDGES:
                raise ValueError("numbered_photo_graph_limit")
            key = len(edges)
            edges[key] = [node,*path,last]
            neighbors[node].append(key)
            neighbors[last].append(key)
    return edges, neighbors, {index:nodes[p] for index,p in anchors.items()}


def outward(edge, node):
    return edge if edge[0] == node else edge[::-1]


def exits(edges, neighbors, node, previous):
    choices = [k for k in neighbors.get(node,()) if k != previous]
    if previous is None or len(choices) != 3:
        return choices
    # At a four-way crossing only an unambiguous opposing pair continues.
    def tangent(key):
        path = outward(edges[key], node)
        p = next((p for p in path if math.dist(p,node) >= 12),path[-1])
        v = np.subtract(p,node)
        return v/max(np.linalg.norm(v),1.)
    pairs = []
    for a,b in combinations([previous,*choices],2):
        if np.dot(tangent(a),tangent(b)) < -.82:
            pairs.append((a,b))
    if len(pairs) == 2 and len({k for pair in pairs for k in pair}) == 4:
        return [k for k in choices if (previous,k) in pairs or (k,previous) in pairs]
    return []


def between(edges, neighbors, start, end):
    paths = []
    work = [(start, [], {start})]
    examined = 0
    while work:
        node, path, visited = work.pop()
        examined += 1
        if examined > MAX_SEARCH:
            return []
        if node == end:
            paths.append(path)
            if len(paths) > 1:
                break
            continue
        for key in exits(edges, neighbors, node, path[-1] if path else None):
            other = outward(edges[key],node)[-1]
            if other not in visited:
                work.append((other,[*path,key],visited | {other}))
    return paths


def extension(edges, neighbors, start, previous, numbered, label):
    node = start
    path = []
    seen = {previous}
    while True:
        choices = exits(edges,neighbors,node,previous)
        if len(neighbors.get(node,())) == 1:
            if numbered.get(node,set()) - {label}:
                return path,node,"different_number_at_terminal"
            return path,node,None
        if len(choices) != 1 or choices[0] in seen:
            return path,node,"ambiguous_junction"
        previous, = choices
        seen.add(previous)
        path.append(previous)
        node = outward(edges[previous],node)[-1]


def resolved_path(edges, neighbors, numbered, nodes, label):
    if len(nodes) == 2:
        start,end = sorted(nodes,key=lambda p:(-p[1],p[0]))
        paths = between(edges,neighbors,start,end)
        if len(paths) != 1 or not paths[0]:
            return None,start,"numbered_span_disconnected_or_ambiguous"
        inner = paths[0]
        before,low,issue = extension(edges,neighbors,start,inner[0],numbered,label)
        if issue:
            return None,low,issue
        after,high,issue = extension(edges,neighbors,end,inner[-1],numbered,label)
        if issue:
            return None,high,issue
        keys = [*reversed(before),*inner,*after]
    elif len(nodes) == 1:
        start, = nodes
        directions = neighbors.get(start,[])
        if len(directions) not in (1,2):
            return None,start,"ambiguous_numbered_marker"
        tails = []
        for key in directions:
            first = outward(edges[key],start)[-1]
            rest,tip,issue = extension(edges,neighbors,first,key,numbered,label)
            if issue:
                return None,tip,issue
            tails.append(([key,*rest],tip))
        if len(tails)==1:
            tails.append(([],start))
        (a,low),(b,high) = sorted(tails,key=lambda part:-part[1][1])
        keys = [*reversed(a),*b]
    else:
        return None,nodes[0],"ambiguous_numbered_marker"
    if len(set(keys)) != len(keys) or high[1] >= low[1]:
        return None,low,"undetermined_direction"
    points = [low]
    for key in keys:
        points.extend(outward(edges[key],points[-1])[1:])
    return simplify_path(points,epsilon_pixels=.85),None,None


def shared_finish_paths(rgb, component, discs):
    """Prove a single upper tip shared by uniquely numbered lower limbs of one ink tree."""
    labels = [m["text"] for _,_,m in discs]
    if len(labels)<2 or len(set(labels))!=len(labels) or not all(m.get("verified") for _,_,m in discs):
        return {}
    # Keep the saturated core of the sampled pigment. Antialiased edges and white
    # type can otherwise join two nearby limbs before the actual shared finish.
    channel = {"red":0,"green":1,"blue":2}[discs[0][2]["colour"]]
    colour = rgb.astype(np.int16)
    dominance = colour[:,:,channel]-np.max(np.delete(colour,channel,axis=2),axis=2)
    samples = []
    for (x,y),radius,_ in discs:
        patch = dominance[max(0,y-radius):y+radius+1,max(0,x-radius):x+radius+1]
        ink = patch[patch>80]
        if len(ink)<radius**2:
            return {}
        samples.append(ink.mean())
    mask = (component & (dominance>max(65,.63*np.median(samples)))).astype(np.uint8)
    for center,radius,_ in discs:
        cv2.circle(mask,center,radius,1,-1)
    mask &= component.astype(np.uint8)
    _,ids = cv2.connectedComponents(mask)
    parts = {ids[y,x] for (x,y),_,_ in discs}
    if len(parts)!=1 or 0 in parts:
        return {}
    core = ids==parts.pop()
    distance = cv2.distanceTransform((~core).astype(np.uint8),cv2.DIST_L2,3)
    if distance[component].max()>max(3,.55*np.median([r for _,r,_ in discs])):
        return {}
    try:
        edges,neighbors,anchors = stroke_network(core,discs)
    except ValueError as exc:
        if str(exc) not in GRAPH_LIMITS:
            raise
        return {}
    if len(anchors)!=len(discs) or len(edges)!=len(neighbors)-1:
        return {}
    numbers = {anchors[m["index"]]:m["text"] for _,_,m in discs}
    leaves = {node for node,arms in neighbors.items() if len(arms)==1}
    tops = [p for p in leaves if all(p[1]<mark[1] for mark in numbers)]
    if len(leaves)!=len(numbers)+1 or len(numbers)!=len(discs) or len(tops)!=1:
        return {}
    top, = tops
    parent = {top:None}
    pending = [top]
    while pending:
        node = pending.pop()
        for key in neighbors[node]:
            other = outward(edges[key],node)[-1]
            if other not in parent:
                parent[other] = key
                pending.append(other)
    if len(parent)!=len(neighbors):
        return {}
    paths = {}
    for foot in sorted(leaves-{top}):
        points = [foot]
        marks = []
        node = foot
        while node!=top:
            if node in numbers:
                marks.append(node)
            arc = outward(edges[parent[node]],node)
            points.extend(arc[1:])
            node = arc[-1]
        if len(marks)!=1 or foot[1]<=marks[0][1] or numbers[marks[0]] in paths:
            return {}
        paths[numbers[marks[0]]] = simplify_path(points,epsilon_pixels=.85)
    return paths


def numbered_photo(image, digest, labels, citations):
    if len(labels) > MAX_FEATURES:
        raise ValueError("numbered_photo_marker_limit")
    scale = min(1.,1400/max(image.size))
    w,h = (max(1,round(v*scale)) for v in image.size)
    rgb = np.asarray(image.convert("RGB").resize((w,h)))
    discs = defaultdict(list)
    for index,label in enumerate(labels):
        box = validate_bbox(label["boundingBox"])
        center = (round((box["x"]+box["width"]/2)*w), round((box["y"]+box["height"]/2)*h))
        radius = round(min(box["width"]*w,box["height"]*h)/2)
        if (radius < 3 or radius > 36 or not (radius <= center[0] < w-radius and radius <= center[1] < h-radius)
                or label.get("colour") not in ("blue","red","green")):
            continue
        discs[label["colour"]].append((center,radius,{**label,"index":index}))
    features,issues = [],[]
    for colour,marks in discs.items():
        mask = disc_ink(rgb,marks)
        _,ids,stats,_ = cv2.connectedComponentsWithStats(mask)
        labels_by_component = defaultdict(list)
        occurrences = defaultdict(set)
        for center,r,mark in marks:
            cc = int(ids[center[1],center[0]])
            labels_by_component[cc].append((center,r,mark))
            occurrences[mark["text"]].add(cc)
        for cc,members in labels_by_component.items():
            x,y,width,height,area = map(int,stats[cc])
            xy = lambda point: [round((point[0]+x)/w,7),round((point[1]+y)/h,7)]
            local = [((u-x,v-y),r,m) for (u,v),r,m in members]
            edges,neighbors,anchors = {},{},{}
            shared = None
            limit = None
            if cc and area < .16*w*h:
                crop = ids[y:y+height,x:x+width] == cc
                try:
                    edges,neighbors,anchors = stroke_network(crop,local)
                except ValueError as exc:
                    if str(exc) not in GRAPH_LIMITS:
                        raise
                    limit = str(exc)
            numbered,positions = defaultdict(set),defaultdict(list)
            for center,r,m in local:
                node = anchors.get(m["index"])
                if node is not None:
                    numbered[node].add(m["text"])
                positions[m["text"]].append((node,m,center))
            for label, observed in sorted(positions.items()):
                nodes = [p for p,_,_ in observed if p is not None]
                where = observed[0][2]
                path = None
                if limit:
                    issue = limit
                elif not re.fullmatch(r"\d+(?:\.\d+)?",label) or not all(m.get("verified") for _,m,_ in observed):
                    issue = "unverified_number"
                elif len(occurrences[label]) != 1 or len(set(nodes)) != len(observed) or not nodes:
                    issue = "disconnected_numbered_markers"
                else:
                    path,where,issue = resolved_path(edges,neighbors,numbered,nodes,label)
                    if not path and issue=="ambiguous_junction" and len(local)>1:
                        if shared is None:
                            shared = shared_finish_paths(rgb[y:y+height,x:x+width],crop,local) if all(
                                len(occurrences[m["text"]])==1 for _,_,m in local) else {}
                        if label in shared:
                            path,issue = shared[label],None
                if path and 2 <= len(path) <= MAX_POINTS:
                    pts = [xy(p) for p in path]
                    features.append({"id":str(uuid5(NAMESPACE_URL,f"{digest}:{RECIPE}:{colour}:{label}")),
                        "displayLabel":label,"colour":colour,"polylines":[pts],"citationIds":citations,
                        "sourceAlternatives":[],"sourceAnchors":[xy(p) for _,_,p in observed],
                        "componentConfidences":{},"disposition":"unresolved"})
                else:
                    issues.append({"label":label,"colour":colour,"code":issue or "path_size_limit",
                                   "point":xy(where if where is not None else observed[0][2])})
    return {"schemaVersion":"topo_hypothesis_v1","detectorVersion":RECIPE,"assetSha256":digest,
            "width":image.width,"height":image.height,"features":features,"issues":issues}
