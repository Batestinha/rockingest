"""Resolve photographed rock faces from the publisher's placements, route relations and actual rock pixels."""
import re
from collections import defaultdict

import cv2
import numpy as np

from numbered_web_photo import verified_number
from rockingest_engine.web_sector_reading import caption_rows, described_rocks, normalized, place_name
from website_rock_faces import ink_on_one_surface, surface_samples, titled_place


def route_positions(reading):
    marks=defaultdict(list)
    for m in reading["marks"]:
        if verified_number(m):
            marks[m["label"]].append(m)
    return {n:ms[0] for n,ms in marks.items() if len(ms)==1}


def matching_rock_pixels(image,reading):
    h,w=image.shape[:2]
    frame=cv2.resize(image,(min(900,w),round(h*min(900,w)/w)),interpolation=cv2.INTER_AREA)
    h,w=frame.shape[:2]
    points=[p for l in reading["lines"] for p in l["points"]]
    points.extend([m["x"],m["y"]] for m in reading["marks"] if verified_number(m))
    if len(points)<3:
        return None
    hull=cv2.convexHull(np.rint(np.asarray(points)*[w,h]).astype(np.int32))
    mask=np.zeros((h,w),np.uint8)
    cv2.fillConvexPoly(mask,hull,255)
    # Use only landmarks on the illustrated face, excluding coloured printing.
    mask[np.ptp(frame,axis=2)>90]=0
    scale=w/image.shape[1]
    for m in reading["marks"]:
        cv2.circle(mask,(round(m["x"]*w),round(m["y"]*h)),max(3,round(1.3*m["radiusPixels"]*scale)),0,-1)
    for line in reading["lines"]:
        cv2.polylines(mask,[np.rint(np.asarray(line["points"])*[w,h]).astype(np.int32)],False,0,max(3,round(w*.009)))
    for word in reading.get("printing",[]):
        x,y,X,Y=np.rint(np.array(word["box"])*[w,h,w,h]).astype(int)
        mask[max(0,y-3):Y+4,max(0,x-3):X+4]=0
    key,desc=cv2.SIFT_create(2200).detectAndCompute(cv2.cvtColor(frame,cv2.COLOR_RGB2GRAY),mask)
    return (key,desc,hull) if desc is not None and len(key)>=14 and cv2.contourArea(hull)>40 else None


def face_overlap(a,b):
    if not a or not b:
        return None
    ka,da,ha=a; kb,db,hb=b
    matches=cv2.BFMatcher().knnMatch(da,db,k=2)
    pairs=[p for p,q in matches if p.distance<.72*q.distance]
    if len(pairs)<14:
        return None
    src=np.float32([ka[p.queryIdx].pt for p in pairs]); dst=np.float32([kb[p.trainIdx].pt for p in pairs])
    matrix,mask=cv2.findHomography(src,dst,cv2.RANSAC,2.5)
    if matrix is None or mask is None:
        return None
    good=mask.ravel()!=0
    if sum(good)<14 or sum(good)<.45*len(pairs):
        return None
    coverage=[cv2.contourArea(cv2.convexHull(pts[good]))/cv2.contourArea(hull) for pts,hull in ((src,ha),(dst,hb))]
    if min(coverage)<.18:
        return None
    return dict(inliers=int(sum(good)),coveredFractions=[round(v,3) for v in coverage])


def neighbouring_slab(group, overview, known, bindings, catalogue):
    """A right and left route on one slab, pictured apart from another explicitly described wall."""
    r=overview["reading"]
    labels=route_positions(r)
    known_set=set(known.get("routes",[]))
    if len(known_set)<2 or not known_set<labels.keys():
        return None
    others=labels.keys()-known_set
    if len(others)!=3:
        return None
    rows={}
    for n in labels:
        readings=bindings.get((group,n),[])
        if len(readings)!=1:
            return None
        rows[n]=readings[0]
    if len({v["originalSha256"] for v in rows.values()})!=1:
        return None
    divider=[v for n,v in rows.items() if n in known_set and
             re.search(r"\bsepara\b.*\bparede\b.*\b(?:parede|vias)\b",normalized(v["description"]))]
    if not divider:
        return None
    features=[]
    for n in others:
        desc=normalized(rows[n]["description"])
        if "placa" not in desc:
            return None
        features.append((n,desc))
    left=[(n,t) for n,t in features if "a esquerda da " in t];right=[(n,t) for n,t in features if "a direita da via anterior" in t]
    if len(left)!=1 or len(right)!=1:
        return None
    ln,_=left[0];rn,_=right[0]
    center=others-{ln,rn}
    if len(center)!=1:
        return None
    cn,=center
    center_name="".join(normalized(rows[cn]["name"]).split())
    named=re.split(r"[aà]\s+esquerda\s+da\s+",rows[ln]["description"],flags=re.I)
    if (len(named)!=2 or "".join(normalized(re.split(r"[.;,!?]",named[1],maxsplit=1)[0]).split())!=center_name or
            int(rows[cn]["number"])+1!=int(rows[rn]["number"]) or not labels[ln]["x"]<labels[cn]["x"]<labels[rn]["x"]):
        return None
    frame=np.array(r["pixels"])
    xy=lambda n:np.array([labels[n]["x"],labels[n]["y"]])*frame
    spread=max(np.linalg.norm(xy(a)-xy(b)) for ns in (others,known_set) for a in ns for b in ns)
    separation=min(np.linalg.norm(xy(a)-xy(b)) for a in known_set for b in others)
    radius=max(m["radiusPixels"] for m in labels.values())
    if separation<max(8*radius,3*spread) or not any(l["label"] in others for l in r["lines"]):
        return None
    routes=sorted(others,key=int)
    return dict(name=None,kind="cliff",subsection=group,routes=routes,slot=r["slot"],slug=overview["gallery"]["slug"],
                originalSha256=r["originalSha256"],sourceKey=["photographed slab",sorted(rows[n]["sourceRowId"] for n in routes)],
                knownRoutes=sorted(known_set),knownOriginalSha256=known["originalSha256"],sheet=rows[cn]["originalSha256"],
                descriptionRows=[rows[n] for n in routes],divider=divider[0],sourceRouteNames={n:catalogue[n]["name"] for n in routes},
                whereabouts=group+" — "+rows[ln]["name"]+", "+rows[cn]["name"]+", "+rows[rn]["name"],
                markerSeparationRadii=round(separation/radius,1))


def observed_rocks(docs, entries, plates, bindings, named, faces, original_rgb):
    editions=[{b["galleryItem"]["index"]+1:b for b in d["blocks"] if b.get("galleryItem")} for d in docs]
    urls={d["url"] for d in docs}
    if len(docs)!=2 or {d["language"] for d in docs}!={"pt","en"}:
        return [],[]
    described=described_rocks(next(d for d in docs if d["language"]=="pt")["blocks"])
    catalog=defaultdict(dict)
    for e in entries:
        if e.get("table") and {t["citation"]["sourceUrl"] for t in e["table"]}==urls:
            catalog[e["place"]][e["label"]]=e
    observations=[]; resolved=[]
    for slot,p in plates.items():
        g=p["gallery"];r=p["reading"]
        if not r.get("lines") or any(slot not in pages or any(pages[slot]["galleryItem"][k]!=g[k] for k in ("slug","title","caption")) for pages in editions):
            continue
        scope=[group for group in catalog if titled_place(g["title"],group)]
        if len(scope)!=1:
            continue
        group,=scope
        labels=route_positions(r)
        roster={v["label"] for v in caption_rows(g["caption"])}
        if not roster or roster!=labels.keys() or not roster<=catalog[group].keys():
            continue
        blocks={d["url"]:pages[slot]["key"] for d,pages in zip(docs,editions)}
        if group in faces and set(faces[group].get("routes",[]))<roster:
            proof=neighbouring_slab(group,p,faces[group],bindings,catalog[group])
            if proof and all({v["slot"] for v in catalog[group][n]["legends"]}=={slot} and
                             all(t["fields"]["Type"].casefold()=="single" for t in catalog[group][n]["table"])
                             for n in proof["routes"]):
                resolved.append(dict(**proof,editions=blocks))
        if (described.get(place_name(group),{}).get("kind")!="boulder" or len(roster)<2 or
                any(slot==b["slot"] for b in named) or not re.search(r"\b(?:aresta|arete|edge)\b",normalized(g["title"])) or
                {l["label"] for l in r["lines"]}!=roster or
                any({v["slot"] for v in catalog[group][n]["legends"]}!={slot} for n in roster)):
            continue
        img=original_rgb(slot)
        if not ink_on_one_surface(img,surface_samples(r["pixels"],r["lines"])):
            continue
        source=matching_rock_pixels(img,r)
        compared=[];matches=[]
        for peer,plate in plates.items():
            title=plate["gallery"]["title"]
            if peer==slot or not titled_place(title,group):
                continue
            names=[b["name"] for b in named if b["slot"]==peer and b["subsection"]==group]
            if not names and re.search(r"\b(?:centro|lado esquerdo|lado direito|centre|left side|right side)$",normalized(title)):
                names=[group]
            if len(names)!=1:
                continue
            overlap=face_overlap(source,matching_rock_pixels(original_rgb(peer),plate["reading"]))
            compared.append(dict(slot=peer,name=names[0],originalSha256=plate["reading"]["originalSha256"],overlap=overlap))
            if overlap:
                matches.append(names[0])
        item=dict(slot=slot,subsection=group,routes=sorted(roster),originalSha256=r["originalSha256"],
                  editions=blocks,samePhotographedFace=True,comparisons=compared)
        if len(set(matches))==1:
            resolved.append(dict(**item,reuseName=matches[0]))
        else:
            item["hold"]="photographed_together_existing_rock_identity_unresolved"
        observations.append(item)
    return resolved,observations
