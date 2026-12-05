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

from rockingest_engine import blobs, capture, climb_assembly, operation_modes, semantics
from rockingest_engine.climb_publication import verified_omissions
from rockingest_engine.db import canonical, connect, digest, stable_id
from rockingest_engine.delivery import owner_deliveries_paused, source_copy
from rockingest_engine.pdf_map_ocr import GuideMapOcrTimeout, MAP_CONTEXT_PHASE
from rockingest_engine.source_pdf_scan_resume import PENDING as SCAN_PENDING_REASON, ScanPending
from rockingest_engine.source_topos import _image_bytes
from numbered_boulder_pdf import PRIMES, UNPANELLED_ROUTE, entity, lines, read_panels, shared_sections, structure
import lettered_boulder_pdf as lettered
import lettered_pdf_absence as text_only
from numbered_photo_lines import trace
from shared_route_sections import POLICY, extend
from foreground_verified_text import approve, assess_name, table_cells, verify
from foreground_delivery import deliver, reconcile_deliveries
from foreground_media import assess_variant_line, read_ink, prepare_assets
from foreground_context import prepare as prepare_context
from foreground_pdf_inventory import register_inventory

MAX_PDF_BYTES = 256 * 1024 * 1024
MAX_LETTERED_ENTRIES = 2_000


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
        if operation_modes.current(db) != "automatic":
            raise ValueError("isolated processing mode differs from the frozen automatic policy")
        if db.execute("SELECT paused FROM settings WHERE id=1").fetchone()["paused"]:
            raise ValueError("source processing is paused")
        if owner_deliveries_paused(db):
            raise ValueError("owner deliveries are paused")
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
    sealed=blobs.path(row["original_blob"])
    if not sealed.exists() or not original.samefile(sealed):
        with original.open("rb") as stream:
            if blobs.put_stream(stream,limit=MAX_PDF_BYTES)!=row["original_blob"]:
                raise ValueError("immutable source copy mismatch")
    with connect() as db:
        retained=db.execute("SELECT receipt FROM source_copy_receipts WHERE version_id=%s",(version,)).fetchone()
    receipt=retained["receipt"] if retained else source_copy(row)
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
    with connect() as db:
        retained = {page["number"]:page for page in db.execute(
            "SELECT * FROM pages WHERE version_id=%s AND number BETWEEN 1 AND %s",(version,total))}
    for number in range(1, total+1):
        if saved:=retained.get(number):
            yield saved
            continue
        unit = stable_id(version, "foreground-page", number)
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


def optical_page(page, measured, consumed, table_panels, scanned_page, reader):
    scanned, holds, scan_consumed = lettered.scan_panels(page,measured,reader,consumed)
    fading = []
    if scanned_page and not (table_panels or scanned) and (image:=lettered.rendered_page(page,'RGB')):
        fading, fading_holds = lettered.read_fading_tables(image,reader)
        holds.extend({**hold,"pageImageSha256":page["image_blob"]} for hold in fading_holds)
    anchor, has_anchor = lettered.scan_context(page,measured,reader)
    return scanned, fading, holds, sorted(scan_consumed), anchor, has_anchor


def read_printed_scopes(pages,unassigned,scan_resume):
    # Keep these reads after the complete row pass and outside table receipts.
    # Adjacent pages can supply a running title or a separately printed opener.
    target_pages = {row['page'] for row in unassigned}
    nearby = {near for n in target_pages for near in range(max(1,n-2),min(len(pages),n+2)+1)}
    budget = lettered.ScanReads()
    readings = {}
    for number in sorted(nearby):
        page = pages[number-1]
        opener = number not in target_pages
        def measure(reader):
            return lettered.read_running_header_page(page,reader,raster_opener=opener)
        try:
            phase = lettered.RUNNING_HEADER_PHASE+('_opener' if opener else '')
            readings[number] = (scan_resume.page(page,phase,budget.read,measure)
                                if scan_resume else measure(budget))
        except ScanPending:
            return {**scan_resume.progress(len(pages),len(pages)),
                    'headerPagesThrough':max(readings,default=0),'nextHeaderPage':number}
    scopes = lettered.running_header_scopes(readings)
    for row in unassigned:
        if scope:=scopes.get(row['page']):
            row['printedScope'] = scope
    return None


def read_source(args):
    pages = list(captured_pages(args.sha256, args.version_id))
    area = sector = None
    compiled, problems, photos, issues, maps = [], [], [], [], []
    unassigned = []
    secondary = None
    table_contexts = set()
    table_count = 0
    scanned_sector = sector_proof = None
    scan_budget = lettered.ScanReads()
    scan_resume = getattr(args,"scan_resume",None)
    next_page = None
    scanned_area = None
    with pdfium.PdfDocument(str(args.pdf)) as document:
        for page in pages:
            n, text = page["number"], page["text"]
            content = lines(text)
            scanned_page = lettered.scan_backed(page)
            if not content and not scanned_page:
                scanned_sector = sector_proof = None
                issues.append({"page":n,"reason":"empty source page"})
                continue
            if not area:
                row = next((line for line in content if line.startswith("AREA ")), None)
                if row:
                    area = entity("area", "area", "", row[5:].strip(), None, n, row)
            classic_page = "grade" in text.casefold()
            sector_page = any(lettered.declares_scan_sector(line) for line in content)
            measured = lettered.rows(page) if classic_page or scanned_page or sector_page else []
            table_panels, table_holds, consumed = lettered.parse(measured) if classic_page else ([],[],set())
            def measure(reader):
                return optical_page(page,measured,consumed,table_panels,scanned_page,reader)
            try:
                optical = (scan_resume.page(page,"table",scan_budget.read,measure)
                           if scan_resume and (scanned_page or sector_page) else measure(scan_budget))
                scanned, fading, scan_holds, consumed_pages, scan_anchor, has_anchor = optical
                scan_consumed = set(consumed_pages)
                if (scanned or fading) and area and scanned_area is None:
                    area_page = pages[area["citation"]["pageNumber"]-1]
                    def measure_area(reader):
                        return lettered.scan_context(area_page,lettered.rows(area_page),reader,lettered.SCAN_AREA)
                    anchor,_ = (scan_resume.page(area_page,"area_caption",scan_budget.read,measure_area)
                                if scan_resume else measure_area(scan_budget))
                    scanned_area = bool(anchor and anchor["quote"]==area["citation"]["quote"])
            except ScanPending:
                next_page = n
                break
            def reported(issue):
                return {**issue,"page":n,"pageId":str(page["id"]),"textSha256":page["blob"]}
            issues.extend(reported(item) for item in [*table_holds,*scan_holds])
            if has_anchor:
                scanned_sector = sector_proof = None
                if scan_anchor:
                    scanned_sector = entity("scanned-sector:"+str(n),"sector","",scan_anchor["name"],
                                            area["ref"] if area else None,n,scan_anchor["quote"])
                    sector_proof = {**scan_anchor,"pageNumber":n,"pageId":str(page["id"]),"textSha256":page["blob"]}
            for tables, scoped_sector, raster_proof in ((table_panels,sector,None),([*scanned,*fading],scanned_sector,sector_proof)):
                if not tables:
                    continue
                if secondary is None and (tables is table_panels or (area and scoped_sector)):
                    secondary = lettered.secondary_pages(args.pdf)
                secondary_text = secondary or []
                stable=[]
                for slot,panel in enumerate(tables,1):
                    raster = panel.get("layout") in (lettered.SCAN_LAYOUT,lettered.FADING_LAYOUT)
                    accepted = ({entry["number"] for entry in panel["entries"]} if raster else
                                lettered.verify_panel(panel,secondary_text[n-1] if n<=len(secondary_text) else ''))
                    if raster_proof:
                        panel["sectorEvidence"] = raster_proof
                    retained=[]
                    for entry in panel["entries"]:
                        if entry["number"] not in accepted:
                            issues.append(reported({"code":"lettered_table_second_read_disagrees",
                                "rock":panel["rock"],"number":entry["printedNumber"],"quote":entry["header"],
                                "region":entry["rowRegion"],"heading":panel["heading"],"header":panel["header"]}))
                            continue
                        if table_count>=MAX_LETTERED_ENTRIES:
                            issues.append(reported({"code":"lettered_table_edition_limit","maximum":MAX_LETTERED_ENTRIES,
                                "rock":panel["rock"],"number":entry["printedNumber"],"quote":entry["header"],
                                "region":entry["rowRegion"]}))
                            break
                        proof = {"layout":lettered.LAYOUT,"heading":panel["heading"],"headingRegion":panel["headingRegion"],
                            "header":panel["header"],"row":entry["header"],
                            "rowRegion":entry["rowRegion"],"cells":entry["cells"],"pageId":str(page["id"]),
                            "textSha256":page["blob"],"pageImageSha256":page["image_blob"]}
                        if raster:
                            proof.update(lettered.panel_proof(panel))
                            proof.update(entry.get("rasterProof",{}))
                            if "labelReadingSha256" in entry:
                                proof["labelReadingSha256"] = entry["labelReadingSha256"]
                        valid_context = [(context and context["citation"]["pageNumber"]<=len(secondary_text) and
                                   [" ".join(line.split()) for line in secondary_text[context["citation"]["pageNumber"]-1].splitlines()]
                                       .count(context["citation"]["quote"])==1) for context in (area,scoped_sector)]
                        if raster:
                            if area and scoped_sector:
                                valid_context[0] = bool(scanned_area and valid_context[0])
                            else:
                                # A visible typed caption still anchors its own level.
                                # The graph requires the complete independently checked parent chain.
                                valid_context = [bool(scanned_area),bool(raster_proof)]
                        missing_scope = [part for part,valid in zip(("area","sector"),valid_context,strict=True) if not valid]
                        holds = [reported({**item,"pageImageSha256":page["image_blob"]} if raster else item)
                                 for item in entry["fieldHolds"]]
                        holds.extend(reported({"code":code,"rock":panel["rock"],"number":entry["printedNumber"],
                                               "quote":entry["header"],"region":entry["rowRegion"]})
                            for code in ("lettered_table_source_photo_unverified","lettered_table_source_line_unverified",
                                         "lettered_table_rock_location_unverified"))
                        if missing_scope:
                            placement = reported({"code":"lettered_table_sector_context_unverified",
                                "rock":panel["rock"],"number":entry["printedNumber"],"missingScope":missing_scope,**proof})
                            issues.append(placement)
                            if raster:
                                unassigned.append(dict(page=n,panel=slot,rock=panel["rock"],sector=None,**entry,
                                    sourceTable=proof,sourceHolds=[placement,*holds],unassignedScope=missing_scope))
                                table_count+=1
                            continue
                        problems.append(dict(page=n,panel=slot,rock=panel["rock"],sector=scoped_sector["name"],**entry,
                                             sourceTable=proof,sourceHolds=holds))
                        retained.append(entry)
                        table_count+=1
                    if retained:
                        stable.append({**panel,"entries":retained})
                if stable:
                    table_contexts.add(scoped_sector["name"])
                    compiled.append(lettered.compile_tables(page,pages,stable,area,scoped_sector))
            if not has_anchor and not scanned and not scan_consumed and not fading:
                scanned_sector = sector_proof = None
            if fading:
                continue
            if not content and not scanned:
                issues.append({"page":n,"reason":"empty source page"})
            if consumed or scan_consumed:
                content=lines("\n".join(lettered.quote(row) for i,row in enumerate(measured) if i not in consumed|scan_consumed))
            panels, panel_hold, panel_slots = read_panels(content)
            if panel_hold:
                issues.append({**panel_hold, "page": n, "pageId": str(page["id"]), "textSha256": page["blob"]})
            if not panels:
                if not panel_hold and not table_panels and not scan_consumed and len(content)==1 and not lettered.ROCK.fullmatch(content[0]):
                    sector = entity("map:"+str(n), "sector", "", content[0], area["ref"] if area else None, n, content[0])
                    geometry=page.get("geometry") or {}
                    if "imageRegions" not in geometry or geometry["imageRegions"]:
                        maps.append(dict(page=n,title=content[0]))
                continue
            if not panel_hold and (table_panels or scan_consumed):
                panel_hold = reported({"code":UNPANELLED_ROUTE,"missingReaderCapability":"mixed_legacy_and_lettered_photo_order"})
                issues.append(panel_hold)
            if not panel_hold:
                if not area or not sector:
                    raise ValueError(f"page {n} lacks its source context")
                graph = structure(n, panels, area, sector)
                result = semantics.compile_graph(graph, page, stable_id(args.version_id, "printed", n), context=pages)
                compiled.append(result)
                photos.extend(topo_photos(document, n, panels))
            # A held page gives us printed identities without a complete panel/image ordering.
            sector_name = sector["name"] if sector else None
            for slot,panel in zip(panel_slots,panels,strict=True):
                problems.extend(dict(page=n,panel=slot,rock=panel["rock"],sector=sector_name,**e) for e in panel["entries"])
    if table_contexts:
        shared_sections([entry for entry in problems if not entry.get("sourceTable")])
        for entry in problems:
            if entry.get("sourceTable"):
                entry.update(sharedSections=[],optionalFinish=None)
    else:
        shared_sections(problems)
    source=dict(pages=len(pages),maps=maps,observations=compiled,problems=problems,photos=photos,issues=issues)
    if unassigned:
        source["unassignedTableRows"] = unassigned
    if next_page:
        source["scanReading"] = scan_resume.progress(next_page-1,len(pages))
        source["sharedRouteChecks"] = {"policy":POLICY,"code":SCAN_PENDING_REASON}
        return source
    if unassigned and (scope_progress:=read_printed_scopes(pages,unassigned,scan_resume)):
        source["scanReading"] = scope_progress
        source["sharedRouteChecks"] = {"policy":POLICY,"code":SCAN_PENDING_REASON}
        return source
    if table_contexts:
        source["letteredSectors"]=sorted(table_contexts)
        classic_sectors={e["name"] for g in compiled if g.get("layout")!=lettered.LAYOUT
                         for e in g["entities"] if e["kind"]=="sector"}
        source["maps"]=[item for item in maps if item["title"] in classic_sectors]
        coverage=(text_only.examine(args.pdf,args.sha256,pages,problems,secondary)
            if not issues and not photos and all(entry.get("sourceTable") and not entry["sourceTable"].get("sourceLayout") for entry in problems)
            else {"policy":text_only.POLICY,"code":"lettered_text_scope_contains_unexamined_source_evidence"})
        source["letteredTextEvidence"]=coverage
        if coverage.get("code"):
            diagnostic={**coverage,"originalSha256":args.sha256}
            if number:=coverage.get("page"):
                page=pages[number-1]
                diagnostic.update(pageId=str(page["id"]),textSha256=page["blob"])
            issues.append(diagnostic)
    source["sharedRouteChecks"]={"policy":POLICY,**extend(args.pdf,source)}
    return source


def assemble(source, version, owner, readings, observations, verified_appearances, verified_context, *, only_climbs=None, reader_basis=None):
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
        scope=verified_context.get("letteredTextOnly")
        if scope and item["subjectId"] in scope["subjects"]:
            item["_letteredTextOnly"]={k:scope[k] for k in ("id","sha256")}
        elif item["subjectId"] in subject_entries:
            # The established photographic layout still requires affirmative trace and location work.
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
            climb_assembly.persist_candidate(db,version_row,item,reviewed,owner,schedule_delivery=False,numbered_pdf_reader=reader_basis)
    holds = []
    for item in candidates:
        own=next((record for record in item["records"] if record["id"]==item["id"]),None)
        holds.append({"subjectId":item["subjectId"], "climbId":item["id"],
                      "assemblyId":stable_id(version,item["id"],item["dependencySha256"],climb_assembly.RECIPE),
                      "parentRecordId":own["fields"].get("parentId") if own else None,
                      "errors":item["errors"], "missing":item["missing"],
                      **({"sourceOmissions":own["fields"]["climb"]["omissions"]}
                         if item.get("_letteredTextOnly") and own and own["fields"]["climb"]["omissions"] else {}),
                      **({"pendingWork":item["pendingWork"]} if item.get("pendingWork") else {})})
    return {"approvedRevisions":len(rows), "settledSubjects":len(settled), "compiledClimbs":len(candidates),
            "assemblyErrors":dict(Counter(reason.split(":")[0] for item in holds for reason in item["errors"])),
            "missingElements":dict(Counter(reason for item in holds for reason in item["missing"]))}, holds


def verify_reading(path,version,observations):
    if not observations.get("letteredSectors"):
        return verify(path,version,observations)
    tables,classic=[],[]
    for graph in observations["observations"]:
        (tables if graph.get("layout")==lettered.LAYOUT else classic).append(graph)
    checked,counts=lettered.stage(version,tables)
    register_inventory(version,observations,checked,stage=1)
    if not classic:
        return checked,approve(version,counts)
    legacy,audit=verify(path,version,{**observations,"observations":classic})
    return [*checked,*legacy],{**audit,"letteredFieldChecks":dict(counts)}


def deliver_ready(source, version, checked, observations, appearances, context, *, climb_id=None, assemblies=None, selection=None, reader_basis=None):
    if observations.get("sharedRouteChecks",{}).get("policy")!=POLICY:
        raise ValueError("Read and assemble the source under the current shared-route policy before delivery")
    if assemblies is None:
        _,assemblies=assemble(source,version,climb_assembly.snapshot(source),checked,observations,appearances,
                              context,only_climbs={climb_id} if climb_id else None,reader_basis=reader_basis)
    current={r["climbId"]:r["assemblyId"] for r in assemblies if not r["errors"]}
    result=deliver(version,climb_id=climb_id,climb_ids=selection,current=current)
    def rebuild(owner, group):
        _, holds = assemble(source,version,owner,checked,observations,appearances,context,only_climbs=group,reader_basis=reader_basis)
        return holds
    return reconcile_deliveries(source,version,result,rebuild)


def verified_assemblies(args, owner, checked, observations, media_checks, report, cells, attempted, only_climbs=None):
    from rockingest_engine import climb_approach_routing as routing, climb_assessment
    while True:
        stats,holds=assemble(args.source_id,args.version_id,owner,checked,observations,media_checks,
                             report["context"],only_climbs=only_climbs,reader_basis=getattr(args,"reader_basis",None))
        with connect() as db:
            text_scope=report["context"].get("letteredTextOnly",{}).get("sha256")
            asks=db.execute("""SELECT * FROM units WHERE version_id=%s AND (kind='climb_approach_route'
                OR (kind IN ('climb_assess','climb_verify_absence')
                    AND (input->'elements' IN ('["name"]'::jsonb,'["line"]'::jsonb) OR input->>'sourceScopeSha256'=%s)))
                AND receipt IS NULL ORDER BY ordinal""",(args.version_id,text_scope)).fetchall()
        asks=[u for u in asks if u["id"] not in attempted]
        if not asks:
            return stats,holds
        for unit in asks:
            attempted.add(unit["id"])
            if unit["kind"]!="climb_approach_route":
                if text_scope and unit["input"].get("sourceScopeSha256")==text_scope:
                    answer=text_only.assess(unit,observations["letteredTextEvidence"],args.sha256)
                    section="sourceOmissionAssessments"
                elif unit["input"]["elements"]==["name"]:
                    answer=assess_name(unit,observations,cells,args.sha256)
                    section="nameAssessments"
                else:
                    answer=assess_variant_line(args.pdf,unit,observations,media_checks,cells,args.sha256)
                    section="lineAssessments"
                if answer:
                    with connect() as db:
                        climb_assessment.commit(db,unit,answer,dispatch=False)
                report.setdefault(section,[]).append({"unit":str(unit["id"]),"kind":unit["kind"],"answered":bool(answer)})
                continue
            try:
                result=routing.perform(unit)
                with connect() as db:
                    routing.commit(db,unit,result,dispatch=False)
                report["routing"].append({"operation":unit["input"]["operation"],"resultSha256":result["resultSha256"]})
            except (ValueError,RuntimeError,httpx.HTTPError) as error:
                report["routing"].append({"operation":unit["input"]["operation"],"error":str(error)[:200]})


def deliver_source(source,version,fields,observations,appearances,context,holds,climb_id,prepare,*,reader_basis=None):
    result=deliver_ready(source,version,fields,observations,appearances,context,climb_id=climb_id,assemblies=holds,reader_basis=reader_basis)
    if climb_id:
        return result
    current={h["climbId"]:h for h in holds}
    failures={f["climbId"]:f for f in result["refusals"]}
    confirmed={r["climbId"] for r in result["receipts"]}
    dependencies={"variant_identity_pending","related_climb_acceptance_outstanding"}
    retryable={"climb_owner_changed","climb_evidence_changed"}
    while True:
        waiting={key for key,h in current.items() if dependencies.intersection(h["errors"])}
        waiting.update(key for key,f in failures.items() if f["code"] in retryable)
        if not waiting:
            break
        # An accepted sibling changes the inputs to both assembly and source
        # verification. A fresh assembly can ask a new absence question.
        _,prepared=prepare(climb_assembly.snapshot(source),only_climbs=waiting)
        current.update((h["climbId"],h) for h in prepared)
        if not any(not h["errors"] for h in prepared):
            break
        sent=deliver_ready(source,version,fields,observations,appearances,context,
                           assemblies=prepared,selection=waiting,reader_basis=reader_basis)
        for name in ("pending","posts"):
            result[name]+=sent[name]
        for name in ("receipts","rebuilt"):
            result[name].extend(sent[name])
        recovered={row["climbId"] for row in sent["receipts"]}
        for key in recovered:
            failures.pop(key,None)
        failures.update((row["climbId"],row) for row in sent["refusals"])
        # Only a further owner acknowledgement can unblock another pass. A
        # refusal with no progress returns to the caller with its exact reason.
        if not recovered-confirmed:
            break
        confirmed.update(recovered)
    result["refusals"]=list(failures.values())
    holds[:]=current.values()
    return result


def owner_outcomes(snapshot,version,original):
    with connect() as db:
        omissions=verified_omissions(db,snapshot,version,original)
    omitted={climb for climb,proof in omissions.items() if proof["element"]=="name"}
    variant_lines={climb for climb,proof in omissions.items() if proof["element"]=="line"}
    counted=sum(item["complete"] for item in snapshot["imports"])
    pending_ids={r["id"] for r in snapshot["imports"] if not r["complete"]}-omitted-variant_lines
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
    return 0 if run(args)["status"] == "delivered" else 1


def run(args):
    started = time.monotonic()
    args.output.mkdir(parents=True,exist_ok=False)
    report = {"startedAt":utc(), "sourceId":args.source_id, "versionId":args.version_id,
              "originalSha256":args.sha256, "status":"incomplete"}
    phase = "bind original"
    reader_basis = getattr(args,"reader_basis",None)
    scan_resume = getattr(args,"scan_resume",None)
    resumed = None
    try:
        if args.pdf.stat().st_size > MAX_PDF_BYTES:
            raise ValueError("source exceeds the foreground input bound")
        if scan_resume:
            original_identity,retained_original = scan_resume.verify_original(args.pdf)
        else:
            with args.pdf.open("rb") as stream:
                if hashlib.file_digest(stream,"sha256").hexdigest()!=args.sha256:
                    raise ValueError("supplied PDF does not match frozen digest")
        phase = "receiver baseline"
        before = climb_assembly.snapshot(args.source_id)
        save(args.output/"owner-before.json",before)
        phase = "archive frozen original"
        version = register(args.source_id,args.version_id,args.sha256)
        if reader_basis:
            phase = "reconcile retained owner acknowledgements"
            resumed = deliver(args.version_id,receipt_heads={head["climb_id"]:head["revision_id"] for head in before["heads"]})
            if resumed["refusals"]:
                report["delivery"] = resumed
                raise RuntimeError("climb_receipt_lookup_pending")
        phase = "archive frozen original"
        receipt = capture_source(args.pdf, args.version_id,version)
        report["archiveReceipt"] = receipt
        phase = "read original"
        observations = read_source(args)
        if scan_resume:
            scan_resume.assert_original(args.pdf,original_identity)
            if observations.get("scanReading"):
                scan_resume.retain_original(args.pdf,original_identity)
            elif retained_original:
                # The retained file identity avoids streaming the full input on
                # each provisional turn. Verify the bytes again before facts.
                final_identity,_ = scan_resume.verify_original(args.pdf,force=True)
                if final_identity!=original_identity:
                    raise ValueError("pdf_scan_original_changed")
        save(args.output/"source-reading.json",observations)
        register_inventory(version,observations)
        report["sharedRouteChecks"]=observations["sharedRouteChecks"]
        report["sourceReading"] = {"pages":observations["pages"], "maps":len(observations["maps"]),
            "numberedEntries":len(observations["problems"]),
            "rocks":len({(p.get("sector") if p.get("sourceTable") else None,p["rock"]) for p in observations["problems"]}),
            "namedInlineVariants":sum(len(e["variants"]) for e in observations["problems"]),
            "photos":len(observations["photos"]), "lineCandidates":sum(len(p["lines"]) for p in observations["photos"])}
        if unassigned:=observations.get("unassignedTableRows"):
            report["sourceReading"]["unassignedTableRows"] = len(unassigned)
            report["sourceReading"]["numberedEntries"] += len(unassigned)
            report["sourceReading"]["unassignedPhysicalLabels"] = len({(e['page'],e['panel'],e['rock']) for e in unassigned})
        if scan_reading:=observations.get("scanReading"):
            report.update(status="reading",scanReading=scan_reading)
            return report
        unrecognized_pages = sum(issue.get("code") == UNPANELLED_ROUTE for issue in observations["issues"])
        if unrecognized_pages:
            report["sourceReading"]["unrecognizedRoutePages"] = unrecognized_pages
            if not observations.get("letteredSectors") and not unassigned:
                raise ValueError(UNPANELLED_ROUTE)
        if not observations["problems"]:
            if unassigned:
                raise ValueError("lettered_table_area_or_sector_unverified")
            if any(issue.get("code","").startswith("lettered_table_") for issue in observations["issues"]):
                raise ValueError("lettered_table_rows_unverified")
            raise ValueError("unsupported_numbered_pdf_layout")
        phase = "verify printed cells and request automatic approval"
        checked, report["automaticApproval"] = verify_reading(args.pdf,version,observations)
        save(args.output/"checked-fields.json",checked)
        phase = "verify photographic route appearances"
        media_checks,report["photoChecks"]=read_ink(args.pdf,version,observations,checked)
        register_inventory(version,observations,checked,media_checks,stage=1)
        save(args.output/"checked-appearances.json",media_checks)
        phase = MAP_CONTEXT_PHASE
        if observations.get("letteredSectors"):
            classic=[g for g in observations["observations"] if g.get("layout")!=lettered.LAYOUT]
            sectors={e["name"] for g in classic for e in g["entities"] if e["kind"]=="sector"}
            if classic:
                report["context"]=prepare_context(args.pdf,version,{**observations,"observations":classic,
                    "maps":[item for item in observations["maps"] if item["title"] in sectors]})
            else:
                report["context"]={"maps":[],"locationStatus":"lettered_table_rock_location_unverified"}
                with connect() as db:
                    if not unassigned and not any(item["sourceTable"].get("sourceLayout")
                                                  for item in observations["problems"] if item.get("sourceTable")):
                        db.execute("UPDATE versions SET capture_closed=true WHERE id=%s AND NOT capture_closed",(version["id"],))
                    evidence=observations["letteredTextEvidence"]
                    if scope:=text_only.persist(db,version,evidence,checked):
                        report["context"].update(letteredTextOnly=scope,locationStatus="assessing_source_whereabouts_and_position")
        else:
            report["context"]=prepare_context(args.pdf,version,observations)
        phase = "prepare original and cleaned assets at RockDB"
        report["media"]=prepare_assets(args.version_id)
        phase = "assemble approved source observations"
        report.update(routing=[],nameAssessments=[],lineAssessments=[])
        cells,_,_=table_cells(args.pdf)
        attempted=set()
        def prepare(owner, only_climbs=None):
            return verified_assemblies(args,owner,checked,observations,media_checks,report,cells,attempted,only_climbs)
        report["assembly"],holds=prepare(before)
        register_inventory(version,observations,checked,media_checks,holds,stage=2)
        phase = "deliver sealed climbs and reconcile receipts"
        save(args.output/"assembly-holds.json",holds)
        report["delivery"] = deliver_source(args.source_id,args.version_id,checked,observations,media_checks,
                                            report["context"],holds,args.deliver_climb,prepare,reader_basis=reader_basis)
        if resumed:
            report["delivery"]["pending"] += resumed["pending"]
            report["delivery"]["receipts"] = resumed["receipts"] + report["delivery"]["receipts"]
        register_inventory(version,observations,checked,media_checks,holds,stage=3)
        if scope:=report["context"].get("letteredTextOnly"):
            locations={hold["subjectId"] for hold in holds if any(
                item["element"]=="location" for item in hold.get("sourceOmissions",()))}
            if set(scope["subjects"])<=locations:
                report["context"]["locationStatus"]="source_position_absence_verified"
        save(args.output/"assembly-holds.json",holds)
        report["assembly"]["assemblyErrors"]=dict(Counter(err.split(":")[0] for h in holds for err in h["errors"]))
        report["assembly"]["missingElements"]=dict(Counter(field for h in holds for field in h["missing"]))
    except climb_assembly.AssemblerTimeout as error:
        report["error"] = error.evidence(phase)
    except Exception as error:
        if isinstance(error,GuideMapOcrTimeout) and phase==MAP_CONTEXT_PHASE and error.image:
            report["error"] = error.evidence()
        else:
            report["error"] = {"phase":phase,"type":type(error).__name__,"reason":str(error)[:350],
                               "detail":getattr(error,"detail",None)}
    finally:
        try:
            if "scanReading" not in report:
                census = report.get("sourceReading", {})
                expected=census.get("numberedEntries",0)+census.get("namedInlineVariants",0)
                accepted=("error" not in report and not args.deliver_climb and expected and
                          not census.get("unrecognizedRoutePages") and
                          len(holds)==expected and not report["assembly"]["assemblyErrors"] and
                          not report["delivery"]["refusals"])
                expected_ids={h["climbId"] for h in holds} if accepted else set()
                after,outcome=publication_outcome(args,expected_ids,time.monotonic()+args.publication_timeout)
                save(args.output/"owner-after.json",after)
                report["owner"]={"before":len(before["imports"]) if "before" in locals() else None,**outcome}
                with connect() as db:
                    if "version" in locals():
                        climb_assembly.reconcile_inventory(db,version,after)
                    report["provider"] = db.execute("""SELECT (SELECT count(*) FROM agent_attempts a JOIN units u ON u.id=a.unit_id
                        WHERE u.version_id=%s) AS attempts, count(*) AS entries, coalesce(sum(e.settled_microusd),0)::bigint AS "settledMicroUsd",
                        count(*) FILTER(WHERE e.settled_microusd IS NULL) AS unsettled
                        FROM provider_spend_entries e JOIN agent_attempts a ON a.id=e.attempt_id JOIN units u ON u.id=a.unit_id
                        WHERE u.version_id=%s""",(args.version_id,args.version_id)).fetchone()
                if expected_ids and {v["id"] for v in after["imports"]}==expected_ids and outcome["awaitingVerification"]:
                    report["awaitingPublicationIds"]=sorted(expected_ids)
                if (expected_ids and report["owner"]["after"]==expected and not report["owner"]["awaitingVerification"]
                        and {v["id"] for v in after["imports"]}==expected_ids):
                    report["status"] = "delivered"
        except climb_assembly.AssemblerTimeout as error:
            report["readbackError"] = error.evidence("receiver publication readback")
        except Exception as error:
            report["readbackError"] = {"type":type(error).__name__,"reason":str(error)[:350],"detail":getattr(error,"detail",None)}
        finally:
            report.update(finishedAt=utc(),elapsedSeconds=round(time.monotonic()-started,2))
            save(args.output/"run.json",report)
            print(json.dumps(report,ensure_ascii=False))
    # Only the independent reference comparison can award a qualification pass.
    return report


if __name__=="__main__":
    raise SystemExit(main())
