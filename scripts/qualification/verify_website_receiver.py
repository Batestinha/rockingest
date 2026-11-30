"""Compare a website sector's received climbs and published drawings to its frozen originals."""
import argparse
import hashlib
import io
import json
from pathlib import Path
from zipfile import ZipFile

import cv2
import numpy as np
from PIL import Image
from scipy.spatial import cKDTree

from check_sector_markings import sample, distance
from compare_foreground_guide import published_anchor_errors, published_route, verified_unnamed
from verify_foreground_photo import read
from verify_source_recordings import inspect_tape
from website_photo_reference import ordered_line_error, reference


def address(data):
    return hashlib.sha256(data).hexdigest()


def inventory(rows, identities, checked):
    expected = {(r["Sub Sector"], r["#"]): {"name":r["Route Name"], "grade":r["Grade"], "origin":"sector table"}
                for r in rows}
    if len(expected) != len(rows):
        raise ValueError("Repeated reference number within one source subsector")
    extra = identities["extraPrintedClimb"]
    if not extra["inSectorTable"]:
        key = (identities["subsector"], extra["label"])
        if key in expected:
            raise ValueError("Gallery-only reference duplicates a table climb")
        expected[key] = {"name":extra["name"], "grade":extra["printedGrade"], "origin":"numbered photo legend"}
    received = {(item["subsector"], item["number"]):item["climbId"] for item in checked}
    if len(set(received.values())) != len(received):
        raise ValueError("Multiple source routes share an owner identity")
    if len(received) != len(checked) or not received.keys() <= expected.keys():
        raise ValueError("Receiver route has no unique source identity")
    return [{"subsector":place, "printedNumber":label, **values, "matchedOwnerId":received.get((place,label))}
            for (place,label),values in expected.items()]


def publication_check(f,args,media_body,all_media,clean,cid,size,original,scale,tolerance,tapes,*,png=None):
    try:
        item, route = published_route(all_media.values(),clean["sha256"],cid)
    except ValueError as exc:
        f["publicationIssue"] = str(exc)
    else:
        path = "/v1/providers/rockdb-explorer/media/climbing/" + "/".join(item[k] for k in ("assetId","versionId","sha256"))
        data = media_body(args.rockdev,path,args.rockdev_token)
        assert len(data) == item["byteSize"]
        with Image.open(io.BytesIO(data)) as im:
            assert im.format == "PNG" and im.size == size
            rgb = np.asarray(im.convert("RGB"),dtype=np.int16)
        colour = np.array(list(bytes.fromhex(route["color"].removeprefix("#"))))
        ys,xs = np.where(np.abs(rgb-colour).max(axis=2)<34)
        cloud = np.column_stack((xs,ys))*scale/size
        pixel_error = float(cKDTree(cloud).query(sample(original,.4))[0].max()) if len(cloud) else None
        annotation = {"width":int(scale[0]),"height":int(scale[1]),"traceTolerancePixels":tolerance}
        start, bottom = published_anchor_errors(route,(0,0,1,1),size,original,annotation)
        key = (cid,item["versionId"],item["sha256"],clean["sha256"])
        f["publication"] = dict(sha256=item["sha256"],revisionId=item["versionId"],ownerDisplayNumber=route["number"],
                                 startError=round(start,3),bottomAnchorError=round(bottom,3),
                                 inkError=round(pixel_error,3) if pixel_error is not None else None)
        if png:
            if png.exists() and address(png.read_bytes()) != address(data):
                raise ValueError("Publication changed while checking the shared photo")
            if not png.exists():
                png.write_bytes(data)
        if key in tapes:
            binding = {"publication":f["publication"],"assetSha256":{"CLEANED":clean["sha256"]}}
            try:
                f["nativeRecording"] = inspect_tape(tapes[key],binding,np.asarray(original),(0,0,1,1),np.asarray(size),annotation)
            except ValueError as exc:
                f["nativeRecording"] = {"passed":False,"issue":str(exc),"publicationSha256":item["sha256"],
                                        "revisionId":item["versionId"],"cleanedSha256":clean["sha256"]}


def panorama_control(plate,source,clean,observations):
    with Image.open(io.BytesIO(source)) as original, Image.open(io.BytesIO(clean)) as repaired:
        if original.size!=repaired.size:
            raise ValueError("Panorama media use different coordinate frames")
        size = np.array(original.size)
        frame = np.array(plate["frame"])
        scale = size/frame
        def patches(point,r):
            x,y = np.round(point*scale).astype(int)
            box = (x-r,y-r,x+r+1,y+r+1)
            return [np.asarray(im.crop(box).convert("RGB"),dtype=np.int16) for im in (original,repaired)]
        natural = []
        for point in plate["naturalRock"]:
            a,b = patches(point,max(2,round(size[0]/650)))
            natural.append(round(float(np.abs(a-b).mean()),3))
        neighbour = []
        for point in plate["neighbouringRouteInk"]:
            a,b = patches(point,max(2,round(size[0]/620)))
            green = lambda im: (im[:,:,1]>im[:,:,0]+30)&(im[:,:,1]>im[:,:,2]+22)
            marked = green(a)
            neighbour.append(round(float(green(b)[marked].mean()),3) if marked.any() else None)
        grade = plate["printedGrade"]
        reference_box = np.array(grade["box"])/np.tile(frame,2)
        eligible = [v for v in observations if v["slot"]==plate["slot"] and
                    v["originalSha256"]==plate["originalSha256"] and v["photoGrade"]==grade["text"]==v["legendGrade"]]
        overlap = 0.
        for word in eligible:
            box = np.array(word["box"])
            common = np.maximum(0,np.minimum(box[2:],reference_box[2:])-np.maximum(box[:2],reference_box[:2]))
            union = np.prod(box[2:]-box[:2])+np.prod(reference_box[2:]-reference_box[:2])-np.prod(common)
            overlap = max(overlap,float(np.prod(common)/max(union,1e-10)))
        x0,y0,x1,y1 = np.round(reference_box*np.tile(size,2)).astype(int)
        pad = max(3,round((y1-y0)*.5))
        region = (x0-pad,y0-pad,x1+pad,y1+pad)
        patches = [np.asarray(im.crop(region).convert("RGB")) for im in (original,repaired)]
        field = [im.min(axis=2) for im in patches]
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(2*pad+1,2*pad+1))
        details = [cv2.morphologyEx(g,cv2.MORPH_TOPHAT,kernel).astype(float)[pad:-pad,pad:-pad] for g in field]
        high = ((field[0][pad:-pad,pad:-pad]>=188)&(np.ptp(patches[0],axis=2)[pad:-pad,pad:-pad]<39)&(details[0]>=24))
        remaining = float(np.mean(details[1][high]>np.maximum(16,details[0][high]*.60))) if high.any() else None
    return {"printedSourceGrade":grade["text"],"foregroundGradeBoxIoU":round(overlap,3),
            "gradeInkRemaining":round(remaining,3) if remaining is not None else None,
            "neighbourInkRemaining":neighbour,"rockPatchMeanErrors":natural,
            "passed":len(eligible)==1 and overlap>=.5 and remaining is not None and remaining<=.25 and
                     all(v is not None and v<=.15 for v in neighbour) and all(v<=5 for v in natural)}


def verify_numbered_face(args,ref,records,imports,latest,sector,media_body,all_media,tapes,trial,observations=()):
    """One owner identity per climb, one native publication check per source photo."""
    rocks = [v for v in records.values() if v["kind"]==ref["rockKind"] and v["name"]==ref["subsector"]
             and v["parentId"]==sector["id"]]
    if len(rocks)>1:
        raise ValueError("Numbered rock has multiple owner identities")
    candidates = [records[c] for c in imports if rocks and records[c]["parentId"]==rocks[0]["id"]
                  and records[c]["kind"]==ref.get("kind","PROBLEM")]
    if not candidates:
        return []
    previews = {}
    with ZipFile(args.archive) as z:
        if address(z.read("manifest.json"))!=ref["sourceManifestSha256"]:
            raise ValueError("Numbered reference cites a different edition")
        for plate in ref["plates"]:
            sha = plate["originalSha256"]
            raw = z.read("sha256/"+sha)
            if address(raw)!=sha:
                raise ValueError("Numbered reference cites a different photograph")
            with Image.open(io.BytesIO(raw)) as im:
                previews[plate["slot"]] = np.asarray(im.convert("RGB").resize((270,180),Image.Resampling.LANCZOS),float)
    checked = []
    for number,climb in ref["climbs"].items():
        found = [r for r in candidates if (r["name"] and r["name"]==climb["name"]) or
                 any(v.get("label")==number for v in r["climb"]["drawings"])]
        if not found:
            continue
        if len(found)!=1:
            raise ValueError("Printed number matches multiple climbs on the same rock")
        record, = found
        cid = record["id"]
        grade = record.get("grade") or (record.get("gradeConversion") or {}).get("source") or {}
        photos = [m for m in record["media"] if m.get("imageView")]
        originals = {m["sha256"]:m for m in photos if m["imageView"]["role"]=="ORIGINAL"}
        cleaned = {m["assetId"]:m for m in photos if m["imageView"]["role"]=="CLEANED"}
        tested = {}
        for line in record["climb"]["drawings"]:
            if line.get("label")!=number:
                raise ValueError("Owner climb has a drawing for a different printed number")
            clean = cleaned[line["photoId"]]
            if clean["sha256"]!=line["photoSha256"]:
                raise ValueError("Drawing cites a different cleaned photo version")
            source = originals[clean["imageView"]["originalSha256"]]
            images = []
            for m in (source,clean):
                path = "/v1/rockdev-projections/source-maps/"+m["assetId"]+"/"+m["sha256"]
                raw = media_body(args.catalog,path,args.projection_token)
                if len(raw)!=m["byteSize"]:
                    raise ValueError("Receiver photo size differs from its receipt")
                with Image.open(io.BytesIO(raw)) as im:
                    images.append((im.size,np.asarray(im.convert("RGB").resize((270,180),Image.Resampling.LANCZOS),float),raw))
            size,preview,_ = images[0]
            if images[1][0]!=size:
                raise ValueError("Cleaned photo and source use different frames")
            matches = [(p,float(np.abs(previews[p["slot"]]-preview).mean())) for p in ref["plates"]]
            matches = [(p,e) for p,e in matches if e<3]
            if len(matches)!=1:
                raise ValueError("Drawing does not identify one expected original photo")
            plate,error = matches[0]
            slot = plate["slot"]
            if slot in tested:
                raise ValueError("Duplicate owner drawing for one source appearance")
            route = plate["routes"][number]
            out = {"slot":slot,"originalSha256":plate["originalSha256"],"expectedExtent":route["extent"],
                   "sourcePreviewMeanAbsoluteError":round(error,4),"passed":False}
            tested[slot] = out
            if route["extent"]!="full":
                out["issue"] = "Full publication lacks a frozen full-path reference"
                continue
            scale = np.array(plate["frame"])
            points = [[p["x"]*scale[0],p["y"]*scale[1]] for p in line["points"]]
            tolerance = ref["distanceTolerancePixels"]
            out["ownerDrawingErrorPixels"] = ordered_line_error(route["points"], points,tolerance)
            png = args.png_dir/(plate["originalSha256"]+".png") if args.png_dir else None
            publication_check(out,args,media_body,all_media,clean,cid,size,route["points"],scale,tolerance,tapes,png=png)
            pub = out.get("publication",{})
            out["passed"] = (out["ownerDrawingErrorPixels"] is not None and out["ownerDrawingErrorPixels"]<=tolerance
                             and out.get("nativeRecording",{}).get("passed",False) and
                             all(pub.get(k) is not None and pub[k]<=tolerance for k in ("inkError","bottomAnchorError")))
            if "printedGrade" in plate:
                out["sourceControls"] = panorama_control(plate,images[0][2],images[1][2],
                                                         [v for v in observations if v["label"]==number])
                out["passed"] = out["passed"] and out["sourceControls"]["passed"]
        expected = {p["slot"] for p in ref["plates"] if p["routes"][number]["extent"]!="absent"}
        unnamed = climb["name"] is None and verified_unnamed(trial,record,[{"field":"name","value":None}],all_media)
        if ref.get("kind")=="ROUTE":
            identity = (record["kind"]=="ROUTE" and record["roped"]["protectionStyle"]==climb["discipline"] and
                        record["route"]["statedPitchCount"]==climb["pitches"] and
                        all(d.get("label")==number for d in record["climb"]["drawings"]))
        else:
            identity = record["kind"]=="PROBLEM" and record.get("printedLabel")==number
        checked.append({"subsector":ref["subsector"],"number":number,"climbId":cid,"deliveryId":latest[cid]["idempotencyKey"],
                        "kind":record["kind"],"parentId":record["parentId"],"grade":grade.get("value"),
                        "appearances":list(tested.values()),"missingAppearances":sorted(expected-tested.keys()),
                        "matchesReference":bool((imports[cid] or unnamed) and identity and
                            (record["name"] or None)==climb["name"] and grade.get("value")==climb["grade"] and
                            expected==tested.keys() and all(v["passed"] for v in tested.values()))})
    return checked


def verify(args):
    gold = args.gold
    def document(name):
        return json.loads((gold / name).read_bytes())
    trial = document("cabo-sector-trials-20261129.json")
    site = document(trial["tableReference"]["file"])
    assert address((gold / trial["tableReference"]["file"]).read_bytes()) == trial["tableReference"]["sha256"]
    face = document("cabo-espinhaco-forca-place-20261129.json")
    drawing = document("cabo-espinhaco-forca-original-20261129-v2.json")
    identities = document("cabo-espinhaco-photo-identity-20261129.json")
    numbered = reference(gold)
    panorama = None
    foreground = None
    serial = None
    if args.foreground:
        raw = (gold/"cabo-espinhaco-22-originals-v1.json").read_bytes()
        if address(raw)!="f4c6250776f5711f9e719001726ce1fa1a97c879733f37b477c0b5ae0f4a5133":
            raise ValueError("Panorama control differs from its pre-development freeze")
        panorama = json.loads(raw)
        foreground = json.loads(args.foreground.read_bytes())
        serial = json.loads(args.cohort.read_bytes())["cohort"]
        if (foreground["sourceId"],foreground["versionId"])!=(trial["sourceId"],trial["sourceVersionId"]):
            raise ValueError("Foreground evidence belongs to another edition")
    if numbered["sourceManifestSha256"]!=trial["sourceManifestSha256"] or numbered["galleryReferenceSha256"]!=drawing["galleryReferenceSha256"]:
        raise ValueError("Numbered photo reference belongs to another trial")
    assert address((gold / "cabo-espinhaco-gallery-20261129.json").read_bytes()) == drawing["galleryReferenceSha256"]
    page, = [p for p in site["pages"] if p["url"] == trial["development"]["url"]]
    rows = [v["fields"] for table in page["tables"] for v in table["rows"]]
    source_total = len(rows) + int(not identities["extraPrintedClimb"]["inSectorTable"])
    snapshot = json.loads(args.snapshot.read_bytes())
    owner = json.loads(args.deliveries.read_bytes())
    assert snapshot["sourceId"] == trial["sourceId"]
    records = {s["record"]["id"]: s["record"] for s in snapshot["records"]}
    imports = {r["id"]: r["complete"] for r in snapshot["imports"]}
    heads = {s["climb_id"]: s for s in snapshot["heads"]}
    latest = {e["climbId"]: e for e in sorted(owner["deliveries"], key=lambda x:x["receivedAt"])}
    assert set(latest) == set(heads) == set(imports)
    for cid, received in latest.items():
        receipt = received["receipt"]
        assert (int(heads[cid]["revision"]), receipt["climbId"], receipt["payloadSha256"]) == (
            received["revision"], cid, received["payloadSha256"])
    all_imports,all_latest=imports,latest
    imports={k:v for k,v in imports.items() if records[k]["kind"]!="PITCH"}
    latest={k:v for k,v in latest.items() if k in imports}
    frame = drawing["coordinateFrame"]
    scale = np.array([frame["width"],frame["height"]])
    tolerance = frame["distanceTolerancePixels"]
    result = {"sourceId":snapshot["sourceId"],"sourceArchiveSha256":trial["sourceArchiveSha256"],
              "sector":identities["sector"],"sourceExpected":source_total,"ownerClimbs":len(imports),
              "ownerComplete":sum(imports.values()),"expectedCountLessOwnerClimbs":source_total-len(imports),
              "ownerRecords":len(records),"distinctOwnerDeliveryKeys":len({x["idempotencyKey"] for x in owner["deliveries"]}),
              "rawPhotoSha256":face["originalPhotoSha256"],"tolerance":tolerance,
              "ownerSnapshotSha256":address(args.snapshot.read_bytes()),"ownerSqlEvidenceSha256":address(args.deliveries.read_bytes())}
    if not imports:
        return {**result, "status":"failed", "checked":[], "verifiedOnControlledFace":0,
                "verifiedReceiverClimbs":0,"eightClimbMilestonePassed":False,
                "panoramaMilestonePassed":False,"priorLineOnlyDelivered":0,
                "sourceInventory":inventory(rows, identities, []),
                "missingOnControlledFace":[r["number"] for r in face["climbs"]], "controlledFacePassed":False}
    sector, = [r for r in records.values() if r["kind"] == "SECTOR" and r["name"] == identities["sector"]]
    cliffs = [r for r in records.values() if r["kind"] == "CLIFF" and r["name"] == face["sourcePlace"]]
    if len(cliffs) > 1 or (cliffs and cliffs[0]["parentId"] != sector["id"]):
        raise ValueError("Expected one independently identified cliff in the sector")
    rock = cliffs[0] if cliffs else None
    if rock and rock["spatial"]["point"]["coordinates"] != [face["longitude"],face["latitude"]]:
        raise ValueError("Receiver changed the mapped cliff coordinates")
    candidates = [records[c] for c in imports if rock and records[c]["parentId"] == rock["id"]]
    all_media = {m["id"]:m for r in records.values() for m in r["media"]}
    traces = {v["label"]:v for v in drawing["routes"]}
    with ZipFile(args.archive) as z:
        manifest = z.read("manifest.json")
        assert address(manifest) == trial["sourceManifestSha256"]
        raw = z.read("sha256/" + face["originalPhotoSha256"])
        assert address(raw) == face["originalPhotoSha256"]
        with Image.open(io.BytesIO(raw)) as im:
            source_preview = np.array(im.convert("RGB").resize((270,180), Image.Resampling.LANCZOS), dtype=float)
    tapes = {}
    if args.tapes:
        for line in args.tapes.read_bytes().splitlines():
            tape = json.loads(line)
            key = (tape["climb"], tape["revision"], tape["png"], tape["background"])
            if key in tapes:
                raise ValueError("Duplicate attributed tape")
            tapes[key] = tape
    binaries = {}
    def media_body(origin, path, credential):
        if path not in binaries:
            raw = read(origin, path, credential, args.ca, 32*1024**2)
            if address(raw) != path.rsplit("/",1)[-1]:
                raise ValueError("Media bytes differ from the receiver address")
            binaries[path] = raw
        return binaries[path]
    checked, outstanding = [], []
    for ref in face["climbs"]:
        label = ref["number"]
        table, = [r for r in rows if r["Sub Sector"] == face["sourcePlace"] and r["#"] == label]
        found = [r for r in candidates if any(d.get("label") == label for d in r["climb"]["drawings"])]
        if not found:
            outstanding.append(label)
            continue
        record, = found
        line, = [d for d in record["climb"]["drawings"] if d.get("label") == label]
        cid = record["id"]
        points = [(p["x"]*scale[0], p["y"]*scale[1]) for p in line["points"]]
        original = traces[label]["points"]
        error = max(distance(sample(original),sample(points)),distance(sample(points),sample(original)),
                    np.linalg.norm(np.asarray(points[0])-original[0]),np.linalg.norm(np.asarray(points[-1])-original[-1]))
        grade = record.get("grade") or (record.get("gradeConversion") or {}).get("source")
        conflict = traces[label]["photoGrade"] != table["Grade"]
        grade_ok = ((not grade and any(x["printed"] == traces[label]["photoGrade"] and x["entryGrade"] == table["Grade"]
                                     for x in record.get("sourceGradeFindings",[]))) if conflict
                    else bool(grade and grade["value"] == table["Grade"]))
        photos = {m["imageView"]["role"]:m for m in record["media"] if m.get("imageView")}
        clean, source = photos["CLEANED"], photos["ORIGINAL"]
        assert clean["sha256"] == line["photoSha256"] and clean["assetId"] == line["photoId"]
        assert clean["imageView"]["originalSha256"] == source["sha256"]
        f = dict(subsector=face["sourcePlace"],climbId=cid,deliveryId=latest[cid]["idempotencyKey"],number=label,name=record["name"],ownerComplete=imports[cid],
                 sourceGrade=grade,gradeFindings=record.get("sourceGradeFindings",[]),gradePreserved=grade_ok,
                 nameMatches=(record["name"] or None) == ref["name"],ownerDrawingErrorPixels=round(float(error),3),
                 parentCliffId=rock["id"],photoSha256=source["sha256"],cleanedSha256=clean["sha256"])
        info = record.get("information") or {}
        history = {h["text"] for h in info.get("history",[])}
        equipment = {e["text"] for e in info.get("equipment",[])}
        f["sourceDetailChecks"] = {
            "singlePitch": record["route"]["statedPitchCount"] == 1,
            "traditional": record["roped"]["protectionStyle"] == "TRAD",
            "opening": all(table[k] in history for k in ("Date","Opened by") if table[k] != "?"),
            "equipment": all(k + ": " + table[k] in equipment for k in ("Bolt Conditions","Rebolted"))}
        if ref["name"] is None:
            f["verifiedSourceNameOmission"] = verified_unnamed(
                {"sourceVersionId":trial["sourceVersionId"], "originalSha256":trial["sourceArchiveSha256"]},
                record, [{"field":"name","value":ref["name"]}], all_media)
        images = {}
        for role, m in (("original",source),("cleaned",clean)):
            path = "/v1/rockdev-projections/source-maps/" + m["assetId"] + "/" + m["sha256"]
            data = media_body(args.catalog,path,args.projection_token)
            assert len(data) == m["byteSize"]
            with Image.open(io.BytesIO(data)) as im:
                images[role] = im.convert("RGB")
        size = images["original"].size
        assert images["cleaned"].size == size
        miniature = np.asarray(images["original"].resize((270,180),Image.Resampling.LANCZOS),dtype=float)
        f["sourcePreviewMeanAbsoluteError"] = round(float(np.abs(miniature-source_preview).mean()),4)
        publication_check(f,args,media_body,all_media,clean,cid,size,original,scale,tolerance,tapes,png=args.png)
        pub = f.get("publication") or {}
        f["matchesReference"] = bool((f["ownerComplete"] or f.get("verifiedSourceNameOmission"))
            and f["nameMatches"] and f["gradePreserved"] and all(f["sourceDetailChecks"].values())
            and f["sourcePreviewMeanAbsoluteError"] < 3 and f["ownerDrawingErrorPixels"] <= tolerance
            and all(pub.get(k) is not None and pub[k] <= tolerance for k in ("inkError","bottomAnchorError"))
            and f.get("nativeRecording", {}).get("passed"))
        checked.append(f)
    matched = sum(v["matchesReference"] for v in checked)
    face_passed = matched == len(face["climbs"]) and not outstanding
    numbered_checks = verify_numbered_face(args,numbered,records,imports,latest,sector,media_body,all_media,tapes,
            {"sourceVersionId":trial["sourceVersionId"],"originalSha256":trial["sourceArchiveSha256"]})
    checked.extend(numbered_checks)
    pitch_audit=[]
    if getattr(args,"multipitch",False):
        from verify_website_pitches import audit
        pitch_audit=audit(args,records,all_imports,all_latest,sector,media_body,all_media,tapes,publication_check)
        checked.extend(v for v in pitch_audit if v["matchesReference"])
    bindings = list(checked)
    cohort_delivered = []
    if panorama:
        extra = verify_numbered_face(args,panorama,records,imports,latest,sector,media_body,all_media,tapes,
                {"sourceVersionId":trial["sourceVersionId"],"originalSha256":trial["sourceArchiveSha256"]},
                foreground["printedGradeReadings"])
        checked.extend(extra)
        candidates = {r["climbId"]:r["subjectId"] for r in foreground["nativeAssemblies"]}
        source = {r["subjectId"]:r for r in serial["subjects"]}
        if serial["sourceIdentities"]!=source_total or len(source)!=source_total or not set(latest)<=candidates.keys():
            raise ValueError("Received climbs cannot be reconciled to the source cohort")
        bindings = []
        controlled = {r["climbId"]:r for r in checked}
        for cid in latest:
            s = source[candidates[cid]]
            identity = {"subsector":s["place"],"number":s["number"],"climbId":cid}
            if cid in controlled and any(controlled[cid][k]!=v for k,v in identity.items()):
                raise ValueError("Source subject and independently verified owner identity disagree")
            bindings.append(identity)
            if s["previouslyLineOnly"]:
                cohort_delivered.append(identity)
    caption_checks = []
    if getattr(args,"caption_prior",None):
        from verify_website_caption_faces import audit, milestone as caption_milestone
        caption_checks,caption_prior,caption_ref=audit(args,trial,foreground,serial,records,imports,latest,sector,
                                                      media_body,all_media,tapes,publication_check)
        checked.extend(v for v in caption_checks if v["received"])
    verified = len({v["climbId"] for v in checked if v["matchesReference"]})
    target = set(numbered["milestone"])
    milestone = face_passed and target <= {v["number"] for v in numbered_checks if v["matchesReference"]}
    status = "failed" if len(imports)!=source_total or any(not v["matchesReference"] for v in checked) else "incomplete_reference"
    if verified == source_total == len(imports):
        status = "passed"
    new_gate = bool(panorama and len(imports)>=7 and verified>=6 and face_passed and
                    all(any(v["matchesReference"] and v["number"]==n for v in extra) for n in panorama["climbs"]) and
                    any(v["number"]=="1" and any(p["slot"]==10 and p["passed"] for p in v["appearances"])
                        for v in numbered_checks))
    scored_ids = {v["climbId"] for v in checked}
    scored_ids.update(v["climbId"] for v in pitch_audit if v.get("climbId") and
                      v["auditOutcome"] in ("failed","missing_source_view"))
    result = {**result, "status":status, "checked":checked, "restrictions":sector["description"],
            "multipitchAudit":pitch_audit, "nativePitchReceipts":len(all_imports)-len(imports),
            "verifiedReceiverClimbs":verified,"eightClimbMilestonePassed":milestone,
            "panoramaReceiverMilestonePassed":new_gate,"priorLineOnlyDelivered":len(cohort_delivered),
            "priorLineOnlyReceiverIdentities":cohort_delivered,
            "sourceInventory":inventory(rows, identities, bindings),
            "ownerIdsWithoutSourceMatch":sorted(set(imports) - {v["climbId"] for v in bindings}),
            "ownerIdsWithoutIndependentViewScore":sorted(set(imports) - scored_ids),
            "missingOnControlledFace":outstanding, "verifiedOnControlledFace":matched, "controlledFacePassed":face_passed}
    if caption_checks:
        result["captionFaceAudit"]=caption_checks
        result["captionFaceMilestone"]=caption_milestone(caption_checks,caption_prior,result,checked,caption_ref,foreground)
    return result


def multipitch_recheck(result, prior, foreground):
    if address(prior)!="46aa8ca83fda6bb499c5ac10be18779aec7a6f19ddbf31fa5c8a6c74f1e01ea0":
        raise ValueError("Wrong historical Espinhaço receiver score")
    previous=json.loads(prior)
    def received(score):
        return {(r["subsector"],r["printedNumber"]):r["matchedOwnerId"] for r in score["sourceInventory"] if r["matchedOwnerId"]}
    old,now=received(previous),received(result)
    missing=[key for key in old if now.get(key)!=old[key]]
    routes={("Espinhaço",n) for n in ("11","13")}
    controls={(r["subsector"],r["number"]) for r in previous["checked"] if r["matchesReference"]}|routes
    passed={(r["subsector"],r["number"]) for r in result["checked"] if r["matchesReference"]}
    additional={("Espinhaço","11"),("Espinhaço","30")}
    provider=foreground["provider"]
    return {"priorOwnerClimbsRetained":len(old)-len(missing),"priorIdentityRegressions":sorted(missing),
            "missingRequiredReceipts":sorted(additional-now.keys()),"requiredControlsPassed":len(controls&passed),
            "failedRequiredControls":sorted(controls-passed),
            "passed":bool(result["sourceExpected"]==102 and len(now)>=22 and len(old)==20 and not missing
                          and additional<=now.keys() and len(controls)==8 and controls<=passed
                          and all(provider[k]==0 for k in ("attempts","entries","unsettled","settledMicroUsd")))}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for n in ("gold","archive","snapshot","deliveries","output","ca","projection-token","rockdev-token"):
        parser.add_argument("--"+n,type=Path,required=True)
    parser.add_argument("--catalog",required=True)
    parser.add_argument("--multipitch",action="store_true")
    parser.add_argument("--pitch-reference",type=int,choices=(1,2),default=1)
    parser.add_argument("--transfer-score",action="store_true",help="Include the independently frozen Miradouro measurements")
    parser.add_argument("--previous-score",type=Path,help="Frozen twenty-climb receiver result for the multipitch recheck")
    parser.add_argument("--caption-prior",type=Path,help="Use the frozen eleven-route controls and previous 22 receipts")
    parser.add_argument("--readings",type=Path,help="Original-photo optical readings for the multipitch comparison")
    parser.add_argument("--rockdev",required=True)
    parser.add_argument("--tapes",type=Path)
    parser.add_argument("--foreground",type=Path,help="Verify source grade readings and reconcile all delivered subject IDs")
    parser.add_argument("--cohort",type=Path,help="Source identity inventory and previous line-only cohort")
    parser.add_argument("--png",type=Path)
    parser.add_argument("--png-dir",type=Path, help="Save numbered-photo publications by source photo digest")
    args=parser.parse_args()
    if bool(args.foreground)!=bool(args.cohort):
        parser.error("Supply foreground readings and source cohort together")
    if args.caption_prior and not (args.foreground and args.readings and args.transfer_score):
        parser.error("Caption qualification requires the fresh readings, full cohort and previous transfer controls")
    if args.multipitch and not (args.readings and args.foreground):
        parser.error("Multipitch verification requires the optical readings, foreground report and cohort")
    if (args.transfer_score or args.pitch_reference!=1) and not args.multipitch:
        parser.error("A versioned pitch reference or transfer score requires multipitch verification")
    if args.png_dir:
        args.png_dir.mkdir(parents=True,exist_ok=True)
    result=verify(args)
    if args.previous_score:
        if not args.multipitch or args.pitch_reference!=2:
            parser.error("The multipitch recheck requires the corrected reference")
        result["multipitchRecheck"]=multipitch_recheck(result,args.previous_score.read_bytes(),json.loads(args.foreground.read_bytes()))
    if args.transfer_score:
        transfer,=(r for r in result["multipitchAudit"] if r["number"]=="16")
        result["reservedTransfer"]={k:transfer[k] for k in ("name","number","auditOutcome","matchesReference","missingAppearances")}
    args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n")
    print(json.dumps({k:result[k] for k in ("status","sourceExpected","ownerClimbs","verifiedOnControlledFace","controlledFacePassed")}))
    raise SystemExit(0 if result["status"] == "passed" else 1)
