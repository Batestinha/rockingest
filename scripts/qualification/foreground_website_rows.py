"""Stage and assemble independently corroborated website readings on isolated RockSuite peers."""
import argparse
import hashlib
import io
import json
import re
from collections import Counter, defaultdict
from contextlib import nullcontext
from functools import cache
from copy import deepcopy
from pathlib import Path
from urllib.parse import urldefrag, urlsplit
from uuid import UUID
from zipfile import BadZipFile, ZipFile

import numpy as np
import httpx
from bs4 import BeautifulSoup
from PIL import Image
from psycopg.types.json import Jsonb
from rockingest_engine import blobs, climb_approach_routing, climb_assembly, climb_assets, operation_modes, semantics, source_maps
from rockingest_engine.climb_readiness import settled_subjects
from rockingest_engine.db import connect, digest, stable_id
from rockingest_engine.delivery import owner_deliveries_paused
from rockingest_engine.web_sector_reading import described_rocks, normalized, place_name, published_restrictions, read_sector
from foreground_delivery import deliver, reconcile_deliveries, recover_website_receipts
from foreground_verified_text import approve, persist, register_entities
from read_sector_website import captured, with_trusted_catalogue
from read_website_photos import body
from website_photo_sources import checked_plates, composite_fields, gallery_photo_unit, matched_views, register_photo, visual_fields
from website_cross_view_wall import cleaning_input, recover_cross_view_walls, visual_fields as wall_fields
from website_illustrations import printed_access_map
from website_printed_grades import grade_key, registered_grades
from website_clean_photo import full_photo_frame, prepare as prepare_photos
from website_rock_faces import captioned_boulders, marked_faces
from website_authored_cliff import authored_cliffs
from website_ascending_stations import add_dashed_drawing
from website_description_sheets import bind_sheets
from website_embedded_legend import bind_keys, register_scans, additional_views, scan_fields
from website_pitch_variants import refine_featured
from website_arrow_stations import recover_itineraries
from website_sheet_annotations import apply_sheet_evidence
from website_observed_rocks import observed_rocks, record_single_number_rock_holds
from website_hardware_routes import recover_hardware_face
from website_plate_evidence import refine_plates, standalone_boulders
from website_station_branches import recover_branches
from website_named_exit import refine_named_exits
from website_graded_joins import recover_graded_joins
from website_boulder_exits import recover_common_exits
from website_decimal_boulders import recover_decimal_branches
from website_repeated_boulders import recover_repeated_boulders
from website_project_exits import recover_project_exits
from website_grade_intervals import register_grade_intervals, stage_interval_grades
from website_aid_stations import register_aid_paths
from website_station_spans import register_station_spans
from website_documentary_photos import documentary_captions, stage_documentary
from website_unnamed import check_names, name_evidence
from website_unlocated import check_locations, location_evidence
from rockingest_engine import source_appearances, owner_delivery_refusal
from website_entry_inventory import (inventory_composite_panels, inventory_cross_view_walls, inventory_overlaid_keys, inventory_rows, inventory_side_legends, inventory_swatch_numerals,
                                     inventory_uncaptioned_panoramas, record_preparations, record_traces)


RECIPE = "website-publisher-row-v1"


def version_record(source, edition, sha, base, receipt, settings):
    with connect() as db:
        if db.execute("SELECT current_setting('rockingest.qualification', true) AS env").fetchone()["env"] != "foreground":
            raise ValueError("An isolated foreground database is required")
        if operation_modes.current(db) != "automatic" or owner_deliveries_paused(db):
            raise ValueError("The foreground environment is not in automatic delivery mode")
        if (receipt["sourceDocumentId"] != edition or receipt["sha256"] != sha or
                receipt["sizeBytes"] != blobs.path(sha).stat().st_size or
                receipt["receiptSha256"] != digest({k: v for k, v in receipt.items() if k != "receiptSha256"})):
            raise ValueError("RockDB source copy does not match the selected archive")
        db.execute("INSERT INTO sources(id,identity,kind,display_name) VALUES (%s,%s,'web',%s) ON CONFLICT DO NOTHING",
                   (source, base, base))
        db.execute("""INSERT INTO versions(id,source_id,number,sha256,original_blob,media_type)
                    VALUES (%s,%s,1,%s,%s,'application/zip') ON CONFLICT DO NOTHING""", (edition, source, sha, sha))
        version = db.execute("SELECT * FROM versions WHERE id=%s AND source_id=%s AND current", (edition, source)).fetchone()
        if not version or version["original_blob"] != sha or version["sha256"] != sha:
            raise ValueError("Different edition registered for this source")
        if settings:
            if (settings["sourceId"],settings["sourceVersionId"],settings["sha256"],settings["kind"]) != (source,edition,sha,"web"):
                raise ValueError("Source settings do not identify the sealed website edition")
            if ((settings["autoPublish"] is not None and type(settings["autoPublish"]) is not bool)
                    or type(settings["archiveCaptureClosed"]) is not bool):
                raise ValueError("Invalid source settings")
            source_fields = (settings["identity"],settings["displayName"],settings["autoPublish"],settings["sourcePublicationDate"])
            db.execute("""UPDATE sources SET (identity,display_name,auto_publish,publication_date)=(%s,%s,%s,%s)
                WHERE id=%s AND (identity,display_name,auto_publish,publication_date) IS DISTINCT FROM (%s,%s,%s,%s)""",
                       (*source_fields,source,*source_fields))
            vfields = (settings["archiveCaptureClosed"],settings["versionPublicationDate"])
            db.execute("""UPDATE versions SET (capture_closed,publication_date)=(%s,%s)
                WHERE id=%s AND (capture_closed,publication_date) IS DISTINCT FROM (%s,%s)""",(*vfields,edition,*vfields))
            version = db.execute("SELECT * FROM versions WHERE id=%s", (edition,)).fetchone()
        db.execute("INSERT INTO source_copy_receipts(version_id,receipt) VALUES (%s,%s) ON CONFLICT DO NOTHING",
                   (edition, Jsonb(receipt)))
        return version


def register_page(db, version, doc, number, *, put=None):
    put=put or blobs.put
    edition = str(version["id"])
    unit = stable_id(edition, RECIPE, doc["url"])
    page_id = stable_id(edition, "published-page", doc["url"])
    original = doc["originalSha256"]
    text = "\n".join(b["text"] for b in doc["blocks"])
    db.execute("""INSERT INTO units(id,version_id,kind,input_key,input,receipt,completed_at)
                VALUES (%s,%s,'foreground_capture',%s,%s,%s,now()) ON CONFLICT DO NOTHING""",
               (unit, edition, doc["url"], Jsonb({"sourceUrl": doc["url"]}),
                Jsonb({"rawHtml": original, "assembledHtml": doc.get("assembledHtmlSha256"), "text": put(text.encode())})))
    db.execute("""INSERT INTO pages(id,version_id,unit_id,number,title,text,url,blob,sha256)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
               (page_id, edition, unit, number, doc["title"], text, doc["url"], original, original))
    page = db.execute("SELECT * FROM pages WHERE id=%s", (page_id,)).fetchone()
    if not page or page["sha256"] != original or page["text"] != text:
        raise ValueError("A previously staged page differs from the source")
    return page, unit


def fields_for(db, version, unit, entity, subject, cite, values, counts, *, placement=None):
    for field, value in values.items():
        fact_id = stable_id(entity["key"], RECIPE, field, value, digest(cite))
        fact = {"id": fact_id, "page_id": cite["pageId"], "subject_key": entity["key"], "subject_kind": entity["kind"],
                "subject_name": entity["name"], "field": field, "value": value, "citation": cite,
                "fact_sha256": digest([entity["key"], field, value, cite])}
        persist(db, version, unit, fact, subject, recipe=RECIPE, slot=field+":"+placement if placement else None)
        counts[field] += 1


def stage_composite_views(db,version,entity,subject,views,plates,photo_archive,pages,geometry,counts,*,photo_register=None):
    photo_register=photo_register or register_photo
    for view in views:
        if not (panel:=view.get("panel")) or not panel.get("solidStroke"):
            continue
        slot = view["slot"]
        if slot not in pages:
            plate=plates[slot]
            pages[slot]=photo_register(db,version,photo_archive(plate),plate)
        photo,image_unit=pages[slot]
        if evidence:=composite_fields(photo,view,entity["name"]):
            cite,values=evidence
            placement=digest([photo["sha256"],slot,panel["panelId"]])
            fields_for(db,version,image_unit,entity,subject,cite,values,counts,placement=placement)
            geometry[(subject,slot,view["number"],panel["panelId"])]=values["topo_line"]["geometry"]


def row_checks(entry,subject,plates,checked_drawings,inventory_by_key,capture_scope,authored,scoped,parent):
    """A verified drawing's subject/page key is not the publisher row key."""
    from rockingest_engine.website_sector_capture import location_proof
    for ref in entry["legends"]:
        plate=plates.get(ref["slot"])
        if not plate or ref["label"] not in plate["reading"].get("singlePitchCheck",{}).get("labels",[]):
            continue
        drawing_key=(subject,plate["pageNumber"])
        checked_drawings.setdefault(drawing_key,{})[ref["label"]]=next((line["points"] for line in plate["reading"]["lines"]
            if line["label"]==ref["label"] and line.get("stationProof")),None)
    if capture_scope and (source_proof:=location_proof(capture_scope,entry,authored,scoped,parent)):
        row_key=(entry["place"],entry["label"],entry["name"])
        inventory_by_key[row_key]['websiteLocationProof']=source_proof


def parent_relation(parent):
    return {"schemaVersion": 1, "contract": "source.subject-relation.v1", "relation": "parent",
            "targetSourceSubjectId": parent["sourceSubjectId"]}


def tentative_project(grade):
    """Keep the exact catalogue wording when a publisher marks its estimate as provisional."""
    return bool(re.fullmatch(r"proj(?:ect|ecto|eto)?\.?\s*\(\s*[1-9][abc]?[+-]?\s*\?\s*\)", grade.strip(), re.I))


def printed_grade_fields(text, kind):
    """A literal grade reading carries no normalized value or pitch assertion."""
    if not text or not (printed := text.strip()) or len(printed.encode("utf-16-le")) > 4000:
        return {}
    return {"record_information": {"schemaVersion": 1, "gradeReadings": [
        {"id": kind.lower(), "kind": kind, "text": printed}]}}


def stage_printed_table_grade(db, version, entity, subject, row, page, unit, quote, counts):
    if not (values := printed_grade_fields(row["fields"].get("Grade"), "TABLE")):
        return
    locator = row["citation"]
    cite = semantics.citation(page, quote)
    cite["locator"].update(sourceBlock=locator, sourceColumn="Grade")
    if publisher := row.get("publisherRecord"):
        cite["locator"]["publisherRecord"] = publisher
    fields_for(db, version, unit, entity, subject, cite, values, counts,
               placement="grade-table:"+digest(locator))


def stage_printed_caption_grade(db, version, entity, subject, ref, archive_pages, counts):
    if ref.get("embeddedKey") or not (values := printed_grade_fields(ref.get("printedGrade"), "PHOTO_CAPTION")):
        return
    locator = ref["citation"]
    source_page, source_unit, _ = archive_pages[locator["sourceUrl"]]
    cite = semantics.citation(source_page, ref["quote"])
    cite["locator"].update(sourceBlock=locator, gallerySlot=ref["slot"], printedLabel=ref["label"])
    fields_for(db, version, source_unit, entity, subject, cite, values, counts,
               placement="grade-caption:"+digest([locator, ref["label"], ref["quote"]]))


def corrected_grade_finding(db, version, entity, photo, grade):
    """Replace an automatic conflict from a truncated reading of this same printed word."""
    if not grade.get("fragments"):
        return None
    prior = db.execute("""SELECT f.value,f.citation FROM facts f JOIN source_fact_revisions r
        ON r.id=f.delivery_revision_id WHERE f.version_id=%s AND f.subject_key=%s AND f.page_id=%s
        AND f.recipe=%s AND f.field='source_grade_finding' AND f.value->>'kind'='unclear'
        AND NOT f.removed AND NOT f.superseded AND f.inherited_decision_id IS NULL
        AND NOT EXISTS(SELECT 1 FROM source_fact_revisions other JOIN facts edit ON edit.id=other.fact_id
           LEFT JOIN decisions d ON d.fact_id=edit.id WHERE other.observation_id=r.observation_id AND
           (edit.recipe='reviewer-edit-v1' OR d.id IS NOT NULL AND coalesce(d.note,'') NOT LIKE 'Automatic:%%'))
        ORDER BY r.revision DESC LIMIT 1""",(version["id"],entity["key"],photo["id"],RECIPE)).fetchone()
    if not prior:
        return None
    previous = prior["value"]
    prefix = "".join(grade["fragments"][:-1])
    region = prior["citation"]["locator"].get("region")
    if (previous.get("printed","").casefold()!=prefix.casefold() or not region
            or grade_key(previous.get("entryGrade",""))!=grade_key(grade["grade"])):
        return None
    x,y,u,v = grade["box"]
    cx,cy = region["x"]+region["width"]/2, region["y"]+region["height"]/2
    if x<=cx<=u and y<=cy<=v:
        return {**previous,"kind":"misread"}
    return None


def restriction_readings(archive, docs, sector_id):
    readings = {}
    for _, doc in docs:
        bindings = {tuple(g["binding"][:2]) for b in doc["blocks"] if (g := b.get("galleryItem"))}
        if len(bindings) != 1:
            return {}
        collection, key = bindings.pop()
        if key != sector_id:
            return {}
        soup = BeautifulSoup(body(archive, doc["assembledHtmlSha256"]), "html.parser")
        script = soup.find("script", id="wix-warmup-data", type="application/json")
        if not script or not script.string:
            return {}
        store = json.loads(script.string).get("appsWarmupData", {}).get("dataBinding", {}).get("dataStore", {})
        record = store.get("recordsByCollectionId", {}).get(collection, {}).get(key, {})
        reading = published_restrictions(doc, record)
        if not reading:
            return {}
        readings[doc["url"]] = {**reading, "collection": collection, "rowId": key,
                                "assembledHtmlSha256": doc["assembledHtmlSha256"]}
    return readings


def physical_context(db, version, page, unit, doc, counts, source_names, photographed, named_boulders=(), observed=(), authored=()):
    headings = [b for b in doc["blocks"] if b["kind"] == "heading" and len(b["headings"]) == 1]
    if len(headings) != 1:
        return {}, None
    heading = headings[0]
    name = heading["text"]
    binding_ids = {g["binding"][1] for b in doc["blocks"] if (g := b.get("galleryItem"))}
    if len(binding_ids) != 1:
        return {}, None
    this_sector = next(iter(binding_ids))
    def place(kind, original, parent=None, *, name=name, key=None, locator=None, describe=True, whereabouts=None,
              visual=None):
        evidence_page,evidence_unit,region = visual if visual else (page,unit,None)
        cite = semantics.citation(evidence_page, original["text"], region)
        cite["locator"].update(domPath=original["domPath"], publishedSectorRecord=this_sector)
        if locator:
            cite["locator"].update(locator)
        entity_key = stable_id(str(version["id"]), RECIPE, kind, this_sector, key) if key else stable_id(str(version["id"]), RECIPE, kind, this_sector)
        entity = {"key": entity_key, "kind": kind, "name": name or "",
                  "label": "", "parent_key": parent["key"] if parent else None, "path": [kind, this_sector], "citation": cite}
        subject = register_entities(db, {"entities": [entity]}, version)[entity["key"]]
        values = {"name": name} if name else {}
        if whereabouts:
            values["location_description"]=whereabouts
            if name is None:
                values["source_name"]=None
        if key and describe:
            values["source_description"] = original["text"]
        if parent:
            values["subject_relation"] = parent_relation(parent)
        fields_for(db, version, evidence_unit, entity, subject, cite, values, counts)
        return {**entity, "sourceSubjectId": subject}
    sector = place("sector", heading)
    cliff_words = re.compile(r"\b(?:falésia d[oa]|cliff (?:of )?)\s*" + re.escape(name) + r"\b", re.I)
    source = next((b for b in doc["blocks"] if b["kind"] == "text" and cliff_words.search(b["text"])), None)
    cliff = place("cliff", source, sector) if source else None
    places = {}
    blocks = {b["key"]: b for b in doc["blocks"]}
    for key, definition in described_rocks(doc["blocks"]).items():
        matches = [n for n in source_names if place_name(n) == key]
        if len(matches) != 1 or (cliff and place_name(cliff["name"]) == key):
            continue
        b = {**blocks[definition["block"]], "text": definition["text"]}
        places[matches[0]] = place(definition["kind"], b, sector, name=matches[0], key=key)
    for place_name_key, proof in photographed.items():
        if place_name_key in places:
            continue
        defining = {**blocks[proof["block"]],"text":proof["text"]}
        face = place("cliff",defining,sector,name=place_name_key,key=normalized(place_name_key),
                     locator={"photographedFace":proof},describe="routes" not in proof)
        # A face proved by its photograph alone holds only the routes printed on it.
        places[place_name_key] = {**face,"routes":proof["routes"]} if "routes" in proof else face
    by_route={}
    for proof in named_boulders:
        original=blocks[proof["editions"][doc["url"]]]
        boulder=place("boulder",original,sector,name=proof["name"],key=normalized(proof["name"]),
                      locator={"captionedBoulder":proof},describe=False)
        for number in proof["routes"]:
            by_route[proof["subsection"],number]=boulder
    for proof in observed:
        group=proof["subsection"]
        if proof.get("reuseName"):
            matches={v["key"]:v for v in [*places.values(),*by_route.values()] if v["name"]==proof["reuseName"]}
            if len(matches)!=1:
                continue
            rock=next(iter(matches.values()))
        else:
            original=blocks[proof["editions"][doc["url"]]]
            rock=place(proof["kind"],original,sector,name=None,key=proof["sourceKey"],describe=False,
                       locator={"photographedRock":proof},whereabouts=proof["whereabouts"])
        for number in proof["routes"]:
            by_route[group,number]=rock
    for proof,photo,photo_unit in authored:
        panel = proof["panel"]
        x,y,X,Y = panel["heading"]["box"]
        w,h = panel["pixels"]
        region = {"x":x/w,"y":y/h,"width":(X-x)/w,"height":(Y-y)/h}
        primary = next(source for source in panel["sources"] if source["sourceUrl"]==doc["url"])
        original = {"domPath":primary["domPath"],"text":panel["heading"]["text"]}
        rock = place("cliff",original,sector,name=proof["name"],key=proof["sourceKey"],describe=False,
                     locator={"photographedCliff":proof},visual=(photo,photo_unit,region))
        for number in proof["routes"]:
            by_route[proof["subsection"],number]=rock
    return {"sector":sector,"mainCliff":cliff,"rocks":places,"photographedFaces":photographed,"captionedBoulders":by_route},this_sector


def row_parent(context, place, views, plates, label=None):
    if not context:
        return None
    if named:=context.get("captionedBoulders",{}).get((place,label)):
        return named
    cliff = context["mainCliff"]
    if cliff and normalized(place) == normalized(cliff["name"]):
        return cliff
    rock = context["rocks"].get(place)
    if rock and rock["kind"] == "cliff":
        return rock if rock.get("routes") is None or label in rock["routes"] else context["sector"]
    if rock and any(normalized(plates[slot]["gallery"]["title"]) in {
            normalized(place + " " + qualifier) for qualifier in ("lado esquerdo", "centro", "lado direito",
                                                                   "left side", "centre", "center", "right side")}
            for slot, _, _ in views):
        return rock
    return context["sector"]


def row_facts(db, version, page, unit, reading, block, counts, parent, sector_id):
    fields, record = reading["fields"], reading["publisherRecord"]
    route_type = fields.get("Type", "").strip()
    kind = "problem" if route_type.casefold() == "boulder" else "route"
    name = fields["Route Name"].strip()
    label = fields["#"]
    key = stable_id(str(version["id"]), "website-catalogue-row", record["collection"], record["sourceRowId"])
    cite = semantics.citation(page, block["text"])
    cite["locator"].update(sourceBlock=reading["citation"], publisherRecord=record)
    entity = {"key": key, "kind": kind, "label": label, "name": "" if semantics.placeholder(name) else name,
              "parent_key": None, "path": [record["collection"], record["sourceRowId"]], "citation": cite}
    # A catalogue subsector may contain several physical rocks. Its string
    # scopes the evidence, while the native physical assessment supplies the parent.
    cite["locator"]["sourceSubsector"] = fields["Sub Sector"]
    subject = register_entities(db, {"entities": [entity]}, version)[key]
    values = {"source_label": label, "location_description": fields["Sub Sector"]}
    if parent and sector_id and record["sourceSectorId"] == sector_id:
        values["subject_relation"] = parent_relation(parent)
    if entity["name"]:
        values["name"] = entity["name"]
    if fields["Grade"] and not semantics.placeholder_grade(fields["Grade"]):
        # The table and the publisher's data feed can agree while the grade
        # printed by the route on the photo differs. Keep the table reading.
        values["source_table_grade"] = fields["Grade"]
        if tentative_project(fields["Grade"]):
            values["source_grade_finding"] = {"kind": "unclear", "printed": fields["Grade"], "page": page["number"]}
    for column, field in (("Quality", "quality"), ("Opened by", "opened_by"), ("Date", "opened_at"),
                          ("Rock Type", "rock_type")):
        if fields[column] and not semantics.placeholder(fields[column]):
            values[field] = fields[column]
    printed_style = fields.get("Style", "").strip()
    style = printed_style.casefold()
    if style in {"traditional", "trad", "sport", "mixed"}:
        values["discipline"] = "trad" if style == "traditional" else style
    if kind == "route" and route_type.casefold() == "single":
        values["pitch_count"] = 1
    for column, printed in (("Style", printed_style), ("Type", route_type)):
        # Match the owner's 240 UTF-16 code unit bound without truncating the cell.
        if printed and len(printed.encode("utf-16-le")) <= 480 and not semantics.placeholder(printed):
            classification = {"id": column.lower(), "kind": column.upper(), "text": printed}
            cell = {**cite, "locator": {**cite["locator"], "sourceColumn": column}}
            fields_for(db, version, unit, entity, subject, cell,
                       {"record_information": {"schemaVersion": 1, "classifications": [classification]}},
                       counts, placement=column)
    for column in ("Bolt Conditions", "Rebolted"):
        if fields[column] and not semantics.placeholder(fields[column]):
            cell = {**cite, "locator": {**cite["locator"], "sourceColumn": column}} if kind == "problem" else cite
            fields_for(db, version, unit, entity, subject, cell,
                       {"equipment_condition": column + ": " + fields[column]}, counts, placement=column)
    fields_for(db, version, unit, entity, subject, cite, values, counts)
    return entity, subject


def gallery_subject(db, version, page, unit, entry, views, parent, counts):
    slot, ref, _ = views[0]
    cite = semantics.citation(page, ref["quote"])
    cite["locator"].update(publishedLegends=[r["citation"] for r in entry["legends"]],
                           witnessedImages=[v[0] for v in views], sourceSubsector=entry["place"])
    key = stable_id(version["id"], RECIPE, "gallery-only", entry["place"], entry["label"])
    kind = "problem" if parent["kind"] == "boulder" else "route" if parent["kind"] == "cliff" else None
    if not kind:
        return None
    entity = {"key": key, "kind": kind, "label": entry["label"], "name": entry["name"] or "",
              "parent_key":parent["key"], "path":[entry["place"], entry["label"]], "citation":cite}
    subject = register_entities(db, {"entities":[entity]}, version)[key]
    values = {"source_label":entry["label"], "location_description": entry["place"],
              "subject_relation": parent_relation(parent)}
    if entry["name"]:
        values["name"] = entry["name"]
    if entry["grade"]:
        values["source_legend_grade"] = entry["grade"]
    fields_for(db, version, unit, entity, subject, cite, values, counts)
    return entity, subject


@climb_assembly.compiler_session()
def assemble(version, owner, rows, evidence, settled, photos, pending, subjects=None, *, section_subjects=None,
             reader_section=None, reader_capabilities=frozenset()):
    edition, source = str(version["id"]), str(version["source_id"])
    data = {"sourceId": source, "rows": evidence, "snapshot": owner, "settledSubjectIds": settled,
            "pendingMediaSubjects": pending, "photos": photos}
    candidates = (climb_assembly.compiler("assemble", data) if subjects is None else
                  [climb_assembly.compiler("assembleClimb", {**data, "climbSubjectId": subject})
                   for subject in sorted(subjects)])

    @cache
    def reference_snapshot():
        try:
            return climb_assembly.snapshot(source)
        except climb_assembly.OwnerUnavailable:
            return None

    current = {}
    if section_subjects is not None:
        candidates = [item for item in candidates if item["subjectId"] in section_subjects]
    with connect() as db:
        for item in candidates:
            item["_foreground"] = True
            item["evidenceRevisionIds"] = sorted(str(r["revision_id"]) for r in rows
                                                 if r["payload"]["sourceSubjectId"] in item["dependencies"])
            item["mediaSha256"] = climb_assembly.wire_digest([m for m in photos if m["subjectId"] in item["dependencies"]])
            climb_assembly.persist_candidate(db,version,item,rows,owner,schedule_delivery=False,
                                              reader_section=reader_section,reader_capabilities=reader_capabilities,
                                              website_photo_stability=True,website_reference_snapshot=reference_snapshot)
            if not item["errors"]:
                current[item["id"]] = stable_id(edition, item["id"], item["dependencySha256"], climb_assembly.RECIPE)
    return candidates, current


def record_retained_photo_preparations(entry, candidate, revision, owner=None):
    """Keep the inventory aligned with the actual current owner proof after a no-op."""
    retained = candidate.get("retainedPhotoPreparations")
    previous = (candidate.get("deliveryUnchanged") or candidate.get("deliveryUnchangedPending") or {}).get("revisionId")
    if not (retained and previous and previous==revision and entry["subjectId"]==candidate["subjectId"]):
        return
    from rockingest_engine.website_photo_stability import owner_reference_is_current
    if any("referenceRevision" in record and (owner is None or not owner_reference_is_current(record,owner))
           for record in candidate["records"]):
        return
    by_photo = {(item["assetId"],item["from"]):item["verificationId"] for item in retained}
    for view in entry["appearances"]:
        photo = view.get("cleanPhoto")
        if photo and (verification:=by_photo.get((photo["assetId"],photo["verificationId"]))):
            photo["verificationId"] = verification


def check_approaches(edition, attempted):
    with connect() as db:
        units = db.execute("""SELECT * FROM units WHERE version_id=%s AND kind='climb_approach_route'
                              AND receipt IS NULL ORDER BY ordinal""", (edition,)).fetchall()
    completed = []
    for unit in units:
        key = str(unit["id"])
        if key in attempted:
            continue
        trial = {"operation":unit["input"]["operation"]}
        attempted[key] = trial
        try:
            result = climb_approach_routing.perform(unit)
            with connect() as db:
                climb_approach_routing.commit(db, unit, result, dispatch=False)
            trial.update(resultSha256=result["resultSha256"], proofBlob=result["proofBlob"])
            completed.append(key)
        except (ValueError,RuntimeError,httpx.HTTPError) as exc:
            trial["error"] = str(exc)[:240]
            if "approach_evidence_unavailable" in trial["error"]:
                break
    return completed


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--source-id", type=lambda s: str(UUID(s)), required=True)
    p.add_argument("--version-id", type=lambda s: str(UUID(s)), required=True)
    p.add_argument("--source-settings", type=Path, help="Registration metadata for this exact archived source version")
    p.add_argument("--sha256", required=True)
    p.add_argument("--sector-url", required=True)
    p.add_argument("--copy-receipt", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--gallery-readings", type=Path)
    p.add_argument("--photo-audit-dir",type=Path,help="Write the fresh per-placement readings and located source crops")
    p.add_argument("--gallery-supplement", type=Path)
    p.add_argument("--gallery-supplement-sha256")
    p.add_argument("--linked-map", type=Path)
    p.add_argument("--overview-path", action="append", default=[])
    args = p.parse_args()
    if bool(args.gallery_supplement) != bool(args.gallery_supplement_sha256):
        p.error("A gallery supplement requires its exact digest")
    return run(args)


def stage_historical_photo_presence(db,version,section,inventory,entries_by_subject,route_entities,plates,
                                    photo_archive,photo_register,counts):
    """Stage ordinary *photo-only* facts; no line, grade or new parent."""
    from rockingest_engine import website_historical_photo_presence as historical
    for row in inventory:
        subject=row.get('subjectId')
        entry=entries_by_subject.get(subject)
        entity=route_entities.get(subject)
        if not entry or not entity or not row.get('rock') or row.get('namedVariant'):continue
        for view in row['appearances']:
            if not (proof:=historical.occurrence(row,view)):continue
            slot=view['slot'];plate=plates.get(slot)
            refs=[r for r in entry['legends'] if r['slot']==slot and r.get('embeddedKey')]
            source=proof['sourceBlock']
            sources={r['citation']['sourceUrl'] for r in refs}
            if not (plate and len(refs)==2 and len(sources)==2 and len(entry['table'])==2 and
                    sources=={r['citation']['sourceUrl'] for r in entry['table']} and
                    {r['citation']['language'] for r in refs}=={'pt','en'} and
                    all(r['embeddedKey']==proof['embeddedPhotoKey'] and r['label']==proof['printedNumber'] for r in refs)
                    and sum(r['citation']==source and r['quote']==view['quote'] for r in refs)==1
                    and source['sourceUrl']==section and plate['original']['original']==proof['originalSha256']
                    and plate['reading']['originalSha256']==proof['originalSha256']
                    and proof['embeddedPhotoKey'] in plate['reading'].get('embeddedKey',{}).get('rows',())
                    and all(any(m.get('scanNumeral') and m.get('label')==view['number'] and [m['x'],m['y']]==p
                                for m in plate['reading'].get('marks',())) for p in proof['numberedAnchors'])):
                view['pendingPhotoProjectionHold']={'code':'historical_photo_identity_unverified'}
                continue
            try:
                sheet,image_unit=photo_register(db,version,photo_archive(plate),plate)
                if sheet['sha256']!=proof['originalSha256'] or not historical.reopen(proof):
                    view['pendingPhotoProjectionHold']={'code':'historical_photo_source_crop_unverified'}
                    continue
            except (ValueError,OSError,KeyError,BadZipFile,Image.DecompressionBombError):
                view['pendingPhotoProjectionHold']={'code':'historical_photo_original_unavailable'}
                continue
            x,y,X,Y=proof['embeddedPhotoKey']['box']
            cite=semantics.citation(sheet,view['quote'],dict(x=x,y=y,width=X-x,height=Y-y))
            cite['locator'].update(plate.get('supplementReceipt') or {})
            cite['locator'].update(gallerySlot=slot,printedLabel=view['number'],sourceOriginalSha256=sheet['sha256'],
                                   sourceBlock=source,embeddedPhotoKey=proof['embeddedPhotoKey'],historicalPhotoPresence=proof)
            value={'imageSha256':sheet['image_blob'],'meaning':plate['reading']['title'],'label':view['number'],
                   'geometry':{'type':'box','points':[{'x':0,'y':0},{'x':1,'y':1}]}}
            fields_for(db,version,image_unit,entity,subject,cite,{'rock_photo':value},counts,placement=sheet['sha256'])
            view['historicalPhotoPresence']=proof
            view.pop('pendingPhotoProjectionHold',None)


def prepare_pending_gallery_frames(db,version,section,inventory,plates,photo_archive,rendered,*,photo_register=None):
    photo_register=photo_register or register_photo
    from rockingest_engine import website_catalog_frames
    from rockingest_engine.reader_delivery import gallery_projection,pending_gallery_views

    grouped = defaultdict(list)
    for entry in inventory:
        if entry.get("subjectId") and not entry.get("namedVariant"):
            for view in pending_gallery_views(entry,db=db,version=version,section=section):
                grouped[view["slot"]].append(view)
    pending = set()
    for slot, views in sorted(grouped.items()):
        plate = plates.get(slot)
        if not plate or plate["gallery"]["index"]+1!=slot or any(
                view["originalSha256"]!=plate["original"]["original"] for view in views):
            for view in views:
                view["pendingPhotoProjectionHold"] = {"code":"pending_gallery_occurrence_unverified"}
            continue
        item = plate["original"]
        page_id = stable_id(gallery_photo_unit(version,item),"page")
        occurrence = {"pageId":page_id,"page":plate["pageNumber"],"sourceUrl":item["url"],
                      "stagedFrameSha256":item["image"]}
        try:
            if not db.execute("SELECT id FROM pages WHERE id=%s AND version_id=%s",
                              (page_id,version["id"])).fetchone():
                archive = photo_archive(plate)
                if not all(0<archive.getinfo("sha256/"+item[key]).file_size<=website_catalog_frames.MAX_BYTES
                           for key in ("original","image")):
                    raise ValueError("Gallery frame exceeds the source byte limit")
                page,_unit = photo_register(db,version,archive,plate)
                if str(page["id"])!=page_id:
                    raise ValueError("Registered occurrence differs from the gallery")
            bound = {**views[0],"galleryFrame":occurrence}
            identifier = website_catalog_frames.prepare(db,version,section,gallery_projection(bound),rendered)
        except (KeyError,ValueError,OSError,BadZipFile,Image.DecompressionBombError):
            identifier = None
        for view in views:
            if identifier:
                view["galleryFrame"] = occurrence
                pending.add(identifier)
            else:
                view["pendingPhotoProjectionHold"] = {"code":"pending_gallery_projection_unverified"}
    return pending



def record_pending_gallery_receipts(db,version,section,inventory):
    from rockingest_engine.website_catalog_frames import registered_frame
    from rockingest_engine.reader_delivery import gallery_projection,pending_gallery_views

    checked = {}
    changed = False
    for entry in inventory:
        eligible = {id(view) for view in pending_gallery_views(entry,db=db,version=version,section=section)}
        for view in entry["appearances"]:
            if not view.get("galleryFrame"):
                continue
            key = (view["slot"],view["galleryFrame"]["pageId"])
            if id(view) in eligible and key not in checked:
                checked[key] = registered_frame(db,version,section,gallery_projection(view)) is not None
            if id(view) not in eligible:
                # A successfully cleaned trace is no longer in pending work;
                # the earlier raw frame registration is harmless history.
                if view.pop("pendingPhotoProjectionHold",None):
                    changed=True
                continue
            if not checked[key]:
                view["pendingPhotoProjectionHold"] = {"code":"pending_gallery_catalog_receipt_unverified"}
                changed = True
    return changed



def delivery_photos(db, version, assets, preparations, checked_drawings):
    """Use this run's cleanup only for the original asset it verified."""
    from website_single_pitch import unchecked_subjects

    prepared={photo["originalAsset"]:photo for photo in preparations.get("prepared",())}
    selections={asset:photo["verificationId"] for asset,photo in prepared.items()}
    selections.update((photo["originalAsset"],None) for photo in preparations.get("held",())
                      if photo.get("originalAsset"))
    photos,pending=climb_assets.photos(db,version,selections=selections)
    if not checked_drawings:
        return photos,pending
    expected={}
    for asset in assets:
        # The modern station measurements use the full projected frame. A
        # historical crop (or any other crop from that page) has its own basis.
        if not full_photo_frame(asset):
            continue
        for page in asset.get("sourcePages",()):
            if drawing:=checked_drawings.get((asset["subjectId"],page)):
                expected[asset["subjectId"],asset["assetId"]]=drawing
    cleaned={asset:photo["cleanedAsset"] for asset,photo in prepared.items() if selections[asset]}
    return photos,sorted(set(pending)|unchecked_subjects(photos,expected,cleaned))


def read_pages(archive, records, *, frozen_only):
    from rockingest_engine.website_sector_capture import FrozenPageError

    pages, holds = [], []
    for number,record in records:
        try:
            page = captured(archive,record,frozen_only=frozen_only)
        except FrozenPageError as error:
            holds.append({**error.details,'language':record['language']})
        else:
            pages.append((number,page))
    return pages, holds


def save_partial_catalogue(args, version, docs, readings, scope, recovery=None):
    from rockingest_engine.source_imports import reader_revision

    reason = 'sector_capture_page_evidence_incomplete'
    rows = inventory_rows(readings,args.sector_url,include_table=True)
    for row in rows:
        row.setdefault('assemblyErrors',[]).append(reason)
        for view in row['appearances']:
            view.update(trace='blocked',issues=[{'code':reason}])
    basis = digest([scope['evidenceSha256'],reader_revision('application/zip')])
    with connect() as db:
        for number,doc in docs:
            register_page(db,version,doc,number)
        source_appearances.inventory(db,args.version_id,args.sector_url,rows,
                                    [*scope['holds'],*readings['unresolvedLegends']],basis=basis,stage=0,capture_scope=scope)
    result = {'sourceId':args.source_id,'versionId':args.version_id,'sectorCapture':scope,
              'observedCatalogueRows':len(readings['tableClimbs']),'nativeAssemblies':[],
              'outbox':recovery or {'refusals':[]}}
    args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n')
    return result


def run(args):
    from rockingest_engine import website_sector_capture

    target = urlsplit(args.sector_url)
    base = f"{target.scheme}://{target.netloc.removeprefix('www.')}/"
    receipt = json.loads(args.copy_receipt.read_bytes())
    settings = json.loads(args.source_settings.read_bytes()) if args.source_settings else None
    version = version_record(args.source_id, args.version_id, args.sha256, base, receipt, settings)
    recovery = ({'receipts':[],'refusals':[]} if getattr(args,'marked_cliff_placement',None) else
                recover_website_receipts(version,args.sector_url,getattr(args,'receipt_recovery_cursor',None)))
    continuation = recovery.pop('continuation',None)
    if continuation and getattr(args,'scheduled_receipt_recovery',False):
        return {'receiptRecoveryContinuation':continuation,'outbox':recovery}
    receipt_holds = {row['climbId'] for row in recovery['refusals']}
    map_hold = getattr(args,"linked_map_hold",None)
    map_capture = getattr(args,"linked_map_capture",None)
    pinned_pages = {page["url"] for page in (map_capture or map_hold or {}).get("pages", [])}
    scope_urls = getattr(args,"sector_page_urls",None)
    if scope_urls or pinned_pages:
        scope_urls = {*(scope_urls or pinned_pages),args.sector_url}
    frozen_only = not version["capture_closed"]
    with ZipFile(blobs.path(args.sha256)) as archive:
        from rockingest_engine.source_readers import json_member
        manifest = json_member(archive,"manifest.json")
        manifest_bytes = archive.read("manifest.json")
        records = [(i, r) for i, r in enumerate(manifest["documents"], 1) if not r.get("alias") and
                   (r["url"] in scope_urls if scope_urls else
                    urlsplit(r["url"]).netloc == target.netloc and urlsplit(r["url"]).path in (target.path, "/en"+target.path))]
        docs,page_holds = read_pages(archive,records,frozen_only=frozen_only)
        overview_paths = {v for path in args.overview_path for v in (path,"/en"+path)}
        overview_records = [(i,r) for i,r in enumerate(manifest['documents'],1) if not r.get('alias') and
                            urlsplit(r['url']).netloc==target.netloc and urlsplit(r['url']).path in overview_paths]
        overviews,overview_holds = read_pages(archive,overview_records,frozen_only=frozen_only)
        for _,overview in overviews:
            overview_holds.extend(overview.get('frozenCaptureHolds',()))
        partial_scope = None
        if page_holds:
            partial_scope = website_sector_capture.build(archive,manifest,version,args.sector_url,docs,None,
                            overview_images=getattr(args,'sector_overview_images',()),page_holds=page_holds)
    if not docs and partial_scope is None:
        raise ValueError("No sector pages found")
    readings = read_sector([with_trusted_catalogue(d) for _,d in docs],
                           [with_trusted_catalogue(d) for _,d in overviews])
    readings['unresolvedLegends'].extend(overview_holds)
    if partial_scope is not None:
        return save_partial_catalogue(args,version,docs,readings,partial_scope,recovery)
    if load_overview := getattr(args,'load_sector_overview',None):
        args.sector_overview_images,args.sector_overview_holds = load_overview()
    from website_linked_pitches import read_linked_pitches
    linked_pitch_layouts = {}
    linked_manifest=manifest
    supplement=getattr(args,'linked_pitch_supplement',None)
    optical_entries=None
    with ZipFile(blobs.path(args.sha256)) as archive:
        if supplement:
            from rockingest_engine.website_linked_pdf_supplement import MemberArchive,merge_documents
            # The original optical extraction consumed the original catalogue
            # plus its then available (or missing) linked readings. A new document
            # can enrich downstream facts, but is not a new browser/photo input.
            # Keep the exact old extraction input, not a generalized cache hit.
            # The optical register_pitch_views only consumes table/legend identity.
            optical_entries=deepcopy(readings["tableClimbs"])
            read_linked_pitches(archive,manifest,[d for _,d in docs],optical_entries)
            for entry in optical_entries:
                entry.pop('linkedHistoryReadings',None)
                entry.pop('linkedHistoryHolds',None)
            _,supplement_path,documents=supplement
            linked_manifest=merge_documents(manifest,documents,supplement_sha=supplement[0])
            with ZipFile(supplement_path) as extra:
                linked_pitch_holds=read_linked_pitches(MemberArchive(archive,extra,documents),linked_manifest,[d for _,d in docs],
                                                      readings["tableClimbs"],layouts=linked_pitch_layouts)
        else:
            linked_pitch_holds = read_linked_pitches(archive, manifest, [d for _, d in docs], readings["tableClimbs"],
                                                    layouts=linked_pitch_layouts)
    primary = next((pair for pair in docs if pair[1]["url"] == args.sector_url), None)
    if not primary:
        raise ValueError("Missing primary-language page")
    linked_map = args.linked_map
    checked_map = None
    map_attachments = []
    if linked_map:
        from website_linked_map import MapEvidenceError, check_map, read_topo_attachments
        headings = [b["text"] for b in primary[1]["blocks"] if b["kind"]=="heading" and len(b["headings"])==1]
        with ZipFile(blobs.path(args.sha256)) as archive:
            try:
                checked_map = check_map(linked_map,version,archive,docs,args.sector_url,
                                        headings[0] if len(headings)==1 else None,readings["tableClimbs"],allow_sector_access=True)
            except MapEvidenceError as error:
                map_hold = {**(map_capture or {}),"code":error.code,"reason":str(error)}
                linked_map = None
            else:
                map_attachments,attachment_holds = read_topo_attachments(linked_map,checked_map,archive,docs,manifest['originals'])
                readings['unresolvedLegends'].extend(attachment_holds)
    if map_hold:
        readings["unresolvedLegends"].append(map_hold)
    sector_overviews = getattr(args,"sector_overview_images",())
    capture_scope = None
    sector_subject_id = None
    if frozen_only:
        with ZipFile(blobs.path(args.sha256)) as archive, (
                ZipFile(linked_map) if checked_map and map_attachments else nullcontext()) as map_bundle:
            capture_scope = website_sector_capture.build(archive,manifest,version,args.sector_url,docs,checked_map,
                map_bundle=map_bundle,map_attachments=map_attachments,
                overview_images=sector_overviews)
        readings["unresolvedLegends"].extend(capture_scope["holds"])
    inventory=inventory_rows(readings,args.sector_url)
    documentary_holds = []
    identities,geometry,source_rocks={},{},{}
    from rockingest_engine.source_imports import reader_revision
    with args.linked_map.open("rb") if args.linked_map else nullcontext() as linked:
        basis=[args.sha256,args.gallery_supplement_sha256,
               hashlib.file_digest(linked,"sha256").hexdigest() if linked else None,reader_revision('application/zip')]
    if capture_scope:
        basis.append(capture_scope["evidenceSha256"])
    elif sector_overviews:
        basis.append(sector_overviews)
    if supplement:
        basis.append({'linkedPitchSupplement':supplement[0]})
    inventory_basis=digest(basis)
    from website_inventory_progress import evidence_basis,inventory as website_inventory
    immutable_scope=evidence_basis(archive_sha=args.sha256,manifest_sha=hashlib.sha256(manifest_bytes).hexdigest(),
        section=args.sector_url,gallery_sha=args.gallery_supplement_sha256,linked_map_sha=basis[2],
        records=records,pages=docs,overview_records=overview_records,overview_pages=overviews,
        capture_closed=version['capture_closed'],capture_scope=capture_scope,map_capture=map_capture,map_hold=map_hold,
        sector_overviews=sector_overviews,sector_overview_holds=getattr(args,'sector_overview_holds',()),
        linked_pitch_supplement_sha=supplement[0] if supplement else None)
    for entry in readings['tableClimbs']:
        for hold in entry.get('linkedHistoryHolds',[]):
            readings['unresolvedLegends'].append({**hold,'place':entry['place'],'number':entry['label'],'name':entry['name']})
    def save_inventory(db, stage):
        scoped = {"capture_scope":capture_scope,"sector_subject_id":sector_subject_id} if capture_scope else {}
        return website_inventory(db,args.version_id,args.sector_url,inventory,readings["unresolvedLegends"],
                                     basis=inventory_basis,stage=stage,source_evidence_basis=immutable_scope,
                                     documentary_holds=documentary_holds,
                                     map_attachments=map_attachments,**scoped)
    import website_facts_checkpoint as checkpoint
    from rockingest_engine import reader_delivery_capabilities
    reader_scope = {'reader_section':args.sector_url,'reader_capabilities':reader_delivery_capabilities.available()}
    checkpoint_scope=checkpoint.basis(version,args.sector_url,inventory_basis,immutable_scope,reader_scope['reader_capabilities'],
        diagnostics=bool(args.gallery_readings or args.photo_audit_dir),marked=bool(getattr(args,'marked_cliff_placement',None)))
    import website_pre_facts_checkpoint as pre_facts
    pre_scope=pre_facts.basis(checkpoint_scope)
    load_metrics,pre_load_metrics={},{}
    with connect() as db:
        retained=checkpoint.load(db,checkpoint_scope,load_metrics)
        if retained is not None:
            restored_projections=checkpoint.reopen_rendered(db,version,args.sector_url,retained)
            if restored_projections is None:
                retained=None;load_metrics['reason']='checkpoint_projection_reopen_failed'
        refined=pre_facts.load(db,pre_scope,pre_load_metrics) if retained is None else None
        if retained is None:save_inventory(db,0)
    # Both renderings and the source table's own structured record must agree.
    checked = [e for e in readings["tableClimbs"] if not e.get("identityHold") and len(e["table"]) == len(docs) and
               all(r.get("publisherRecord") for r in e["table"]) and
               len({(r["publisherRecord"]["sourceRowId"], digest(r["fields"])) for r in e["table"]}) == 1]
    if optical_entries is not None:
        optical_checked=[e for e in optical_entries if not e.get("identityHold") and len(e["table"])==len(docs) and
                         all(r.get("publisherRecord") for r in e["table"]) and
                         len({(r["publisherRecord"]["sourceRowId"],digest(r["fields"])) for r in e["table"]})==1]
        # Guard against an unexpected effect on every actual photo/identity input.
        photo_inputs=lambda rows:[{k:v for k,v in e.items() if k not in
                 ('linkedPitchReadings','linkedPitchHolds','linkedHistoryReadings','linkedHistoryHolds')} for e in rows]
        if photo_inputs(optical_checked)!=photo_inputs(checked):
            raise ValueError("linked_pdf_changed_optical_catalogue_identity")
    else:
        optical_checked=[{k:v for k,v in e.items() if k not in ('linkedHistoryReadings','linkedHistoryHolds')} for e in checked]
    documentary,caption_holds = documentary_captions([doc for _,doc in docs],readings["tableClimbs"],checked)
    documentary_holds.extend(caption_holds)
    documentary_errors = {photo["slot"]:None for photo in documentary}
    documentary_by_row = defaultdict(list)
    for photo in documentary:
        documentary_by_row[photo["key"]].append(photo)
    counts, subjects, gallery_subjects = Counter(), [], []
    cross_listings, table_grades = [], {}
    map_audit, printed_maps, source_grades, complete_plates = None, [], [], {}
    supplemental_pages, unnamed_by_subject = [], {}
    map_rosters = []
    multipitch, pitch_views = {}, {}
    checked_drawings = {}
    import time, os, sys
    optical_started=time.monotonic()
    from website_fact_photo_io import EvidenceBytes,PhotoStaging,RGBWindow
    photo_store=EvidenceBytes()
    rgb_window=None
    def process_io():
        try:
            return {k:int(v) for line in Path('/proc/self/io').read_text().splitlines()
                    for k,v in (line.split(':',1),) if k in ('read_bytes','write_bytes','syscr','syscw')}
        except (OSError,ValueError):return {}
    starting_io=process_io()
    initial_pressure=None
    if os.environ.get('ROCKINGEST_GALLERY_PROFILE')=='1':
        try:initial_pressure=Path('/proc/pressure/io').read_text().splitlines()
        except OSError:pass
    def optical_phase(stage, **details):
        if os.environ.get('ROCKINGEST_GALLERY_PROFILE')=='1':
            print(json.dumps({'stage':'website_foreground_reader','phase':stage,
                              'elapsedSeconds':round(time.monotonic()-optical_started,3),
                             'processIoDelta':{k:v-starting_io.get(k,v) for k,v in process_io().items()},
                             'photoIo':dict(photo_store.stats),'rgbIo':dict(rgb_window.stats) if rgb_window else {},
                             **({'initialIoPressure':initial_pressure} if stage=='gallery_started' and initial_pressure else {}),**details},
                             sort_keys=True),file=sys.stderr,flush=True)
    optical_phase('source_checkpoint_lookup',facts=load_metrics,preFacts=pre_load_metrics)
    if retained is None:
        optical_phase('gallery_started')
        # Image/OCR work can take minutes. Finish it before opening the native
        # proposal transaction, including on a replay with retained readings.
        with ZipFile(blobs.path(args.sha256)) as archive, (
                ZipFile(args.gallery_supplement) if args.gallery_supplement else nullcontext()) as supplement:
            gallery_plates = checked_plates(args.gallery_readings, (hashlib.sha256(manifest_bytes).hexdigest(), manifest),
                                            primary[1], supplement, archive=archive, supplement_sha=args.gallery_supplement_sha256,
                                            source_sha=args.sha256,audit_directory=args.photo_audit_dir,entries=optical_checked,version=args.version_id,
                                            documentary_errors=documentary_errors)
            documentary_sources = defaultdict(set)
            for photo in documentary:
                if plate:=gallery_plates.get(photo["slot"]):
                    documentary_sources[plate["original"]["original"]].add(photo["key"])
            composite_plates = {slot: plate for slot, plate in gallery_plates.items() if plate["reading"].get("compositePanels")}
            plates = {slot: plate for slot, plate in gallery_plates.items() if slot not in composite_plates}
            def photo_archive(plate):
                return supplement if plate["supplementReceipt"] else archive
            def load_original_rgb(slot):
                plate=gallery_plates[slot]
                source=supplement if plate["supplementReceipt"] else archive
                with Image.open(io.BytesIO(body(source,plate["original"]["original"]))) as image:
                    return np.asarray(image.convert("RGB"))
            rgb_window=RGBWindow(load_original_rgb)
            original_rgb=rgb_window
            optical_phase("gallery_core_returned",slots=len(gallery_plates))
            core_fingerprint=pre_facts.fingerprint(gallery_plates)
            catalogue_fingerprint=pre_facts.fingerprint(readings)
            if refined is not None and pre_facts.validate(refined,gallery_plates,documentary_errors,catalogue_fingerprint):
                gallery_plates=refined['gallery_plates']
                readings=refined['readings']
                checked=refined['checked']
                inventory=refined['inventory']
                documentary_errors=refined['documentary_errors']
                sheets=refined['sheets']
                photographed=refined['photographed']
                named_boulders=refined['named_boulders']
                observed=refined['observed']
                shared=refined['shared']
                unnamed=refined['unnamed']
                authored=refined['authored']
                unlocated=refined['unlocated']
                authored_location_by_route=refined['authored_location_by_route']
                map_rosters=refined['map_rosters']
                composite_plates={slot:p for slot,p in gallery_plates.items() if p["reading"].get("compositePanels")}
                plates={slot:p for slot,p in gallery_plates.items() if slot not in composite_plates}
                optical_phase("pre_facts_optical_resumed",slots=len(gallery_plates))
            else:
                refine_plates(plates,original_rgb,version=args.version_id)
                refine_featured(checked,plates,original_rgb)
                recover_itineraries(checked,plates,original_rgb)
                recover_branches(checked,plates,original_rgb,version=args.version_id)
                optical_phase("station_refinements_returned")
                recover_graded_joins(checked,plates,original_rgb)
                refine_named_exits(checked,plates,original_rgb)
                recover_decimal_branches(checked,plates,original_rgb)
                readings["unresolvedLegends"].extend(bind_keys([d for _,d in docs],checked,plates,original_rgb,version=args.version_id))
                register_scans(checked,plates,original_rgb,version=args.version_id)
                inventory=inventory_rows(readings,args.sector_url)
                readings["unresolvedLegends"].extend(
                    inventory_composite_panels(inventory,checked,composite_plates,[d for _,d in docs],args.sector_url))
                readings["unresolvedLegends"].extend(
                    inventory_overlaid_keys(inventory,checked,plates,[d for _,d in docs],args.sector_url))
                readings["unresolvedLegends"].extend(
                    inventory_side_legends(inventory,checked,plates,[d for _,d in docs],args.sector_url))
                sheets=bind_sheets([d for _,d in docs],checked,plates,original_rgb,version=args.version_id)
                readings["unresolvedLegends"].extend(apply_sheet_evidence(
                    plates,checked,sheets,original_rgb,documents=[d for _,d in docs],originals=manifest["originals"]))
                for item in inventory:
                    if refs:=sheets.get((item["place"],item["number"])):
                        item["descriptionSheets"]=refs
                recover_cross_view_walls(checked,plates,[d for _,d in docs],original_rgb)
                optical_phase("wall_registration_returned")
                inventory_cross_view_walls(inventory,plates,args.sector_url)
                inventory_uncaptioned_panoramas(inventory,plates,[d for _,d in docs],args.sector_url)
                inventory_swatch_numerals(inventory,checked,plates)
                if composite_plates or any(plate["reading"].get("overlaidKey") or plate["reading"].get("sideLegend")
                                           for plate in plates.values()):
                    with connect() as db:
                        save_inventory(db,0)
                if args.photo_audit_dir:
                    for slot,plate in plates.items():
                        (args.photo_audit_dir/f"slot-{slot:02d}.json").write_text(json.dumps(plate["reading"],ensure_ascii=False)+"\n")
                rock_map = None if checked_map and checked_map[1].get("scope")=="sector_access" else linked_map
                photographed = marked_faces(rock_map, photo_archive, args.sha256, primary[1], checked, plates)
                named_boulders=captioned_boulders([d for _,d in docs],checked,plates)
                named_boulders.extend(standalone_boulders([d for _,d in docs],checked,plates))
                observed,shared=observed_rocks([d for _,d in docs],checked,plates,sheets,named_boulders,photographed,original_rgb)
                for face in observed:
                    recover_hardware_face(plates[face["slot"]],face,original_rgb)
                recovered_slots = set(register_station_spans(checked,plates))|set(register_grade_intervals(checked,plates))
                recovered_slots.update(register_aid_paths(checked,plates))
                recovered_slots.update(recover_common_exits(checked,plates,original_rgb))
                recovered_slots.update(recover_repeated_boulders(checked,plates,original_rgb))
                recovered_slots.update(recover_project_exits(checked,plates,original_rgb))
                from website_linked_pitch_traces import recover_linked_pitch_sections
                recovered_slots.update(recover_linked_pitch_sections(checked,plates,original_rgb))
                # The repeated-ink observation is *post*-optical. No older expensive
                # refinement, registration or native grade cache sees this new field.
                from website_gallery_cache import pending_panorama_observations
                optical_phase('geometry_settled')
                pending_panorama_count=0
                for slot,plate in plates.items():
                    reading=plate['reading']
                    if not reading.get('panorama') or not any(
                            issue.get('code')=='disconnected_numbered_markers' for issue in reading.get('held',())):
                        continue
                    raw=body(photo_archive(plate),plate['original']['original'])
                    reading['pendingRepeatedInk']=pending_panorama_observations(reading,raw,photo_store.put)
                    pending_panorama_count+=1
                    if args.photo_audit_dir:
                        recovered_slots.add(slot)
                optical_phase('pending_observations_returned',panoramas=pending_panorama_count)

                if args.photo_audit_dir:
                    for slot in sorted(recovered_slots):
                        reading=plates[slot]["reading"]
                        (args.photo_audit_dir/f"slot-{slot:02d}.json").write_text(json.dumps(reading,ensure_ascii=False)+"\n")
                for item in inventory:
                    for observation in shared:
                        if item["place"]==observation["subsection"] and item["number"] in observation["routes"]:
                            item["sharedRockObservation"]=observation
                unnamed = name_evidence(archive, docs, [*checked,*readings["legendOnlyReadings"]], photographed, plates,
                                        linked_map,boulders=named_boulders,overviews=overviews,point_rosters=map_rosters)
                for row in inventory:
                    if proof:=unnamed.get((row["place"],row["number"])):
                        row["sourceNameOmission"]=proof
                established = {(rock["subsection"],number) for rock in [*named_boulders,*observed] for number in rock["routes"]}
                established.update((name,e["label"]) for name,proof in photographed.items() for e in checked if e["place"]==name and
                                   ("routes" not in proof or e["label"] in proof["routes"]))
                authored = authored_cliffs([d for _,d in docs],checked,inventory,plates,composite_plates,args.sector_url,
                                          original_rgb,established=established)
                unlocated = location_evidence(docs, photographed, linked_map,boulders=named_boulders,names=unnamed,
                                              observed=observed,authored=authored,checked_map=checked_map)
                # A local panel can establish a physical face using two separate
                # routes on one original. The location check requires two originals.
                unlocated = {key:proof for key,proof in unlocated.items()
                             if not proof.get('authoredCliff') or proof['photo']!=proof['sheet']}
                authored_location_by_route = {(rock['subsection'],number):rock for rock in authored
                                              for number,row in rock['rows'].items()
                                              if row['photo']['originalSha256']!=rock['panel']['originalSha256']}
                pre_metrics={}
                if pre_scope and core_fingerprint and catalogue_fingerprint:
                    with connect() as db:
                        saved=pre_facts.save(db,pre_scope,{
                            'coreFingerprint':core_fingerprint,
                            'catalogueFingerprint':catalogue_fingerprint,
                            'gallery_plates':gallery_plates,
                            'readings':readings,
                            'checked':checked,
                            'inventory':inventory,
                            'documentary_errors':documentary_errors,
                            'sheets':sheets,
                            'photographed':photographed,
                            'named_boulders':named_boulders,
                            'observed':observed,
                            'shared':shared,
                            'unnamed':unnamed,
                            'authored':authored,
                            'unlocated':unlocated,
                            'authored_location_by_route':authored_location_by_route,
                            'map_rosters':map_rosters,
                        },photo_store.put,pre_metrics)
                    optical_phase("pre_facts_optical_checkpoint",retained=saved,checkpoint=pre_metrics)
                else:
                    optical_phase("pre_facts_optical_checkpoint",retained=False,checkpoint={'reason':'scope_or_fingerprint_unavailable'})
            if rgb_window:rgb_window.clear()
            optical_phase("source_fact_transaction_start")
        rendered_photos, pending_gallery_assets = {}, set()
        with connect() as db, ZipFile(blobs.path(args.sha256)) as archive, (
                ZipFile(args.gallery_supplement) if args.gallery_supplement else nullcontext()) as supplement:
            photo_register=PhotoStaging(db,version,photo_store,register_photo)
            archive_pages = {d["url"]:(*register_page(db, version, d, index,put=photo_store.put), {b["key"]:b for b in d["blocks"]})
                             for index,d in [*docs,*overviews]}
            page, unit, blocks = archive_pages[args.sector_url]
            def photo_archive(plate):
                return supplement if plate["supplementReceipt"] else archive
            for slot, plate in gallery_plates.items():
                if not plate["supplementReceipt"]:
                    continue
                if not all(any(b.get("galleryItem", {}).get("index") == slot - 1 and
                               b["galleryItem"]["slug"] == plate["gallery"]["slug"] for b in d["blocks"]) for _, d in docs):
                    raise ValueError("Supplemental original is missing from a published language placement")
                try:
                    staged, _ = photo_register(db, version, supplement, plate)
                except (KeyError,ValueError,OSError,BadZipFile,Image.DecompressionBombError) as error:
                    if slot not in documentary_errors:
                        raise
                    documentary_errors[slot] = str(error)
                    continue
                supplemental_pages.append({"slot":slot, "pageId":str(staged["id"]), "sha256":staged["sha256"],
                                           "sourceUrl":staged["url"], **plate["supplementReceipt"]})
            authored_sources = []
            for proof in authored:
                plate = composite_plates[proof["panel"]["slot"]]
                photo, photo_unit = photo_register(db,version,photo_archive(plate),plate)
                authored_sources.append((proof,photo,photo_unit))
            context, sector_id = physical_context(db, version, page, unit, primary[1], counts,
                                                  {entry["place"] for entry in readings["tableClimbs"]},photographed,named_boulders,observed,
                                                  authored_sources)
            if capture_scope:
                sector_subject_id = context["sector"]["sourceSubjectId"] if context else None
                website_sector_capture.stage_images(db,version,capture_scope)
            restrictions = restriction_readings(archive, docs, sector_id)
            if restrictions:
                original = restrictions[args.sector_url]
                cite = semantics.citation(page, original["text"])
                cite["locator"].update(sourceBlock=original["citation"], publisherRestrictions=restrictions)
                sector = context["sector"]
                fields_for(db, version, unit, sector, sector["sourceSubjectId"], cite,
                           {"restrictions": original["text"]}, counts)
            for entry in readings["tableClimbs"]:
                for r in entry["legends"]:
                    if r["slot"] in plates and r["label"] != entry["label"]:
                        plates[r["slot"]]["renumbered"] = True
            if rgb_window:rgb_window.clear()
            optical_phase("source_context_staged",factCalls=sum(counts.values()))
            languages = {doc["language"] for _, doc in docs}
            evidence_by_slot = {}
            composite_pages = {}
            route_entities = {}
            entries_by_subject = {}
            inventory_by_key = {(row["place"],row["number"],row["name"]):row for row in inventory
                                if not row.get("sourceRowKey")}
            for entry in checked:
                reading = next(r for r in entry["table"] if r["citation"]["sourceUrl"] == args.sector_url)
                views = matched_views(entry, plates, args.sector_url, languages)
                views.extend(additional_views(entry,plates,args.sector_url,languages,views))
                parent = row_parent(context, entry["place"], views, plates, entry["label"])
                e, subject = row_facts(db, version, page, unit, reading, blocks[reading["citation"]["block"]],
                                       counts, parent, sector_id)
                route_entities[subject] = e
                entries_by_subject[subject] = entry
                subjects.append(subject)
                key = (entry["place"],entry["label"],entry["name"])
                for view in inventory_by_key[key]['appearances']:
                    if (proof:=view.get('crossViewWall')) and proof.get('stroke'):
                        ref={**view,'label':view['number'],'citation':view['source']}
                        evidence_by_slot.setdefault(view['slot'],[]).append((e,subject,ref,[proof['stroke']['mark']]))
                stage_composite_views(db,version,e,subject,inventory_by_key[key]["appearances"],composite_plates,
                                      photo_archive,composite_pages,geometry,counts,photo_register=photo_register)
                for photo in documentary_by_row.get(key,()):
                    slot = photo["slot"]
                    plate = gallery_plates.get(slot)
                    try:
                        if issue:=documentary_errors[slot]:
                            raise ValueError(issue)
                        if not plate:
                            raise ValueError("The cited original is missing from the frozen source")
                        if len(documentary_sources[plate["original"]["original"]])!=1:
                            raise ValueError("The same original names distinct climbs in separate placements")
                        if plate["reading"]["reading"]!="no_numbered_text_legend":
                            raise ValueError("The cited original has a marked or composite reading")
                        supplied = stage_documentary(db,version,e,subject,photo,plate,photo_archive(plate),
                                                    manifest["originals"],archive_pages,args.sector_url,counts,fields_for,put=photo_store.put)
                    except (KeyError,ValueError,OSError,BadZipFile,Image.DecompressionBombError) as error:
                        hold = {**photo,"code":"documentary_original_unavailable","reason":str(error)}
                        documentary_holds.append(hold)
                        inventory_by_key[key].setdefault("documentaryPhotos",[]).append({**hold,"status":"held"})
                    else:
                        inventory_by_key[key].setdefault("documentaryPhotos",[]).append(supplied)
                for ref in entry["legends"]:
                    stage_printed_caption_grade(db, version, e, subject, ref, archive_pages, counts)
                    row=ref.get("embeddedKey")
                    if not row or ref["citation"]["sourceUrl"]!=args.sector_url:
                        continue
                    plate=plates[ref["slot"]]
                    sheet,image_unit=photo_register(db,version,photo_archive(plate),plate)
                    x,y,X,Y=row["box"]
                    cite=semantics.citation(sheet,ref["quote"],dict(x=x,y=y,width=X-x,height=Y-y))
                    cite["locator"].update(embeddedPhotoKey=row,sourceBlock=ref["citation"],gallerySlot=ref["slot"])
                    fields_for(db,version,image_unit,e,subject,cite,{"source_listing":{"#":row["label"],
                               "Sub Sector":entry["place"],"Route Name":row["name"],"Grade":row["grade"] or ""}},
                               counts,placement=row["sourceOriginalSha256"])
                if parent and parent["kind"] in ("cliff","boulder"):
                    source_rocks[subject]={"sourceSubjectId":parent["sourceSubjectId"],"name":parent["name"] or None,
                                           "kind":parent["kind"],"citation":parent["citation"]}
                if reading["fields"]["Type"].strip().casefold()=="multipitch":
                    multipitch[subject]=(e,entry)
                if proof := unnamed.get((entry["place"], entry["label"])):
                    unnamed_by_subject[subject] = proof
                table_grades[subject] = reading["fields"]["Grade"]
                reading_key = entry["place"],entry["label"]
                scoped = unlocated.get(reading_key)
                if scoped:
                    scoped.update(subjectId=subject,rockSubjectId=parent["sourceSubjectId"])
                row_checks(entry,subject,plates,checked_drawings,inventory_by_key,capture_scope,
                           authored_location_by_route.get(reading_key),scoped,parent)
                for sheet in sheets.get((entry["place"],entry["label"]),[]):
                    if not sheet["grade"] or grade_key(sheet["grade"])==grade_key(table_grades[subject]):
                        continue
                    plate=plates[sheet["slot"]]
                    sheet_page,sheet_unit=photo_register(db,version,photo_archive(plate),plate)
                    x,y,X,Y=sheet["box"]
                    cite=semantics.citation(sheet_page,sheet["grade"],{"x":x,"y":y,"width":X-x,"height":Y-y})
                    cite["locator"].update(descriptionSheet=sheet)
                    finding={"kind":"unclear","printed":sheet["grade"],"entryGrade":table_grades[subject],"page":sheet_page["number"]}
                    fields_for(db,version,sheet_unit,e,subject,cite,{"source_grade_finding":finding},counts,placement=sheet["originalSha256"])
                identities[(entry["place"],entry["label"],entry["name"])]=subject
                listings = []
                for source_row in [*entry["table"],*entry["overview"]]:
                    locator = source_row["citation"]
                    origin = locator["sourceUrl"]
                    source_page, source_unit, source_blocks = archive_pages[origin]
                    cite = semantics.citation(source_page, source_blocks[locator["block"]]["text"])
                    cite["locator"].update(sourceBlock=locator,publisherRecord=reading["publisherRecord"])
                    stage_printed_table_grade(db, version, e, subject, source_row, source_page, source_unit,
                                             source_blocks[locator["block"]]["text"], counts)
                    fields_for(db,version,source_unit,e,subject,cite,{"source_listing":source_row["fields"]},counts,placement=origin)
                    listings.append({"url":origin, "block":locator["block"],"pageId":str(source_page["id"])})
                if entry["overview"]:
                    cross_listings.append({"place":entry["place"],"name":entry["name"],"label":entry["label"],
                                           "subjectId":subject,"citations":listings})
                for slot, ref, marks in views:
                    evidence_by_slot.setdefault(slot, []).append((e, subject, ref, marks))
            for entry in readings["legendOnlyReadings"]:
                views = matched_views(entry, plates, args.sector_url, languages)
                if len({plates[s]["original"]["original"] for s, _, _ in views}) < 2:
                    continue
                parent = row_parent(context, entry["place"], views, plates, entry["label"])
                if parent is None:
                    continue
                staged = gallery_subject(db, version, page, unit, entry, views, parent, counts)
                if staged:
                    e, subject = staged
                    identities[(entry["place"],entry["label"],entry["name"])]=subject
                    gallery_subjects.append(subject)
                    if proof := unnamed.get((entry["place"], entry["label"])):
                        unnamed_by_subject[subject] = proof
                    for ref in entry["legends"]:
                        stage_printed_caption_grade(db, version, e, subject, ref, archive_pages, counts)
                        locator=ref["citation"]
                        source_page,source_unit,_=archive_pages[locator["sourceUrl"]]
                        cite=semantics.citation(source_page,ref["quote"])
                        cite["locator"].update(sourceBlock=locator,gallerySlot=ref["slot"],printedLabel=ref["label"])
                        fields_for(db,version,source_unit,e,subject,cite,{"source_listing":{"#":ref["label"],
                                   "Sub Sector":entry["place"],"Route Name":ref["name"] or "?","Grade":ref["grade"]}},
                                   counts,placement=f"{locator['sourceUrl']}#gallery-{ref['slot']}")
                    if parent["kind"] in ("cliff","boulder"):
                        source_rocks[subject]={"sourceSubjectId":parent["sourceSubjectId"],"name":parent["name"],
                                               "kind":parent["kind"],"citation":parent["citation"]}
                    for slot, ref, marks in views:
                        evidence_by_slot.setdefault(slot, []).append((e, subject, ref, marks))
            optical_phase("source_catalogue_facts_staged",factCalls=sum(counts.values()),photoSlots=len(evidence_by_slot))
            for slot, by_subject in evidence_by_slot.items():
                plate = plates[slot]
                photo, image_unit = photo_register(db, version, photo_archive(plate), plate)
                grades = {}
                if not plate["reading"].get("embeddedKey") and (plate["reading"].get("lines") or plate["reading"].get("locatedGrades")):
                    grades = registered_grades(blobs.read(photo["sha256"]), plate)
                preparation_plate=cleaning_input(plate)
                if preparation_plate["reading"].get("lines"):
                    complete_plates[photo["number"]] = (preparation_plate, grades)
                with Image.open(io.BytesIO(blobs.read(photo["image_blob"]))) as im:
                    rgb = np.asarray(im.convert("RGB"))
                for e, subject, ref, marks in by_subject:
                    if proof:=ref.get('crossViewWall'):
                        cite,values=wall_fields(photo,ref,plate)
                        geometry[(subject,slot,ref['label'])]=values['topo_line']['geometry']
                        fields_for(db,version,image_unit,e,subject,cite,values,counts,placement=photo['sha256'])
                        label=proof['stroke']['grade']
                        x,y,X,Y=label['box']
                        grade_cite=semantics.citation(photo,label['grade'],{'x':x,'y':y,'width':X-x,'height':Y-y})
                        grade_cite['locator'].update(crossViewWall=proof,gallerySlot=slot,
                                                     sourceOriginalSha256=proof['originalSha256'],printedLabel=ref['label'])
                        fields_for(db,version,image_unit,e,subject,grade_cite,{'source_photo_grade':label['grade']},counts,
                                   placement=photo['sha256'])
                        continue
                    cite, values = (scan_fields(photo,plate,ref,marks) if ref.get("embeddedKey")
                                    else visual_fields(photo,plate,ref,marks,rgb))
                    for line in plate["reading"]["lines"]:
                        if line["label"]==ref["label"] and line.get("printedOptions"):
                            cite["locator"].update(printedPitchOptions=line["printedOptions"],printedGradeCell=ref["grade"])
                        if line["label"]==ref["label"] and line.get("stationEvidence"):
                            cite["locator"]["itineraryStations"]=line["stationEvidence"]
                    add_dashed_drawing(photo,plate["reading"],ref,marks,rgb,cite,values)
                    if "topo_line" in values:
                        geometry[(subject,slot,ref["label"])]=values["topo_line"]["geometry"]
                    fields_for(db, version, image_unit, e, subject, cite, values, counts, placement=photo["sha256"])
                    if subject in multipitch and "topo_line" in values:
                        line=next((x for x in plate["reading"]["lines"] if x["label"]==ref["label"] and x.get("pitchSegments")),None)
                        if line:
                            pitch_views.setdefault(subject,[]).append((image_unit,cite,values,line))
                    if proof := cite["locator"].get("gradeIntervalProof"):
                        source_grades.append(stage_interval_grades(
                            db,version,image_unit,e,subject,photo,ref,proof,counts,fields_for))
                        continue
                    if cite["locator"].get("aidStationProof") or cite["locator"].get("namedExitProof"):
                        # Each optical word is attached to its own pitch.
                        # A foreign nearby free grade is not a reading for this route.
                        continue
                    span_grade = cite["locator"].get("stationSpanProof",{}).get("photographedGrade")
                    common_grade = cite["locator"].get("commonExitProof",{}).get("photographedGrade")
                    boulder_grade = cite["locator"].get("repeatedBoulderProof",{}).get("photographedGrade")
                    boulder_grade = boulder_grade or cite["locator"].get("projectExitProof",{}).get("photographedGrade")
                    grade = boulder_grade or common_grade or span_grade or grades.get(ref["label"])
                    if grade:
                        left, top, right, bottom = grade["box"]
                        reading = semantics.citation(photo, grade["grade"], {"x":left,"y":top,"width":right-left,"height":bottom-top})
                        reading["locator"].update(gallerySlot=slot, sourceOriginalSha256=photo["sha256"], printedLabel=ref["label"])
                        if grade.get("descriptionSheet"):
                            reading["locator"].update(descriptionSheet=grade["descriptionSheet"],sheetNumber=grade["sheetNumber"])
                        fields_for(db,version,image_unit,e,subject,reading,{"source_photo_grade":grade["grade"]},counts,placement=photo["sha256"])
                        keys = [grade_key(value) for value in (grade["grade"],ref["grade"],table_grades.get(subject) or "")]
                        # The verified printed span can have an uppercase OCR glyph
                        # for the same letter. Keep its literal photographic citation.
                        photo_key,caption_key,table_key = [key.casefold() for key in keys] if boulder_grade or span_grade or common_grade else keys
                        if photo_key==caption_key==table_key:
                            if semantics.placeholder_grade(table_grades[subject]):
                                finding = {"kind":"unclear","printed":grade["grade"],"page":photo["number"]}
                                fields_for(db,version,image_unit,e,subject,reading,
                                           {"source_grade_finding":finding},counts,placement=photo["sha256"])
                            else:
                                fields_for(db,version,image_unit,e,subject,reading,{"grade":table_grades[subject]},counts)
                                corrected = corrected_grade_finding(db,version,e,photo,grade)
                                if corrected:
                                    fields_for(db,version,image_unit,e,subject,reading,
                                               {"source_grade_finding":corrected},counts,placement=photo["sha256"])
                        elif table_grades.get(subject) and photo_key!=table_key:
                            finding = {"kind": "unclear", "printed": grade["grade"], "entryGrade": table_grades[subject],
                                       "page": photo["number"]}
                            fields_for(db, version, image_unit, e, subject, reading,
                                       {"source_grade_finding": finding}, counts, placement=photo["sha256"])
                        source_grades.append({"slot":slot,"subject":subject,"label":ref["label"],"photoGrade":grade["grade"],
                                              "legendGrade":ref["grade"],"originalSha256":photo["sha256"],"box":grade["box"]})
            optical_phase("source_visual_facts_staged",factCalls=sum(counts.values()))
            from website_pitch_records import stage as stage_pitches
            record_traces(db,args.version_id,inventory,plates,geometry,identities)
            for entry in inventory:
                if rock:=source_rocks.get(entry["subjectId"]):
                    entry["rock"]=rock
            stage_historical_photo_presence(db,version,args.sector_url,inventory,entries_by_subject,route_entities,plates,
                                            photo_archive,photo_register,counts)
            from rockingest_engine import guide_legend_cliff
            from website_legend_association import association,printed_grade_discrepancy,local_named_grade_discrepancy
            capabilities = reader_scope['reader_capabilities']
            eligible_associations = []
            catalogued = {(entry['place'],entry['label'],entry['name']):entry for entry in checked}
            for row in inventory:
                key = row['place'],row['number'],row['name']
                if row.get('subjectId') not in route_entities or not (entry:=catalogued.get(key)):
                    continue
                if placed:=association(row,entry,composite_plates,[doc for _,doc in docs],context,sector_id):
                    reading,rock = placed
                    proof = guide_legend_cliff.bound_proof(version,args.sector_url,reading)
                    row['websiteCliffAssociation'] = proof
                    eligible_associations.append((proof,rock))
                    discrepancy=printed_grade_discrepancy(proof,entry)
                else:
                    discrepancy=local_named_grade_discrepancy(capture_scope,row,entry,version)
                if discrepancy:
                    slot = discrepancy['slot']
                    plate = composite_plates[slot]
                    photo,photo_unit = photo_register(db,version,photo_archive(plate),plate)
                    x,y,right,bottom = discrepancy['sourcePixelBox']
                    w,h = plate['reading']['compositePanels']['pixels']
                    printed = discrepancy['printedPhotoLegend']
                    cite = semantics.citation(photo,printed['text'],{'x':x/w,'y':y/h,'width':(right-x)/w,'height':(bottom-y)/h})
                    cite['locator'].update(printedPhotoLegend=discrepancy)
                    finding = {'kind':'unclear','printed':printed['text'],'entryGrade':discrepancy['websiteTable']['reading'],
                               'page':photo['number']}
                    fields_for(db,version,photo_unit,route_entities[row['subjectId']],row['subjectId'],cite,
                               {'source_grade_finding':finding},counts,placement='printed-photo-legend:'+discrepancy['panelId'])
                    row.setdefault('sourceHolds',[]).append(discrepancy)
            marked_subject = None
            if selection:=getattr(args,'marked_cliff_placement',None):
                from rockingest_engine.guide_cliff_admission import stage as stage_marked_cliff
                marked_subject = stage_marked_cliff(db,version,selection,context,sector_id,inventory,
                                                   {**plates,**composite_plates},route_entities,photo_archive,counts)
            if eligible_associations and not marked_subject and {'markedCliffPlacement','markedPublicReview'}<=capabilities:
                # The ordinary marked relationship approval reopens this exact inventory.
                save_inventory(db,1)
                for proof,rock in eligible_associations:
                    plate = composite_plates[proof['original']['slot']]
                    photo,_ = photo_register(db,version,photo_archive(plate),plate)
                    guide_legend_cliff.stage(db,version,proof,rock,photo,route_entities[proof['sourceSubjectId']])
            if 'pendingSourceLines' in capabilities:
                pending_gallery_assets = prepare_pending_gallery_frames(db,version,args.sector_url,inventory,
                                            {**plates,**composite_plates},photo_archive,rendered_photos,photo_register=photo_register)
            linked_documents = [(item['sha256'],urldefrag(item['finalUrl'])[0]) for item in linked_manifest.get('linkedPitchDocuments', [])
                                if isinstance(item,dict) and isinstance(item.get('sha256'),str) and
                                re.fullmatch(r'[0-9a-f]{64}',item['sha256']) and isinstance(item.get('finalUrl'),str)]
            pitch_parents,pitch_names=stage_pitches(db,version,unit,multipitch,pitch_views,counts,fields_for,
                                                   linked_layouts=linked_pitch_layouts,linked_documents=linked_documents,
                                                   supplementary_documents=set(linked_documents)-
                                                     {(item.get('sha256'),urldefrag(item['finalUrl'])[0]) for item in manifest.get('linkedPitchDocuments',[])
                                                      if isinstance(item,dict) and isinstance(item.get('finalUrl'),str) and isinstance(item.get('sha256'),str)})
            unnamed_by_subject.update(pitch_names)
            for slot, plate in plates.items():
                guide_map = printed_access_map(photo_archive(plate), plate, {e["place"] for e in readings["tableClimbs"]})
                if guide_map:
                    photo, _ = photo_register(db, version, photo_archive(plate), plate)
                    printed_maps.append({**guide_map, "pageNumber":photo["number"]})
            if linked_map and context:
                from website_linked_map import read_map
                facts, map_audit = read_map(linked_map, version, archive, docs, page, context,
                                            readings["tableClimbs"], db, checked=checked_map)
                if map_attachments:
                    map_audit['topoAttachments'] = map_attachments
                for entity, field, origin, value, cite in facts:
                    fields_for(db, version, unit, entity, entity["sourceSubjectId"], cite, {field:value}, counts,
                               placement=origin)
            # Pending frame registration adds source-bound occurrence evidence to the inventory.
            # Commit the exact final stage-one inventory alongside the facts checkpoint.
            optical_phase("source_pitches_and_map_facts_staged",factCalls=sum(counts.values()))
            facts_inventory=save_inventory(db,1)
            facts_metrics={}
            if checkpoint_scope:
                checkpoint_saved=checkpoint.save(db,checkpoint_scope,facts_inventory,{
                    'inventory':inventory,
                    'readings':readings,
                    'checked':checked,
                    'documentary':documentary,
                    'documentary_holds':documentary_holds,
                    'counts':counts,
                    'subjects':subjects,
                    'gallery_subjects':gallery_subjects,
                    'cross_listings':cross_listings,
                    'map_audit':map_audit,
                    'printed_maps':printed_maps,
                    'source_grades':source_grades,
                    'complete_plates':complete_plates,
                    'supplemental_pages':supplemental_pages,
                    'unnamed_by_subject':unnamed_by_subject,
                    'map_rosters':map_rosters,
                    'checked_drawings':checked_drawings,
                    'pending_gallery_assets':pending_gallery_assets,
                    'plates':plates,
                    'composite_plates':composite_plates,
                    'composite_pages':composite_pages,
                    'entries_by_subject':entries_by_subject,
                    'route_entities':route_entities,
                    'context':context,
                    'pitch_parents':pitch_parents,
                    'marked_subject':marked_subject,
                    'unlocated':unlocated,
                    'named_boulders':named_boulders,
                    'observed':observed,
                    'shared':shared,
                    'photographed':photographed,
                    'restrictions':restrictions,
                    'sector_subject_id':sector_subject_id,
                },facts_metrics)
                optical_phase('source_facts_checkpoint_retained',retained=checkpoint_saved,checkpoint=facts_metrics)
            else:
                optical_phase('source_facts_checkpoint_retained',retained=False,checkpoint={'reason':'scope_unavailable'})
    else:
        inventory=retained['inventory']
        readings=retained['readings']
        checked=retained['checked']
        documentary=retained['documentary']
        documentary_holds=retained['documentary_holds']
        counts=retained['counts']
        subjects=retained['subjects']
        gallery_subjects=retained['gallery_subjects']
        cross_listings=retained['cross_listings']
        map_audit=retained['map_audit']
        printed_maps=retained['printed_maps']
        source_grades=retained['source_grades']
        complete_plates=retained['complete_plates']
        supplemental_pages=retained['supplemental_pages']
        unnamed_by_subject=retained['unnamed_by_subject']
        map_rosters=retained['map_rosters']
        checked_drawings=retained['checked_drawings']
        pending_gallery_assets=retained['pending_gallery_assets']
        plates=retained['plates']
        composite_plates=retained['composite_plates']
        composite_pages=retained['composite_pages']
        entries_by_subject=retained['entries_by_subject']
        route_entities=retained['route_entities']
        context=retained['context']
        pitch_parents=retained['pitch_parents']
        marked_subject=retained['marked_subject']
        unlocated=retained['unlocated']
        named_boulders=retained['named_boulders']
        observed=retained['observed']
        shared=retained['shared']
        photographed=retained['photographed']
        restrictions=retained['restrictions']
        sector_subject_id=retained['sector_subject_id']
        rendered_photos=restored_projections
        optical_phase('source_facts_resumed',entries=len(inventory),sourceSlots=len(plates)+len(composite_plates))
    optical_phase("source_facts_staged")
    approval = approve(version, counts)
    if not approval.get('hold'):
        from website_effective_grades import stage as stage_effective_grades
        with connect() as db:
            derived_scales = stage_effective_grades(db,version,entries_by_subject,route_entities,plates,counts,fields_for)
        if derived_scales:
            scale_approval = approve(version, counts)
            approval = {**scale_approval,
                        'autoEligible':approval['autoEligible']+scale_approval['autoEligible'],
                        'nativeSystemRequests':approval['nativeSystemRequests']+scale_approval['nativeSystemRequests'],
                        'derivedGradeScales':derived_scales}
    if printed_maps and context:
        with connect() as db:
            sector = context["sector"]
            source_maps.build(db, version, {sector["key"]:{"kind":"sector", "subject":sector["sourceSubjectId"],
                              "maps":[{"page":m["pageNumber"],"crop":None,"markers":[]} for m in printed_maps]}},
                              only={sector["key"]})
    assets, asset_receipts, preparations = [], [], {}
    if plates or composite_pages:
        with connect() as db:
            assets = climb_assets.attachments(db,args.version_id,plan=True,rendered=rendered_photos)
        historical={slot:(photo,composite_plates[slot]) for slot,(photo,_) in composite_pages.items()}
        preparations = prepare_photos(args.version_id, assets, complete_plates,historical=historical,inventory=inventory)
        record_preparations(inventory,preparations)
        with connect() as db:
            save_inventory(db,2)
            unstaged = db.execute("""SELECT * FROM climb_media_assets
                WHERE receipt IS NULL AND (version_id=%s OR asset_id=ANY(%s::uuid[]))""",
                (args.version_id,sorted(pending_gallery_assets))).fetchall()
        associated_assets = {asset["assetId"] for asset in assets}
        associated_assets.update(photo["cleanedAsset"] for photo in preparations["prepared"])
        for asset in unstaged:
            try:
                asset_receipts.append(climb_assets.stage(asset, wake=False)["receiptSha256"])
            except (ValueError,KeyError):
                # A pending-only occurrence may remain held without freezing
                # ordinary media associations on other climbs. Transport failures
                # still follow the existing source-worker retry path.
                if str(asset["asset_id"]) not in pending_gallery_assets-associated_assets:
                    raise
        if pending_gallery_assets:
            with connect() as db:
                if record_pending_gallery_receipts(db,version,args.sector_url,inventory):
                    save_inventory(db,2)
    owner = climb_assembly.snapshot(args.source_id)
    with connect() as db:
        rows = climb_assembly.approved_rows(db, args.version_id)
        settled = sorted(settled_subjects(db, args.version_id))
        photos,pending = delivery_photos(db,args.version_id,assets,preparations,checked_drawings)
    evidence = [{"sequence": i, "receivedAt": r["created_at"].isoformat(), "fact": {**r["payload"],
                 "approval": {"kind": "system_derivation" if r["automatic"] else "fact_decision"}}}
                for i, r in enumerate(rows, 1)]
    routing, name_checks, location_checks = {}, {}, {}
    section_subjects = {marked_subject} if marked_subject else set(subjects) | set(gallery_subjects) | set(pitch_parents)
    while True:
        candidates, current = assemble(version, owner, rows, evidence, settled, photos, pending,
                                       section_subjects=section_subjects,**reader_scope)
        new_routes = check_approaches(args.version_id, routing)
        new_names = check_names(args.version_id, candidates, unnamed_by_subject, name_checks)
        new_locations = check_locations(args.version_id, candidates, unlocated, location_checks)
        if not new_routes and not new_names and not new_locations:
            break
    release_cut=getattr(args,"reader_first_release",None)
    selected={item["id"] for item in candidates if item["id"] not in receipt_holds}
    if release_cut:
        target=[item for item in candidates if item["id"]==release_cut["climbId"]]
        if len(target)!=1 or release_cut["section"]!=args.sector_url:
            raise ValueError("reader_first_release_target_changed")
        selected &= {release_cut["climbId"]}
    delivery = deliver(args.version_id, climb_ids=selected,current=current)
    for field in ("receipts","refusals"):
        delivery[field][:0] = recovery[field]
    by_id = {item["id"]: item for item in candidates}
    def rebuild(fresh, ids):
        subjects = {by_id[key]["subjectId"] for key in ids}
        while True:
            rebuilt, sealed = assemble(version, fresh, rows, evidence, settled, photos, pending,
                                       subjects,**reader_scope)
            # A receipt-first stale Rules 8 seal may have only now released its
            # single pending attempt. The next assembly can require the new
            # approach calculation; settle those ordinary shared units before
            # returning the rebuilt seal. The edition's attempted set prevents
            # repeated native calls on unchanged unavailable evidence.
            if not any(item.get("currentApproachBasis") and any(
                    error.startswith("approach_routing_pending:") for error in item["errors"]) for item in rebuilt):
                break
            if not check_approaches(args.version_id, routing):
                break
        by_id.update((item["id"], item) for item in rebuilt)
        return [{"climbId": item["id"], "assemblyId": sealed.get(item["id"]), "errors": item["errors"]}
                for item in rebuilt]
    delivery = reconcile_deliveries(args.source_id, args.version_id, delivery, rebuild)
    if pitch_parents and not marked_subject and not release_cut:
        # A pitch can reference a route the receiver already owns. The route's
        # complete sequence can then reference the individually acknowledged pitches.
        route_ids={c["subjectId"]:c["id"] for c in candidates if c["subjectId"] in set(pitch_parents.values())}
        for dependent in (True, False):
            fresh=climb_assembly.snapshot(args.source_id)
            held={r["id"] for r in fresh["imports"]}
            children={c["subjectId"]:c["id"] for c in candidates if c["subjectId"] in pitch_parents}
            selected=({child for child,parent in pitch_parents.items() if route_ids.get(parent) in held}
                      if dependent else {parent for child,parent in pitch_parents.items() if children.get(child) in held})
            if not selected:
                continue
            while True:
                batch,seals=assemble(version,fresh,rows,evidence,settled,photos,pending,selected,**reader_scope)
                if not check_names(args.version_id,batch,unnamed_by_subject,name_checks):
                    break
            by_id.update((c["id"],c) for c in batch)
            sent=deliver(args.version_id,climb_ids=set(seals)-receipt_holds,current=seals)
            sent=reconcile_deliveries(args.source_id,args.version_id,sent,rebuild)
            for key in ("pending","posts"):
                delivery[key]+=sent[key]
            for key in ("receipts","refusals","rebuilt"):
                delivery.setdefault(key,[]).extend(sent.get(key,[]))
        # Ordered children and their completed parents can change the shared
        # owner records after the original route pass finished.
        survivors={r["climbId"]:r for r in delivery["refusals"] if r.get("lastAttemptBasis")}
        if survivors:
            final={"pending":0,"posts":0,"receipts":[],"refusals":list(survivors.values()),"reassemble":list(survivors)}
            final=reconcile_deliveries(args.source_id,args.version_id,final,rebuild)
            delivery["refusals"]=[r for r in delivery["refusals"] if r["climbId"] not in survivors or not r.get("lastAttemptBasis")]
            delivery["posts"]+=final["posts"]
            for key in ("receipts","refusals","rebuilt"):
                delivery[key].extend(final[key])
    candidates = list(by_id.values())
    after = climb_assembly.snapshot(args.source_id)
    # Updating the in-memory result needs no long write transaction.
    by_subject={c["subjectId"]:c for c in candidates}
    heads={str(h["climb_id"]):str(h["revision_id"]) for h in after["heads"]}
    for entry in inventory:
        candidate=by_subject.get(entry.get("subjectId"))
        if candidate:
            entry.update(climbId=candidate["id"],assemblyErrors=candidate["errors"],missing=candidate["missing"])
            if candidate.get("dependencySha256") and (delivery["refusals"] or candidate.get("ownerDeliveryRefusals")):
                assembly_id=stable_id(str(version["id"]),candidate["id"],candidate["dependencySha256"],climb_assembly.RECIPE)
                if refusals:=owner_delivery_refusal.for_assembly(delivery["refusals"],candidate["id"],
                        assembly_id,candidate.get("ownerDeliveryRefusals",())):
                    entry.update(deliveryAssemblyId=str(assembly_id),ownerDeliveryRefusals=refusals)
            if candidate.get("pendingWork"):
                entry["pendingWork"]=candidate["pendingWork"]
            own=next((r for r in candidate["records"] if r["id"]==candidate["id"]),None)
            if entry.get("rock") and own:
                entry["rock"]={**entry["rock"],"recordId":own["fields"].get("parentId")}
            record_retained_photo_preparations(entry,candidate,heads.get(candidate["id"]),after)
    record_single_number_rock_holds(inventory,[doc for _,doc in docs],checked,plates,named_boulders,map_rosters,
                                    (map_audit or {}).get("sha256"),owner=after)
    # Overview photographs are additional, partial physical-face evidence only.
    # Reopen the same immutable source/member outside the inventory write transaction.
    from website_related_surfaces import cached_observations as related_surface_observations
    with ZipFile(blobs.path(args.sha256)) as related_archive, (
            ZipFile(args.gallery_supplement) if args.gallery_supplement else nullcontext()) as related_supplement:
        def related_rgb(slot):
            plate=plates[slot]
            source=related_supplement if plate.get("supplementReceipt") else related_archive
            with Image.open(io.BytesIO(body(source,plate["original"]["original"]))) as original:
                return np.asarray(original.convert("RGB"))
        related_surface_observations(version,args.sector_url,hashlib.sha256(manifest_bytes).hexdigest(),
            args.gallery_supplement_sha256,inventory,plates,[doc for _,doc in overviews],
            [doc for _,doc in docs],manifest["originals"],related_archive,related_rgb,
            reader=reader_revision('application/zip'))
    with connect() as db:
        from rockingest_engine.source_appearance_media import annotate as account_photos
        account_photos(db,args.source_id,version,inventory,{},candidates=by_subject,section=args.sector_url)
        save_inventory(db,3)
        climb_assembly.reconcile_inventory(db,version,after)
        document_progress = source_appearances.report(db,args.source_id,args.version_id,section=args.sector_url,limit=0) if documentary else {}
        provider = db.execute("""SELECT (SELECT count(*) FROM agent_attempts a JOIN units u ON u.id=a.unit_id
            WHERE u.version_id=%s) AS attempts, count(*) AS entries, coalesce(sum(e.settled_microusd),0)::bigint AS "settledMicroUsd",
            count(*) FILTER(WHERE e.settled_microusd IS NULL) AS unsettled FROM provider_spend_entries e
            JOIN agent_attempts a ON a.id=e.attempt_id JOIN units u ON u.id=a.unit_id WHERE u.version_id=%s""",
            (args.version_id,args.version_id)).fetchone()
    result = {"sourceId": args.source_id, "versionId": args.version_id, "copyReceipt": receipt["receiptSha256"],
              "provider":provider,"sourceFactsResumed":retained is not None,
              "unresolvedPhotoReadings":[{"slot":slot,"originalSha256":p["reading"]["originalSha256"],
                                          "issues":p["reading"]["sourceHolds"]} for slot,p in plates.items()
                                         if p["reading"].get("sourceHolds")],
              "historicalSideLegends":[{"slot":slot,**key} for slot,p in plates.items()
                                       if (key:=p["reading"].get("sideLegend"))],
              "registeredSourceSettings": settings,
              **({"sectorCapture":capture_scope} if capture_scope else {}),
              "supplementalGalleryPages": supplemental_pages,
              "documentaryMedia":{"documented":len(documentary),"supplied":counts[climb_assets.DOCUMENTARY_PHOTO],
                                  "received":document_progress.get("documentaryMedia",{}).get("received",0),
                                  "holds":documentary_holds},
              "nameChecks": name_checks,
              "locationChecks": location_checks,
              "corroboratedTableSubjects": len(set(subjects)), "legendOnlyCandidates": len(readings["legendOnlyReadings"]),
              "stagedGalleryOnlySubjects": gallery_subjects, "stagedPhotoRevisions": counts["rock_photo"],
              "stagedLineRevisions": counts["topo_line"], "newAssetReceipts": asset_receipts,
              "linkedMap": map_audit,
              **({"linkedMapHold":map_hold} if map_hold else {}),
              "printedAccessMaps": printed_maps,
              "printedGradeReadings":source_grades,
              "linkedPitchDocuments":{"holdCount":len(linked_pitch_holds),
                                      "rows":sum(bool(row.get("linkedPitchReadings")) for row in inventory),
                                      "historyRows":sum(bool(row.get("linkedHistoryReadings")) for row in inventory),
                                      "historyHoldCount":sum(len(row.get("linkedHistoryHolds",[])) for row in inventory)},
              "crossPageListings":cross_listings,
              "mappedPhotographicFaces":photographed,
              "observedRockFaces":observed,"sharedPhotographicFaces":shared,
              "sectorRestrictions":restrictions,
              "photoPreparation":preparations,
              "approachEvidence": routing,
              "approval": approval, "approvedRevisions": len(rows), "settledSubjects": len(settled),
              "outbox": delivery, "ownerAfter": {key: len(after[key]) for key in ("records", "heads")},
              "nativeAssemblies": [{"climbId": c["id"], "subjectId": c["subjectId"],
                                    "errors": c["errors"], "missing": c["missing"],
                                    **({"retainedPhotoPreparations":c["retainedPhotoPreparations"]}
                                       if c.get("retainedPhotoPreparations") else {})} for c in candidates]}
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({"tableSubjects": len(subjects), "approvedRequests": approval["committedRequests"],
                      "nativeAssemblies": len(candidates), "assemblyErrors": dict(Counter(
                          err.split(":")[0] for c in candidates for err in c["errors"])),
                      "missing": dict(Counter(err for c in candidates for err in c["missing"]))}))
    return result


if __name__ == "__main__":
    main()
