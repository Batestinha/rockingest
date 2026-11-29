"""Run one original against the qualifying RockSuite peers in the foreground.

The clean receiver, archive and engine store belong to this qualification.
The scorer runs separately and the importer never opens the reference.
"""
import argparse
from collections import Counter, defaultdict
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
from numbered_boulder_pdf import PRIMES, entries, entity, lines, shared_sections, structure
from numbered_photo_lines import trace
from shared_route_sections import POLICY, extend
from foreground_verified_text import assess_name, table_cells, verify
from foreground_delivery import deliver
from foreground_media import assess_variant_line, read_ink, prepare_assets
from foreground_context import prepare as prepare_context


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
            markings = trace(rgb,{e["number"]:e["description"] for e in panel["entries"]})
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
    shared_sections(problems)
    source=dict(pages=len(pages),maps=maps,observations=compiled,problems=problems,photos=photos,issues=issues)
    source["sharedRouteChecks"]={"policy":POLICY,**extend(args.pdf,source)}
    return source


def assemble(source, version, owner, readings, observations, verified_appearances, verified_context, *, only_climbs=None):
    positioned={label for sheet in verified_context["maps"] for label in sheet["rocks"]}
    needed, checked=defaultdict(set),defaultdict(set)
    relations={(entry["rock"],entry["number"]):entry["sharedSections"] for entry in observations["problems"]}
    optional={(e["rock"],e["number"]):e["optionalFinish"]["quote"] for e in observations["problems"] if e.get("optionalFinish")}
    topouts=defaultdict(set)
    full=defaultdict(set)
    for entry in observations["problems"]:
        needed[entry["rock"],entry["number"]].add((entry["page"],entry["panel"]))
    for panel in observations["photos"]:
        for line in panel["lines"]:
            needed[panel["rock"],line["number"]].add((panel["page"],panel["panel"]))
    for line in verified_appearances:
        checked[line["rock"],line["number"]].add((line["page"],line["panel"]))
        key=(line["rock"],line["number"])
        finish=line.get("optionalFinishProof") or {}
        if key in optional and finish.get("quote")==optional[key]:
            topouts[key].add((line["page"],line["panel"]))
        wanted={(r["part"],r["target"],r["quote"]) for r in relations.get(key,[])}
        matched={(r["part"],r["target"],r["quote"]) for r in line.get("sharedSectionProofs",[]) if r["policy"]==POLICY}
        if wanted and matched==wanted and all(target for _,target,_ in wanted):
            full[key].add((line["page"],line["panel"]))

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
    native_ids={item["subjectId"]:item["id"] for item in candidates}
    target_subjects={(v["rock"].translate(PRIMES),v["number"].translate(PRIMES)):v["subjectId"]
                     for v in readings if v["field"]=="source_label" and v["number"]}
    if only_climbs is not None:
        candidates=[candidate for candidate in candidates if candidate["id"] in only_climbs]
    subject_entries = {e["subjectId"]:(e["rock"],e["number"]) for e in readings if e["number"] is not None}
    unnamed={e["subjectId"] for e in readings if e.get("explicitUnnamedHeader")}
    with connect() as db:
        version_row=db.execute("SELECT * FROM versions WHERE id=%s",(version,)).fetchone()
    for item in candidates:
        item["_foreground"]=True
        item["evidenceRevisionIds"]=sorted(str(r["revision_id"]) for r in reviewed if r["payload"]["sourceSubjectId"] in item["dependencies"])
        item["mediaSha256"]=climb_assembly.wire_digest([m for m in media if m["subjectId"] in item["dependencies"]])
        # Each numbered entry in this layout is in a photographic panel. Missing
        # preparation is owed work. It cannot be inferred as an absence of source imagery.
        if item["subjectId"] in subject_entries:
            rock,number=subject_entries[item["subjectId"]]
            rock,number=rock.translate(PRIMES),number.translate(PRIMES)
            if needed[rock,number]-checked[rock,number]:
                item["errors"].append("printed_appearance_verification_outstanding")
            if relations.get((rock,number)) and needed[rock,number]-full[rock,number]:
                item["errors"].append("documented_shared_route_extent_outstanding")
            if (rock,number) in optional and needed[rock,number]-topouts[rock,number]:
                item["errors"].append("optional_top_out_verification_outstanding")
            for section in relations.get((rock,number),[]):
                target=native_ids.get(target_subjects.get((rock,section["target"])))
                field="START_POSITION" if section["part"]=="start" else "FINISH_RULE"
                record=next((r.get("fields",{}) for r in item["records"] if r["id"]==item["id"]),{})
                links=[o.get("relatedClimbId") for c in record.get("characteristics",[]) if c["key"]==field
                       for o in c["value"].get("observations",[]) if o.get("text")==section["quote"]]
                if not target or links!=[target]:
                    item["errors"].append("related_climb_acceptance_outstanding")
            if rock not in positioned or "location" in item["missing"]:
                item["errors"].append("printed_rock_location_verification_outstanding")
            if "name" in item["missing"] and item["subjectId"] not in unnamed:
                item["errors"].append("printed_name_omission_verification_outstanding")
            if "photograph" in item["missing"]:
                item["errors"].append("source_photograph_preparation_outstanding")
            if "line" in item["missing"]:
                item["errors"].append("printed_topo_line_verification_outstanding")
        with connect() as db:
            climb_assembly.persist_candidate(db,version_row,item,reviewed,owner,schedule_delivery=False)
    holds = [{"subjectId":item["subjectId"], "climbId":item["id"],
              "assemblyId":stable_id(version,item["id"],item["dependencySha256"],climb_assembly.RECIPE),
              "errors":item["errors"], "missing":item["missing"]} for item in candidates]
    return {"approvedRevisions":len(rows), "settledSubjects":len(settled), "compiledClimbs":len(candidates),
            "assemblyErrors":dict(Counter(reason.split(":")[0] for item in holds for reason in item["errors"])),
            "missingElements":dict(Counter(reason for item in holds for reason in item["missing"]))}, holds


def deliver_ready(source, version, checked, observations, appearances, context, *, climb_id=None, assemblies=None):
    if observations.get("sharedRouteChecks",{}).get("policy")!=POLICY:
        raise ValueError("Read and assemble the source under the current shared-route policy before delivery")
    if assemblies is None:
        _,assemblies=assemble(source,version,climb_assembly.snapshot(source),checked,observations,appearances,
                              context,only_climbs={climb_id} if climb_id else None)
    current={r["climbId"]:r["assemblyId"] for r in assemblies if not r["errors"]}
    result=deliver(version,climb_id=climb_id,current=current)
    changed=set(result.pop("reassemble"))
    replaced={e["climbId"]:e["id"] for e in result["refusals"] if e["climbId"] in changed}
    result["rebuilt"]=[]
    result["refusals"]=[e for e in result["refusals"] if e["climbId"] not in changed]
    # One owner change can invalidate dozens of sibling payloads. Compile all
    # newly refused climbs against one fresh source graph. Only a climb that
    # collides again needs its own final read immediately before its next POST.
    batches=[changed] if changed else []
    for attempt in range(2):
        collided=set()
        for group in batches:
            owner=climb_assembly.snapshot(source)
            _,holds=assemble(source,version,owner,checked,observations,appearances,context,only_climbs=group)
            eligible={h["climbId"]:h["assemblyId"] for h in holds if not h["errors"]}
            for h in holds:
                if h["errors"]:
                    result["refusals"].append({"climbId":h["climbId"],"code":",".join(h["errors"])})
            for climb in group-{h["climbId"] for h in holds}:
                result["refusals"].append({"climbId":climb,"code":"reassembly_did_not_seal"})
            if not eligible:
                continue
            sent=deliver(version,climb_ids=eligible,current=eligible)
            result["posts"]+=sent["posts"]
            result["receipts"].extend(sent["receipts"])
            retry=set(sent["reassemble"])
            existing={v["id"] for v in owner["imports"]}
            refused={v["climbId"] for v in sent["refusals"]}
            for climb in eligible:
                receipts=[v["id"] for v in sent["receipts"] if v["climbId"]==climb]
                result["rebuilt"].append({"climbId":climb,"supersededDeliveryId":replaced[climb],
                                          "acceptedDeliveryIds":receipts})
                if not receipts and climb not in existing|refused|retry:
                    result["refusals"].append({"climbId":climb,"code":"reassembly_did_not_seal"})
            for refusal in sent["refusals"]:
                if refusal["climbId"] in retry:
                    replaced[refusal["climbId"]]=refusal["id"]
                if attempt==1 or refusal["climbId"] not in retry:
                    result["refusals"].append(refusal)
            collided.update(retry)
        batches=[{climb} for climb in sorted(collided)]
    return result


def deliver_source(source,version,fields,observations,appearances,context,holds,climb_id):
    result=deliver_ready(source,version,fields,observations,appearances,context,climb_id=climb_id,assemblies=holds)
    if climb_id:
        return result
    # The owner resolves a variant or a shared position only after its partner
    # exists. Each pass must satisfy another real dependency to earn a next pass.
    visited=set()
    current={h["climbId"]:h for h in holds}
    pending=holds
    while True:
        waiting={h["climbId"] for h in pending if any(e in h["errors"] for e in (
            "variant_identity_pending","related_climb_acceptance_outstanding"))}
        if not waiting or frozenset(waiting) in visited:
            break
        visited.add(frozenset(waiting))
        _,pending=assemble(source,version,climb_assembly.snapshot(source),fields,observations,appearances,context,only_climbs=waiting)
        for h in pending:
            current[h["climbId"]]=h
            if h["errors"]:
                continue
            sent=deliver_ready(source,version,fields,observations,appearances,context,climb_id=h["climbId"],assemblies=[h])
            for field in ("pending","posts"):
                result[field]+=sent[field]
            for field in ("receipts","refusals","rebuilt"):
                result[field].extend(sent[field])
    holds[:]=current.values()
    return result


def owner_outcomes(snapshot,version,original):
    records={s["record"]["id"]:s["record"] for s in snapshot["records"]}
    published={(r["climbId"],pub["photoSha256"]) for record in records.values() for m in record["media"]
               if (pub:=m.get("publication")) for r in pub["routes"] if r["labelDrawn"] and r["climbId"] in pub["expectedClimbIds"]}
    with connect() as db:
        verified={str(r["id"]) for r in db.execute("""SELECT id FROM units WHERE version_id=%s AND kind='climb_verify_absence'
            AND receipt->>'absenceVerified'='true'""",(version,))}
    omitted=[]
    variant_lines=[]
    for item in snapshot["imports"]:
        record=records[item["id"]]
        details=record.get("climb") or {}
        proof=details.get("omissions",[])
        drawings=details.get("drawings",[])
        if (not item["complete"] and not record["name"] and not details.get("processing") and len(proof)==1
                and proof[0]["element"]=="name" and proof[0]["assessmentId"] in verified
                and proof[0]["sourceDocumentId"]==version and proof[0]["sourceSha256"]==original and drawings
                and all((item["id"],d["photoSha256"]) in published for d in drawings)):
            omitted.append(item["id"])
        main=records.get(record.get("variantOfId"),{})
        if (not item["complete"] and main and main.get("parentId")==record.get("parentId") and not drawings
                and not details.get("processing") and len(proof)==1 and proof[0]["element"]=="line"
                and proof[0]["assessmentId"] in verified and proof[0]["sourceDocumentId"]==version
                and proof[0]["sourceSha256"]==original):
            photos={m["sha256"] for m in record["media"] if (m.get("preparation") or {}).get("sourceDocumentId")==version}
            if photos & {m["sha256"] for m in main["media"]}:
                variant_lines.append(item["id"])
    counted=sum(item["complete"] for item in snapshot["imports"])
    pending_ids={r["id"] for r in snapshot["imports"] if not r["complete"]}-set(omitted)-set(variant_lines)
    return dict(after=len(snapshot["imports"]),complete=counted,verifiedSourceNameOmissions=len(omitted),
                verifiedVariantLineOmissions=len(variant_lines),
                awaitingVerification=len(pending_ids), pendingClimbIds=sorted(pending_ids))


def publication_outcome(args,expected_ids,deadline):
    etag,snapshot=climb_assembly.changed_snapshot(args.source_id)
    outcome=owner_outcomes(snapshot,args.version_id,args.sha256)
    progress=[]
    previous=None
    delay=30
    while True:
        if outcome!=previous:
            progress.append(dict(observedAt=utc(),**outcome))
            save(args.output/"publication-progress.json",progress)
            previous=outcome
            delay=30
        if not expected_ids or expected_ids!={row["id"] for row in snapshot["imports"]} or not outcome["awaitingVerification"]:
            break
        remaining=deadline-time.monotonic()
        if remaining<=0:
            break
        time.sleep(min(delay,remaining))
        etag,updated=climb_assembly.changed_snapshot(args.source_id,etag)
        if updated is not None:
            snapshot=updated
            outcome=owner_outcomes(snapshot,args.version_id,args.sha256)
        delay=min(60,delay*2)
    return snapshot,outcome


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pdf",type=Path,required=True)
    parser.add_argument("--sha256",required=True)
    parser.add_argument("--source-id",type=lambda v:str(UUID(v)),required=True)
    parser.add_argument("--version-id",type=lambda v:str(UUID(v)),required=True)
    parser.add_argument("--output",type=Path,required=True)
    parser.add_argument("--deliver-climb",type=lambda v:str(UUID(v)),help="Limit an isolated acceptance check to this climb")
    parser.add_argument("--publication-timeout",type=int,default=3600,
                        help="Maximum seconds to await published drawings after every expected climb was delivered")
    args = parser.parse_args()
    if not 0<=args.publication_timeout<=48*3600:
        parser.error("publication timeout must be between zero and 48 hours")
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
        report["sharedRouteChecks"]=observations["sharedRouteChecks"]
        report["sourceReading"] = {"pages":observations["pages"], "maps":len(observations["maps"]),
            "numberedEntries":len(observations["problems"]), "rocks":len({p["rock"] for p in observations["problems"]}),
            "namedInlineVariants":sum(len(e["variants"]) for e in observations["problems"]),
            "photos":len(observations["photos"]), "lineCandidates":sum(len(p["lines"]) for p in observations["photos"])}
        phase = "verify printed cells and request automatic approval"
        checked, report["automaticApproval"] = verify(args.pdf,version,observations)
        save(args.output/"checked-fields.json",checked)
        phase = "verify photographic route appearances"
        media_checks,report["photoChecks"]=read_ink(args.pdf,version,observations,checked)
        save(args.output/"checked-appearances.json",media_checks)
        phase = "verify guide context"
        report["context"]=prepare_context(args.pdf,version,observations)
        phase = "prepare original and cleaned assets at RockDB"
        report["media"]=prepare_assets(args.version_id)
        phase = "assemble approved source observations"
        from rockingest_engine import climb_approach_routing as routing, climb_assessment
        report["routing"]=[]
        report["nameAssessments"]=[]
        report["lineAssessments"]=[]
        cells,_,_=table_cells(args.pdf)
        attempted=set()
        while True:
            report["assembly"], holds = assemble(args.source_id,args.version_id,before,checked,observations,media_checks,report["context"])
            with connect() as db:
                asks=db.execute("""SELECT * FROM units WHERE version_id=%s AND (kind='climb_approach_route'
                    OR (kind IN ('climb_assess','climb_verify_absence') AND input->'elements' IN ('["name"]'::jsonb,'["line"]'::jsonb)))
                    AND receipt IS NULL ORDER BY ordinal""",(args.version_id,)).fetchall()
            asks=[u for u in asks if u["id"] not in attempted]
            if not asks:
                break
            for unit in asks:
                attempted.add(unit["id"])
                if unit["kind"]!="climb_approach_route":
                    if unit["input"]["elements"]==["name"]:
                        answer=assess_name(unit,observations,cells,args.sha256)
                    else:
                        answer=assess_variant_line(args.pdf,unit,observations,media_checks,cells,args.sha256)
                    if answer:
                        with connect() as db:
                            climb_assessment.commit(db,unit,answer,dispatch=False)
                    section="nameAssessments" if unit["input"]["elements"]==["name"] else "lineAssessments"
                    report[section].append({"unit":str(unit["id"]),"kind":unit["kind"],"answered":bool(answer)})
                    continue
                try:
                    result=routing.perform(unit)
                    with connect() as db:
                        routing.commit(db,unit,result,dispatch=False)
                    report["routing"].append({"operation":unit["input"]["operation"],"resultSha256":result["resultSha256"]})
                except (ValueError,RuntimeError,httpx.HTTPError) as error:
                    report["routing"].append({"operation":unit["input"]["operation"],"error":str(error)[:200]})
        phase = "deliver sealed climbs and reconcile receipts"
        save(args.output/"assembly-holds.json",holds)
        report["delivery"] = deliver_source(args.source_id,args.version_id,checked,observations,media_checks,
                                            report["context"],holds,args.deliver_climb)
        save(args.output/"assembly-holds.json",holds)
        report["assembly"]["assemblyErrors"]=dict(Counter(err.split(":")[0] for h in holds for err in h["errors"]))
        report["assembly"]["missingElements"]=dict(Counter(field for h in holds for field in h["missing"]))
    except Exception as error:
        report["error"] = {"phase":phase,"type":type(error).__name__,"reason":str(error)[:350]}
    finally:
        try:
            census = report.get("sourceReading", {})
            expected=census.get("numberedEntries",0)+census.get("namedInlineVariants",0)
            accepted=("error" not in report and not args.deliver_climb and expected and
                      len(holds)==expected and not report["assembly"]["assemblyErrors"] and
                      not report["delivery"]["refusals"])
            expected_ids={h["climbId"] for h in holds} if accepted else set()
            after,outcome=publication_outcome(args,expected_ids,time.monotonic()+args.publication_timeout)
            save(args.output/"owner-after.json",after)
            report["owner"]={"before":len(before["imports"]) if "before" in locals() else None,**outcome}
            with connect() as db:
                report["provider"] = db.execute("""SELECT (SELECT count(*) FROM agent_attempts a JOIN units u ON u.id=a.unit_id
                    WHERE u.version_id=%s) AS attempts, count(*) AS entries, coalesce(sum(e.settled_microusd),0)::bigint AS "settledMicroUsd",
                    count(*) FILTER(WHERE e.settled_microusd IS NULL) AS unsettled
                    FROM provider_spend_entries e JOIN agent_attempts a ON a.id=e.attempt_id JOIN units u ON u.id=a.unit_id
                    WHERE u.version_id=%s""",(args.version_id,args.version_id)).fetchone()
            if (expected_ids and report["owner"]["after"]==expected and not report["owner"]["awaitingVerification"]
                    and {v["id"] for v in after["imports"]}==expected_ids):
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
