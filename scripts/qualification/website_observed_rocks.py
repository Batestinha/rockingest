"""Resolve photographed rock faces from the publisher's placements, route relations and actual rock pixels."""
import re
from collections import Counter, defaultdict

import cv2
import numpy as np

from numbered_web_photo import verified_number
from rockingest_engine.db import digest
from rockingest_engine.web_sector_reading import caption_rows, cited, described_rocks, normalized, place_name, table_fields
from website_rock_faces import agrees, ink_on_one_surface, surface_samples, titled_place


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


def _single_number_citations(entry, view, plate, documents):
    """Bind the one verified trace to both intact publisher row and photo placements."""
    number,slot = entry["label"],view["slot"]
    sha = view.get("originalSha256") or ""
    photo,gallery = plate["reading"],plate["gallery"]
    if (view.get("number")!=number or view.get("visibility")!="visible" or not view.get("traceRequirementId") or
            not re.fullmatch(r"[a-f0-9]{64}",sha) or photo.get("originalSha256")!=sha or
            plate["original"].get("original")!=sha or plate.get("renumbered") or
            [m["label"] for m in photo.get("marks",()) if verified_number(m)]!=[number] or
            [line["label"] for line in photo.get("lines",())]!=[number]):
        return []
    table = entry["table"]
    refs = [ref for ref in entry["legends"] if ref["slot"]==slot]
    if (len(table)!=2 or len(refs)!=2 or entry.get("identityHold") or
            table[0]["fields"]!=table[1]["fields"] or
            any(not row.get("publisherRecord",{}).get("sourceRowId") for row in table) or
            len({(row["publisherRecord"]["sourceRowId"],row["publisherRecord"].get("collection"),
                  row["publisherRecord"].get("sourceSectorId")) for row in table})!=1 or
            any(ref.get("embeddedKey") or ref["label"]!=number or ref["slug"]!=gallery["slug"] for ref in refs)):
        return []
    tables = {row["citation"]["sourceUrl"]:row for row in table}
    legends = {ref["citation"]["sourceUrl"]:ref for ref in refs}
    if tables.keys()!=documents.keys() or legends.keys()!=documents.keys() or view["source"] not in [r["citation"] for r in refs]:
        return []

    def checked_block(cite,doc,blocks):
        block = blocks.get(cite["block"])
        return block if block and cited(block,doc)==cite else None

    result = []
    for url,(doc,blocks) in sorted(documents.items(),key=lambda item:item[1][0]["language"]):
        row,ref = tables[url],legends[url]
        fields = row["fields"]
        row_block = checked_block(row["citation"],doc,blocks)
        placement = checked_block(ref["citation"],doc,blocks)
        if not (row_block and row_block["kind"]=="row" and table_fields(row_block)==fields and placement and
                fields.get("#")==number and fields.get("Sub Sector")==entry["place"] and fields.get("Type","").casefold()=="boulder"):
            return []
        image = placement.get("galleryItem") or {}
        if image.get("index")!=slot-1 or any(image.get(key)!=gallery[key] for key in ("slug","title","caption")):
            return []
        legend = list(caption_rows(image["caption"]))
        if len(legend)!=1:
            return []
        [line] = legend
        if (any(line[key]!=ref[key] for key in ("label","name","grade","quote")) or view["quote"]!=ref["quote"] or
                not agrees((number,normalized(line["name"] or ""),line["grade"]),
                           (number,normalized(entry["name"] or ""),fields["Grade"]))):
            return []
        result.append({"table":row["citation"],"gallery":ref["citation"],"quote":ref["quote"]})
    return result


def _comparison_photo(row, view, plates, documents):
    cite = view.get("source") or {}
    source = documents.get(cite.get("sourceUrl"))
    plate = plates.get(view["slot"])
    sha = view.get("originalSha256") or ""
    if not (source and plate and view.get("trace")=="verified" and view.get("visibility")=="visible" and
            view.get("traceRequirementId") and view.get("number")==row["number"] and
            re.fullmatch(r"[a-f0-9]{64}",sha) and plate["reading"].get("originalSha256")==sha and
            plate["original"].get("original")==sha):
        return None
    doc,blocks = source
    block = blocks.get(cite.get("block"))
    gallery = (block or {}).get("galleryItem") or {}
    if not (block and cited(block,doc)==cite and gallery.get("index")==view["slot"]-1 and
            all(gallery.get(key)==plate["gallery"][key] for key in ("slug","title","caption"))):
        return None
    return {"slot":view["slot"],"number":row["number"],"originalSha256":sha,
            "traceRequirementId":view["traceRequirementId"],"source":cite}


def _comparison_candidates(rows, documents, plates, named, owner):
    def named_key(proof):
        return tuple(proof.get(key) for key in ("subsection","name","slot","originalSha256"))

    def count_list(target, values, field, count, truncated, limit):
        target.update({field:values[:limit],count:len(values),truncated:len(values)>limit})

    by_place = defaultdict(list)
    proofs = {}
    conflicting = set()
    for proof in named:
        key = named_key(proof)
        if key in proofs and proofs[key]!=proof:
            conflicting.add(key)
        proofs[key] = proof
    for key in conflicting:
        del proofs[key]
    claimed = set()
    boulders = defaultdict(list)
    for row in rows:
        rock = row.get("rock") or {}
        if row.get("subjectId") and rock.get("sourceSubjectId"):
            boulders[rock["sourceSubjectId"]].append(row)

    owner = owner or {}
    ids_by_subject = defaultdict(set)
    records = {}
    conflicting_records = set()
    for wrapper in owner.get("records",()):
        record = wrapper["record"]
        record_id = record["id"]
        if record_id in records and records[record_id]!=record:
            conflicting_records.add(record_id)
        records[record_id] = record
        for source in record.get("sources",()):
            if source.get("sourceId")==owner["sourceId"]:
                ids_by_subject[source["subjectId"]].add(record_id)
    descriptions = {}
    bound = []
    for subject, siblings in boulders.items():
        row = siblings[0]
        rock = row["rock"]
        cite = rock.get("citation") or {}
        locator = cite.get("locator") or {}
        name, place = rock.get("name"), row["place"]
        proof = locator.get("captionedBoulder")
        key = named_key(proof) if proof else None
        # A conflicting identity cannot reappear as an independent gallery-only hint.
        for sibling in siblings:
            caption = (sibling["rock"].get("citation") or {}).get("locator",{}).get("captionedBoulder")
            if caption and proofs.get(named_key(caption))==caption:
                claimed.add(named_key(caption))
        if not (rock.get("kind")=="boulder" and name and cite and all(
            sibling["place"]==place and all(sibling["rock"].get(field)==rock[field]
                for field in ("name","kind","citation")) for sibling in siblings
        )):
            continue
        source = documents.get(locator.get("sourceUrl"))
        if not source:
            continue
        doc, blocks = source
        sha, page, quote = doc["originalSha256"], cite.get("pageId"), cite.get("sourceText")
        if not (page and quote and locator.get("sourceSha256")==sha and cite.get("evidenceSha256")==
                digest({"pageId":page,"sha256":sha,"quote":quote})):
            continue
        if proof:
            if proofs.get(key)!=proof or (proof["subsection"],proof["name"])!=(place,name):
                continue
            block = blocks.get(proof["editions"].get(doc["url"]))
            if not block or block.get("text")!=quote:
                continue
        else:
            if doc["url"] not in descriptions:
                descriptions[doc["url"]] = described_rocks(blocks.values())
            description = descriptions[doc["url"]].get(place_name(place))
            if not (place_name(name)==place_name(place) and description and
                    description["kind"]=="boulder" and description["text"]==quote):
                continue
            block = blocks[description["block"]]
        if not (locator.get("domPath") and block.get("domPath")==locator["domPath"] and
                block.get("sourceUrl")==doc["url"] and block.get("sourceSha256")==sha):
            continue

        supplied = {s["rock"]["recordId"] for s in siblings if s["rock"].get("recordId")}
        current = ids_by_subject[subject]
        if len(current)>1 or len(supplied)>1 or (current and supplied and current!=supplied):
            continue
        record_id = next(iter(current),None)
        if record_id:
            record = records[record_id]
            if record_id in conflicting_records or record["kind"]!="BOULDER" or record["stage"]=="ARCHIVED":
                continue
        elif not supplied.isdisjoint(records):
            continue

        candidate = {"name":name,"sourceSubjectId":subject,"citation":cite}
        if record_id:
            candidate["recordId"] = record_id
        numbers = {s["number"] for s in siblings}
        if proof:
            candidate.update(slot=proof["slot"],originalSha256=proof["originalSha256"],galleryCitations=proof["editions"])
            numbers.update(proof["routes"])
        count_list(candidate,sorted(numbers,key=lambda n:(len(n),n)),
                   "printedNumbers","printedNumberCount","printedNumbersTruncated",16)
        photos = [photo for sibling in siblings for view in sibling["appearances"]
                  if (photo:=_comparison_photo(sibling,view,plates,documents))]
        # One verified route placement per original is sufficient to locate a comparison frame.
        unique = {}
        for photo in sorted(photos,key=lambda p:(p["slot"],p["originalSha256"],p["number"],
                                                p["traceRequirementId"],p["source"]["sourceUrl"],p["source"]["block"])):
            unique.setdefault((photo["slot"],photo["originalSha256"]),photo)
        count_list(candidate,list(unique.values()),"verifiedPhotos","verifiedPhotoCount","verifiedPhotosTruncated",8)
        bound.append((place,key,candidate))

    proof_counts = Counter(key for _,key,_ in bound)
    record_counts = Counter(candidate.get("recordId") for _,_,candidate in bound)
    for place,key,candidate in bound:
        record_id = candidate.get("recordId")
        if (not key or proof_counts[key]==1) and (not record_id or record_counts[record_id]==1):
            by_place[place].append(candidate)
    for key,proof in proofs.items():
        if key not in claimed:
            candidate = {"name":proof["name"],"slot":proof["slot"],"originalSha256":proof["originalSha256"],
                         "galleryCitations":proof["editions"]}
            count_list(candidate,proof["routes"],"printedNumbers","printedNumberCount","printedNumbersTruncated",16)
            by_place[proof["subsection"]].append(candidate)
    return {place:sorted(choices,key=lambda p:(p["name"],p.get("sourceSubjectId",""),p.get("slot",0)))
            for place,choices in by_place.items()}


def record_single_number_rock_holds(rows, docs, entries, plates, named, point_rosters, map_sha, *, owner=None):
    """Explain held physical identity without proposing a parent or a coordinate."""
    by_row = defaultdict(list)
    for entry in entries:
        by_row[entry["place"],entry["label"],entry["name"]].append(entry)
    documents = {doc["url"]:(doc,{b["key"]:b for b in doc["blocks"]}) for doc in docs}
    bilingual = len(docs)==len(documents)==2 and {d["language"] for d in docs}=={"en","pt"}
    candidates = None
    groups = defaultdict(list)
    for marker in point_rosters:
        if map_sha and marker["mapSha256"]==map_sha:
            groups[place_name(marker["markerName"])].append(marker)
    map_rows = {}
    for row in rows:
        for view in row["appearances"]:
            view.pop("physicalRockObservation",None)
        if (not bilingual or not row.get("subjectId") or row.get("rock") or
                "physical_rock_unresolved" not in row.get("assemblyErrors",())):
            continue
        place,number = row["place"],row["number"]
        matching_rows = by_row.get((place,number,row["name"]),())
        if len(matching_rows)!=1:
            continue
        [entry] = matching_rows
        for view in row["appearances"]:
            plate = plates.get(view["slot"])
            if view.get("trace")!="verified" or not plate or not (bindings:=_single_number_citations(entry,view,plate,documents)):
                continue
            if candidates is None:
                candidates = _comparison_candidates(rows,documents,plates,named,owner)
            comparisons = candidates.get(place,())
            clean = view.get("cleanPhoto") or {}
            proof = {
                "hold":"single_number_physical_identity_unresolved","number":number,"slot":view["slot"],
                "originalSha256":view["originalSha256"],"title":plate["gallery"]["title"],
                "publisherRowId":entry["table"][0]["publisherRecord"]["sourceRowId"],
                "traceRequirementId":view["traceRequirementId"],"publisherPlacements":bindings,
                "lastVerified":"numbered_trace_and_clean_photo" if clean.get("verificationId") and clean.get("assetId") else "numbered_trace",
                "nextEvidence":"A publisher statement tying this numbered line to a distinct rock, or a match of the route-bearing surface in this photograph to an already established rock.",
                "namedCandidates":list(comparisons[:8]),"namedCandidateCount":len(comparisons),
                "namedCandidatesTruncated":len(comparisons)>8,
            }
            if len(groups[place_name(place)])==1:
                marker, = groups[place_name(place)]
                if place not in map_rows:
                    map_rows[place] = list(caption_rows(marker["description"]))
                listed = map_rows[place]
                matching = [item for item in listed if item["label"]==number]
                if (len({item["label"] for item in listed})>1 and len(matching)==1 and
                        agrees((number,normalized(matching[0]["name"] or ""),matching[0]["grade"]),
                               (number,normalized(entry["name"] or ""),entry["table"][0]["fields"]["Grade"]))):
                    proof["mapScope"] = {"kind":"subsection_roster","mapSha256":map_sha,"markerName":marker["markerName"],
                                         "placemarkOrdinal":marker["ordinal"],"listedNumberCount":len({item["label"] for item in listed}),
                                         "quote":matching[0]["quote"]}
            view["physicalRockObservation"] = proof
