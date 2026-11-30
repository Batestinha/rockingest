"""Score every preselected single-pitch climb against the original photograph and the owner."""

import hashlib
import io
import json
from zipfile import ZipFile

import numpy as np
from PIL import Image

from compare_foreground_guide import distance, verified_unnamed
from verify_website_pitches import clean_check
from website_photo_reference import ordered_line_error


REFERENCE = "87728bee170865dd5e226a2964c30958adb9b947a22c8482f43d4dc1f8735e97"
PRIOR = "f259b4134636ebae37bb2f3a666ff0c0fb4a57a0a209545628a5be0d15a227a3"


def sealed(path, digest):
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("Caption face control differs from its pre-trial freeze")
    return json.loads(raw)


def optical_grade(observations, subject, plate, label, route):
    matches = [v for v in observations if v["subject"]==subject and v["slot"]==plate["slot"] and
               v["label"]==label and v["originalSha256"]==plate["originalSha256"]]
    if len(matches)!=1:
        return {"passed":False,"observations":matches}
    (word,) = matches
    box = np.array(word["box"])*np.tile(plate["frame"],2)
    target = np.array(route["gradeBox"])
    common = np.maximum(0,np.minimum(box[2:],target[2:])-np.maximum(box[:2],target[:2]))
    overlap = np.prod(common)/max(1,np.prod(box[2:]-box[:2]))
    center = (box[2:]+box[:2])/2
    inside = np.all((target[:2]<=center)&(center<=target[2:]))
    return {"text":word["photoGrade"],"legend":word["legendGrade"],"observedBox":box.tolist(),
            "fractionInReferenceBox":round(float(overlap),3),
            "passed":bool(inside and overlap>=.8 and word["photoGrade"]==route["photoGrade"]
                          and word["legendGrade"]==route["tableGrade"])}


def preview(raw):
    with Image.open(io.BytesIO(raw)) as im:
        return im.size,np.asarray(im.convert("RGB").resize((270,180),Image.Resampling.LANCZOS),dtype=np.int16)


def audit(args, trial, foreground, serial, records, imports, latest, sector, media_body, all_media, tapes, publication):
    ref = sealed(args.gold/"cabo-espinhaco-caption-faces-v1.json",REFERENCE)
    if ref["sourceArchiveSha256"]!=trial["sourceArchiveSha256"] or ref["linkedMapSha256"]!=foreground["linkedMap"]["sha256"]:
        raise ValueError("Caption reference cites another guide or linked map")
    prior = sealed(args.caption_prior,PRIOR)
    return score_faces(ref,args,trial,foreground,serial,records,imports,latest,sector,media_body,all_media,tapes,publication),prior,ref


def score_faces(ref, args, trial, foreground, serial, records, imports, latest, sector, media_body, all_media, tapes, publication):
    sources = {(s["place"],s["number"]):s for s in serial["subjects"]}
    assemblies = {row["subjectId"]:row for row in foreground["nativeAssemblies"]}
    original = {}
    with ZipFile(args.archive) as archive:
        for plate in ref["plates"]:
            sha = plate["originalSha256"]
            raw = archive.read("sha256/"+sha)
            if hashlib.sha256(raw).hexdigest()!=sha:
                raise ValueError("Photograph differs from the frozen original")
            original[plate["slot"]] = preview(raw)[1]
    def media(m):
        path="/v1/rockdev-projections/source-maps/"+m["assetId"]+"/"+m["sha256"]
        data=media_body(args.catalog,path,args.projection_token)
        if len(data)!=m["byteSize"]:
            raise ValueError("Native asset size differs from receipt")
        return data

    checks=[]
    for plate in ref["plates"]:
        slot,place=plate["slot"],plate["place"]
        point=plate["location"].get("point")
        positions=[v for v in foreground["linkedMap"]["positions"] if v["place"]==place and v["kind"]=="cliff"]
        map_ok=(not positions if point is None else len(positions)==1 and
                positions[0]["sourceName"]==plate["location"]["marker"] and positions[0]["point"]==point)
        reading=json.loads((args.readings/f"slot-{slot:02d}.json").read_bytes())
        if reading["originalSha256"]!=plate["originalSha256"]:
            raise ValueError("Optical reading used another photograph")
        for number,route in plate["routes"].items():
            source=sources[place,number]
            sid=source["subjectId"]
            attempt=assemblies[sid]
            cid=attempt["climbId"]
            word=optical_grade(foreground["printedGradeReadings"],sid,plate,number,route)
            frame=np.array(plate["frame"])
            tolerance=ref["tolerancePixels"]
            candidates=[v for v in reading.get("lines",[]) if v["label"]==number]
            proposal_error=None
            stroke=None
            if len(candidates)==1:
                expected=np.asarray(route["points"])
                points=np.array(candidates[0]["points"])*frame
                proposal_error=ordered_line_error(expected,points,tolerance)
                stroke={"expectedStart":expected[0].tolist(),"measuredStart":points[0].round(3).tolist(),
                        "expectedTop":expected[-1].tolist(),"measuredTop":points[-1].round(3).tolist(),
                        "startErrorPixels":round(float(np.linalg.norm(points[0]-expected[0])),3),
                        "topErrorPixels":round(float(np.linalg.norm(points[-1]-expected[-1])),3),
                        "pathDistancePixels":round(distance(expected,points),3),"orderedPathPassed":proposal_error is not None}
            checks.append(out:={"subsector":place,"number":number,"name":route["name"],"slot":slot,"subjectId":sid,
                  "candidateClimbId":cid,"received":cid in imports,"matchesReference":False,"sourceTraceErrorPixels":proposal_error,
                  "sourceStrokeComparison":stroke,
                  "photoGrade":word,"tableGrade":route["tableGrade"],"expectedPhotoGrade":route["photoGrade"],"mapEvidencePassed":map_ok,
                  "expectedPoint":point,"observedLocation":positions,"assemblyMissing":attempt["missing"],"assemblyErrors":attempt["errors"],
                  "photoPreparationHolds":[v["reason"] for v in foreground["photoPreparation"].get("held",[]) if v["slot"]==slot],
                  "appearances":[],"auditOutcome":"missing_receipt"})
            if cid not in imports:
                continue
            record=records[cid]
            parent=records.get(record["parentId"],{})
            out.update(climbId=cid,deliveryId=latest[cid]["idempotencyKey"],ownerComplete=imports[cid],auditOutcome="failed")
            coord=((parent.get("spatial") or {}).get("point") or {}).get("coordinates")
            parent_ok=(point is not None and map_ok and parent.get("kind")=="CLIFF" and parent.get("name")==place and
                       parent.get("parentId")==sector["id"] and coord==point)
            identity=(record["kind"]=="ROUTE" and (record["name"] or None)==route["name"] and
                      record["route"]["statedPitchCount"]==1)
            omission=route["name"] is None and verified_unnamed({"sourceVersionId":trial["sourceVersionId"],
                    "originalSha256":trial["sourceArchiveSha256"]},record,[{"field":"name","value":None}],all_media)
            if route["name"] is None:
                identity=identity and omission
            grade=record.get("grade") or {}
            nature=record.get("gradeConversion") or {}
            finding=record.get("sourceGradeFindings") or []
            if route["tableGrade"]==route["photoGrade"]:
                grade_ok=route["tableGrade"] in (grade.get("value"),(nature.get("source") or {}).get("value"))
            else:
                grade_ok=not grade and any(f["printed"]==route["photoGrade"] and f["entryGrade"]==route["tableGrade"] for f in finding)
            out.update(parentMatches=parent_ok,ownerPoint=coord,identityMatches=bool(identity),nameOmissionProved=bool(omission),
                       ownerGrade=grade,ownerGradeConversion=nature,ownerGradeFindings=finding,gradePreserved=grade_ok)
            images=[m for m in record["media"] if m.get("imageView")]
            originals={m["sha256"]:m for m in images if m["imageView"]["role"]=="ORIGINAL"}
            cleaned={m["assetId"]:m for m in images if m["imageView"]["role"]=="CLEANED"}
            for line in record["climb"]["drawings"]:
                obs={"printedLabel":line.get("label"),"passed":False}
                out["appearances"].append(obs)
                clean=cleaned.get(line["photoId"])
                if not clean or clean["sha256"]!=line["photoSha256"] or line.get("label")!=number:
                    obs["issue"]="drawing_does_not_match_number_and_cleaned_asset"
                    continue
                source_photo=originals.get(clean["imageView"]["originalSha256"])
                if not source_photo:
                    obs["issue"]="missing_original_asset"
                    continue
                a,b=media(source_photo),media(clean)
                size,small=preview(a)
                error=float(np.abs(original[slot]-small).mean())
                obs.update(originalMediaSha256=source_photo["sha256"],cleanedMediaSha256=clean["sha256"],
                           sourcePreviewMeanAbsoluteError=round(error,3))
                if error>=3 or preview(b)[0]!=size:
                    obs["issue"]="unexpected_photo_or_frame"
                    continue
                obs["slot"]=slot
                pts=np.asarray([[p["x"],p["y"]] for p in line["points"]])*frame
                obs["ownerDrawingErrorPixels"]=ordered_line_error(route["points"],pts,tolerance)
                obs["cleanup"]=clean_check(a,b,{"frame":plate["frame"],"naturalRockControls":plate["naturalRock"],
                    "printedGradeControl":{"text":route["photoGrade"],"box":route["gradeBox"],
                                          "maximumRemainingInkFraction":ref["maximumRemainingInkFraction"]}},route)
                png=args.png_dir/(plate["originalSha256"]+".png") if args.png_dir else None
                if args.png_dir:
                    for role,item,raw in (("original",source_photo,a),("clean",clean,b)):
                        path=args.png_dir/(role+"-"+item["sha256"]+".jpg")
                        if not path.exists():
                            path.write_bytes(raw)
                publication(obs,args,media_body,all_media,clean,cid,size,route["points"],frame,tolerance,tapes,png=png)
                pub=obs.get("publication",{})
                errors=[obs["ownerDrawingErrorPixels"],pub.get("inkError"),pub.get("bottomAnchorError")]
                obs["passed"] = (all(v is not None and v<=tolerance for v in errors) and obs["cleanup"]["passed"]
                                 and obs.get("nativeRecording",{}).get("passed",False))
            out["matchesReference"]=bool(parent_ok and identity and grade_ok and word["passed"] and (imports[cid] or omission)
                                      and len(out["appearances"])==1 and out["appearances"][0]["passed"])
            if out["matchesReference"]:
                out["auditOutcome"]="passed"
    return checks


def milestone(checks, prior, result, controls, ref, foreground):
    def receipt_map(rows):
        return {(r["subsector"],r["printedNumber"]):r["matchedOwnerId"] for r in rows if r["matchedOwnerId"]}
    old,now=receipt_map(prior["sourceInventory"]),receipt_map(result["sourceInventory"])
    before={v["climbId"] for v in prior["checked"] if v["matchesReference"]}
    after={v["climbId"] for v in controls if v["matchesReference"]}
    lost=[key for key,old_id in old.items() if now.get(key)!=old_id]
    new=[v for v in checks if v["matchesReference"] and (v["subsector"],v["number"]) not in old]
    slots={v["slot"] for v in new}
    delta=[v for v in checks if v["received"] and (v["subsector"],v["number"]) not in old]
    provider=foreground["provider"]
    gate=(len(checks)==11 and len(new)>=2 and len(slots)>=2 and bool(slots.intersection(ref["reservedSlots"])) and
          len(old)==22 and not lost and len(before)==8 and before<=after and
          provider["attempts"]==provider["entries"]==provider["unsettled"]==0 and all(v["mapEvidencePassed"] for v in checks))
    return {"expected":len(checks),"newReceipts":len(delta),"newAllViewPasses":len(new),"passingSlots":sorted(slots),
            "reservedPassingSlots":sorted(slots.intersection(ref["reservedSlots"])),"priorIdentitiesRetained":len(old)-len(lost),
            "identityRegressions":lost,"priorAllViewPassesRetained":len(before&after),"lostVerifiedIds":sorted(before-after),
            "runtimeModelCalls":provider["attempts"],"receiverGatePassed":gate}
