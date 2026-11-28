"""Compare the frozen Baía inventory with an independent owner HTTP read and the source diagnostics."""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
from hashlib import sha256
import json
import math
from pathlib import Path
import ssl
import urllib.request

import numpy as np
import pypdfium2 as pdfium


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
                label_distance = math.dist(to_pixels(line["label"]),marker)
                trace_distance = distance([to_pixels(pt) for pt in line["points"]],p["traces"][number])
                detail.update(labelErrorPixels=round(label_distance,1),traceErrorPixels=round(trace_distance,1))
                if label_distance>ref["annotation"]["comparisonTolerancePixels"]:
                    result = "wrongLabel"
                elif trace_distance>ref["annotation"]["traceTolerancePixels"]:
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
                    for n in panel["markers"]:
                        result[(norm(panel["rock"]),n)].append((original_sha,frame,panel["traces"][n]))
    return result


def compare_drawings(ref, key, rec, media, expected):
    sketches = list((rec.get("climb") or {}).get("drawings",[]))
    failures = []
    for original, (l,t,r,b), hand_trace in expected[key]:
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
        if distance(pts,hand_trace)>a["traceTolerancePixels"]:
            failures.append("owner drawing departs from the printed line")
        if drawing.get("label") and norm(drawing["label"])!=key[1]:
            failures.append("wrong printed number on drawing")
    if sketches:
        failures.append("unmatched owner drawing")
    return failures


def words(value):
    return " ".join(norm(value).split())


def compare_owner(ref, fields, snapshot, photos):
    expected = set(photos)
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
    counts=Counter(dict(correct=0,missing=0,duplicated=0,incorrect=0,unexpected=0))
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
        if rec.get("kind")!="PROBLEM" or not item["complete"]:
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
                allowed=[words(value)] if value is not None or "PROJ" not in norm(fact["evidence"]) else ["","PROJ.","PROJ","PROJECT"]
                if grade not in allowed:
                    issues.append("wrong grade or project status")
            elif field=="quality":
                quality=((rec.get("ratings") or {}).get("quality") or {}).get("baseline") or {}
                characteristic=next((c.get("value",{}) for c in rec.get("characteristics",[]) if c.get("key")=="QUALITY"),{})
                if quality.get("stars",characteristic.get("stars") if isinstance(characteristic,dict) else None)!=len(value):
                    issues.append("wrong source quality")
            elif field in ("description","hazard"):
                extra=words(json.dumps(rec.get("information") or {},ensure_ascii=False)) if field=="hazard" else ""
                if (value is None and prose) or (value is not None and words(value) not in (prose+" "+extra)):
                    issues.append("wrong "+field)
        issues.extend(compare_drawings(ref,key,rec,media,photos))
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
        for child in visible:
            parent=by_id.get(child.get("variantOfId"),{})
            if (words(child.get("name"))==words(v["name"]) and words((child.get("grade") or {}).get("value"))==words(v["grade"])
                    and words(parent.get("name"))==words(v["parent"]) and child.get("parentId")==parent.get("parentId")):
                return True
        return False
    context={"originalMaps":all(m["page"] in source_maps for m in ref["maps"]),
             "printedParking":any(near_parking(r) for r in visible),
             "walkMinutes":any(r.get("kind")=="APPROACH" and (r.get("sourceAccess") or {}).get("minutes")==access["walkMinutes"] for r in visible),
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
    for flag in ("gold","fields","run","output","token","ca","pdf"):
        p.add_argument("--"+flag,type=Path,required=True)
    p.add_argument("--origin",required=True)
    p.add_argument("--line-repair", type=Path)
    args=p.parse_args()
    ref=json.loads(args.gold.read_bytes())
    fields_blob=args.fields.read_bytes()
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
    owner=compare_owner(ref,[json.loads(s) for s in fields_blob.splitlines()],snapshot,reference_photos(ref,args.pdf))
    result={"referenceSha256":sha256(args.gold.read_bytes()).hexdigest(),"observationSha256":sha256(raw).hexdigest(),
            "sourceId":source,"versionId":run["versionId"],"originalSha256":run["originalSha256"],"owner":owner,
            "printedEntries":{"expected":len(expected),"matched":sum(problems[k]==1 for k in expected),
             "duplicates":sum(v>1 for v in problems.values()),"unexpected":len(problems.keys()-expected)},
            "sourceTopos":compare_photos(ref,reading)}
    if args.line_repair:
        result["lineRepairProbe"]=score_probe(ref,json.loads(args.line_repair.read_bytes()))
    entries=result["printedEntries"]
    topos=result["sourceTopos"]["counts"]
    passed=(owner["correct"]==owner["expected"] and not owner["unexpected"] and all(owner["sourceContext"].values())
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
