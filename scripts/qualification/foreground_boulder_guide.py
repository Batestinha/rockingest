"""Run one original against the qualifying RockSuite peers in the foreground.

The clean receiver, archive and engine store belong to this qualification.
The scorer runs separately and the importer never opens the reference.
"""
import argparse
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import time
from uuid import UUID

import httpx
import numpy as np
import pypdfium2 as pdfium
from psycopg.types.json import Jsonb

from rockingest_engine import blobs, capture, climb_assembly, semantics
from rockingest_engine.db import canonical, connect, digest, stable_id
from rockingest_engine.delivery import source_copy
from rockingest_engine.source_topos import _image_bytes
from numbered_boulder_pdf import entries, entity, lines, structure
from numbered_photo_lines import trace
from foreground_verified_text import verify
from foreground_delivery import deliver


def utc():
    return datetime.now(timezone.utc).isoformat()


def save(path, value):
    partial = path.with_suffix(".pending")
    partial.write_bytes(canonical(value))
    partial.replace(path)


def register(source, version, original):
    with connect() as db:
        if db.execute("SELECT current_setting('rockingest.qualification', true) AS setting").fetchone()["setting"] != "foreground":
            raise ValueError("foreground qualification requires an isolated engine database")
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (source,))
        db.execute("""INSERT INTO sources(id,identity,kind,display_name) VALUES(%s,%s,'file',%s)
            ON CONFLICT(id) DO NOTHING""", (source, "sha256:"+original, "Foreground PDF qualification"))
        db.execute("""INSERT INTO versions(id,source_id,number,sha256,original_blob,media_type)
            VALUES(%s,%s,1,%s,%s,'application/pdf') ON CONFLICT(id) DO NOTHING""",
            (version,source,original,original))
        row = db.execute("SELECT * FROM versions WHERE id=%s AND source_id=%s AND current", (version, source)).fetchone()
        if not row or row["original_blob"] != original or row["sha256"] != original:
            raise ValueError("source, edition and original do not match")
        return row


def capture_source(original, version, row):
    with original.open("rb") as stream:
        stored = blobs.put_stream(stream, limit=64*1024*1024)
    if stored != row["original_blob"]:
        raise ValueError("immutable source copy mismatch")
    receipt = source_copy(row)
    if receipt is None:
        raise RuntimeError("source archival has not finished")
    with connect() as db:
        db.execute("INSERT INTO source_copy_receipts(version_id,receipt) VALUES(%s,%s) ON CONFLICT DO NOTHING",
                   (version, Jsonb(receipt)))
    return receipt


def captured_pages(original, version):
    total = capture.file_info(original, "application/pdf")["pages"]
    if not 1 <= total <= 200:
        raise ValueError("the guide exceeds the foreground page limit")
    for number in range(1, total+1):
        unit = stable_id(version, "foreground-page", number)
        with connect() as db:
            saved = db.execute("SELECT * FROM pages WHERE version_id=%s AND number=%s", (version,number)).fetchone()
        if saved:
            yield saved
            continue
        result = capture.render_page(original, "application/pdf", number, recognize_text=False)
        blob = blobs.put(result["text"].encode())
        page_id = stable_id(version, "page", number)
        with connect() as db:
            db.execute("""INSERT INTO units(id,version_id,kind,input_key,input,receipt,completed_at)
                VALUES(%s,%s,'foreground_capture',%s,'{}',%s,now()) ON CONFLICT(id) DO NOTHING""",
                (unit, version, str(number), Jsonb({"imageSha256":result["image_blob"],"textSha256":blob})))
            db.execute("""INSERT INTO pages(id,version_id,unit_id,number,title,text,blob,sha256,image_blob,width,height,geometry)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(id) DO NOTHING""",
                (page_id,version,unit,number,f"Page {number}",result["text"],blob,blob,result["image_blob"],
                 result["width"],result["height"],Jsonb(result["geometry"])))
            saved = db.execute("SELECT * FROM pages WHERE id=%s", (page_id,)).fetchone()
        yield saved


def topo_photos(document, number, panels):
    with closing(document[number-1]) as page:
        width, height = page.get_size()
        images = sorted((obj for obj in page.get_objects(filter=[pdfium.raw.FPDF_PAGEOBJ_IMAGE])
                         if obj.get_px_size()[0] >= 300), key=lambda obj:-obj.get_bounds()[3])
        if len(images) != len(panels):
            raise ValueError(f"page {number} has {len(images)} photos for {len(panels)} text panels")
        result = []
        for i, (obj,panel) in enumerate(zip(images, panels, strict=True), 1):
            left,bottom,right,top = obj.get_bounds()
            frame = [left/width, 1-top/height, right/width, 1-bottom/height]
            with closing(obj.get_bitmap()) as bitmap:
                rgb = np.asarray(bitmap.to_pil().convert("RGB"))
            def point(xy):
                x,y = xy
                return [round(frame[0]+(frame[2]-frame[0])*x/rgb.shape[1], 6),
                        round(frame[1]+(frame[3]-frame[1])*y/rgb.shape[0], 6)]
            markings = trace(rgb)
            for item in markings:
                item["label"] = point(item["label"])
                item["points"] = [point(p) for p in item["points"]]
            result.append(dict(page=number, panel=i, rock=panel["rock"], frame=frame,
                               originalPhotoSha256=hashlib.sha256(_image_bytes(obj)).hexdigest(), lines=markings))
        return result


def read_source(args):
    pages = list(captured_pages(args.sha256, args.version_id))
    area = sector = None
    compiled, problems, photos, issues, maps = [], [], [], [], []
    with pdfium.PdfDocument(str(args.pdf)) as document:
        for page in pages:
            n, text = page["number"], page["text"]
            content = lines(text)
            if not content:
                issues.append({"page":n,"reason":"empty source page"})
                continue
            if not area:
                row = next((line for line in content if line.startswith("AREA ")), None)
                if row:
                    area = entity("area", "area", "", row[5:].strip(), None, n, row)
            panels = entries(text)
            if not panels:
                if len(content)==1:
                    sector = entity("map:"+str(n), "sector", "", content[0], area["ref"] if area else None, n, content[0])
                    maps.append(dict(page=n,title=content[0]))
                continue
            if not area or not sector:
                raise ValueError(f"page {n} lacks its source context")
            graph = structure(n, panels, area, sector)
            result = semantics.compile_graph(graph, page, stable_id(args.version_id, "printed", n), context=pages)
            compiled.append(result)
            photos.extend(topo_photos(document, n, panels))
            for i,panel in enumerate(panels,1):
                problems.extend(dict(page=n,panel=i,rock=panel["rock"],sector=sector["name"],**e) for e in panel["entries"])
    return dict(pages=len(pages),maps=maps,observations=compiled,problems=problems,photos=photos,issues=issues)


def assemble(source, version, owner, readings):
    from rockingest_engine.climb_assets import photos
    from rockingest_engine.climb_readiness import settled_subjects
    with connect() as db:
        reviewed = climb_assembly.approved_rows(db, version)
        settled = sorted(settled_subjects(db, version))
        media, pending = photos(db,version)
    rows = [{"sequence":i, "receivedAt":r["created_at"].isoformat(), "fact":{**r["payload"],
             "approval":{"kind":"system_derivation" if r["automatic"] else "fact_decision"}}}
            for i,r in enumerate(reviewed,1)]
    candidates = climb_assembly.compiler("assemble", dict(sourceId=source, rows=rows, snapshot=owner,
                                         settledSubjectIds=settled, pendingMediaSubjects=pending, photos=media))
    subject_entries = {e["subjectId"]:(e["rock"],e["number"]) for e in readings if e["number"] is not None}
    with connect() as db:
        version_row=db.execute("SELECT * FROM versions WHERE id=%s",(version,)).fetchone()
    for item in candidates:
        item["evidenceRevisionIds"]=sorted(str(r["revision_id"]) for r in reviewed if r["payload"]["sourceSubjectId"] in item["dependencies"])
        item["mediaSha256"]=climb_assembly.wire_digest([m for m in media if m["subjectId"] in item["dependencies"]])
        # Each numbered entry in this layout is in a photographic panel. Missing
        # preparation is owed work. It cannot be inferred as an absence of source imagery.
        if item["subjectId"] in subject_entries:
            if "photograph" in item["missing"]:
                item["errors"].append("source_photograph_preparation_outstanding")
            if "line" in item["missing"]:
                item["errors"].append("printed_topo_line_verification_outstanding")
        with connect() as db:
            climb_assembly.persist_candidate(db,version_row,item,reviewed,owner,schedule_delivery=False)
    holds = [{"subjectId":item["subjectId"], "climbId":item["id"],
              "errors":item["errors"], "missing":item["missing"]} for item in candidates]
    return {"approvedRevisions":len(rows), "settledSubjects":len(settled), "compiledClimbs":len(candidates),
            "assemblyErrors":dict(Counter(reason.split(":")[0] for item in holds for reason in item["errors"])),
            "missingElements":dict(Counter(reason for item in holds for reason in item["missing"]))}, holds


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pdf",type=Path,required=True)
    parser.add_argument("--sha256",required=True)
    parser.add_argument("--source-id",type=lambda v:str(UUID(v)),required=True)
    parser.add_argument("--version-id",type=lambda v:str(UUID(v)),required=True)
    parser.add_argument("--output",type=Path,required=True)
    args = parser.parse_args()
    started = time.monotonic()
    args.output.mkdir(parents=True,exist_ok=False)
    report = {"startedAt":utc(), "sourceId":args.source_id, "versionId":args.version_id,
              "originalSha256":args.sha256, "status":"incomplete"}
    phase = "bind original"
    try:
        if args.pdf.stat().st_size > 64*1024*1024:
            raise ValueError("source exceeds the foreground input bound")
        with args.pdf.open("rb") as stream:
            if hashlib.file_digest(stream,"sha256").hexdigest()!=args.sha256:
                raise ValueError("supplied PDF does not match frozen digest")
        phase = "receiver baseline"
        before = climb_assembly.snapshot(args.source_id)
        save(args.output/"owner-before.json",before)
        phase = "archive frozen original"
        version = register(args.source_id,args.version_id,args.sha256)
        receipt = capture_source(args.pdf, args.version_id,version)
        report["archiveReceipt"] = receipt
        phase = "read original"
        observations = read_source(args)
        save(args.output/"source-reading.json",observations)
        report["sourceReading"] = {"pages":observations["pages"], "maps":len(observations["maps"]),
            "numberedEntries":len(observations["problems"]), "rocks":len({p["rock"] for p in observations["problems"]}),
            "photos":len(observations["photos"]), "lineCandidates":sum(len(p["lines"]) for p in observations["photos"])}
        phase = "verify printed cells and request automatic approval"
        checked, report["automaticApproval"] = verify(args.pdf,version,observations)
        save(args.output/"checked-fields.json",checked)
        phase = "assemble approved source observations"
        report["assembly"], holds = assemble(args.source_id,args.version_id,before,checked)
        save(args.output/"assembly-holds.json",holds)
        phase = "deliver sealed climbs and reconcile receipts"
        report["delivery"] = deliver(args.version_id)
    except Exception as error:
        report["error"] = {"phase":phase,"type":type(error).__name__,"reason":str(error)[:350]}
    finally:
        try:
            after = climb_assembly.snapshot(args.source_id)
            save(args.output/"owner-after.json",after)
            report["owner"] = {"before": len(before["imports"]) if "before" in locals() else None, "after": len(after["imports"]),
                               "complete":sum(item["complete"] for item in after["imports"])}
            with connect() as db:
                report["provider"] = db.execute("""SELECT (SELECT count(*) FROM agent_attempts a JOIN units u ON u.id=a.unit_id
                    WHERE u.version_id=%s) AS attempts, count(*) AS entries, coalesce(sum(e.settled_microusd),0)::bigint AS "settledMicroUsd",
                    count(*) FILTER(WHERE e.settled_microusd IS NULL) AS unsettled
                    FROM provider_spend_entries e JOIN agent_attempts a ON a.id=e.attempt_id JOIN units u ON u.id=a.unit_id
                    WHERE u.version_id=%s""",(args.version_id,args.version_id)).fetchone()
            delivery = report.get("delivery", {})
            census = report.get("sourceReading", {})
            if ("error" not in report and not report["assembly"]["assemblyErrors"] and not delivery.get("refusals")
                    and census.get("numberedEntries", 0) > 0 and report["owner"]["complete"] == census["numberedEntries"]
                    and report["owner"]["after"] == report["owner"]["complete"]):
                report["status"] = "delivered"
        except Exception as error:
            report["readbackError"] = {"type":type(error).__name__,"reason":str(error)[:350]}
        finally:
            report.update(finishedAt=utc(),elapsedSeconds=round(time.monotonic()-started,2))
            save(args.output/"run.json",report)
            print(json.dumps(report,ensure_ascii=False))
    # Only the independent reference comparison can award a qualification pass.
    return 0 if report["status"] == "delivered" else 1


if __name__=="__main__":
    raise SystemExit(main())
