"""Compare the frozen Baía inventory with an independent owner HTTP read and the source diagnostics."""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
from hashlib import sha256
import json
import math
from pathlib import Path
import re
import ssl
import urllib.request
from uuid import UUID

import numpy as np
import pypdfium2 as pdfium

CURRENT_BAIA_REFERENCE=Path(__file__).resolve().parent/"gold"/"baia-photo-measurements-20261129.json"


def registered_reference(path, pdf, archive_receipt=None):
    """Keep the original annotation edition while checking a new intake of identical bytes."""
    ref=read_reference(path)
    if not archive_receipt:
        return ref
    receipt=json.loads(archive_receipt.read_bytes())
    with pdf.open('rb') as stream:
        from hashlib import file_digest
        sha=file_digest(stream,'sha256').hexdigest()
    unsigned={key:value for key,value in receipt.items() if key!='receiptSha256'}
    canonical=json.dumps(unsigned,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()
    if (sha!=ref['originalSha256'] or receipt['sha256']!=sha or receipt['sizeBytes']!=pdf.stat().st_size
            or receipt['objectKey']!='source-copies/objects/'+sha or sha256(canonical).hexdigest()!=receipt['receiptSha256']):
        raise ValueError('archive receipt or registered bytes differ from the annotated original')
    return {**ref,'annotationVersionId':ref['sourceVersionId'],'sourceVersionId':str(UUID(receipt['sourceDocumentId']))}


def read_reference(path):
    source=json.loads(path.read_bytes())
    if "base" not in source:
        return source
    base=source["base"]
    original=path.with_name(base["file"]).read_bytes()
    if sha256(original).hexdigest()!=base["sha256"]:
        raise ValueError("full-route reference parent checksum differs")
    ref=read_reference(path.with_name(base["file"]))
    panels={(p["page"],p["panel"],p["rock"]):p for p in ref["panels"]}
    used=set()
    for entry in source["routes"]:
        panel=panels[entry["page"],entry["panel"],entry["rock"]]
        number=entry["number"]
        if number not in panel["traces"] or (entry["rock"],number) in used:
            raise ValueError("full-route reference has an unbound or repeated numbered entry")
        used.add((entry["rock"],number))
        panel["traces"][number]=entry["trace"]
    for entry in source.get("glyphCenters",[]):
        panel=panels[entry["page"],entry["panel"],entry["rock"]]
        number=entry["number"]
        if panel["markers"].get(number)!=entry["previousRouteEndMarker"] or number in panel.get("glyphCenters",{}):
            raise ValueError("numeral centre is not bound to its original marker")
        panel.setdefault("glyphCenters",{})[number]=entry["point"]
    for entry in [*source["routes"],*source.get("glyphCenters",[])]:
        if entry.get("originalPhotoSha256"):
            panel=panels[entry["page"],entry["panel"],entry["rock"]]
            if panel.setdefault("originalPhotoSha256",entry["originalPhotoSha256"])!=entry["originalPhotoSha256"]:
                raise ValueError("two reference readings identify different originals for one panel")
    ref["sharedRoutes"]=[*ref.get("sharedRoutes",[]),*[r for r in source["routes"] if r.get("sections")]]
    ref["optionalFinishes"]=[*ref.get("optionalFinishes",[]),*source.get("optionalFinishes",[])]
    ref["routePolicy"]=source["policy"]
    return ref


def norm(value):
    return str(value or "").strip().upper().replace("’","'").replace("′","'")


def samples(points):
    pts = []
    for a,b in zip(points,points[1:]):
        pts.extend(np.linspace(a,b,max(2,math.ceil(math.dist(a,b)/3)),endpoint=False))
    return np.asarray([*pts,points[-1]])


def distance(first, second):
    a,b = samples(first),samples(second)
    distances = np.linalg.norm(a[:,None,:]-b[None,:,:],axis=2)
    return float(max(distances.min(axis=1).max(),distances.min(axis=0).max()))


def in_order(actual,expected,tolerance):
    # Walk both drawings from start to finish. Reversing the line or jumping
    # between branches must fail even when they occupy the same set of pixels.
    a,b=samples(actual),samples(expected)
    near=np.linalg.norm(a[:,None,:]-b[None,:,:],axis=2)<=tolerance
    previous=np.zeros(len(b),bool)
    previous[0]=True
    indices=np.arange(1,len(b)+1)
    for row in near:
        reach=row & (previous | np.r_[False,previous[:-1]])
        seed=np.maximum.accumulate(np.where(reach,indices,0))
        gap=np.maximum.accumulate(np.where(row,0,indices))
        previous=seed>gap
        if not previous.any():
            return False
    return bool(near[0,0] and previous[-1])


def compare_photos(ref, reading):
    width,height = ref["annotation"]["width"],ref["annotation"]["height"]
    to_pixels=lambda point:[point[0]*width,point[1]*height]
    actual = {(p["page"],p["panel"],norm(p["rock"])):p["lines"] for p in reading["photos"]}
    totals = Counter()
    mismatches = []
    for p in ref["panels"]:
        key = (p["page"],p["panel"],norm(p["rock"]))
        found = defaultdict(list)
        for line in actual.pop(key,[]):
            found[norm(line["number"])].append(line)
        for number, marker in p["markers"].items():
            candidates = found.pop(number,[])
            detail = dict(page=p["page"],panel=p["panel"],rock=p["rock"],number=number)
            if len(candidates)!=1:
                result = "duplicate" if candidates else "missing"
            else:
                line = candidates[0]
                label_distance = math.dist(to_pixels(line["label"]),p.get("glyphCenters",{}).get(number,marker))
                trace_distance = distance([to_pixels(pt) for pt in line["points"]],p["traces"][number])
                detail.update(labelErrorPixels=round(label_distance,1),traceErrorPixels=round(trace_distance,1))
                if label_distance>ref["annotation"]["comparisonTolerancePixels"]:
                    result = "wrongLabel"
                elif trace_distance>ref["annotation"]["traceTolerancePixels"] or (ref.get("routePolicy")
                        and not in_order([to_pixels(pt) for pt in line["points"]],p["traces"][number],ref["annotation"]["traceTolerancePixels"])):
                    result = "wrongTrace"
                else:
                    result = "matched"
            totals[result]+=1
            if result!="matched":
                mismatches.append({**detail,"result":result})
        totals["extra"]+=sum(map(len,found.values()))
    totals["extra"]+=sum(map(len,actual.values()))
    return {"expected":ref["lineAppearances"],"counts":dict(totals),"discrepancies":mismatches}


def reference_photos(ref, original):
    """Identify the guide's embedded photographs directly from the frozen original."""
    with original.open("rb") as stream:
        import hashlib
        if hashlib.file_digest(stream, "sha256").hexdigest() != ref["originalSha256"]:
            raise ValueError("wrong scoring original")
    by_page = defaultdict(list)
    for panel in ref["panels"]:
        by_page[panel["page"]].append(panel)
    result = defaultdict(list)
    with pdfium.PdfDocument(str(original)) as document:
        if len(document) != ref["pageCount"]:
            raise ValueError("wrong page count")
        for number, panels in by_page.items():
            with closing(document[number-1]) as page:
                width, height = page.get_size()
                photos = sorted((obj for obj in page.get_objects(filter=[pdfium.raw.FPDF_PAGEOBJ_IMAGE])
                                 if obj.get_px_size()[0]>=300),key=lambda o:-o.get_bounds()[3])
                for photo, panel in zip(photos, sorted(panels,key=lambda p:p["panel"]), strict=True):
                    l,b,r,t=photo.get_bounds()
                    frame=(l/width,1-t/height,r/width,1-b/height)
                    original_sha=sha256(bytes(photo.get_data())).hexdigest()
                    if panel.get("originalPhotoSha256",original_sha)!=original_sha:
                        raise ValueError("a corrected reference photograph differs from the frozen original")
                    for n in panel["markers"]:
                        result[(norm(panel["rock"]),n)].append((original_sha,frame,panel["traces"][n],photo.get_px_size()))
    return result


def compare_drawings(ref, key, rec, media, expected):
    sketches = list((rec.get("climb") or {}).get("drawings",[]))
    failures = []
    for original, (l,t,r,b), hand_trace, size in expected[key]:
        candidates = []
        for drawing in sketches:
            image = media.get(drawing["photoId"],{})
            prep = image.get("preparation") or {}
            if (prep.get("originalSha256") == original and prep.get("sourceDocumentId")==ref["sourceVersionId"]
                    and image.get("status")=="READY" and prep.get("outputSha256")==drawing["photoSha256"]==image.get("sha256")):
                candidates.append(drawing)
        if len(candidates)!=1:
            failures.append("missing or ambiguous source photograph and drawing")
            continue
        drawing,=candidates
        sketches.remove(drawing)
        a=ref["annotation"]
        pts=[[(l+(r-l)*v["x"])*a["width"], (t+(b-t)*v["y"])*a["height"]] for v in drawing["points"]]
        if distance(pts,hand_trace)>a["traceTolerancePixels"] or (ref.get("routePolicy") and
                not in_order(pts,hand_trace,a["traceTolerancePixels"])):
            failures.append("owner drawing departs from the printed line")
        if drawing.get("label") and norm(drawing["label"])!=key[1]:
            failures.append("wrong printed number on drawing")
        try:
            _, route=published_route(media.values(),drawing["photoSha256"],rec["id"])
            if ref.get("routePolicy"):
                _,error=published_anchor_errors(route,(l,t,r,b),size,hand_trace,a)
                if error>a["traceTolerancePixels"]:
                    failures.append(f"published number misses the bottom of its printed route by {error:.2f} page pixels")
        except ValueError as error:
            failures.append(str(error))
    if sketches:
        failures.append("unmatched owner drawing")
    return failures


def published_anchor_errors(route,frame,size,hand,annotation):
    x,y=route["start"]
    w,h=size
    l,t,r,b=frame
    actual=((l+(r-l)*x/w)*annotation["width"],(t+(b-t)*y/h)*annotation["height"])
    # Rockexplorer numbers at the lowest ink. A traverse can descend after its
    # printed start, and a horizontal low section can have several valid anchors.
    printed=samples(hand)
    on_line=np.linalg.norm(printed-actual,axis=1).min()
    above_bottom=printed[:,1].max()-actual[1]
    return math.dist(actual,hand[0]),float(max(on_line,above_bottom))


def published_route(media, photo_sha, climb):
    publications={m["id"]:m for m in media if (m.get("publication") or {}).get("photoSha256")==photo_sha
                  and climb in m["publication"]["expectedClimbIds"]}
    if len(publications)!=1:
        raise ValueError("published drawing unavailable or ambiguous")
    item,=publications.values()
    routes=item["publication"]["routes"]
    matches=[v for v in routes if v["climbId"]==climb]
    if len(matches)!=1 or not matches[0]["labelDrawn"]:
        raise ValueError("published drawing lacks a labelled route for this climb")
    route,=matches
    number=route["number"]
    if type(number) is not int or number<1 or sum(v["number"]==number for v in routes)!=1:
        raise ValueError("the displayed number does not identify this climb on its photograph")
    return item,route


def words(value):
    return " ".join(norm(value).split())


def expected_boulder_grade(printed):
    # RockSuite's published boulder grading convention (2026-11-09). Keep
    # this comparison independent of the production normalizer and the reader.
    grades={"III":"3","III+":"3+","IV":"4","IV+":"4+","V":"5","V+":"5+"}
    value=words(printed)
    return grades.get(value,value)


def reference_text_discrepancies(fields,original):
    """Expose reference prose absent from its cited page without changing its score."""
    from subprocess import run
    second=run(["pdftotext","-layout","-enc","UTF-8",str(original),"-"],capture_output=True,check=True,timeout=30)
    pages=second.stdout.decode().split("\f")
    issues=[]
    with pdfium.PdfDocument(str(original)) as document:
        for i in range(len(document)):
            with closing(document[i]) as page,closing(page.get_textpage()) as text:
                primary=words(text.get_text_bounded())
            other=words(pages[i])
            for fact in fields:
                if fact["page"]!=i+1 or fact["field"]!="description" or not fact["value"]:
                    continue
                value=words(fact["value"])
                if value not in primary and value not in other:
                    issues.append({"fieldId":fact["id"],"page":i+1,"entry":fact["path"][-2:],
                                   "issue":"complete expected description missing from both original text readings"})
    return issues


def verified_unnamed(ref,record,facts,media):
    details=record.get("climb") or {}
    omissions=details.get("omissions",[])
    if (record.get("name") or not any(f["field"]=="name" and f["value"] is None for f in facts)
            or len(omissions)!=1 or omissions[0].get("element")!="name"):
        return False
    omission=omissions[0]
    if (omission.get("sourceDocumentId")!=ref["sourceVersionId"] or omission.get("sourceSha256")!=ref["originalSha256"]
            or not omission.get("reason") or not re.fullmatch(r"[0-9a-f]{64}",omission.get("evidenceSha256",""))
            or not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}",omission.get("assessmentId",""))):
        return False
    published={m["publication"]["photoSha256"] for m in media.values() if m.get("publication") and
               record["id"] in m["publication"]["expectedClimbIds"] and
               any(r["climbId"]==record["id"] and r["labelDrawn"] for r in m["publication"]["routes"])}
    drawings=details.get("drawings",[])
    return bool(drawings) and all(d["photoSha256"] in published for d in drawings) and not details.get("processing")


def compare_owner(ref, fields, snapshot, photos):
    expected = set(photos)
    shared={(r["rock"],r["number"]):r for r in ref.get("sharedRoutes",[])}
    optional={(r["rock"],r["number"]):r for r in ref.get("optionalFinishes",[])}
    by_id = {state["record"]["id"]:state["record"] for state in snapshot["records"]}
    media = {m["id"]:m for rec in by_id.values() for m in rec.get("media",[])}
    actual=defaultdict(list)
    variants = {norm(v["name"]) for v in ref["inlineVariants"]}
    for item in snapshot["imports"]:
        rec=by_id.get(item["id"],{})
        if not rec.get("printedLabel") and norm(rec.get("name")) in variants:
            continue
        parent=by_id.get(rec.get("parentId"),{})
        actual[(norm(parent.get("printedLabel")),norm(rec.get("printedLabel")))].append((rec,item))
    field_values=defaultdict(list)
    for f in fields:
        if len(f["path"])==3 and f["path"][-1].startswith("problem:"):
            key=tuple(norm(part.split(":",1)[1]) for part in f["path"][-2:])
            field_values[key].append(f)
    counts=Counter(dict(correct=0,missing=0,duplicated=0,incorrect=0,unexpected=0,
                        ownerComplete=0,verifiedSourceNameOmissions=0,normalizedRomanGrades=0))
    missing=[]
    findings=[]
    for key in sorted(expected):
        matches=actual.pop(key,[])
        if not matches:
            counts["missing"]+=1
            missing.append("/".join(key))
            continue
        if len(matches)>1:
            counts["duplicated"]+=1
            findings.append({"entry":key,"issue":"multiple owner records","ids":[r["id"] for r,_ in matches]})
            continue
        rec,item=matches[0]
        issues=[]
        parent=by_id.get(rec.get("parentId"),{})
        climb=rec.get("climb") or {}
        if item["complete"]:
            counts["ownerComplete"]+=1
        justified=not item["complete"] and verified_unnamed(ref,rec,field_values[key],media)
        if justified:
            counts["verifiedSourceNameOmissions"]+=1
        if rec.get("kind")!="PROBLEM" or not (item["complete"] or justified):
            issues.append("owner reports an incomplete record or the wrong kind")
        if parent.get("kind")!="BOULDER" or climb.get("rockId")!=parent.get("id"):
            issues.append("wrong physical rock")
        prose=words(rec.get("description"))
        for fact in field_values[key]:
            field,value=fact["field"],fact["value"]
            if field=="name" and words(rec.get("name"))!=words(value):
                issues.append("wrong name or source omission")
            elif field=="grade":
                grade=words((rec.get("grade") or {}).get("value"))
                canonical=expected_boulder_grade(value)
                allowed=[canonical] if value is not None or "PROJ" not in norm(fact["evidence"]) else ["","PROJ.","PROJ","PROJECT"]
                if grade not in allowed or (canonical and (rec.get("grade") or {}).get("system")!="Font"):
                    issues.append("wrong grade or project status")
                elif canonical!=words(value):
                    counts["normalizedRomanGrades"]+=1
            elif field=="quality":
                quality=((rec.get("ratings") or {}).get("quality") or {}).get("baseline") or {}
                characteristic=next((c.get("value",{}) for c in rec.get("characteristics",[]) if c.get("key")=="QUALITY"),{})
                if quality.get("stars",characteristic.get("stars") if isinstance(characteristic,dict) else None)!=len(value):
                    issues.append("wrong source quality")
            elif field=="description" and prose!=words(value):
                issues.append("wrong description")
            elif field=="hazard" and words(value) not in prose+" "+words(json.dumps(rec.get("information") or {},ensure_ascii=False)):
                issues.append("wrong hazard")
        issues.extend(compare_drawings(ref,key,rec,media,photos))
        if key in optional:
            if words(optional[key]["quote"]) not in words(rec.get("description")):
                issues.append("the source's optional drop-off is missing from the climb description")
            extra=[r for r in by_id.values() if r.get("variantOfId")==rec["id"] and r.get("stage")!="ARCHIVED"
                   and ("DROP-OFF" in words(r.get("name")) or "DROP-OFF" in words(r.get("description")))]
            if extra:
                issues.append("the optional finish was published as an extra climb")
        if key in shared:
            for section in shared[key]["sections"]:
                field="START_POSITION" if section["part"]=="start" else "FINISH_RULE"
                related=[v.get("relatedClimbId") for c in rec.get("characteristics",[]) if c["key"]==field
                         for v in c["value"].get("observations",[]) if words(section["quote"])==words(v.get("text"))]
                targets=[r for r in by_id.values() if r.get("parentId")==rec["parentId"] and
                         r.get("kind")=="PROBLEM" and norm(r.get("printedLabel"))==section["target"] and r.get("stage")!="ARCHIVED"]
                if len(targets)!=1 or related!=[targets[0]["id"]]:
                    issues.append("missing or incorrect same-rock link for the documented "+section["part"])
                elif compare_drawings(ref,(key[0],section["target"]),targets[0],media,photos):
                    issues.append("related climb lacks its independently verified published drawing")
        counts["incorrect" if issues else "correct"]+=1
        if issues:
            findings.append({"entry":key,"id":rec.get("id"),"issues":issues})
    counts["unexpected"]=sum(map(len,actual.values()))
    visible = [r for r in by_id.values() if r.get("stage")!="ARCHIVED"]
    source_maps={m["source"]["page"] for m in media.values() if m["kind"]=="SOURCE_MAP" and m.get("source",{}).get("sourceDocumentId")==ref["sourceVersionId"]}
    access=ref["access"]
    lat,lon=access["parkingLatLon"]
    def near_parking(rec):
        pt=(rec.get("spatial") or {}).get("point") or {}
        coordinates=pt.get("coordinates",[])
        return (rec.get("kind")=="PARKING" and pt.get("type")=="Point" and len(coordinates)>=2
                and abs(coordinates[0]-lon)<1e-5 and abs(coordinates[1]-lat)<1e-5)
    def variant_matches(v):
        candidates=[r for r in visible if words(r.get("name"))==words(v["name"])]
        if len(candidates)!=1:
            return False
        child,=candidates
        parent=by_id.get(child.get("variantOfId"),{})
        identity=(words((child.get("grade") or {}).get("value"))==words(v["grade"]) and
                  words(parent.get("name"))==words(v["parent"]) and child.get("parentId")==parent.get("parentId"))
        if not identity or not ref.get("routePolicy"):
            return identity
        original={item[0] for item in photos[(v["rock"],v["number"])]}
        photographs={p.get("originalSha256") for m in child["media"] if (p:=m.get("preparation"))
                     and p.get("sourceDocumentId")==ref["sourceVersionId"] and m.get("status")=="READY"}
        details=child.get("climb") or {}
        omissions=details.get("omissions",[])
        return bool(photographs&original and not details.get("drawings") and not details.get("processing") and
                    len(omissions)==1 and omissions[0]["element"]=="line" and omissions[0].get("reason")
                    and omissions[0].get("sourceDocumentId")==ref["sourceVersionId"]
                    and omissions[0].get("sourceSha256")==ref["originalSha256"]
                    and re.fullmatch(r"[0-9a-f]{64}",omissions[0].get("evidenceSha256","")))
    area_text=" ".join(words(json.dumps([r.get("description"),r.get("characteristics"),r.get("information")],
                                        ensure_ascii=False)) for r in visible if r["kind"]=="AREA")
    approaches=[r for r in visible if r["kind"]=="APPROACH"]
    context={"originalMaps":all(m["page"] in source_maps for m in ref["maps"]),
             "printedParking":any(near_parking(r) for r in visible),
             "walkMinutes":bool(approaches) and all((r.get("sourceAccess") or {}).get("minutes")==access["walkMinutes"] for r in approaches),
             "approachDescription":bool(approaches) and all(words(access["approachEvidence"]) in words(r.get("description")) for r in approaches),
             "safety":all(words(v) in area_text for v in access["safetyEvidence"]),
             "restrictionsAndConditions":all(words(f["value"]) in area_text for f in fields if len(f["path"])==1
                                             and f["field"] in ("restriction","conditions")),
             "styleRockLandingAndDryingTime":all(words(f["value"]) in area_text for f in fields if len(f["path"])==1
                                                  and f["field"] in ("style","rock_type","landing","drying_time")),
             "printedBoulderCount":all(re.search(r"N[º°O]\s+OF BOULDERS\s*[—:\-]?\s*"+re.escape(str(f["value"]))+r"\b",area_text)
                                       is not None for f in fields if len(f["path"])==1 and f["field"]=="boulder_count"),
             "inlineVariants":all(variant_matches(v) for v in ref["inlineVariants"])}
    return {"expected":len(expected),"ownerImports":len(snapshot["imports"]),**dict(counts),
            "missingEntries":missing,"findings":findings,"sourceContext":context}


def score_probe(ref, probe):
    panel, = (p for p in ref["panels"] if (p["page"],p["panel"],norm(p["rock"]))==(probe["page"],probe["panel"],norm(probe["rock"])))
    a=ref["annotation"]
    expected=panel["traces"][probe["number"]]
    actual=[[x*a["width"],y*a["height"]] for x,y in probe["points"]]
    error=distance(actual,expected)
    return {"page":probe["page"],"panel":probe["panel"],"rock":probe["rock"],"number":probe["number"],
            "recipe":probe["recipe"],"traceErrorPixels":round(error,1),"tolerancePixels":a["traceTolerancePixels"],
            "matched":error<=a["traceTolerancePixels"]}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--gold",type=Path,default=CURRENT_BAIA_REFERENCE)
    p.add_argument("--fields",type=Path,help="Defaults to the field file named in the inventory")
    for flag in ("run","output","token","ca","pdf"):
        p.add_argument("--"+flag,type=Path,required=True)
    p.add_argument("--origin",required=True)
    p.add_argument("--line-repair", type=Path)
    args=p.parse_args()
    ref=read_reference(args.gold)
    fields_blob=(args.fields or args.gold.with_name(ref["fieldReference"]["file"])).read_bytes()
    if sha256(fields_blob).hexdigest()!=ref["fieldReference"]["sha256"]:
        raise ValueError("field reference checksum mismatch")
    run=json.loads((args.run/"run.json").read_bytes())
    if (run["originalSha256"],run["versionId"])!=(ref["originalSha256"],ref["sourceVersionId"]):
        raise ValueError("run is for another edition")
    source=run["sourceId"]
    request=urllib.request.Request(args.origin+"/v1/climbing/sources/"+source+"/assembly-snapshot",
        headers={"Authorization":"Bearer "+args.token.read_text().strip()})
    with urllib.request.urlopen(request,context=ssl.create_default_context(cafile=str(args.ca)),timeout=15) as response:
        raw=response.read(32*1024*1024+1)
    if len(raw)>32*1024*1024:
        raise ValueError("snapshot exceeded bound")
    snapshot=json.loads(raw)
    if snapshot["sourceId"]!=source or snapshot!=json.loads((args.run/"owner-after.json").read_bytes()):
        raise ValueError("independent owner read differs from the measured run")
    reading=json.loads((args.run/"source-reading.json").read_bytes())
    problems=Counter((norm(e["rock"]),norm(e["number"])) for e in reading["problems"])
    expected={(norm(p["rock"]),n) for p in ref["panels"] for n in p["markers"]}
    fields=[json.loads(s) for s in fields_blob.splitlines()]
    ref_issues=reference_text_discrepancies(fields,args.pdf)
    owner=compare_owner(ref,fields,snapshot,reference_photos(ref,args.pdf))
    result={"referenceSha256":sha256(args.gold.read_bytes()).hexdigest(),"observationSha256":sha256(raw).hexdigest(),
            "sourceId":source,"versionId":run["versionId"],"originalSha256":run["originalSha256"],"owner":owner,
            "printedEntries":{"expected":len(expected),"matched":sum(problems[k]==1 for k in expected),
             "duplicates":sum(v>1 for v in problems.values()),"unexpected":len(problems.keys()-expected)},
            "sourceTopos":compare_photos(ref,reading),"referenceTextDiscrepancies":ref_issues}
    if args.line_repair:
        result["lineRepairProbe"]=score_probe(ref,json.loads(args.line_repair.read_bytes()))
    entries=result["printedEntries"]
    topos=result["sourceTopos"]["counts"]
    passed=(not ref_issues and owner["correct"]==owner["expected"] and not owner["unexpected"] and all(owner["sourceContext"].values())
            and entries["matched"]==entries["expected"] and not entries["duplicates"] and not entries["unexpected"]
            and topos.get("matched",0)==ref["lineAppearances"] and not topos.get("extra"))
    # A positive score covers these measured checks. Source-map rock placement, access text and
    # safety evidence still require inspection of the complete owner publication.
    result["measuredChecksPassed"]=passed
    result["verdict"]="measured_checks_passed_pending_full_source_review" if passed else "failed"
    args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n")
    print(json.dumps({**{k:owner[k] for k in ("expected","correct","missing","duplicated","incorrect","unexpected")},
                      "sourceTopos":result["sourceTopos"]["counts"]}))
    return 0 if passed else 1


if __name__=="__main__":
    raise SystemExit(main())
