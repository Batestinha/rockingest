"""Measure pitch evidence for a suffixed route with a named shared exit."""
from collections import defaultdict
import re
from subprocess import TimeoutExpired
from time import monotonic

import cv2
import numpy as np

from numbered_web_photo import glyph_bitmap, verified_number
from rockingest_engine.web_sector_reading import normalized
from solid_web_lines import dense_path
from website_description_sheets import words
from website_disc_occlusion import occluding_discs, photographed_free_grade
from website_pitch_topo import ink_graph, pitch_grades, segment_options, station_rings
from website_panorama import paint_core, source_ink
from website_swatch_numbers import placed_disc, same_disc
from website_repeated_pitches import direct_leg, stroke_words
from website_printed_grades import grade_key


RECIPE = "printed-suffixed-named-exit-v1"
SUFFIX = re.compile(r"[1-9]\d{0,2}\.[a-z]",re.I)
EXIT = re.compile(r"\s*\(\s*(?:sa[ií]da\s+pel[oa]|(?:exit|finish)\s+(?:via|by))\s+([^()]+?)\s*\)\s*$",re.I)


def named_exit(text):
    if not (match:=EXIT.search(text)):
        return None
    grades=pitch_grades(text[:match.start()].strip())
    return {"grades":grades,"exit":normalized(match[1])} if len(grades)==3 and normalized(match[1]) else None


def suffix_bitmap(rgb, centre, radius):
    """Require a real baseline full stop between tall glyphs before OCR."""
    ink=glyph_bitmap(rgb,*centre,radius)
    if ink is None:
        return None
    _,ids,stats,_=cv2.connectedComponentsWithStats(ink)
    components=sorted((int(x),int(y),int(w),int(h),int(n)) for n,(x,y,w,h,area) in enumerate(stats[1:],1)
                      if area>=max(3,.012*radius**2))
    if not 3<=len(components)<=5:
        return None
    tall=max(p[3] for p in components)
    if not .48*radius<=tall<=1.35*radius:
        return None
    body,dot,suffix=components[:-2],components[-2],components[-1]
    glyphs=[*body,suffix]
    if (not .14*tall<=dot[3]<=.37*tall or not .13*tall<=dot[2]<=.43*tall or
            any(not .69*tall<=h<=tall or abs(y+h-(dot[1]+dot[3]))>.23*tall for x,y,w,h,_ in glyphs) or
            any(not 0<=b[0]-a[0]-a[2]<=.60*tall for a,b in zip(components,components[1:]))):
        return None
    yy,xx=np.nonzero(np.isin(ids,[part[-1] for part in components]))
    x,y,X,Y=xx.min(),yy.min(),xx.max()+1,yy.max()+1
    left,top=np.asarray(centre)-round(radius)
    return (ink[y:Y,x:X],[int(left+x),int(top+y),int(left+X),int(top+Y)],
            [int(left+dot[0]),int(top+dot[1]),int(left+dot[0]+dot[2]),int(top+dot[1]+dot[3])])


def read_suffix(rgb, centre, radius, deadline):
    shift=max(1,round(.07*radius))
    x,y=centre
    crops=[(a,b,scale) for a,b in ((x,y),(x+shift,y),(x-shift,y),(x,y+shift))
           for scale in (1.01,1.04,1.10)]
    for a,b,scale in crops:
        bitmap=suffix_bitmap(rgb,(a,b),radius*scale)
        if bitmap is None:
            continue
        ink,box,dot=bitmap
        sightings=[]
        for mode,resize in ((7,2),(8,3)):
            tile=cv2.resize((1-ink)*255,None,fx=resize,fy=resize,interpolation=cv2.INTER_NEAREST)
            tile=cv2.copyMakeBorder(tile,12,12,12,12,cv2.BORDER_CONSTANT,value=255)
            found=words(tile,mode,"eng",timeout=min(2,max(0,deadline-monotonic())))
            if len(found)!=1 or found[0]["confidence"]<65 or not SUFFIX.fullmatch(found[0]["text"]):
                break
            sightings.append({"mode":mode,"text":found[0]["text"],"confidence":found[0]["confidence"]})
        if len(sightings)==2 and len({v["text"].casefold() for v in sightings})==1:
            return {"label":sightings[0]["text"].casefold(),"numeralBox":box,"decimalPointBox":dot,
                    "opticalObservations":sightings}
    return None


def suffix_marks(rgb, reading, labels):
    """Propose circular painted marks without accepting a nearby ordinary decimal disc."""
    h,w=rgb.shape[:2]
    if h*w>48_000_000:
        return []
    frame_w=min(1800,w)
    frame_h=round(h*frame_w/w)
    reduced=cv2.resize(rgb,(frame_w,frame_h),interpolation=cv2.INTER_AREA)
    ratio=frame_w/w
    known=defaultdict(list)
    for mark in reading["marks"]:
        if verified_number(mark):
            known[mark["colour"]].append(mark)
    deadline=monotonic()+16
    result=[]
    for colour,swatch in sorted(reading["panorama"]["pigments"].items()):
        prior=known[colour]
        if not prior:
            continue
        radius=float(np.median([mark["radiusPixels"] for mark in prior]))
        if not 6<=radius<=90:
            continue
        r=radius*ratio
        kernel=2*max(2,round(.78*r))+1
        paint=paint_core(reduced,swatch)
        solid=cv2.morphologyEx(paint,cv2.MORPH_CLOSE,cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(kernel,kernel)))
        distance=cv2.distanceTransform(solid,cv2.DIST_L2,5)
        peak_kernel=np.ones((7,7),np.uint8)
        peaks=(distance==cv2.dilate(distance,peak_kernel)) & (.58*r<=distance) & (distance<=1.23*r)
        _,_,_,centres=cv2.connectedComponentsWithStats(np.uint8(peaks))
        if len(centres)>240:
            continue
        registered=[{"centre":[v["x"]*w,v["y"]*h],"radiusPixels":v["radiusPixels"]} for v in prior]
        for a,b in centres[1:]:
            x,y=round(a/ratio),round(b*h/frame_h)
            site={"centre":[x,y],"radiusPixels":radius}
            if any(same_disc(site,mark) for mark in registered):
                continue
            if not (measured:=placed_disc(rgb,swatch,x,y,round(radius))):
                continue
            X,Y,R,inner,outer,exits=measured
            if not (foot:=read_suffix(rgb,[X,Y],R,deadline)) or foot["label"] not in labels:
                continue
            mark={**foot,"centre":[X,Y],"x":round(X/w,7),"y":round(Y/h,7),"radiusPixels":R,
                  "colour":colour,"swatch":swatch,"rimAgreement":inner,"outerPaintFraction":outer,
                  "inkContinuations":exits,"originalSha256":reading["originalSha256"],"recipe":RECIPE}
            if not any(same_disc(mark,other) for other in result):
                result.append(mark)
    return result


def station_at(rgb, swatch, guess, radius):
    """Fit the annulus on native paint, tolerating the printed slash or short overprint."""
    h,w=rgb.shape[:2]
    x,y=np.rint(guess).astype(int)
    reach=round(2.2*radius)
    if not reach<=x<w-reach or not reach<=y<h-reach:
        return None
    tile=rgb[y-reach:y+reach+1,x-reach:x+reach+1]
    paint=paint_core(tile,swatch)!=0
    white=(tile.min(axis=2)>=178)&(np.ptp(tile,axis=2)<=65)
    step=max(1,round(.055*radius))
    possibles=np.arange(-round(.69*radius),round(.69*radius)+1,step)
    centres=np.stack(np.meshgrid(possibles,possibles),axis=-1).reshape(-1,2)
    centres=centres[np.linalg.norm(centres,axis=1)<=.70*radius]
    radii=np.arange(max(4,round(.37*radius)),round(1.02*radius)+1,step)
    angles=np.arange(48)*np.pi/24
    rays=np.stack((np.sin(angles),np.cos(angles)),axis=1)
    samples=centres[:,None,None,None,:]+reach+radii[None,:,None,None,None]*(
        np.array([.50,.92,1.04,1.36])[:,None,None]*rays)
    coords=np.rint(samples).astype(int)
    v,u=coords[...,0],coords[...,1]
    rim=paint[v[:,:,1:3],u[:,:,1:3]].any(axis=2).mean(axis=-1)
    shell=paint[v[:,:,3],u[:,:,3]].mean(axis=-1)
    eyes=white[v[:,:,0],u[:,:,0]].mean(axis=-1)
    scores=rim-.56*shell+.17*eyes-.0015*np.linalg.norm(centres,axis=1)[:,None]
    viable=(rim>=.65)&(shell<=.38)&(eyes>=.17)
    if not viable.any():
        return None
    i,j=np.unravel_index(np.argmax(np.where(viable,scores,-1)),scores.shape)
    if np.any(viable & (scores>=scores[i,j]-.035)&(
            np.linalg.norm(centres-centres[i],axis=1)[:,None]>.43*radius)):
        return None
    dy,dx=centres[i]
    return {"centre":[int(x+dx),int(y+dy)],"radiusPixels":int(radii[j]),
            "rimSupport":round(float(rim[i,j]),3),"eyeSupport":round(float(eyes[i,j]),3)}


def native_route(rgb, reading, foot, interior, partner, grades, *, family=None):
    """Measure same-pigment spans between original source marks and stations."""
    colour=foot["colour"]
    swatch=foot["swatch"]
    size=np.array(rgb.shape[1::-1]); radius=foot["radiusPixels"]
    peer=np.asarray(partner["points"])*size
    points=np.vstack((foot["centre"],peer))
    lo=np.maximum(0,np.rint(points.min(axis=0)-[13*radius,6*radius]).astype(int))
    hi=np.minimum(size,np.rint(points.max(axis=0)+[13*radius,4*radius]).astype(int))
    span=hi-lo
    frame=np.rint(span*min(1.,11/radius)).astype(int)
    if np.min(frame)<40 or np.prod(span)>7_000_000 or np.prod(frame)>900_000:
        return {},"named_exit_source_frame_unverified"
    frame[1]=round(span[1]*frame[0]/span[0]); scale=frame/span
    tile=rgb[lo[1]:hi[1],lo[0]:hi[0]]
    reduced=cv2.resize(tile,tuple(frame),interpolation=cv2.INTER_AREA)
    local_radius=radius*scale.mean()

    def local(value):
        return (np.asarray(value)-lo)*scale

    def native(value):
        return (np.asarray(value)/scale+lo).round(2).tolist()

    discs=[]
    for mark in [foot,*interior,*reading["marks"],*reading.get("swatchNumerals",())]:
        if mark["colour"]!=colour or (mark["label"]==foot["label"] and mark not in (foot,*interior)):
            continue
        x,y=np.rint(local(np.array([mark["x"],mark["y"]])*size)).astype(int)
        r=max(3,round(mark["radiusPixels"]*scale.mean()))
        if r<x<frame[0]-r and r<y<frame[1]-r and all(np.hypot(x-a,y-b)>r for a,b,_,_ in discs):
            discs.append((x,y,r,mark["label"]))
    words=[]
    for word in reading.get("printing",()):
        box=local(np.asarray(word["box"]).reshape(2,2)*size)
        if (box>=0).all() and (box<frame).all():
            words.append((word,box))
    printing=[{"box":(box/frame).reshape(-1).tolist()} for _,box in words]
    paint=source_ink(tile,{colour:swatch},radius,int(frame[0]))!=0
    foreign={key:v for key,v in reading["panorama"]["pigments"].items() if key!=colour}
    overprint=source_ink(tile,foreign,radius,int(frame[0]))!=0 if foreign else np.zeros_like(paint)
    rings=[ring for ring in station_rings(reduced,paint,local_radius)
           if all(np.hypot(ring[0]-x,ring[1]-y)>=1.12*r for x,y,r,_ in discs)]
    evidence={"sourcePixelBox":[*lo.tolist(),*hi.tolist()],"pitchObservations":[]}
    if len(rings)>64:
        return evidence,"named_exit_station_graph_unverified"
    net=ink_graph(reduced,colour,discs,printing=printing,observed_ink=paint,
                  observed_overprint=overprint,stations=rings)
    if not net:
        return evidence,"named_exit_station_graph_unverified"
    nodes,starts=net[:2]
    initial=starts.get(foot["label"],[])
    if not initial:
        return evidence,"named_exit_ground_disc_not_registered"
    first_foot=initial[0]
    distances=cv2.distanceTransform(np.uint8(~paint),cv2.DIST_L2,5)

    stations={first_foot:{"centre":foot["centre"],"radiusPixels":radius,"pigment":colour,"kind":"suffixed_ground_disc"}}

    def station(index):
        if index not in stations:
            match=station_at(rgb,swatch,native(nodes[index][:2]),radius)
            stations[index]={**match,"pigment":colour} if match else None
        return stations[index]

    def nearest(point):
        matched=[index for index,ring in enumerate(rings) if np.linalg.norm(np.asarray(ring[:2])-local(point))<=.54*local_radius]
        return matched[0] if len(matched)==1 else None

    def observed(path,start,end,cover=None):
        length=len(path)
        x,y=path.T
        strong=distances[y,x]<=1.43
        bounded=(np.linalg.norm(path-nodes[start][:2],axis=1)<=nodes[start][2]+2) | (
                 np.linalg.norm(path-nodes[end][:2],axis=1)<=nodes[end][2]+2)
        accounted=strong|bounded if cover is None else strong|bounded|cover[y,x]
        missing=np.flatnonzero(~accounted)
        gaps=np.split(missing,np.flatnonzero(np.diff(missing)>1)+1)
        return (length>=5*local_radius and (strong if cover is None else strong|cover[y,x]).mean()>=.82 and
                len(missing)<=.12*length and max(map(len,gaps))<=max(3,.55*local_radius))

    def passes_station(path, start, end):
        # A graph can skirt a partially overprinted ring's small analysis
        # zone. A real encountered belay still ends this photographic pitch.
        for index,ring in enumerate(rings):
            if index in (start,end) or np.linalg.norm(path-ring[:2],axis=1).min()>1.5*local_radius:
                continue
            if mark:=station(index):
                point=local(mark["centre"])
                # Allow one analysis pixel for rounding on the fitted rim.
                if np.linalg.norm(path-point,axis=1).min()<=mark["radiusPixels"]*scale.mean()+1:
                    return True
        return False

    def proof(ordinal,path,start,end,word):
        approximation=cv2.approxPolyDP(path.astype(np.float32),.8,False).reshape(-1,2)
        native_points=native(approximation)
        origin,finish=station(start),station(end)
        native_points[0],native_points[-1]=origin["centre"],finish["centre"]
        return {"ordinal":ordinal,"nativePoints":native_points,"photographedGrade":word,
                "from":origin,"to":finish,"catalogueGrade":grades[ordinal-1]}

    def grade_matches(word, ordinal):
        return word and grade_key(word["grade"]).casefold()==grade_key(grades[ordinal-1]).casefold()

    first=[]
    for end,_ in segment_options(net,first_foot,frame[1]):
        path,ambiguous=direct_leg(net,first_foot,end)
        if (path is None or ambiguous or not observed(path,first_foot,end)
                or passes_station(path,first_foot,end)):
            continue
        word,=stroke_words(rgb,[path],words,local_radius)
        if grade_matches(word,1) and station(end):
            first.append((end,path,word))
    if len(first)==1:
        lower,path,word=first[0]
        initial_proof=proof(1,path,first_foot,lower,word)
        evidence["pitchObservations"].append(initial_proof)
    else:
        lower=None
        if 2<=len(first)<=6:
            evidence["firstPitchCandidates"]=[proof(1,path,first_foot,end,word) for end,path,word in first]
    # The named pitch is reported as the partner's measured span until the
    # variant's own second pitch reaches this exact station from below.
    shared=nearest(peer[0]);terminal=nearest(peer[-1])
    if shared is not None and terminal is not None and shared!=terminal and station(shared) and station(terminal):
        named_path=local(peer)
        word,=stroke_words(rgb,[dense_path(named_path)],words,local_radius)
        if grade_matches(word,len(grades)):
            evidence["namedExitObservation"]={"ordinal":len(grades),"photographedGrade":word,
                "nativePoints":[station(shared)["centre"],*peer[1:-1].round(2).tolist(),station(terminal)["centre"]],
                "from":station(shared),"to":station(terminal),
                "namedRouteLabel":partner["label"],"joinVerified":False}
    if lower is None:
        return evidence,"named_exit_first_pitch_station_or_grade_unverified"
    if "namedExitObservation" not in evidence:
        return evidence,"named_exit_partner_stations_or_grade_unverified"
    if lower==shared:
        return evidence,"named_exit_ordered_intermediate_stations_unverified"
    points=[lower,*sorted(initial[1:],key=lambda i:-nodes[i][1]),shared]
    if any(nodes[a][1]<=nodes[b][1] for a,b in zip(points,points[1:])):
        return evidence,"named_exit_intermediate_numeral_order_unverified"
    def intermediate(graph, cover=None):
        pieces,gaps=[],[]
        for a,b in zip(points,points[1:]):
            path,ambiguous=direct_leg(graph,a,b)
            if path is None or ambiguous or not observed(path,a,b,cover) or passes_station(path,a,b):
                gaps.append({"from":native(nodes[a][:2]),"to":native(nodes[b][:2]),"ambiguous":ambiguous})
            else:
                pieces.append(path)
        return pieces,gaps

    segments,broken=intermediate(net)
    occlusion=None
    optical_holds=[]
    candidates=[]
    if broken and family and not any(gap["ambiguous"] for gap in broken):
        try:
            candidates=occluding_discs(rgb,reduced,lo,scale,radius,colour,reading["panorama"]["pigments"],
                                       reading["marks"],family,optical_holds=optical_holds)
        except TimeoutExpired:
            return evidence,"named_exit_foreign_disc_ocr_timeout"
        repaired=[]
        for candidate in candidates:
            endpoints=[local(rim["rim"]) for rim in candidate["strokeRims"]]
            midpoint=np.mean(endpoints,axis=0)
            cover=np.zeros(paint.shape,np.uint8)
            cv2.line(cover,tuple(np.rint(endpoints[0]).astype(int)),tuple(np.rint(endpoints[1]).astype(int)),1,2)
            cover=cover!=0
            graph=ink_graph(reduced,colour,discs,printing=printing,observed_ink=paint|cover,
                            observed_overprint=overprint,stations=rings)
            if not graph:
                continue
            pieces,gaps=intermediate(graph,cover)
            if gaps or not any(
                np.linalg.norm(path-midpoint,axis=1).min()<=2 and
                all(np.linalg.norm(path-rim,axis=1).min()<=.28*local_radius for rim in endpoints)
                for path in pieces
            ):
                continue
            repaired.append((pieces,{**candidate,"companion":family}))
        if len(repaired)==1:
            segments,occlusion=repaired[0]
            broken=[]
        elif candidates:
            evidence["foreignDiscCandidates"]=candidates
    if broken:
        evidence["intermediateGaps"]=broken
        if optical_holds:
            evidence["foreignDiscOpticalHolds"]=optical_holds
            evidence["foreignDiscCompanion"]=family
        if segments:
            evidence["intermediateFragments"]=[native(cv2.approxPolyDP(path.astype(np.float32),.8,False).reshape(-1,2))
                                               for path in segments]
        if optical_holds and not candidates:
            return evidence,"named_exit_foreign_disc_number_unverified"
        return evidence,"named_exit_intermediate_pigment_connection_unverified"
    middle=np.vstack([segments[0],*[part[1:] for part in segments[1:]]])
    if occlusion:
        evidence["middlePitchOcclusion"]=occlusion
        try:
            word=photographed_free_grade(rgb,middle,words,local_radius,family["middleGrade"])
        except TimeoutExpired:
            return evidence,"named_exit_intermediate_grade_ocr_timeout"
    else:
        word,=stroke_words(rgb,[middle],words,local_radius)
    if not grade_matches(word,2):
        return evidence,"named_exit_intermediate_grade_unverified"
    evidence["pitchObservations"].append(proof(2,middle,lower,shared,word))
    evidence["namedExitObservation"]["joinVerified"]=True
    evidence["pitchObservations"].append(evidence["namedExitObservation"])
    return evidence,None


def registered_segments(proof):
    frame=np.array(proof["sourcePixels"])
    return [(np.asarray(span["nativePoints"])/frame).round(7).tolist() for span in proof["pitchObservations"]]


def named_partner(entries, entry, slot, gallery, variant):
    """Resolve one same-place entry using exact independent catalogue and caption identities."""
    from rockingest_engine.web_sector_reading import caption_rows

    def source(cite):
        return cite["language"],cite["sourceUrl"],cite["sourceSha256"]

    identity=variant["catalogueGrades"]
    scope={source(cite) for cite in variant["tables"]}
    matches=[row for row in entries if row is not entry and row["place"]==entry["place"]
             and normalized(row["name"] or "")==identity["exit"]]
    if len(matches)!=1:
        return None
    target,=matches
    label=target["label"]
    grade=grade_key(identity["grades"][-1]).casefold()
    name=target["name"]
    table=target["table"]
    refs=[ref for ref in target["legends"] if ref["slot"]==slot]
    caption=[row for row in caption_rows(gallery["caption"]) if row["label"]==label]
    if (len(table)!=len(scope) or {source(row["citation"]) for row in table}!=scope or
            any(grade_key(row["fields"]["Grade"]).casefold()!=grade or row["fields"]["#"]!=label or
                normalized(row["fields"].get("Route Name") or "")!=identity["exit"] for row in table) or
            len(refs)!=len(scope) or {source(ref["citation"]) for ref in refs}!=scope or
            any(ref["slug"]!=gallery["slug"] or ref["label"]!=label or ref.get("embeddedKey") or
                grade_key(ref["grade"]).casefold()!=grade or normalized(ref.get("name") or "")!=identity["exit"] for ref in refs) or
            len(caption)!=1 or grade_key(caption[0]["grade"]).casefold()!=grade or normalized(caption[0]["name"] or "")!=identity["exit"]):
        return None
    return {"label":label,"name":name,"captions":[ref["citation"] for ref in refs],"tables":[row["citation"] for row in table]}


def cited_family(entries, entry, plates, slot, scope):
    from website_grade_intervals import published_views

    source_number=entry["label"].split(".",1)[0]
    matches=[row for row in entries if row["place"]==entry["place"] and row["label"]==source_number]
    if len(matches)!=1:
        return None
    original,=matches
    name=original.get("name")
    if not name or normalized(entry["name"]) not in {f"{normalized(name)} variant",f"{normalized(name)} variante"}:
        return None
    counterpart=published_views(original,plates,grammar=pitch_grades).get(slot)
    if not counterpart:
        return None
    def sources(cites):
        return {(c["language"],c["sourceUrl"],c["sourceSha256"]) for c in cites}
    grades=counterpart["catalogueGrades"]
    if (len(grades)!=3 or not re.fullmatch(r"A[0-5][+-]?",grades[1]) or
            sources(counterpart["tables"])!=sources(scope["tables"])):
        return None
    return {"label":source_number,"name":name,"middleGrade":grades[1],"tableCitations":counterpart["tables"],
            "captionCitations":counterpart["captions"]}


def refine_named_exits(entries, plates, read_rgb):
    """Keep defensible partial photo evidence, and require two measured originals for a full line."""
    from website_grade_intervals import published_views

    selected=defaultdict(list)
    observed=defaultdict(list)
    for index,entry in enumerate(entries):
        if SUFFIX.fullmatch(entry["label"]):
            for slot,view in published_views(entry,plates,grammar=named_exit).items():
                selected[slot].append((index,entry,view))
    for slot,items in selected.items():
        plate=plates[slot]; reading=plate["reading"]
        if not reading.get("panorama"):
            continue
        rgb=read_rgb(slot)
        labels=[entry["label"] for _,entry,_ in items]
        if len(set(labels))!=len(labels) or len(labels)>8:
            continue
        try:
            marks=suffix_marks(rgb,reading,{label.casefold() for label in labels})
            optical_issue=None
        except TimeoutExpired:
            marks,optical_issue=[],"named_exit_suffixed_disc_timeout"
        for index,entry,scope in items:
            label=entry["label"]
            if any(line["label"]==label for line in reading.get("lines",())):
                continue
            identity=scope["catalogueGrades"]
            grades=identity["grades"]
            partner=named_partner(entries,entry,slot,plate["gallery"],scope)
            sightings=[m for m in marks if m["label"]==label.casefold()]
            grounds=[m for m in sightings if len(m["inkContinuations"])==1 and
                     m["inkContinuations"][0]["outerPoint"][1]<m["centre"][1]-.5*m["radiusPixels"] and
                     all(m["y"]>other["y"] for other in sightings if other is not m)]
            evidence={"recipe":RECIPE,"label":label,"originalSha256":reading["originalSha256"],
                      "sourcePixels":reading["pixels"],"sourceText":scope["catalogueText"],
                      "catalogueGrades":grades,"captionCitations":scope["captions"],"tableCitations":scope["tables"],
                      "suffixedNumerals":sightings,"pitchObservations":[]}
            if len(grounds)!=1:
                issue=optical_issue or "named_exit_suffixed_ground_disc_unverified"
            elif not partner:
                evidence["ground"]=grounds[0]
                issue="named_exit_partner_identity_unverified"
            else:
                ground,=grounds
                evidence.update(ground=ground,partner=partner)
                candidates=[line for line in reading["lines"] if line["label"]==partner["label"] and
                            line["colour"]==ground["colour"] and line.get("originalSha256")==evidence["originalSha256"] and
                            (line.get("stationBranch") or line.get("stationSpanProof"))]
                if len(candidates)!=1:
                    issue="named_exit_partner_trace_unverified"
                else:
                    family=cited_family(entries,entry,plates,slot,scope)
                    own,issue=native_route(rgb,reading,ground,[v for v in sightings if v is not ground],candidates[0],grades,
                                           family=family)
                    evidence.update(own)
            observed[index].append((slot,evidence,issue))
    for results in observed.values():
        complete=[proof for _,proof,issue in results if not issue]
        paired={proof["originalSha256"] for proof in complete}
        peers={proof["partner"]["label"] for proof in complete}
        for slot,proof,issue in results:
            reading=plates[slot]["reading"]
            if not issue and len(paired)>=2 and len(peers)==1:
                foot=proof["ground"]
                segments=registered_segments(proof)
                points=segments[0]+[point for span in segments[1:] for point in span[1:]]
                reading["lines"].append({"label":proof["label"],"colour":foot["colour"],"points":points,
                    "sourceAnchors":[[foot["x"],foot["y"]]],"originalSha256":proof["originalSha256"],
                    "recipe":RECIPE,"pitchSegments":segments,"printedPitchGrades":proof["catalogueGrades"],
                    "namedExitProof":{**proof,"pairedOriginals":sorted(paired)}})
            else:
                failure={"code":issue or "named_exit_paired_original_unverified",**proof}
                if ground:=proof.get("ground"):
                    failure["point"]=[ground["x"],ground["y"]]
                reading.setdefault("sourceHolds",[]).append(failure)
    return sorted(selected)
