"""Compare the main-face source readings and receiver publications to the frozen original photographs."""
import argparse
from functools import lru_cache
import hashlib
import io
import json
from pathlib import Path
from zipfile import ZipFile

import numpy as np
from PIL import Image

from numbered_web_photo import verified_number
from verify_foreground_photo import read
from verify_website_caption_faces import sealed
from verify_website_receiver import publication_check
from website_photo_reference import ordered_line_error


REFERENCE = "3068d42ff7b54e5f774c9f0e5f898a567e077270d6226fe7191210613f1a4fce"
WARMUP_REFERENCES = (
    ("cabo-moedinhas-warmup-v1.json", "0ce09392cf11afc22a4788fd76da5b9c8cfcfbb3549a484e7a407495a41e5f26"),
    ("cabo-moedinhas-warmup-v2.json", "84bbc061bd63c886bba1d802b831a280efc662c4542ef6f271f90bd73362cf28"),
)


def load(path):
    return json.loads(path.read_bytes())


def score_source(ref, directory, sector, before):
    plates = {p["slot"]:p for p in ref["plates"]}
    observations = {n:load(directory/f"slot-{n:02d}.json") for n in [*plates,8]}
    records = {r["record"]["id"]:r["record"] for r in before["records"]}
    present = {records[v["id"]]["name"] for v in before["imports"] if records[v["id"]]["kind"]=="ROUTE"
               and records[records[v["id"]]["parentId"]]["name"]==ref["place"]}
    rows = []
    for entry in sector["tableClimbs"]:
        label = entry["label"]
        if entry["place"]!=ref["place"] or entry["name"] in present:
            continue
        views = []
        for n,number in sorted({(l["slot"],l["label"]) for l in entry["legends"]}):
            if n not in observations:
                raise ValueError(f"Missing original-photo reading for gallery slot {n}")
            observed = observations[n]
            plate = plates.get(n,{})
            if plate and (observed["originalSha256"],observed["pixels"])!=(plate["originalSha256"],plate["pixels"]):
                raise ValueError("Source reading refers to a different photograph")
            lines = [v for v in observed["lines"] if v["label"]==number]
            holds = [v for v in observed.get("held",[]) if v.get("label")==number]
            markers = [m for m in observed["marks"] if m.get("label")==number and verified_number(m)]
            item = {"slot":n,"localNumber":number,"verifiedNumbers":len(markers),"completeLines":len(lines),
                    "holds":sorted({v.get("code") or v.get("reason") or "unresolved_ink" for v in holds})}
            control = plate.get("routes",{}).get(label)
            if control:
                tol = ref["toleranceAtWidth1000"]
                width,height = observed["pixels"]
                frame = np.array([1000,1000*height/width])
                factor = 1000/ref["measurementWidth"]
                item["numberError"] = min((round(float(np.linalg.norm(frame*[m["x"],m["y"]]-
                            factor*np.array(control["number"]))),3) for m in markers),default=None)
                partial = [h for h in holds if h.get("code")=="unresolved_traverse_continuation"]
                measured = lines[0] if len(lines)==1 else partial[0] if len(partial)==1 else {}
                parts = measured.get("pitchSegments") or ([measured["points"]] if measured.get("points") else [])
                item["segmentErrors"] = [ordered_line_error(np.array(p)*factor,np.asarray(v)*frame,tol)
                                         for p,v in zip(control["segments"],parts)]
                item["comparedSegments"] = len(item["segmentErrors"])
                item["withinTolerance"] = (item["comparedSegments"]==len(control["segments"]) and
                   all(err is not None and err<=tol for err in item["segmentErrors"]) and
                   item["numberError"] is not None and item["numberError"]<=tol)
                item["sourceGradeReadings"] = [w["text"] for w in observed["printing"] if w.get("printedLabel")==number]
            views.append(item)
        rows.append({"number":label,"name":entry["name"],"views":views})
    return rows


def score_warmup(reference_dir, reading):
    results = []
    for filename, sha in WARMUP_REFERENCES:
        ref = sealed(reference_dir/filename,sha)
        if (reading["slot"],reading["originalSha256"],reading["pixels"]) != (ref["slot"],ref["originalSha256"],ref["pixels"]):
            raise ValueError("Warm-up reading refers to a different original photograph")
        w,h = ref["pixels"]
        frame = np.array([1000,1000*h/w])
        scale = 1000/ref["measurementWidth"]
        tol = ref["toleranceAtWidth1000"]
        rows = []
        for number,control in ref["routes"].items():
            lines = [line["points"] for line in reading["lines"] if line["label"]==number]
            marks = [m for m in reading["marks"] if m["label"]==number and verified_number(m)]
            err = ordered_line_error(np.array(control["points"])*scale,np.asarray(lines[0])*frame,tol) if len(lines)==1 else None
            number_err = round(float(np.linalg.norm(frame*[marks[0]["x"],marks[0]["y"]]-scale*np.array(control["number"]))),3) if len(marks)==1 else None
            passed = err is not None and number_err is not None and max(err,number_err)<=tol
            rows.append({"number":number,"lineError":err,"numberError":number_err,"passed":passed})
        results.append({"referenceSha256":sha,"originalSha256":ref["originalSha256"],"routes":rows,
                        "passed":sum(v["passed"] for v in rows)})
    return results


def drawings(record):
    images = {m["assetId"]:m for m in record["media"] if m.get("imageView")}
    pairs = {}
    for draw in record["climb"]["drawings"]:
        clean = images[draw["photoId"]]
        if clean["sha256"]!=draw["photoSha256"] or clean["imageView"]["role"]!="CLEANED":
            raise ValueError("Drawing cites a different cleaned image")
        key = (clean["imageView"]["originalSha256"],draw["label"])
        if key in pairs:
            raise ValueError("Duplicate drawing for one original and number")
        pairs[key] = (draw,clean)
    return pairs


def score_owner(ref, args, before):
    snapshot = load(args.snapshot)
    if snapshot["sourceId"]!=before["sourceId"]:
        raise ValueError("Receiver source changed")
    records = {r["record"]["id"]:r["record"] for r in snapshot["records"]}
    previous = {r["record"]["id"]:r["record"] for r in before["records"]}
    heads = {h["climb_id"]:h for h in snapshot["heads"]}
    deliveries = {d["climbId"]:d for d in sorted(load(args.receipts)["deliveries"],key=lambda d:d["revision"])}
    if heads.keys()!=deliveries.keys() or heads.keys()!={i["id"] for i in snapshot["imports"]}:
        raise ValueError("Receiver heads, imports and receipts disagree")
    for cid,d in deliveries.items():
        if (d["receipt"]["climbId"],d["receipt"]["payloadSha256"],d["revision"])!=(cid,d["payloadSha256"],int(heads[cid]["revision"])):
            raise ValueError("Receipt does not bind the measured revision")
    tapes = {}
    for row in args.tapes.read_text().splitlines():
        tape = json.loads(row)
        key = tuple(tape[k] for k in ("climb","revision","png","background"))
        if key in tapes:
            raise ValueError("Duplicate native recording")
        tapes[key] = tape
    media = {m["id"]:m for rec in records.values() for m in rec["media"]}
    @lru_cache(maxsize=12)
    def body(origin, path, token):
        data = read(origin,path,token,args.ca,32*1024**2)
        if hashlib.sha256(data).hexdigest()!=path.rsplit("/",1)[1]:
            raise ValueError("Receiver bytes differ from their digest")
        return data
    def photo(m):
        return body(args.catalog,"/v1/rockdev-projections/source-maps/"+m["assetId"]+"/"+m["sha256"],args.projection_token)
    def thumbnail(raw):
        with Image.open(io.BytesIO(raw)) as im:
            return np.asarray(im.convert("RGB").resize((192,144),Image.Resampling.LANCZOS),np.int16)
    warmup = None
    plates = ref["plates"]
    if args.warmup_references:
        filename,sha = WARMUP_REFERENCES[-1]
        warmup = sealed(args.warmup_references/filename,sha)
        plates = [*plates,warmup]
    with ZipFile(args.archive) as z:
        originals = {}
        for p in plates:
            raw = z.read("sha256/"+p["originalSha256"])
            if hashlib.sha256(raw).hexdigest()!=p["originalSha256"]:
                raise ValueError("Frozen publisher image differs from the reference")
            originals[p["slot"]] = thumbnail(raw)
    before_ids = {v["id"] for v in before["imports"]}
    tol = ref["toleranceAtWidth1000"]
    prior = {"missingIds":sorted(before_ids-heads.keys()),"unchangedTraces":0,"changedTraces":[],"changedBackgrounds":[],
             "refreshedPublicationChecks":[]}
    for cid in sorted(before_ids & heads.keys()):
        now = drawings(records[cid])
        for key,(old,background) in drawings(previous[cid]).items():
            new,image = now.get(key,({},{}))
            if new.get("points")!=old["points"]:
                prior["changedTraces"].append([cid,*key])
                continue
            prior["unchangedTraces"] += 1
            if image["sha256"]!=background["sha256"]:
                prior["changedBackgrounds"].append([cid,*key])
                if args.changed_regressions:
                    with Image.open(io.BytesIO(photo(image))) as cleaned:
                        size = cleaned.size
                    frame = np.array([1000,round(1000*size[1]/size[0])])
                    accepted = np.array([[p["x"],p["y"]] for p in old["points"]])*frame
                    row = {"climbId":cid,"receiverOriginalSha256":key[0],"number":key[1]}
                    publication_check(row,args,body,media,image,cid,size,accepted,frame,tol,tapes)
                    pub = row.get("publication",{})
                    row["passed"] = bool(pub.get("inkError") is not None and
                        max(pub["inkError"],pub["bottomAnchorError"])<=tol and row.get("nativeRecording",{}).get("passed"))
                    prior["refreshedPublicationChecks"].append(row)
    def appearance(cid, number, pairs, images, plate, line, measurement_width):
        slot = plate["slot"]
        result = {"slot":slot,"originalSha256":plate["originalSha256"],"passed":False}
        candidates = [(draw,clean) for (sha,label),(draw,clean) in pairs.items() if label==number and sha in images
                      and np.abs(thumbnail(photo(images[sha]))-originals[slot]).mean()<=3.5]
        if len(candidates)!=1:
            result["issue"]="missing_or_ambiguous_stored_drawing"
            return result
        draw,clean = candidates[0]
        raw = photo(clean)
        with Image.open(io.BytesIO(raw)) as im:
            size = im.size
        frame = np.array([1000,round(1000*size[1]/size[0])])
        hand = np.asarray(line)*1000/measurement_width
        pts = np.array([[p["x"],p["y"]] for p in draw["points"]])*frame
        error = ordered_line_error(hand,pts,tol)
        result.update(storedLineError=error,preparation=clean["preparation"]["verificationId"])
        publication_check(result,args,body,media,clean,cid,size,hand,frame,tol,tapes)
        pub = result.get("publication",{})
        result["passed"]=bool(error is not None and error<=tol and pub.get("inkError") is not None and
            max(pub["inkError"],pub["bottomAnchorError"])<=tol and result.get("nativeRecording",{}).get("passed"))
        return result

    def check(number, name, place, ids, expected, grade_check):
        out = {"name":name,"place":place,"number":number,"received":len(ids)==1,"appearances":[],"passed":False}
        if len(ids)!=1:
            return out
        cid, = ids
        rec = records[cid]
        out.update(climbId=cid,payloadSha256=deliveries[cid]["payloadSha256"],newAtReceiver=cid not in before_ids)
        grade = rec.get("grade") or (rec.get("gradeConversion") or {}).get("source")
        findings = rec.get("sourceGradeFindings",[])
        out.update(grade=grade,gradeFindings=findings)
        out["gradePassed"] = grade_check(grade,findings)
        images = {m["sha256"]:m for m in rec["media"] if (m.get("imageView") or {}).get("role")=="ORIGINAL"}
        pairs = drawings(rec)
        out["appearances"] = [appearance(cid,number,pairs,images,plate,line,width) for plate,line,width in expected]
        out["geometryPassed"] = len(pairs)==len(expected) and all(v["passed"] for v in out["appearances"])
        out["passed"] = out["newAtReceiver"] and out["geometryPassed"] and out["gradePassed"]
        return out

    checked = []
    for number,spec in ref["routes"].items():
        if "catalogueGrade" not in spec:
            continue
        ids = [cid for cid in heads if records[cid]["kind"]=="ROUTE" and records[cid].get("name")==spec["name"]
               and records[records[cid]["parentId"]]["name"]==ref["place"]]
        def exact_grade(grade, findings):
            if spec["catalogueGrade"]==spec["photoGrade"]:
                return bool(grade and grade["value"]==spec["photoGrade"] and not any(f["kind"]=="unclear" for f in findings))
            return grade is None and any(f["kind"]=="unclear" and f["printed"]==spec["catalogueGrade"] for f in findings)
        expected = [(p,p["routes"][number]["segments"][0],ref["measurementWidth"]) for p in ref["plates"]]
        checked.append(check(number,spec["name"],ref["place"],ids,expected,exact_grade))
    if warmup:
        for number,control in warmup["routes"].items():
            ids = [cid for cid in heads if records[cid]["kind"]=="PROBLEM" and records[cid].get("printedLabel")==number and
                   records[records[cid]["parentId"]]["name"]==warmup["title"]]
            row = check(number,None,"Moedinhas",ids,[(warmup,control["points"],warmup["measurementWidth"])],
                        lambda grade,findings: grade is None)
            if len(ids)==1:
                rec = records[ids[0]]
                parent = records[rec["parentId"]]
                omissions = {v["element"] for v in rec["climb"]["omissions"]
                             if v["sourceSha256"]==warmup["sourceArchiveSha256"] and v.get("assessmentId")}
                row["omissionsPassed"] = (not rec.get("name") and {"name","location"}<=omissions and
                                           not any((v.get("spatial") or {}).get("point") for v in (rec,parent)))
                row["passed"] = row["passed"] and row["omissionsPassed"]
            checked.append(row)
    return {"guideClimbs":sum(records[c]["kind"]!="PITCH" for c in heads),"pitchChildren":sum(records[c]["kind"]=="PITCH" for c in heads),
            "previous":prior,"targets":checked}


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("reference","before","readings","sector","output"):
        parser.add_argument("--"+name,type=Path,required=True)
    for name in ("snapshot","receipts","tapes","archive","ca","projection-token","rockdev-token"):
        parser.add_argument("--"+name,type=Path)
    for name in ("catalog","rockdev"):
        parser.add_argument("--"+name)
    parser.add_argument("--warmup-references",type=Path)
    parser.add_argument("--changed-regressions",action="store_true")
    args = parser.parse_args()
    ref = sealed(args.reference,REFERENCE)
    before = load(args.before)
    result = {"referenceSha256":REFERENCE,"cohort":score_source(ref,args.readings,load(args.sector),before)}
    if args.warmup_references:
        result["moedinhasSourcePhoto"] = score_warmup(args.warmup_references,load(args.readings/"slot-15.json"))
    if args.snapshot:
        result["receiver"] = score_owner(ref,args,before)
    args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n")
