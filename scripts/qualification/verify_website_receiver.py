"""Compare a website sector's received climbs and published drawings to its frozen originals."""
import argparse
import hashlib
import io
import json
from pathlib import Path
from urllib.parse import urlsplit
from zipfile import ZipFile

import numpy as np
from PIL import Image
from scipy.spatial import cKDTree

from check_sector_markings import sample, distance
from compare_foreground_guide import published_anchor_errors, published_route
from verify_foreground_photo import read
from verify_source_recordings import inspect_tape


def address(data):
    return hashlib.sha256(data).hexdigest()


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
    sector, = [r for r in records.values() if r["kind"] == "SECTOR" and r["name"] == identities["sector"]]
    cliffs = [r for r in records.values() if r["kind"] == "CLIFF" and r["name"] == face["sourcePlace"]]
    if len(cliffs) != 1 or cliffs[0]["parentId"] != sector["id"]:
        raise ValueError("Expected one independently identified cliff in the sector")
    rock = cliffs[0]
    if rock["spatial"]["point"]["coordinates"] != [face["longitude"],face["latitude"]]:
        raise ValueError("Receiver changed the mapped cliff coordinates")
    candidates = [records[c] for c in imports if records[c]["parentId"] == rock["id"]]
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
        f = dict(climbId=cid,deliveryId=latest[cid]["idempotencyKey"],number=label,name=record["name"],ownerComplete=imports[cid],
                 sourceGrade=grade,gradeFindings=record.get("sourceGradeFindings",[]),gradePreserved=grade_ok,
                 nameMatches=record["name"] == ref["name"],ownerDrawingErrorPixels=round(float(error),3),
                 parentCliffId=rock["id"],photoSha256=source["sha256"],cleanedSha256=clean["sha256"])
        info = record.get("information") or {}
        history = {h["text"] for h in info.get("history",[])}
        equipment = {e["text"] for e in info.get("equipment",[])}
        f["sourceDetailChecks"] = {
            "singlePitch": record["route"]["statedPitchCount"] == 1,
            "traditional": record["roped"]["protectionStyle"] == "TRAD",
            "opening": all(table[k] in history for k in ("Date","Opened by") if table[k] != "?"),
            "equipment": all(k + ": " + table[k] in equipment for k in ("Bolt Conditions","Rebolted"))}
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
            if args.png:
                if args.png.exists() and address(args.png.read_bytes()) != address(data):
                    raise ValueError("Publication changed while checking the shared photo")
                if not args.png.exists():
                    args.png.write_bytes(data)
            if key in tapes:
                binding = {"publication":f["publication"],"assetSha256":{"CLEANED":clean["sha256"]}}
                f["nativeRecording"] = inspect_tape(tapes[key],binding,np.asarray(original),(0,0,1,1),np.asarray(size),annotation)
        checked.append(f)
    return {"sourceId":snapshot["sourceId"],"sourceArchiveSha256":trial["sourceArchiveSha256"],
            "sector":sector["name"],"sourceExpected":source_total,"ownerClimbs":len(imports),
            "ownerComplete":sum(imports.values()),"expectedCountLessOwnerClimbs":source_total-len(imports),
            "ownerRecords":len(records),"distinctOwnerDeliveryKeys":len({x["idempotencyKey"] for x in owner["deliveries"]}),
            "rawPhotoSha256":face["originalPhotoSha256"],"tolerance":tolerance,"checked":checked,
            "missingOnControlledFace":outstanding,"restrictions":sector["description"],
            "ownerSnapshotSha256":address(args.snapshot.read_bytes()),"ownerSqlEvidenceSha256":address(args.deliveries.read_bytes())}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for n in ("gold","archive","snapshot","deliveries","output","ca","projection-token","rockdev-token"):
        parser.add_argument("--"+n,type=Path,required=True)
    parser.add_argument("--catalog",required=True)
    parser.add_argument("--rockdev",required=True)
    parser.add_argument("--tapes",type=Path)
    parser.add_argument("--png",type=Path)
    args=parser.parse_args()
    result=verify(args)
    args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n")
