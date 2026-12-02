"""Qualify new Espinhaço receipts against the publisher photographs and the owner's actual PNGs and recordings."""
import argparse
from functools import lru_cache
import hashlib
import io
import json
from pathlib import Path

import numpy as np
from PIL import Image

from verify_foreground_photo import read
from verify_website_caption_faces import sealed
from verify_website_main_face import drawings
from verify_website_receiver import publication_check
from website_photo_reference import ordered_line_error


GUIDE="b1606d163219c6a517797a97d3d0c020951018b7ea54407ffb31e4d8bf336488"
ROCKS="1ef32dcd951d3b14b8f5c455092203d8f3a721d22f29528fd5d2586b1ae7bc14"
PERDIDO_PANORAMA="77dbd45be42afa504c759cb69b51bbb49749694609f18e6b27745296d6025f7b"
BAIETA="41a1d69a26baca2231548fea80032554dd3675ad33d0769e23cfd9e70ba5df44"
MOEDINHAS="22ee52e6503691c8361046137a4f15b40217207f544056769e091df9cf1333c4"
TARGETS={("Moedinhas","9"),("Moedinhas","4")}


def controls(batch="receipt-recovery"):
    root=Path(__file__).with_name("gold")
    guide=sealed(root/"cabo-espinhaco-receipt-recovery-v1.json",GUIDE)
    boulder=sealed(root/"cabo-baieta-boulder-v1.json",BAIETA)
    earlier=sealed(root/"cabo-moedinhas-originals-v1.json",MOEDINHAS)
    html=sealed(root/"cabo-frozen-html-20261129.json","7af88814ea9e35e312596de723b04deefda7512b6caa47205a1079a124e261e5")
    specs=[]
    for plate in guide["plates"]+boulder["plates"]:
        plate=dict(plate)
        if link:=plate.get("pathReference"):
            original,=[p for p in earlier["plates"] if p["slot"]==link["slot"] and p["originalSha256"]==plate["originalSha256"]]
            plate["path"]=original["routes"][link["number"]]["points"]
        if "grade" not in plate and "photoGrade" not in plate:
            rows=[row["fields"] for page in html["pages"] if page["url"].endswith("/sectores/espinhaco")
                  for table in page["tables"] for row in table["rows"] if row["fields"].get("Sub Sector")==plate["place"]
                  and row["fields"].get("#")==plate["number"] and row["fields"].get("Route Name")==plate["name"]]
            values={row["Grade"] for row in rows}
            if len(values)!=1:
                raise ValueError("Frozen publisher table lacks a unique route grade")
            plate["grade"]=values.pop()
        specs.append(plate)
    for p in earlier["plates"]:
        measured=p["routes"].get("1",{})
        if measured.get("extent")=="full":
            specs.append(dict(slot=p["slot"],place="Moedinhas",number="1",name="Moedinhas",
                              originalSha256=p["originalSha256"],grade=earlier["climbs"]["1"]["grade"],path=measured["points"]))
    if batch=="rocks-and-sheets":
        frozen=sealed(root/"cabo-espinhaco-rocks-and-sheets-v1.json",ROCKS)
        if frozen["sourceArchiveSha256"]!=guide["sourceArchiveSha256"]:
            raise ValueError("Reference editions differ")
        specs=[p for p in specs if p["place"]=="Sector Perdido"]+[dict(p) for p in frozen["plates"]]
        for p in specs:
            sheets=[(sheet,row) for sheet in frozen["descriptionSheets"] for row in sheet["rows"]
                    if sheet["title"].startswith(p["place"]+" -") and row[3]==p["number"]]
            if sheets:
                sheet,row=sheets[0]
                p["sheetControl"]=(sheet["originalSha256"],row)
            p["rockControl"]=next((r for r in frozen["rockEvidence"] if r["slot"]==p["slot"]),None)
    return guide["sourceArchiveSha256"],specs


def compare_clean(source, cleaned, spec):
    image=np.asarray(source.convert("RGB"),np.int16)
    changed=np.asarray(cleaned.convert("RGB"),np.int16)
    h,w=image.shape[:2]
    if changed.shape!=image.shape:
        raise ValueError("Source and cleaned frames differ")
    residual=[]
    for box in spec["whitePrinting"]:
        x,y,X,Y=np.rint(np.asarray(box)*w/1000).astype(int)
        tile=image[y:Y,x:X]
        ink=(tile.min(2)>218)&(np.ptp(tile,axis=2)<25)
        if ink.sum()<12:
            raise ValueError("Printed ink absent in reference window")
        residual.append(round(float((changed[y:Y,x:X][ink].min(1)>218).mean()),4))
    rock=[]
    for x,y in spec["naturalSamples"]:
        x,y=np.rint(np.array([x,y])*w/1000).astype(int)
        rad=max(2,round(.003*w))
        region=np.s_[y-rad:y+rad+1,x-rad:x+rad+1]
        rock.append(round(float(np.abs(changed[region]-image[region]).mean()),4))
    return dict(whiteInkRemaining=residual,rockPatchMeanErrors=rock,passed=max(residual)<=.08 and max(rock)<=5)


def undelivered(entry):
    def appearance(v):
        issues=[]
        for issue in v.get("issues",[]):
            hold={k:issue[k] for k in ("code","point","gradeWitnesses","sequenceComplete") if k in issue}
            if segments:=issue.get("pitchSegments"):
                hold["measuredPitchEnds"]=[segment[-1] for segment in segments]
            if options:=issue.get("possibleContinuations"):
                hold["possibleNextPitchEnds"]=[segment[-1] for segment in options]
            if crop:=issue.get("crop"):
                hold["sourceCropSha256"]=crop["sha256"]
            issues.append(hold)
        return dict(slot=v["slot"],number=v["number"],originalSha256=v.get("originalSha256"),trace=v["trace"],
                    visibility=v.get("visibility"),preparation=(v.get("cleanPhoto") or {}).get("verificationId"),
                    photoHold=(v.get("photoHold") or {}).get("reason"),issues=issues)
    evidence=entry.get("sourceNameOmission",{})
    return dict(place=entry["place"],number=entry["number"],name=entry["name"],climbId=entry.get("climbId"),
                missing=entry.get("missing",[]),assemblyErrors=entry["assemblyErrors"],
                printedNamePlaceholder=bool(evidence),sourceGrade=evidence.get("grade"),
                appearances=[appearance(v) for v in entry["appearances"]])


def audit(args):
    from rockingest_engine import blobs
    batch=getattr(args,"batch","receipt-recovery")
    archive,specs=controls(batch)
    def load(p):
        return json.loads(p.read_bytes())
    owner=load(args.snapshot)
    before=load(args.before)
    ledger=load(args.ledger)
    baseline=load(args.baseline)
    old={s["record"]["id"]:s["record"] for s in before["records"]}
    records={s["record"]["id"]:s["record"] for s in owner["records"]}
    heads={h["climb_id"]:h for h in owner["heads"]}
    prior_ids={h["climb_id"] for h in before["heads"]}
    latest={d["climbId"]:d for d in sorted(load(args.receipts)["deliveries"],key=lambda d:int(d["revision"]))}
    if set(latest)!=set(heads) or set(heads)!={i["id"] for i in owner["imports"]} or owner["sourceId"]!=before["sourceId"]:
        raise ValueError("Owner receipt, import and head inventories differ")
    for cid,d in latest.items():
        head=heads[cid]
        if (d["receipt"]["climbId"],d["receipt"]["payloadSha256"],d["receipt"]["revisionId"],int(d["revision"]))!=(
                cid,d["payloadSha256"],head["revision_id"],int(head["revision"])):
            raise ValueError("Wrong revision or payload in owner receipt")
    tapes={}
    for raw in args.tapes.read_text().splitlines():
        tape=json.loads(raw)
        key=tuple(tape[k] for k in ("climb","revision","png","background"))
        if key in tapes:
            raise ValueError("Duplicate recording for the same published drawing")
        tapes[key]=tape
    media={m["id"]:m for rec in records.values() for m in rec.get("media",[])}
    @lru_cache(maxsize=7)
    def body(origin,path,token):
        raw=read(origin,path,token,args.ca,32*1024**2)
        if hashlib.sha256(raw).hexdigest()!=path.rsplit("/",1)[1]:
            raise ValueError("Receiver media hash mismatch")
        return raw
    def photo(m):
        raw=body(args.catalog,"/v1/rockdev-projections/source-maps/"+m["assetId"]+"/"+m["sha256"],args.projection_token)
        if len(raw)!=m["byteSize"]:
            raise ValueError("Receiver photograph size differs from receipt")
        return Image.open(io.BytesIO(raw))
    source={(e["place"],e["number"]):e for e in ledger["entries"]}
    prior={e["climbId"]:e for e in baseline["entries"] if e["ownerReceipt"]}
    changed=[]
    unchanged=0
    backgrounds=[]
    refresh=[]
    for cid in prior_ids & heads.keys():
        now=drawings(records[cid])
        for key,(a,bg) in drawings(old[cid]).items():
            b,clean=now.get(key,({},{}))
            if b.get("points")!=a["points"]:
                changed.append([cid,*key])
            else:
                unchanged+=1
                if clean["sha256"]!=bg["sha256"]:
                    backgrounds.append([cid,*key])
                    with photo(clean) as repaired:
                        size=repaired.size
                    frame=np.array([1000,round(1000*size[1]/size[0])])
                    accepted=np.array([[p["x"],p["y"]] for p in a["points"]])*frame
                    item={"climbId":cid,"number":key[1],"receiverOriginalSha256":key[0],
                          "previousBackground":bg["sha256"],"currentBackground":clean["sha256"]}
                    publication_check(item,args,body,media,clean,cid,size,accepted,frame,9,tapes)
                    pub=item.get("publication",{})
                    item["passed"]=bool(pub.get("inkError") is not None and
                          max(pub["inkError"],pub["bottomAnchorError"])<=9 and item.get("nativeRecording",{}).get("passed"))
                    refresh.append(item)
    rows=[]
    for spec in specs:
        place,number=spec["place"],spec["number"]
        e=source[place,number]
        cid=e.get("climbId")
        row={"place":place,"number":number,"slot":spec["slot"],"originalSha256":spec["originalSha256"],
             "climbId":cid,"received":cid in latest,"passed":False}
        rows.append(row)
        if cid not in latest:
            row["issue"]="awaiting_owner_receipt"
            continue
        row.update(payloadSha256=latest[cid]["payloadSha256"],revisionId=heads[cid]["revision_id"],newAtReceiver=cid not in prior)
        try:
            rec=records[cid]
            parent=records[rec["parentId"]]
            omitted={o["element"] for o in rec["climb"]["omissions"] if o.get("assessmentId") and o["sourceSha256"]==archive}
            expected_name=spec["name"]
            numbered=(rec.get("printedLabel")==number or rec["kind"]=="ROUTE" and rec.get("printedLabel") is None and expected_name)
            rock_ok=parent["name"]==spec.get("rock",place)
            if control:=spec.get("rockControl"):
                if control.get("otherCluster"):
                    known={records[source[place,n]["climbId"]]["parentId"] for n in control["otherCluster"]}
                    rock_ok=(not parent.get("name") and parent["kind"]=="CLIFF" and parent["id"] not in known and
                             parent["spatial"]["point"] is None and "location" in omitted and
                             place in ((parent.get("rock") or {}).get("locationHint") or {}).get("description",""))
                else:
                    same_face={records[peer["climbId"]]["parentId"] for n in control["numbers"]
                               if (peer:=source[place,n])["climbId"] in heads}
                    rock_ok=(parent["kind"]=="BOULDER" and same_face=={parent["id"]} and
                             (e.get("sharedRockObservation") or {}).get("samePhotographedFace") is True)
            row["identityPassed"]=bool(numbered and rock_ok and
                    (rec.get("name")==expected_name if expected_name else not rec.get("name") and "name" in omitted))
            if sheet:=spec.get("sheetControl"):
                original_sha,(sheet_num,sheet_name,sheet_grade,local)=sheet
                from website_description_sheets import name_key
                row["sheetPassed"]=any(v["originalSha256"]==original_sha and v["number"]==sheet_num and
                    v["catalogueNumber"]==local and v["grade"]==sheet_grade and name_key(v["name"])==name_key(sheet_name)
                    for v in e.get("descriptionSheets",[]))
            grades=[(rec.get("grade") or {}).get("value"),((rec.get("gradeConversion") or {}).get("source") or {}).get("value")]
            if expected_grade:=spec.get("grade"):
                row["gradePassed"]=expected_grade in grades
            elif "photoGrade" in spec or "descriptionGrade" in spec:
                printed=spec.get("photoGrade",spec.get("descriptionGrade"))
                row["gradePassed"]=(not any(grades) and any(f["kind"]=="unclear" and f["printed"]==printed
                                  and f.get("entryGrade")==spec["catalogueGrade"] for f in rec.get("sourceGradeFindings",[]))
                                  and "location" in omitted)
            elif "printedUnknownGrade" in spec:
                row["gradePassed"]=not any(grades) and any(f["kind"]=="unclear" and f.get("printed")==spec["printedUnknownGrade"]
                                                         for f in rec.get("sourceGradeFindings",[]))
            else:
                row["gradePassed"]=True
            original=blobs.read(spec["originalSha256"])
            if hashlib.sha256(original).hexdigest()!=spec["originalSha256"]:
                raise ValueError("Frozen publisher photograph hash mismatch")
            def preview(image):
                return np.asarray(image.convert("RGB").resize((192,144),Image.Resampling.LANCZOS),np.int16)
            with Image.open(io.BytesIO(original)) as guide:
                thumb=preview(guide)
            originals={m["sha256"]:m for m in rec["media"] if (m.get("imageView") or {}).get("role")=="ORIGINAL"}
            pairs=[]
            for (sha,n),(draw,clean) in drawings(rec).items():
                if n==number and sha in originals:
                    with photo(originals[sha]) as image:
                        if np.abs(preview(image)-thumb).mean()<=3.5:
                            pairs.append((draw,clean,originals[sha]))
            if len(pairs)!=1:
                raise ValueError("No unique stored drawing on this original")
            draw,clean,original_media=pairs[0]
            with photo(clean) as repaired, photo(original_media) as printed:
                size=repaired.size
                if size!=printed.size:
                    raise ValueError("Receiver source and repair use different frames")
                if "whitePrinting" in spec:
                    row["photographicCleanup"]=compare_clean(printed,repaired,spec)
            frame=np.array([1000,round(1000*size[1]/size[0])])
            hand=np.asarray(spec["path"])
            path=np.asarray([[p["x"],p["y"]] for p in draw["points"]])*frame
            row.update(preparation=clean["preparation"]["verificationId"],storedLineError=ordered_line_error(hand,path,9))
            publication_check(row,args,body,media,clean,cid,size,hand,frame,9,tapes)
            pub=row.get("publication",{})
            row["passed"]=bool(row["identityPassed"] and row["gradePassed"] and row.get("sheetPassed",True) and row["storedLineError"] is not None
                and row["storedLineError"]<=9 and pub.get("inkError") is not None and
                max(pub["inkError"],pub["bottomAnchorError"])<=9 and row.get("nativeRecording",{}).get("passed")
                and row.get("photographicCleanup",{}).get("passed",True))
        except (ValueError,KeyError) as exc:
            row["issue"]=str(exc)
    # Check every previously complete comparison against the live receiver and
    # its exact acknowledged payload. The ledger also checks its publication revision.
    live={e["climbId"]:e for e in ledger["entries"]}
    prior_full={cid for cid,e in prior.items() if e["allViewsChecked"]}
    lost_full=sorted(cid for cid in prior_full if not live.get(cid,{}).get("allViewsChecked"))
    passed={k for k in TARGETS if any((v["place"],v["number"])==k and v["passed"] and v["newAtReceiver"] for v in rows)}
    milestone=passed==TARGETS and ledger["received"]>=62
    if batch=="rocks-and-sheets":
        panorama=sealed(Path(__file__).with_name("gold")/"cabo-perdido-panorama-v1.json",PERDIDO_PANORAMA)
        if panorama["sourceArchiveSha256"]!=archive:
            raise ValueError("Panorama reference belongs to a different edition")
        additional=[]
        for number in panorama["holding"]:
            entry=source["Sector Perdido",number]
            views=[v for v in entry["appearances"] if v["slot"]==panorama["slot"] and
                   v.get("originalSha256")==panorama["originalSha256"]]
            recorded=len(views)==1 and (bool(views[0].get("publicationCheck") or views[0].get("absenceChecked")) or
                  (not entry["allViewsChecked"] and views[0].get("trace")=="blocked" and
                   (views[0].get("unregisteredPanorama") or {}).get("sheetSha256")==panorama["descriptionSheetSha256"]))
            additional.append(dict(number=number,slot=panorama["slot"],accountedFor=recorded,
                                   publicationChecked=bool(len(views)==1 and views[0].get("publicationCheck"))))
        fresh={v["climbId"] for v in rows if v["passed"] and v["newAtReceiver"] and live[v["climbId"]]["allViewsChecked"]}
        milestone=(ledger["received"]>=67 and ledger["allViewsChecked"]>=19 and len(fresh)>=2 and
                   all(v["accountedFor"] for v in additional))
    return {"reference":ROCKS if batch=="rocks-and-sheets" else GUIDE,"sourceArchiveSha256":archive,"checked":rows,"received":ledger["received"],
            **({"additionalPanoramaReference":PERDIDO_PANORAMA,"additionalPanoramaViews":additional} if batch=="rocks-and-sheets" else {}),
            "allViewsChecked":ledger["allViewsChecked"],"pitchChildren":sum(records[c]["kind"]=="PITCH" for c in heads),
            "newGuideIds":sorted(c for c in heads.keys()-prior_ids if records[c]["kind"]!="PITCH"),
            "missingPriorIds":sorted(prior_ids-heads.keys()),"priorFullPasses":len(prior_full),"lostPriorPasses":lost_full,
            "unchangedPriorTraces":unchanged,"changedPriorTraces":changed,"changedPriorBackgrounds":backgrounds,
            "refreshedBackgroundChecks":refresh,
            "undelivered":[undelivered(e) for e in ledger["entries"] if not e["ownerReceipt"]],
            "firstMilestonePassed":milestone and not (prior_ids-heads.keys())
                  and not changed and not lost_full and all(v["passed"] for v in refresh)}


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    for key in ("snapshot","before","ledger","baseline","receipts","tapes","ca","projection-token","rockdev-token","output"):
        p.add_argument("--"+key,type=Path,required=True)
    for key in ("catalog","rockdev"):
        p.add_argument("--"+key,required=True)
    p.add_argument("--record-version")
    p.add_argument("--batch",choices=("receipt-recovery","rocks-and-sheets"),default="receipt-recovery")
    args=p.parse_args()
    result=audit(args)
    args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n")
    if args.record_version:
        if any(not v["accountedFor"] for v in result.get("additionalPanoramaViews",[])):
            raise ValueError("Current inventory is missing a source panorama comparison")
        from record_publication_checks import record_views
        record_views(args.record_version,result["reference"],result["checked"],json.loads(args.snapshot.read_bytes()))
    print(json.dumps({k:v for k,v in result.items() if k not in ("checked","changedPriorBackgrounds","refreshedBackgroundChecks","undelivered")}))
    raise SystemExit(0 if result["firstMilestonePassed"] else 1)

