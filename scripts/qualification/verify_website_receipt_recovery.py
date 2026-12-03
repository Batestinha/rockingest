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
from verify_website_caption_faces import REFERENCE as CAPTION_FACES, sealed
from verify_website_main_face import drawings
from verify_website_receiver import publication_check
from website_photo_reference import ordered_line_error
from verify_website_embedded_legend import REFERENCE as PHOTO_KEY, PIGMENT, controls as embedded_controls, measured_paths, source_checks


GUIDE="b1606d163219c6a517797a97d3d0c020951018b7ea54407ffb31e4d8bf336488"
ROCKS="1ef32dcd951d3b14b8f5c455092203d8f3a721d22f29528fd5d2586b1ae7bc14"
PERDIDO_PANORAMA="77dbd45be42afa504c759cb69b51bbb49749694609f18e6b27745296d6025f7b"
BAIETA="41a1d69a26baca2231548fea80032554dd3675ad33d0769e23cfd9e70ba5df44"
MOEDINHAS="22ee52e6503691c8361046137a4f15b40217207f544056769e091df9cf1333c4"
TARGETS={("Moedinhas","9"),("Moedinhas","4")}
STATION_LINES="33503e14af6b7183793d35592b5d7a0df4507a1b66103e2325eb2ef917dad867"
STATION_BRANCHES="b705858cc5572e267205df2d3852e165405a27ece93c9a63354fcc926d402c32"


def branch_source_check(version, subject, spec):
    """Compare the approved numeral and grade citations to their native source positions."""
    from numbered_web_photo import verified_number
    from rockingest_engine import climb_assembly
    from rockingest_engine.db import connect
    with connect() as db:
        rows=climb_assembly.approved_rows(db,version,subjects=[subject],revision_ids=True)
        facts=db.execute("""SELECT id,payload FROM source_fact_revisions WHERE id=ANY(%s::uuid[])
            AND payload->>'field' IN ('rock_photo','source_photo_grade')""",([r["revision_id"] for r in rows],)).fetchall()
    errors={}
    for row in facts:
        fact=row["payload"]
        locator=fact["citation"]["locator"]
        if (locator.get("sourceOriginalSha256"),locator.get("printedLabel"))!=(spec["originalSha256"],spec["number"]):
            continue
        if fact["field"]=="rock_photo":
            marks=[m for m in locator.get("numeralEvidence",[]) if m["label"]==spec["number"] and
                   m["colour"]=="green" and verified_number(m)]
            if len(marks)!=1:
                continue
            point=[marks[0]["x"],marks[0]["y"]]
            key="numberCentre"
        else:
            if fact["value"]!=spec["grade"]:
                continue
            region=locator["region"]
            point=[region["x"]+region["width"]/2,region["y"]+region["height"]/2]
            key="gradeCentre"
        error=np.linalg.norm(np.asarray(point)*spec["pixels"]-spec[key])*1000/spec["pixels"][0]
        errors[key]=dict(errorAtWidth1000=round(float(error),3),acceptedRevision=str(row["id"]))
    return dict(observed=errors,passed=len(errors)==2 and all(r["errorAtWidth1000"]<=9 for r in errors.values()))


def complete_station_publication(rows):
    if len(rows)!=6 or not all(v["passed"] for v in rows):
        return False
    return (len({(v["publication"]["sha256"],v["publication"]["revisionId"]) for v in rows})==1 and
            len({v["nativeRecording"]["nativeLineId"] for v in rows})==6 and
            len({v["publication"]["ownerDisplayNumber"] for v in rows})==6)


def station_controls(root, html, archive):
    plate=sealed(root/"cabo-espinhaco-lines-v2.json",STATION_LINES)["2"]
    faces=sealed(root/"cabo-espinhaco-caption-faces-v1.json",CAPTION_FACES)
    face,=[p for p in faces["plates"] if p["slot"]==plate["slot"]]
    if (faces["sourceArchiveSha256"]!=archive or face["originalSha256"]!=plate["originalSha256"]
            or face["frame"]!=plate["frame"] or face["location"]["point"] is not None):
        raise ValueError("Station reference photographs or location controls differ")
    specs=[]
    for number,line in plate["routes"].items():
        names={(row["fields"]["Route Name"],row["fields"]["Grade"]) for page in html["pages"]
               if page["url"].endswith("/sectores/espinhaco") for table in page["tables"] for row in table["rows"]
               if row["fields"].get("Sub Sector")==face["place"] and row["fields"].get("#")==number}
        if len(names)!=1 or line["extent"]!="full":
            raise ValueError("Station control lacks a complete stroke or a unique table row")
        (name,grade),=names
        printed=face["routes"].get(number)
        if printed and (printed["name"],printed["tableGrade"])!=(name,grade):
            raise ValueError("Printed and catalogue references differ in identity")
        spec=dict(slot=face["slot"],place=face["place"],number=number,name=name,grade=grade,
                  originalSha256=plate["originalSha256"],path=line["points"],inkLab=line["inkLab"],
                  whitePrinting=[r["gradeBox"] for r in face["routes"].values()],naturalSamples=face["naturalRock"])
        if printed and printed["photoGrade"]!=grade:
            spec.update(catalogueGrade=spec.pop("grade"),photoGrade=printed["photoGrade"])
        specs.append(spec)
    return specs


def station_observations(ledger, frozen):
    """Read the completed plate refinements and compare them to the live appearance ledger."""
    from rockingest_engine import blobs
    from rockingest_engine.db import connect, digest
    by_slot={p["slot"]:p["originalSha256"] for p in frozen["plates"] if p["slot"] in (9,10,11)}
    by_slot[2],={v["originalSha256"] for e in ledger["entries"] if e["place"]=="Bloco Superior"
                 for v in e["appearances"] if v["slot"]==2}
    readings={}
    with connect() as db:
        for slot,sha in by_slot.items():
            saved=db.execute("""SELECT input_key,input,receipt FROM units WHERE version_id=%s AND
                  kind='source_plate_refinement' AND input->>'source'=%s AND receipt IS NOT NULL
                  ORDER BY completed_at DESC,id DESC LIMIT 1""",(ledger["versionId"],sha)).fetchone()
            if not saved or digest(saved["input"])!=saved["input_key"]:
                raise ValueError("Gallery refinement lacks its source-bound receipt")
            address=saved["receipt"]["sha256"]
            raw=blobs.read(address)
            if hashlib.sha256(raw).hexdigest()!=address:
                raise ValueError("Gallery refinement hash differs from its receipt")
            data=json.loads(raw)
            readings[slot]=dict(originalSha256=sha,reader=saved["input"]["reader"],readingSha256=address,
                                observations=data.get("stationContactReadings",[]))
    if len({r["reader"] for r in readings.values()})!=1:
        raise ValueError("Gallery plates were measured by different reader versions")
    positive=readings[2]["observations"]
    pair,=[v for v in positive if v["labels"]==["4","5"] and v["reason"]=="verified"]
    contact,=[v for v in positive if v["labels"]==["1"] and v["reason"]=="verified"]
    verified=(pair["junctionArms"]==3 and pair["numberedStarts"]==2 and bool(pair["contact"]) and
              contact["sharedWith"]==["2","3"] and bool(contact["contact"]))
    checks=[]
    for entry in ledger["entries"]:
        if entry["place"]!="Moedinhas" or entry["number"] not in ("2.1","3.2"):
            continue
        for view in entry["appearances"]:
            slot=view["slot"]
            if slot not in (9,10,11) or view.get("originalSha256")!=by_slot[slot]:
                raise ValueError("Transfer appearance uses a different original")
            row=dict(number=entry["number"],slot=slot,trace=view["trace"],visibility=view["visibility"])
            if slot==11:
                census=view.get("visibilityEvidence",{})
                row["passed"]=(view["trace"]==view["visibility"]=="absent" and
                               census.get("originalSha256")==by_slot[slot] and census.get("labels") and
                               row["number"] not in census["labels"])
                row["visibleNumbers"]=census.get("labels")
            else:
                obs,=[v for v in readings[slot]["observations"] if v["labels"]==["2.1","3.2"]]
                hold,=[v for v in view["issues"] if v["code"]=="ambiguous_junction"]
                row.update(observation=obs,crop=hold["crop"]["sha256"])
                row["passed"]=(view["visibility"]=="visible" and view["trace"]=="blocked" and
                               hold["point"]==obs["point"] and hold["crop"]["sourceOriginalSha256"]==by_slot[slot] and
                               obs["junctionArms"]=={9:4,10:3}[slot] and obs["reason"]!="verified")
            checks.append(row)
    return dict(plates=readings,transfer=checks,passed=bool(verified and len(checks)==6 and all(v["passed"] for v in checks)))


def controls(batch="receipt-recovery"):
    root=Path(__file__).with_name("gold")
    guide=sealed(root/"cabo-espinhaco-receipt-recovery-v1.json",GUIDE)
    boulder=sealed(root/"cabo-baieta-boulder-v1.json",BAIETA)
    earlier=sealed(root/"cabo-moedinhas-originals-v1.json",MOEDINHAS)
    html=sealed(root/"cabo-frozen-html-20261129.json","7af88814ea9e35e312596de723b04deefda7512b6caa47205a1079a124e261e5")
    if batch=="station-contact":
        return guide["sourceArchiveSha256"],station_controls(root,html,guide["sourceArchiveSha256"])
    if batch=="station-branches":
        frozen=sealed(root/"cabo-espinhaco-station-branches-v1.json",STATION_BRANCHES)
        if frozen["sourceArchiveSha256"]!=guide["sourceArchiveSha256"]:
            raise ValueError("Station measurements belong to a different edition")
        specs=[{**s,"comparisonReference":s.get("comparisonReference",PHOTO_KEY)}
               for s in embedded_controls(html,continuous=True) if s["number"] in ("8","26","27")]
        for plate in frozen["plates"]:
            for number,route in plate["routes"].items():
                specs.append(dict(place=frozen["place"],slot=plate["slot"],number=number,localNumber=number,
                            originalSha256=plate["originalSha256"],pixels=plate["pixels"],numberCentre=route["number"],
                            gradeCentre=route["gradeCentre"],points=(np.array(route["path"])*1000/plate["pixels"][0]).tolist(),
                            comparisonReference=STATION_BRANCHES,**frozen["routes"][number]))
        return frozen["sourceArchiveSha256"],specs
    if batch in ("embedded-legend","embedded-pigment"):
        specs=embedded_controls(html,continuous=batch=="embedded-pigment")
        if batch=="embedded-pigment":
            # The repaired rendering queue also advanced the Moedinhas presentation.
            # Recompare its two drawings against the same immutable measurements.
            for plate in guide["plates"]:
                if plate["place"]=="Moedinhas" and plate["number"]=="9":
                    specs.append({**plate,"points":plate["path"],"comparisonReference":GUIDE})
        return guide["sourceArchiveSha256"],specs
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
    result=dict(whiteInkRemaining=residual,rockPatchMeanErrors=rock,passed=max(residual)<=.08 and max(rock)<=5)
    if "inkLab" in spec:
        import cv2
        # Use the independent colour swatch frozen with the hand trace.
        # This measures the painted red line even on naturally warm rock.
        route=np.zeros((h,w),np.uint8)
        points=np.rint(np.asarray(spec["path"])*w/1000).astype(np.int32)
        cv2.polylines(route,[points],False,1,max(2,round(4*w/1000)))
        def pigment(rgb):
            lab=cv2.cvtColor(rgb.astype(np.uint8),cv2.COLOR_RGB2LAB)
            return np.linalg.norm(lab[route!=0]-np.asarray(spec["inkLab"]),axis=1)<34
        old_ink=pigment(image)
        fraction=float(pigment(changed)[old_ink].mean()) if old_ink.any() else None
        result.update(sourceInkPixels=int(old_ink.sum()),remainingRouteInk=fraction)
        result["passed"] &= fraction is not None and fraction<=.15
    return result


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
    if any("climbId" not in e or "ownerReceipt" not in e for e in ledger["entries"]):
        raise ValueError("The source intake has not attached receiver identities to its current inventory")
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
        local_number=spec.get("localNumber",number)
        row={"place":place,"number":local_number,"slot":spec["slot"],"originalSha256":spec["originalSha256"],
             "climbId":cid,"received":cid in latest,"passed":False}
        if batch in ("embedded-legend","embedded-pigment","station-branches"):
            row["catalogueNumber"]=number
            row["comparisonReference"]=spec.get("comparisonReference",PHOTO_KEY)
        rows.append(row)
        if cid not in latest:
            row["issue"]="awaiting_owner_receipt"
            continue
        row.update(payloadSha256=latest[cid]["payloadSha256"],revisionId=heads[cid]["revision_id"],newAtReceiver=cid not in prior)
        try:
            rec=records[cid]
            if spec.get("comparisonReference")==STATION_BRANCHES:
                row["sourceCheck"]=branch_source_check(ledger["versionId"],e["subjectId"],spec)
                row["sourceCheck"]["pitchCount"]=rec["route"]["statedPitchCount"]
                if not row["sourceCheck"]["passed"] or rec["route"]["statedPitchCount"] is not None:
                    row["issue"]="unverified_source_markings_or_pitch_count"
                    continue
            parent=records[rec["parentId"]]
            omitted={o["element"] for o in rec["climb"]["omissions"] if o.get("assessmentId") and o["sourceSha256"]==archive}
            expected_name=spec["name"]
            numbered=(rec.get("printedLabel")==number or rec["kind"]=="ROUTE" and rec.get("printedLabel") is None and expected_name)
            rock_ok=parent["name"]==spec.get("rock",place)
            if batch=="station-contact":
                previous_faces={old[v["climbId"]]["parentId"] for v in prior.values() if v["place"]==place}
                rock_ok=(rock_ok and previous_faces=={parent["id"]} and parent["kind"]=="CLIFF" and
                         parent["spatial"]["point"] is None and "location" in omitted and
                         rec["kind"]=="ROUTE" and rec["route"]["statedPitchCount"]==1)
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
                if n==local_number and sha in originals:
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
            path=np.asarray([[p["x"],p["y"]] for p in draw["points"]])*frame
            if batch in ("embedded-legend","embedded-pigment","station-branches"):
                candidates=measured_paths(spec,original)
                if not candidates:
                    row["issue"]="independent_reference_partial"
                    continue
                ordered=[(ordered_line_error(points,path,9),i) for i,points in enumerate(candidates)]
                eligible=[(error,i) for error,i in ordered if error is not None and error<=9]
                hand=np.asarray(candidates[min(eligible)[1] if eligible else 0])
            else:
                hand=np.asarray(spec["path"])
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
    if batch=="station-contact":
        frozen=sealed(Path(__file__).with_name("gold")/"cabo-moedinhas-originals-v1.json",MOEDINHAS)
        station=station_observations(ledger,frozen)
        required={"1","4","5"}
        fresh={v["number"] for v in rows if v["passed"] and v["newAtReceiver"] and live[v["climbId"]]["allViewsChecked"]}
        milestone=(ledger["received"]>=72 and ledger["allViewsChecked"]>=23 and fresh==required and
                   complete_station_publication(rows) and
                   sum(records[c]["kind"]=="PITCH" for c in heads)==14 and station["passed"])
    if batch in ("embedded-legend","embedded-pigment","station-branches"):
        prior_pitches={cid for cid in prior_ids if old[cid]["kind"]=="PITCH"}
        current_pitches={cid for cid in heads if records[cid]["kind"]=="PITCH"}
        if not args.baseline_receipts:
            raise ValueError("An immutable earlier receipt history is required for this comparison")
        def history(rows):
            return {json.dumps(r,sort_keys=True,ensure_ascii=False) for r in rows}
        earlier=history(load(args.baseline_receipts)["deliveries"])
        current=history(load(args.receipts)["deliveries"])
        lineage=dict(priorReceiptCount=len(earlier),preservedPriorReceipts=len(earlier & current),
                     priorPitchChildren=len(prior_pitches),preservedPriorPitchIds=len(prior_pitches & current_pitches))
        fresh={v["climbId"] for v in ledger["entries"] if v["ownerReceipt"] and v["climbId"] not in prior}
        if batch=="station-branches":
            claimed=[r for r in rows if r.get("comparisonReference")==STATION_BRANCHES]
            milestone=(len(claimed)==4 and all(r["passed"] and r["climbId"] in fresh and live[r["climbId"]]["allViewsChecked"]
                       for r in claimed) and all(r["passed"] for r in rows) and ledger["identified"]==102
                       and ledger["received"]>=76 and ledger["allViewsChecked"]>=27 and len(prior)==74
                       and len(prior_full)==25 and unchanged>=123 and len(earlier)==500 and earlier<=current
                       and len(prior_pitches)==14 and prior_pitches<=current_pitches)
        else:
            keys=source_checks(ledger)
            milestone=(len(fresh)>=2 and ledger["received"]>=74 and ledger["allViewsChecked"]>=25 and
                       any(v["climbId"] in fresh and v["allViewsChecked"] for v in ledger["entries"]) and
                       unchanged>=118 and keys["passed"] and len(earlier)==435 and earlier<=current
                       and len(prior_pitches)==14 and prior_pitches<=current_pitches)
    reference={"station-contact":STATION_LINES,"station-branches":STATION_BRANCHES,"rocks-and-sheets":ROCKS,"receipt-recovery":GUIDE,"embedded-legend":PHOTO_KEY,"embedded-pigment":PHOTO_KEY}[batch]
    return {"reference":reference,"sourceArchiveSha256":archive,"checked":rows,"received":ledger["received"],
            **({"embeddedPhotoKey":keys,"lineage":lineage} if batch in ("embedded-legend","embedded-pigment") else {}),
            **({"lineage":lineage} if batch=="station-branches" else {}),
            **({"continuousPigmentReference":PIGMENT} if batch=="embedded-pigment" else {}),
            **({"captionAndLocationReference":CAPTION_FACES,"stationReadings":station} if batch=="station-contact" else {}),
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
    p.add_argument("--baseline-receipts",type=Path)
    p.add_argument("--record-version")
    p.add_argument("--batch",choices=("receipt-recovery","rocks-and-sheets","station-contact","station-branches","embedded-legend","embedded-pigment"),default="receipt-recovery")
    args=p.parse_args()
    result=audit(args)
    args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n")
    if args.record_version:
        if args.batch=="station-contact" and not complete_station_publication(result["checked"]):
            raise ValueError("Current publication does not yet contain all six checked routes")
        if any(not v["accountedFor"] for v in result.get("additionalPanoramaViews",[])):
            raise ValueError("Current inventory is missing a source panorama comparison")
        from record_publication_checks import record_views
        snapshot=json.loads(args.snapshot.read_bytes())
        for sha in {r.get("comparisonReference",result["reference"]) for r in result["checked"]}:
            subset=[r for r in result["checked"] if r.get("comparisonReference",result["reference"])==sha]
            record_views(args.record_version,sha,subset,snapshot)
    print(json.dumps({k:v for k,v in result.items() if k not in ("checked","changedPriorBackgrounds","refreshedBackgroundChecks","undelivered","stationReadings")}))
    raise SystemExit(0 if result["firstMilestonePassed"] else 1)

