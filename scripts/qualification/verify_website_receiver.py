"""Compare a website sector's received climbs and published drawings to its frozen originals."""
import argparse
import hashlib
import io
import json
from pathlib import Path
from zipfile import ZipFile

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
            f["nativeRecording"] = inspect_tape(tapes[key],binding,np.asarray(original),(0,0,1,1),np.asarray(size),annotation)


def verify_numbered_face(args,ref,records,imports,latest,sector,media_body,all_media,tapes,trial):
    """One owner identity per climb, one native publication check per source photo."""
    rocks = [v for v in records.values() if v["kind"]==ref["rockKind"] and v["name"]==ref["subsector"]
             and v["parentId"]==sector["id"]]
    if len(rocks)>1:
        raise ValueError("Numbered rock has multiple owner identities")
    candidates = [records[c] for c in imports if rocks and records[c]["parentId"]==rocks[0]["id"]]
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
                    images.append((im.size,np.asarray(im.convert("RGB").resize((270,180),Image.Resampling.LANCZOS),float)))
            size,preview = images[0]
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
        expected = {p["slot"] for p in ref["plates"] if p["routes"][number]["extent"]!="absent"}
        unnamed = climb["name"] is None and verified_unnamed(trial,record,[{"field":"name","value":None}],all_media)
        checked.append({"subsector":ref["subsector"],"number":number,"climbId":cid,"deliveryId":latest[cid]["idempotencyKey"],
                        "appearances":list(tested.values()),"missingAppearances":sorted(expected-tested.keys()),
                        "matchesReference":bool((imports[cid] or unnamed) and record["kind"]=="PROBLEM" and
                            record.get("printedLabel")==number and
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
    verified = sum(bool(v["matchesReference"]) for v in checked)
    target = set(numbered["milestone"])
    milestone = face_passed and target <= {v["number"] for v in numbered_checks if v["matchesReference"]}
    status = "failed" if len(imports)!=source_total or any(not v["matchesReference"] for v in checked) else "incomplete_reference"
    if verified == source_total == len(imports):
        status = "passed"
    return {**result, "status":status, "checked":checked, "restrictions":sector["description"],
            "verifiedReceiverClimbs":verified,"eightClimbMilestonePassed":milestone,
            "sourceInventory":inventory(rows, identities, checked),
            "ownerIdsWithoutSourceMatch":sorted(set(imports) - {v["climbId"] for v in checked}),
            "missingOnControlledFace":outstanding, "verifiedOnControlledFace":matched, "controlledFacePassed":face_passed}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for n in ("gold","archive","snapshot","deliveries","output","ca","projection-token","rockdev-token"):
        parser.add_argument("--"+n,type=Path,required=True)
    parser.add_argument("--catalog",required=True)
    parser.add_argument("--rockdev",required=True)
    parser.add_argument("--tapes",type=Path)
    parser.add_argument("--png",type=Path)
    parser.add_argument("--png-dir",type=Path, help="Save numbered-photo publications by source photo digest")
    args=parser.parse_args()
    if args.png_dir:
        args.png_dir.mkdir(parents=True,exist_ok=True)
    result=verify(args)
    args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n")
    print(json.dumps({k:result[k] for k in ("status","sourceExpected","ownerClimbs","verifiedOnControlledFace","controlledFacePassed")}))
    raise SystemExit(0 if result["status"] == "passed" else 1)
