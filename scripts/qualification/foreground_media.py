"""Ground printed route labels and traces in the immutable embedded photograph."""
from collections import Counter, defaultdict
from contextlib import closing
import hashlib
import io
import re
import subprocess

import cv2
import httpx
import numpy as np
from PIL import Image
import pypdfium2 as pdfium
from psycopg.types.json import Jsonb

from dashed_line_graph import entire_branches, route_graph
from foreground_verified_text import approve, persist
from numbered_boulder_pdf import PRIMES
from numbered_photo_lines import ink_parts, nearest_chains
from shared_route_sections import sample, separation
from source_route_graph import continuous_paths, start_phrase
from rockingest_engine import blobs, climb_assets, climb_topos, semantics, topo_repair
from rockingest_engine.db import connect, digest, foreground_unit, stable_id
from rockingest_engine.source_topos import _image_bytes

RECIPE = "numbered-photograph-ink-v1"


def yellow(rgb):
    hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
    near = cv2.inRange(hsv, (19, 100, 155), (38, 255, 255))
    _, ids = cv2.connectedComponents(near)
    red,green,blue = rgb.transpose(2,0,1)
    # Brown or pale rock falls in the anti-aliased edge colour range. A printed
    # dash also contains the bright yellow core of the guide's original ink.
    core = (near!=0)&(red>205)&(green>200)&(blue<98)
    kept = np.bincount(ids[core],minlength=int(ids.max())+1)>0
    return (kept[ids]*255).astype(np.uint8)


def label_text(component):
    h,w=component.shape
    _,_,boxes,_=cv2.connectedComponentsWithStats(component)
    digits=[b for b in boxes[1:] if b[3]>=h*.72]
    if not digits:
        return ""
    end=max(x+width for x,_,width,_,_ in digits)
    prime=any(x>=end and y<h*.24 and .12*h<=height<=.48*h and size>=3
              for x,y,width,height,size in boxes[1:])
    numeral=component[:,:end]
    votes=Counter()
    for mode,repeat,pad in (("10",1,5),("13",1,4),("13",3,3)):
        cell=cv2.copyMakeBorder(255-numeral,pad,pad,pad,pad,cv2.BORDER_CONSTANT,value=255)
        canvas=cv2.resize(np.tile(cell,(1,repeat)),None,fx=4,fy=4,interpolation=cv2.INTER_CUBIC)
        png=cv2.imencode(".png",canvas)[1].tobytes()
        read=subprocess.run(["tesseract","stdin","stdout","--psm",mode,"-c","tessedit_char_whitelist=0123456789"],
                            input=png,capture_output=True,timeout=6,check=True)
        result="".join(read.stdout.decode().split())
        count=len(digits)
        if len(result)==count*repeat and result[:count]*repeat==result:
            votes[result[:count]]+=1
            if votes[result[:count]]==2:
                return result[:count]+("'" if prime else "")
    if len(votes)==1:
        return next(iter(votes))+("'" if prime else "")
    if not votes and len(digits)==1:
        # In a printed numeral alphabet only 8 has two enclosed counters.
        # The holes must lie one above the other inside the same glyph.
        x,y,w,height,_=digits[0]
        glyph=component[y:y+height,x:x+w]
        contours,hierarchy=cv2.findContours(glyph,cv2.RETR_CCOMP,cv2.CHAIN_APPROX_SIMPLE)
        holes=[cv2.boundingRect(c) for i,c in enumerate(contours) if hierarchy[0,i,3]>=0
               and cv2.contourArea(c)>height*w*.022] if hierarchy is not None else []
        if len(holes)==2:
            upper,lower=sorted(holes,key=lambda rect:rect[1])
            if upper[1]+upper[3]<=lower[1]+1 and abs(upper[0]+upper[2]/2-lower[0]-lower[2]/2)<w*.32:
                return "8"+("'" if prime else "")
    return ""


def read_glyph(rgb,ink,x,y,right,bottom):
    text=label_text(ink[y:bottom,x:right])
    if text:
        return text.translate(PRIMES)
    # Yellow JPEG fringes can close a digit's counters. Require agreement
    # between a saturated core and a second mask based on channel contrast.
    cropped=rgb[y:bottom,x:right]
    hsv=cv2.cvtColor(cropped,cv2.COLOR_RGB2HSV)
    core=cv2.inRange(hsv,(18,110,180),(36,255,255))
    red,green,blue=cropped.astype(np.int16).transpose(2,0,1)
    yellow_core=(np.minimum(red,green)>blue+60)&(np.minimum(red,green)>150)&(abs(red-green)<75)
    first=label_text(core)
    return first.translate(PRIMES) if first and first==label_text(yellow_core.astype(np.uint8)*255) else ""


def check_panel(rgb, panel, entries):
    """Verify each printed numeral, both ends, all visible strokes and each crossing."""
    lines = panel["lines"]
    labels, _ = ink_parts(rgb)
    if not labels or len(lines)!=len(labels) or len({v["number"] for v in lines})!=len(lines):
        return [], "ambiguous or unmatched photograph labels"
    if any(line["number"] not in entries for line in lines):
        return [], "number not in rock list"
    height,width = rgb.shape[:2]
    l,t,r,b = panel["frame"]
    def pixel(coords):
        return np.array([[(x-l)/(r-l)*width,(y-t)/(b-t)*height] for x,y in coords])
    ink = yellow(rgb)
    route = ink.copy()
    polygons = []
    em = float(np.median([g["bottom"]-g["y"] for g in labels]))
    starts={v["number"]:pixel([v["points"][0]])[0] for v in lines if v["points"]}
    markers={v["number"]:pixel([v["label"]])[0] for v in lines}
    for line in lines:
        marker = pixel([line["label"]])[0]
        g = min(labels,key=lambda g:np.linalg.norm(marker-[(g["right"]+g["x"])/2,(g["bottom"]+g["y"])/2]))
        x,y,right,bottom = (g[k] for k in ("x","y","right","bottom"))
        if np.linalg.norm(marker-[(right+x)/2,(bottom+y)/2])>em*.18:
            return [], "unregistered label"
        if g["number"].endswith("'"):
            right += round(em*.42)
        if read_glyph(rgb,ink,x,y,right,bottom)!=line["number"]:
            return [], "second numeral reading differs"
        route[max(y-1,0):bottom+1,max(0,x-1):right+1]=0
        path = pixel(line["points"])
        if len(path)<2:
            return [], "line does not start by its printed numeral"
        if np.linalg.norm(path[0]-marker)>em*2:
            segment=np.diff(path,axis=0)
            along=((marker-path[:-1])*segment).sum(axis=1)/np.maximum(.01,(segment*segment).sum(axis=1))
            distance=np.linalg.norm(path[:-1]+segment*along.clip(0,1)[:,None]-marker,axis=1).min()
            description=entries.get(line["number"],"") if isinstance(entries,dict) else ""
            gap=np.linalg.norm(path[0]-marker)
            other_ends=[np.linalg.norm(s-marker) for k,s in starts.items() if k!=line["number"]]
            other_markers=[np.linalg.norm(s-path[0]) for k,s in markers.items() if k!=line["number"]]
            clear=gap<=em*3.8 and all(d>gap+em*1.5 for d in [*other_ends,*other_markers])
            shared=distance<=em*1.8 and (line.get("visibleCommonStart") is not None or
                                         re.search(r"\bsame\s+(?:start|as)\b",description or "",re.I))
            if not (clear or shared):
                return [], "line does not start by its printed numeral"
        polygons.append(path)
    _,components,stats,_ = cv2.connectedComponentsWithStats(route)
    selected = (stats[:,4]>=max(8,em*em*.029)) & (np.maximum(stats[:,2],stats[:,3])>=em*.24)
    selected[0]=False
    route=(selected[components]*255).astype(np.uint8)
    distances=cv2.distanceTransform(255-route,cv2.DIST_L2,5)
    strokes=[]
    for path in polygons:
        pen=np.zeros_like(ink)
        cv2.polylines(pen,[np.rint(path).astype(np.int32)],False,255,1)
        if not pen.any() or distances[pen>0].max()>max(7,em*.55):
            return [], "trace crosses a gap without printed support"
        strokes.append(pen)
    union=np.maximum.reduce(strokes)
    delta=cv2.distanceTransform(255-union,cv2.DIST_L2,5)
    red,green,blue=rgb.transpose(2,0,1)
    core=(route>0)&(red>205)&(green>200)&(blue<98)
    # A joined, anti-aliased dash is wider than its centreline at a fork.
    # Bound its bright core and its outer edge separately, including end caps.
    if (not core.any() or delta[core].max()>max(5,em*.44)
            or delta[route>0].max()>max(6,em*.53)):
        return [], "unexplained ink or missing line tip"
    # A turn onto a crossing can explain every pixel while assigning them to the
    # wrong climb. Check the direction on both sides of each shared point.
    accepted=[]
    for i,path in enumerate(polygons):
        others=[v for j,v in enumerate(strokes) if j!=i]
        if not others:
            accepted.append(lines[i])
            continue
        nearby=cv2.distanceTransform(255-np.maximum.reduce(others),cv2.DIST_L2,5)
        arc=np.r_[0,np.linalg.norm(np.diff(path,axis=0),axis=1).cumsum()]
        if arc[-1]<em:
            return [], "short ambiguous route"
        def along(s):
            return np.array([np.interp(s,arc,axis) for axis in path.T]).T
        s=np.arange(em,arc[-1]-em,2.)
        if not len(s):
            accepted.append(lines[i])
            continue
        samples=along(s)
        x,y=np.rint(samples).astype(int).T
        cross=nearby[y.clip(0,height-1),x.clip(0,width-1)]<max(3,em*.23)
        if not cross.any():
            accepted.append(lines[i])
            continue
        before=samples[cross]-along(s[cross]-em)
        after=along(s[cross]+em)-samples[cross]
        cosine=(before*after).sum(axis=1)/np.maximum(.01,np.linalg.norm(before,axis=1)*np.linalg.norm(after,axis=1))
        # At a fork two routes can follow the very same printed stem for
        # several dashes. At an X they overlap only around the intersection.
        runs=np.split(np.flatnonzero(cross),np.flatnonzero(np.diff(np.flatnonzero(cross))>1)+1)
        crossing_indices=np.flatnonzero(cross)
        shared_stem=np.zeros(len(s),dtype=bool)
        for run in runs:
            if s[run[-1]]-s[run[0]]>=em*1.8:
                shared_stem[run]=True
        turns=samples[cross][(cosine<.69)&~shared_stem[crossing_indices]]
        tips=np.concatenate([v[[0,-1]] for j,v in enumerate(polygons) if j!=i])
        if len(turns) and (np.linalg.norm(turns[:,None]-tips[None,:],axis=2).min(axis=1)>em*.75).any():
            continue
        accepted.append(lines[i])
    return accepted, "route turns at shared ink" if len(accepted)!=len(lines) else None


def same_terminals(first,second,em):
    return np.max(np.linalg.norm(np.asarray(first)[[0,-1]]-np.asarray(second)[[0,-1]],axis=1))<em*.55


def unique_ink_connection(traces,line,em):
    # At both gap sizes the exposed ends must have a single continuous route.
    # Reject forks with competing paths between the same two ends.
    for reading in traces:
        candidates=[p["points"] for p in reading if p["startTip"] and p["endTip"] and same_terminals(p["points"],line,em)]
        if len(candidates)!=1 or max(separation(candidates[0],line))>em*.55:
            return False
    return True


def corroborated_siblings(rgb,panel,entries,names=None):
    """A disputed line can share a photo with an independently traceable climb."""
    labels,original_strokes=ink_parts(rgb)
    if not labels:
        return []
    em=float(np.median([g["bottom"]-g["y"] for g in labels]))
    dashes=route_graph(rgb,labels)
    stems,_=entire_branches(rgb,labels,em)
    paired=nearest_chains(rgb,labels,original_strokes)
    connections=None
    height,width=rgb.shape[:2]
    l,t,r,b=panel["frame"]
    def pixel(points):
        return np.rint([[(x-l)*width/(r-l),(y-t)*height/(b-t)] for x,y in points]).astype(np.int32)
    def stroke(points):
        result=np.zeros((height,width),np.uint8)
        cv2.polylines(result,[np.rint(points).astype(np.int32)],False,255,1)
        return result
    ink=yellow(rgb)
    route_ink=ink.copy()
    for glyph in labels:
        x,y,right,bottom=(glyph[k] for k in ("x","y","right","bottom"))
        if "'" in glyph["number"]:
            right+=round(em*.42)
        route_ink[max(0,y-1):bottom+1,max(0,x-1):right+1]=0
    photographed=cv2.distanceTransform(255-route_ink,cv2.DIST_L2,5)
    agreed=[]
    for line in panel["lines"]:
        number=line["number"]
        found=[g for g in labels if g["number"]==number]
        if number not in entries or len(found)!=1 or sum(v["number"]==number for v in panel["lines"])!=1:
            continue
        g,=found
        x,y,right,bottom=(g[k] for k in ("x","y","right","bottom"))
        if "'" in number:
            right+=round(em*.42)
        path=pixel(line["points"])
        if len(path)<2:
            continue
        marker=pixel([line["label"]])[0]
        prose=entries.get(number) if isinstance(entries,dict) else ""
        phrase=start_phrase(prose)
        same_hold=bool(phrase and line.get("printedStart")==phrase and line.get("visibleCommonStart") is not None and
                       any(v["number"]!=number and start_phrase(entries.get(v["number"]))==phrase and
                           np.linalg.norm(pixel(v["points"])[0]-path[0])<em*.55 for v in panel["lines"]))
        shared_start=same_hold or any(p["part"]=="start" for p in line.get("sharedSectionProofs",[]))
        if not shared_start and np.linalg.norm(path[0]-marker)>em*1.8:
            continue
        if read_glyph(rgb,ink,x,y,right,bottom)!=number:
            continue
        side=re.search(r"\btraverse\b[^.!?]{0,42}?\b(left|right)\b",prose or "",re.I)
        if side and not line.get("optionalFinishProof") and not line.get("sharedSectionProofs") and (path[-1,0]-path[0,0])*(1 if side[1]=="right" else -1)<em*.65:
            continue
        mask=stroke(path)
        if np.max(cv2.distanceTransform(255-ink,cv2.DIST_L2,5)[mask>0])>em*.55:
            continue
        distance=cv2.distanceTransform(255-mask,cv2.DIST_L2,5)
        def follows(candidate):
            alternative=stroke(candidate["points"])
            return (distance[alternative>0].max()<em*.43 and
                    cv2.distanceTransform(255-alternative,cv2.DIST_L2,5)[mask>0].max()<em*.43)
        # One read pairs the two ends of each printed dash by local tangent;
        # the other follows a thinned image between exposed ends. Both must
        # explain this numeral's complete curve independently of its siblings.
        agreement=sum(any(v["number"]==number and follows(v) for v in reading) for reading in (dashes,stems,paired))
        if agreement>=2:
            agreed.append(line)
            continue
        # Test the two tips and the entire branch. A second method can
        # interpolate the small gaps between dashes a few pixels differently.
        independently_paired=False
        for alternative in [*dashes,*paired]:
            other=alternative["points"]
            if alternative["number"]!=number or not same_terminals(path,other,em):
                continue
            d=np.linalg.norm(sample(path)[:,None,:]-sample(other)[None,:,:],axis=2)
            errors=np.r_[d.min(axis=0),d.min(axis=1)]
            if errors.max()<em*.58 and np.percentile(errors,95)<em*.40:
                independently_paired=True
                break
        # A named neighbouring exit can resolve which of two routes turns
        # left or right where they cross. Verify the other route's number and
        # terminal stroke before using its location.
        relative=re.search(r'\b(?:exit|finish) (?:a bit )?to the (left|right) of [“"]([^”"]+)[”"]',prose or "",re.I)
        named_exit=False
        if relative and names and any(v["number"]==number and follows(v) for v in stems):
            target=[n for n,name in names.items() if name and name.casefold()==relative[2].casefold()]
            if len(target)==1:
                neighbour=next((v for v in panel["lines"] if v["number"]==target[0]),None)
                if neighbour:
                    trace=pixel(neighbour["points"])
                    sign=1 if relative[1].casefold()=="right" else -1
                    named_exit=(path[-1,0]-trace[-1,0])*sign>em and any(
                        v["number"]==target[0] and same_terminals(trace,v["points"],em) and
                        max(separation(trace,v["points"]))<em*.43 for v in [*paired,*dashes])
        if independently_paired or named_exit:
            if connections is None:
                connections=[continuous_paths(rgb,labels,em,gap) for gap in (.35,.47)]
            if unique_ink_connection(connections,path,em) and photographed[mask>0].max()<em*.55:
                agreed.append(line)
                continue
        if (line.get("graphAgreementPixels",float("inf"))<em*.55 and
              (line.get("optionalFinishProof") or line.get("documentedExtentVerified") or same_hold
               or re.search(r"\btop\s+(?:right|left)\b",prose or "",re.I)) and
              photographed[mask>0].max()<em*.55 and distance[marker[1],marker[0]]<em*1.8):
            # A neighbouring unfinished stroke must not suppress a complete
            # documented route. Check a continuous independently paired run of
            # dashes beside this numeral in addition to its confirmed endpoint.
            for candidate in [*dashes,*paired,*stems]:
                if candidate["number"]!=number:
                    continue
                coords=np.rint(sample(candidate["points"])).astype(int)
                overlap=distance[coords[:,1],coords[:,0]]<em*.42
                hits=np.flatnonzero(overlap)
                runs=np.split(hits,np.flatnonzero(np.diff(hits)>1)+1)
                if any(len(run)*1.5>em*2.4 and np.linalg.norm(coords[run]-marker,axis=1).min()<em*1.8 and
                       (not same_hold or np.linalg.norm(coords[run[-1]]-path[-1])<em*.65) for run in runs):
                    agreed.append(line)
                    break
    return agreed


def check_lines(rgb, panel, entries, names=None):
    """Check all ink in an isolated route image, including both tips and the numeral.

    Recognizing only one part of a longer printed trace cannot pass the reverse
    coverage check. Unseparated routes need a junction-aware check of their own.
    """
    if len(panel["lines"]) != 1 or len(panel["lines"][0]["number"])>1:
        complete,reason=check_panel(rgb,panel,entries)
        if reason and len(panel["lines"])>1:
            accepted={line["number"]:line for line in complete}
            accepted.update({line["number"]:line for line in corroborated_siblings(rgb,panel,entries,names)})
            return list(accepted.values()),reason
        return complete,reason
    line, = panel["lines"]
    if line["number"] not in entries:
        return [], "number not in rock list"
    height, width = rgb.shape[:2]
    l,t,r,b = panel["frame"]
    def pixel(xy):
        return [round((xy[0]-l)/(r-l)*width), round((xy[1]-t)/(b-t)*height)]
    coords = np.array([pixel(v) for v in line["points"]], np.int32)
    marker = np.array(pixel(line["label"]))
    ink = yellow(rgb)
    _, indexed, stats, centres = cv2.connectedComponentsWithStats(ink)
    index = min(range(1,len(stats)),key=lambda i:np.linalg.norm(centres[i]-marker))
    x,y,w,h,area = stats[index]
    if np.linalg.norm(centres[index]-marker)>h*.35:
        return [], "unregistered label"
    number_image = ((indexed[y:y+h,x:x+w]==index)*255).astype(np.uint8)
    if label_text(number_image) != line["number"]:
        return [], "second numeral reading differs"
    route_ink = np.zeros_like(ink)
    for i, (_,_,cw,ch,size) in enumerate(stats[1:],1):
        if i != index and size >= max(8,area*.07) and max(cw,ch) >= h*.25:
            route_ink[indexed==i]=255
    line_mask = np.zeros_like(ink)
    cv2.polylines(line_mask,[coords],False,255,1)
    if not route_ink.any() or not line_mask.any():
        return [], "no separable ink"
    residual = cv2.distanceTransform(255-line_mask,cv2.DIST_L2,5)[route_ink>0]
    gaps = cv2.distanceTransform(255-route_ink,cv2.DIST_L2,5)[line_mask>0]
    if residual.max()>max(5,h*.4) or gaps.max()>max(7,h*.55):
        return [], "line leaves visible dashes or misses an endpoint"
    return [line], None


def proof_unit(db, version, kind, key, data, receipt=None):
    identifier=foreground_unit(db,version,kind,key,data)
    if receipt is not None:
        db.execute("UPDATE units SET receipt=%s,completed_at=now() WHERE id=%s AND receipt IS NULL",
                   (Jsonb(receipt),identifier))
    return identifier


def source_fact(db, version, unit, seed, subject, field, value, citation, slot, *, recipe=RECIPE):
    identifier=stable_id(version["id"],subject,recipe,slot,digest(value),digest(citation))
    fact={**seed,"id":identifier,"field":field,"value":value,"citation":citation,
          "page_id":citation["pageId"],"fact_sha256":digest([subject,field,value,citation])}
    persist(db,version,unit,fact,subject,recipe=recipe,slot=slot)


def read_ink(path, version, source, readings):
    from shared_route_sections import bound_proof
    indices={(r["rock"].translate(PRIMES),r["number"].translate(PRIMES)):r["subjectId"]
             for r in readings if r["number"] and r["field"]=="source_label"}
    seeds={f["subject_key"]:f for g in source["observations"] for f in g["facts"] if f["field"]=="source_label"}
    variant_names={v["subjectId"]:v for v in readings if v.get("mainNumber") and v["field"]=="name"}
    for graph in source["observations"]:
        for fact in graph["facts"]:
            if fact["field"]=="name" and any(v["value"]==fact["value"] for v in variant_names.values()):
                seeds.setdefault(fact["subject_key"],fact)
    source_entries={(e["page"],e["panel"],e["number"]):e for e in source["problems"]}
    reasons=Counter()
    descriptions={(e["rock"],e["number"]):e["description"] for e in source["problems"]}
    names=defaultdict(dict)
    for entry in source["problems"]:
        names[entry["rock"]][entry["number"]]=entry["name"]
    shared={(e["rock"],e["number"]) for e in source["problems"] if e["sharedSections"]}
    optional={(e["rock"],e["number"]) for e in source["problems"] if e.get("optionalFinish")}
    checked=[]
    with connect() as db, pdfium.PdfDocument(str(path)) as document:
        pages={p["number"]:p for p in db.execute("SELECT * FROM pages WHERE version_id=%s",(version["id"],))}
        by_subject={str(b["source_subject_id"]):seeds[b["entity_key"]] for b in db.execute(
            "SELECT entity_key,source_subject_id FROM source_entity_bindings WHERE entity_key=ANY(%s)",(list(seeds),))
            if b["entity_key"] in seeds}
        for panel in source["photos"]:
            page=pages[panel["page"]]
            with closing(document[panel["page"]-1]) as sheet:
                objects=sorted((o for o in sheet.get_objects(filter=[pdfium.raw.FPDF_PAGEOBJ_IMAGE])
                                if o.get_px_size()[0]>=300),key=lambda o:-o.get_bounds()[3])
                obj=objects[panel["panel"]-1]
                data=_image_bytes(obj)
                if hashlib.sha256(data).hexdigest()!=panel["originalPhotoSha256"]:
                    raise ValueError("source photo changed")
                with Image.open(io.BytesIO(data)) as image:
                    rgb=np.asarray(image.convert("RGB"))
            try:
                accepted,reason=check_lines(rgb,panel,{n:descriptions.get((rock,n)) for rock,n in indices if rock==panel["rock"]},names[panel["rock"]])
            except (subprocess.CalledProcessError,subprocess.TimeoutExpired) as error:
                accepted,reason=[],"numeral reading failed: "+type(error).__name__
            if reason:
                reasons[reason]+=1
            left,top,right,bottom=panel["frame"]
            region=dict(x=left,y=top,width=right-left,height=bottom-top)
            box=[{"x":left,"y":top},{"x":right,"y":bottom}]
            for line in accepted:
                number=line["number"]
                proofs=line.get("sharedSectionProofs",[])
                finish=line.get("optionalFinishProof")
                if (panel["rock"],number) in optional and not (finish and bound_proof(panel["originalPhotoSha256"],line,finish)):
                    reasons["optional top-out unverified"]+=1
                    continue
                if (panel["rock"],number) in shared and not (line.get("documentedExtentVerified") and proofs and
                        all(bound_proof(panel["originalPhotoSha256"],line,v) for v in proofs)):
                    reasons["documented shared route extent unverified"]+=1
                    continue
                subject=indices[panel["rock"],number]
                locator=semantics.citation(page,"Boulder "+panel["rock"]+", "+number,region)
                locator["locator"].update(embeddedPhotoSha256=panel["originalPhotoSha256"],
                    printedLabel=number,verifiedBy=RECIPE)
                if proofs:
                    locator["locator"]["documentedSharedSections"]=proofs
                if finish:
                    locator["locator"]["optionalFinish"]=finish
                unit=proof_unit(db,version["id"],"foreground_photo_check",digest([panel["originalPhotoSha256"],number,RECIPE]),
                    {"photo":panel["originalPhotoSha256"],"number":number},{"method":RECIPE,"matched":True})
                for field,typ,points in [("rock_photo","box",box),("topo_line","polyline",[dict(x=x,y=y) for x,y in line["points"]])]:
                    info=dict(imageSha256=page["image_blob"],meaning="Numbered line on the source rock photograph",
                              label=number,geometry=dict(type=typ,points=points))
                    source_fact(db,version,unit,by_subject[subject],subject,field,info,locator,field+":"+panel["originalPhotoSha256"])
                entry=source_entries.get((page["number"],panel["panel"],number),{})
                for variant in entry.get("variants",[]):
                    for child,row in variant_names.items():
                        if (row["page"],row["rock"].translate(PRIMES),row["mainNumber"],row["value"])!=(
                                page["number"],panel["rock"],number,variant["name"]):
                            continue
                        ref=semantics.citation(page,variant["quote"],region)
                        ref["locator"].update(embeddedPhotoSha256=panel["originalPhotoSha256"],parentPrintedNumber=number,
                                              verifiedBy=RECIPE)
                        value=dict(imageSha256=page["image_blob"],meaning="Boulder photograph accompanying the named start variant",
                                   geometry=dict(type="box",points=box))
                        source_fact(db,version,unit,by_subject[child],child,"rock_photo",value,ref,"rock_photo:"+panel["originalPhotoSha256"])
                checked.append(dict(page=page["number"],panel=panel["panel"],number=number,rock=panel["rock"],
                                    subjectId=subject,sharedSectionProofs=proofs,optionalFinishProof=finish))
    audit=approve(version,{"photographicAppearances":len(checked)})
    return checked, {"checked":len(checked),"heldPanels":dict(reasons),"approval":audit}


def clean_and_check(original, group):
    with Image.open(io.BytesIO(blobs.read(original["image_blob"]))) as image:
        rgb=np.asarray(image.convert("RGB"))
    ink=yellow(rgb)
    the_mask=cv2.dilate(ink,cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(9,9)))
    if not 0 < np.count_nonzero(the_mask) < .19*ink.size:
        raise ValueError("ink is not a localized overlay")
    # Telea interpolation preserves the photographic frame and untouched pixels.
    # The verification reopens the encoded result and tests both the printed ink
    # colour and distortion outside the repair against the immutable original.
    clean=cv2.inpaint(rgb,the_mask,4,cv2.INPAINT_TELEA)
    output=io.BytesIO()
    Image.fromarray(clean).save(output,"JPEG",quality=96,subsampling=0)
    data=output.getvalue()
    with Image.open(io.BytesIO(data)) as decoded:
        repaired=np.asarray(decoded.convert("RGB"))
    r,g,b=repaired.transpose(2,0,1).astype(np.int16)
    remnants=(r>173)&(g>168)&(b+68<np.minimum(r,g))&(abs(r-g)<77)
    unchanged=cv2.dilate(the_mask,np.ones((9,9),np.uint8))==0
    error=np.abs(repaired.astype(float)-rgb)
    if remnants[the_mask!=0].any() or not unchanged.any() or error[unchanged].mean()>3.5:
        raise ValueError("output contains printed ink or differs outside the mask")
    sha=blobs.put(data)
    result=dict(imageBlob=sha,imageSha256=sha,width=rgb.shape[1],height=rgb.shape[0],lines=group["lines"],
                attempted=True,pixelCleanupRecipe="numbered-colour-inpaint-v1",lineTracingRecipe=RECIPE,maskOutcome="INK_REMOVED")
    verdict=dict(outcome="CLEANED",reason="The numbered dashes were registered to the original. The decoded photograph passed ink and unchanged-rock checks.",
                 rockPhotograph=True,linesRegistered=True,remainingInk=[])
    return result,verdict


def assess_variant_line(path,unit,source,appearances,cells,sha):
    """Assess a separately named start with no separately identified line."""
    data=unit["input"];climb=data["climb"];name=climb.get("name")
    if data["elements"]!=["line"] or not data.get("sourceCaptureClosed") or not name or climb.get("printedLabel"):
        return None
    found=[(e,v) for e in source["problems"] for v in e["variants"] if v["name"]==name]
    if len(found)!=1 or any(e["name"]==name for e in source["problems"]):
        return None
    entry,variant=found[0]
    parents=[c.get("printedLabel") for c in climb["context"] if c["kind"]=="BOULDER"]
    if len(parents)!=1 or not parents[0] or parents[0].translate(PRIMES)!=entry["rock"]:
        return None
    page,index=entry["page"],entry["panel"]
    panel=next(v for v in source["photos"] if (v["page"],v["panel"])==(page,index))
    numbered={e["number"]:e["description"] for e in source["problems"] if (e["page"],e["panel"])==(page,index)}
    if (set(numbered)!={a["number"] for a in appearances if (a["page"],a["panel"])==(page,index)} or
            re.search(r"\b(?:marked|dashed|drawn|colou?red)\b",entry["description"],re.I)):
        return None
    evidence=data["evidence"]
    if not evidence or any(not e.get("imageSha256") or e.get("imageOmitted") or e.get("originalLinks") for e in evidence):
        return None
    with pdfium.PdfDocument(str(path)) as document:
        if unit["kind"]=="climb_assess":
            occurrences=0
            for n in range(len(document)):
                with closing(document[n]) as sheet,closing(sheet.get_textpage()) as text:
                    occurrences+=text.get_text_bounded().count(name)
            if occurrences!=1 or set(numbered)!={v["number"] for v in panel["lines"]}:
                return None
            method="complete PDF text and numbered photo inventory"
        else:
            matches=[cell for cell in cells.values() if name in cell["description"] or name in cell["name"]]
            if len(matches)!=1 or variant["quote"] not in matches[0]["description"]:
                return None
            with closing(document[page-1]) as sheet:
                objects=sorted((o for o in sheet.get_objects(filter=[pdfium.raw.FPDF_PAGEOBJ_IMAGE])
                                if o.get_px_size()[0]>=300),key=lambda o:-o.get_bounds()[3])
                original=_image_bytes(objects[index-1])
            if hashlib.sha256(original).hexdigest()!=panel["originalPhotoSha256"]:
                return None
            with Image.open(io.BytesIO(original)) as image:
                accepted,reason=check_panel(np.asarray(image.convert("RGB")),panel,numbered)
            if reason or {v["number"] for v in accepted}!=set(numbered):
                return None
            method="independent printed cells, photo numerals and coverage of all marked strokes"
    reason=(f"The guide named {name} as a {variant['start'].lower()} of {entry['name']}. "
            f"The photograph carried the numbered routes {', '.join(numbered)}. It gave no separate line or marked start for this variant.")
    return {"method":method,"originalSha256":sha,"assessments":[dict(element="line",status="ABSENT",reason=reason,
            pageIds=[e["id"] for e in evidence])]}


def prepare_assets(version):
    complete=[]
    holds=[]
    with connect() as db:
        values=climb_assets.attachments(db,version,plan=True)
    for asset,group in climb_topos.groups(values).items():
        with connect() as db:
            if climb_topos.reusable(db,version,asset,group["lines"]):
                continue
            original=db.execute("SELECT * FROM climb_media_assets WHERE asset_id=%s",(asset,)).fetchone()
        try:
            result,verdict=clean_and_check(original,group)
        except ValueError as ex:
            holds.append(dict(assetId=asset,reason=str(ex)))
            continue
        key=climb_topos.key(asset,group["lines"])
        data=dict(assetId=asset,originalSha256=original["sha256"],imageBlob=original["image_blob"],
                  sourcePages=group["pages"],subjectIds=group["subjects"],lines=group["lines"])
        with connect() as db:
            cleanup=proof_unit(db,version,"climb_topo_cleanup",key,data,result)
            verify_input={**data,"cleanupId":cleanup,"result":result}
            study=proof_unit(db,version,"climb_topo_verify",key,verify_input)
            receipt=climb_topos.commit(db,dict(id=study,version_id=version,input=verify_input),verdict,dispatch=False)
            complete.append(receipt["assetId"])
    with connect() as db:
        assets=db.execute("SELECT * FROM climb_media_assets WHERE version_id=%s AND receipt IS NULL ORDER BY asset_id",(version,)).fetchall()
    receipts=[]
    for row in assets:
        try:
            receipts.append(climb_assets.stage(row,wake=False)["receiptSha256"])
        except (ValueError,RuntimeError,httpx.HTTPError) as error:
            holds.append(dict(assetId=str(row["asset_id"]),reason=str(error)[:160]))
    return {"newlyCleaned":len(complete),"assetReceipts":receipts,"holds":holds,
            "associationErrors":[v.get("errorCode") for v in values if v.get("unavailable")]}
