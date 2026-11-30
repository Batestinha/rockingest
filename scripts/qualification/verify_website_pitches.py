"""Compare photographed multipitch routes, child records and publications to their frozen originals."""
import hashlib
import io
import json
import re
from pathlib import Path
from urllib.error import HTTPError
from zipfile import ZipFile

import cv2
import numpy as np
from PIL import Image

from website_photo_reference import ordered_line_error


REFERENCE_SHA="81cbdb1ac9533aa2232bda39923b171cc4e093eec40f4159ffed17502ade9e71"
CORRECTION_SHA="e2cd2f131e8e40ab6fb15cce71cd9ec7ca6ed4aebe5be8476dfa6b96030ab12f"
TRANSFER_SHA="2cf7cf11a669572cee6aae9581b329b6eae5e0d9a5e9c969dcb0db24d008ac76"


def reference(gold, revision=1, transfer=False):
    def frozen(name, digest):
        raw=(gold/name).read_bytes()
        if hashlib.sha256(raw).hexdigest()!=digest:
            raise ValueError(f"Wrong frozen reference for {name}")
        return json.loads(raw)
    result=frozen("cabo-espinhaco-multipitch-v1.json",REFERENCE_SHA)
    if revision==2:
        change=frozen("cabo-espinhaco-multipitch-v2.json",CORRECTION_SHA)
        plate=next(p for p in result["plates"] if p["slot"]==change["slot"])
        if change["baseSha256"]!=REFERENCE_SHA or change["originalSha256"]!=plate["sha256"]:
            raise ValueError("Photo correction belongs to another original")
        idx=plate["naturalRockControls"].index(change["formerRockControl"])
        plate["naturalRockControls"][idx]=change["bareRockControl"]
        plate["printedGradeControl"]=change["printedGrade"]
    elif revision!=1:
        raise ValueError("Unknown multipitch reference version")
    if transfer:
        extra=frozen("cabo-espinhaco-miradouro-v1.json",TRANSFER_SHA)
        number=extra["catalogueNumber"]
        if result["routes"][number]!=extra["route"] or result["sourceArchiveSha256"]!=extra["sourceArchiveSha256"]:
            raise ValueError("Reserved route belongs to a different source edition")
        for plate in result["plates"]:
            matched,=(p for p in extra["plates"] if p["sha256"]==plate["sha256"] and p["frame"]==plate["frame"])
            plate["routes"][number]=matched["routes"][number]
    return result


def pitch_drawing_errors(pitches, photo, route, frame, tolerance):
    """Compare each acknowledged child's drawing to its own interval between source belays."""
    points = np.asarray(route["points"], dtype=float)
    boundaries = [points[0], *route["belays"], points[-1]]
    indices = [int(np.linalg.norm(points - point, axis=1).argmin()) for point in boundaries]
    if sorted(set(indices)) != indices:
        raise ValueError("Source belays must be ordered along the frozen route")
    if len(pitches) != len(indices) - 1:
        return []
    errors = []
    for pitch, start, end in zip(pitches, indices, indices[1:]):
        drawings = [line for line in (pitch or {}).get("climb", {}).get("drawings", [])
                    if line["photoId"] == photo["assetId"] and line["photoSha256"] == photo["sha256"]
                    and line.get("label") == route["localLabel"]]
        if len(drawings) != 1:
            errors.append(None)
            continue
        measured = np.array([[p["x"], p["y"]] for p in drawings[0]["points"]]) * frame
        errors.append(ordered_line_error(points[start:end+1], measured, tolerance))
    return errors


def clean_check(original,clean,plate,route):
    size=tuple(plate["frame"])
    def pixels(data):
        with Image.open(io.BytesIO(data)) as im:
            return np.asarray(im.convert("RGB").resize(size,Image.Resampling.LANCZOS),np.int16)
    a,b=pixels(original),pixels(clean)
    region=np.zeros(a.shape[:2],np.uint8)
    cv2.polylines(region,[np.round(route["points"]).astype(np.int32)],False,1,4)
    green=lambda x:(x[:,:,1]>x[:,:,0]+25)&(x[:,:,1]>x[:,:,2]+16)
    selected=green(a)&(region!=0)
    fraction=float(green(b)[selected].mean()) if selected.any() else None
    errors=[]
    for x,y in plate["naturalRockControls"]:
        roi=np.s_[round(y)-2:round(y)+3,round(x)-2:round(x)+3]
        errors.append(round(float(np.abs(a[roi]-b[roi]).mean()),3))
    result={"remainingRouteInk":fraction,"naturalRockMeanErrors":errors,
            "passed":fraction is not None and fraction<=.15 and all(v<=5 for v in errors)}
    if control:=plate.get("printedGradeControl"):
        x,y,u,v=np.rint(control["box"]).astype(int)
        white=lambda im:(im.min(axis=2)>=207)&(np.ptp(im,axis=2)<=37)
        ink=white(a[y:v,x:u])
        remaining=float(white(b[y:v,x:u])[ink].mean()) if ink.any() else None
        result["printedGrade"]={"text":control["text"],"sourceInkPixels":int(ink.sum()),"remainingFraction":remaining}
        result["passed"] &= remaining is not None and remaining<=control["maximumRemainingInkFraction"]
    return result


def appearance_passed(obs, count, tolerance):
    pitches=obs.get("pitchDrawingErrorsPixels",[])
    errors=[obs.get("ownerDrawingErrorPixels"),*pitches,
            *(obs.get("publication",{}).get(k) for k in ("inkError","bottomAnchorError"))]
    return (len(pitches)==count and all(e is not None and e<=tolerance for e in errors)
            and obs["cleanup"]["passed"] and obs.get("nativeRecording",{}).get("passed",False))


def pitch_grade(cell):
    qualifiers=re.fullmatch(r"(?:(.+?)/)?(A[0-5][+-]?)\s*\(([^)]+)\)",cell)
    if qualifiers:
        obligatory,aid,free=qualifiers.groups()
        return free,aid,obligatory
    return cell,None,None


def measured_source_views(directory, plates, number, tolerance):
    results = []
    for plate in plates:
        expected = plate["routes"].get(number)
        if not expected or "points" not in expected:
            continue
        reading = json.loads((directory / f"slot-{plate['slot']:02d}.json").read_bytes())
        if reading["originalSha256"] != plate["sha256"]:
            raise ValueError("Optical reading cites a different source photo")
        label = expected["localLabel"]
        lines = [line for line in reading["lines"] if line["label"] == label]
        result = {"slot":plate["slot"], "localLabel":label, "sourceSha256":plate["sha256"],
                  "expectedFoot":expected["points"][0], "expectedBelays":expected["belays"],
                  "expectedTop":expected["points"][-1], "candidateLines":len(lines)}
        if len(lines) == 1:
            frame = np.array(plate["frame"])
            points = np.array(lines[0]["points"]) * frame
            result["orderedTraceErrorPixels"] = ordered_line_error(expected["points"], points, tolerance)
            result["measuredFoot"] = points[0].round(3).tolist()
            result["measuredTop"] = points[-1].round(3).tolist()
            parts = lines[0].get("pitchSegments", [])
            result["belayErrorsPixels"] = [
                round(float(np.linalg.norm(np.array(part[-1])*frame-station)),3)
                for part,station in zip(parts[:-1],expected["belays"])]
        results.append(result)
    return results


def audit(args,records,imports,latest,sector,media_body,media,tapes,publication_check):
    ref=reference(args.gold,getattr(args,"pitch_reference",1),getattr(args,"transfer_score",False))
    traced={number for plate in ref["plates"] for number,route in plate["routes"].items() if "points" in route}
    originals={}
    with ZipFile(args.archive) as archive:
        for plate in ref["plates"]:
            buf=archive.read("sha256/"+plate["sha256"])
            if hashlib.sha256(buf).hexdigest()!=plate["sha256"]:
                raise ValueError("Wrong source photograph")
            with Image.open(io.BytesIO(buf)) as im:
                originals[plate["slot"]]=np.asarray(im.convert("RGB").resize((270,180),Image.Resampling.LANCZOS),np.int16)
    def body(m):
        path="/v1/rockdev-projections/source-maps/"+m["assetId"]+"/"+m["sha256"]
        return media_body(args.catalog,path,args.projection_token)
    by_original={}
    def slot_for(m):
        if m["sha256"] not in by_original:
            with Image.open(io.BytesIO(body(m))) as im:
                sample=np.asarray(im.convert("RGB").resize((270,180),Image.Resampling.LANCZOS),np.int16)
            matches=[slot for slot,img in originals.items() if np.abs(sample-img).mean()<3]
            by_original[m["sha256"]]=matches[0] if len(matches)==1 else None
        return by_original[m["sha256"]]
    cliffs={v["id"] for v in records.values() if v["kind"]=="CLIFF" and v["name"]==ref["subsector"] and v["parentId"]==sector["id"]}
    checks=[]
    for number,expected in ref["routes"].items():
        owners=[r for k,r in records.items() if k in imports and r["kind"]=="ROUTE" and
                r["parentId"] in cliffs and r["name"]==expected["name"]]
        out={"subsector":ref["subsector"],"number":number,"name":expected["name"],"owners":len(owners),
             "expectedViews":expected["views"],"appearances":[],"missingAppearances":list(expected["views"]),"matchesReference":False,
             "auditOutcome":"missing_receipt" if not owners else "ambiguous_owner"}
        if number in traced:
            out["sourceTraceComparison"]=measured_source_views(
                args.readings,ref["plates"],number,ref["tolerancePixels"])
        checks.append(out)
        if len(owners)!=1:
            continue
        record=owners[0];cid=record["id"];out.update(climbId=cid,deliveryId=latest[cid]["idempotencyKey"])
        structure=record["route"];pitch_ids=structure["pitchIds"]
        pitches=[records.get(k) for k in pitch_ids]
        clean={m["assetId"]:m for m in record["media"] if (m.get("imageView") or {}).get("role")=="CLEANED"}
        source={m["sha256"]:m for m in record["media"] if (m.get("imageView") or {}).get("role")=="ORIGINAL"}
        seen=[]
        for line in record["climb"]["drawings"]:
            m=clean.get(line["photoId"])
            if not m or m["sha256"]!=line["photoSha256"]:
                out["appearances"].append({"issue":"unmatched_cleaned_photo","passed":False});continue
            orig=source.get(m["imageView"]["originalSha256"])
            if not orig:
                out["appearances"].append({"issue":"cleaned_photo_has_no_original", "passed":False})
                continue
            try:
                slot=slot_for(orig)
            except HTTPError as exc:
                if exc.code not in (404,410):
                    raise
                out["appearances"].append({"issue":"original_unavailable", "sha256":orig["sha256"],
                                           "httpStatus":exc.code, "passed":False})
                continue
            seen.append(slot)
            plate=next((p for p in ref["plates"] if p["slot"]==slot and number in p["routes"]),None)
            obs={"slot":slot,"printedLabel":line.get("label"),"originalMediaSha256":orig["sha256"],
                 "cleanedMediaSha256":m["sha256"],"passed":False};out["appearances"].append(obs)
            if not plate:
                continue
            route=plate["routes"][number]
            if line.get("label")!=route["localLabel"]:
                obs["issue"]="incorrect_photo_local_identity";continue
            if "points" not in route:
                obs["presenceConfirmed"]=True;continue
            frame=np.array(plate["frame"]);tol=ref["tolerancePixels"]
            points=np.array([[v["x"],v["y"]] for v in line["points"]])*frame
            obs["ownerDrawingErrorPixels"]=ordered_line_error(route["points"],points,tol)
            pitch_errors=pitch_drawing_errors(pitches,m,route,frame,tol)
            obs["pitchDrawingErrorsPixels"]=pitch_errors
            data=body(m)
            original_data=body(orig)
            obs["cleanup"]=clean_check(original_data,data,plate,route)
            with Image.open(io.BytesIO(data)) as im:size=im.size
            png=args.png_dir/(plate["sha256"]+".png") if args.png_dir else None
            if args.png_dir:
                (args.png_dir/("clean-"+m["sha256"]+".jpg")).write_bytes(data)
                (args.png_dir/("original-"+orig["sha256"]+".jpg")).write_bytes(original_data)
            publication_check(obs,args,media_body,media,m,cid,size,route["points"],frame,tol,tapes,png=png)
            obs["passed"]=appearance_passed(obs,len(route["belays"])+1,tol)
        out["missingAppearances"]=sorted(set(expected["views"])-set(seen))
        out["statedPitchCount"]=structure["statedPitchCount"]
        out["pitchSequenceComplete"]=structure["pitchSequenceComplete"]
        out["pitches"]=[{"id":p["id"],"ownerRoute":p["climb"]["routeId"],
                         "free":(p.get("grade") or {}).get("value"),"aid":p["roped"]["aidGrade"],
                         "obligatory":(p["roped"].get("obligatoryGrade") or {}).get("value")} for p in pitches if p]
        out["auditOutcome"]="missing_source_view" if out["missingAppearances"] else "presence_only"
        if number not in traced:
            continue
        grades=[pitch_grade(g) for g in expected["pitchGrades"]]
        out["pitchOrderPassed"]=bool(structure["pitchSequenceComplete"] and len(pitches)==structure["statedPitchCount"]==len(grades)
                and len(set(pitch_ids))==len(grades) and all(p and p["id"] in imports and p["kind"]=="PITCH" and
                p["climb"]["routeId"]==cid and ((p.get("grade") or {}).get("value"),p["roped"]["aidGrade"],
                (p["roped"].get("obligatoryGrade") or {}).get("value"))==grade
                for p,grade in zip(pitches,grades)))
        out["matchesReference"]=bool(out["pitchOrderPassed"] and sorted(seen,key=str)==sorted(expected["views"],key=str)
                and all(v["passed"] for v in out["appearances"]))
        out["auditOutcome"]="passed" if out["matchesReference"] else "failed"
    return checks
