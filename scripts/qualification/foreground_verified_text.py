"""Independently check printed fields with Poppler and bind them to native revisions.

This check covers printed cells inside the rock's block. It does not settle a
photographic line, a map, a name omitted by the guide, or a complete climb.
"""
from collections import Counter
import re
import subprocess

from psycopg.types.json import Jsonb
from rockingest_engine import auto_publish, fact_revisions, operation_modes, place_positions
from rockingest_engine.db import connect, digest, stable_id

RECIPE = "foreground-poppler-table-v1"


def explicit_unnamed_header(line):
    numbered,rhs = re.split(r"\.\s+",line,maxsplit=1) if re.match(r"^\d+[’'′]?\.\s+",line) else ("","")
    return bool(numbered and re.fullmatch(r"(?:[?xX]+\s+[-–—]\s+\S+|Proj(?:ect)?\.?)\s*\**",rhs,re.I))


def table_cells(path):
    result = subprocess.run(["pdftotext","-layout","-enc","UTF-8",str(path),"-"],
                            capture_output=True, check=True, timeout=45)
    if len(result.stdout)>8*1024*1024:
        raise ValueError("secondary text layer exceeds limit")
    cells, headings, areas = {}, {}, []
    for page,text in enumerate(result.stdout.decode("utf8").split("\f"),1):
        rock = current = None
        for line in text.splitlines():
            line = line.strip()
            title = re.fullmatch(r"AREA\s+(.+)",line)
            if title:
                areas.append((page,title[1].strip()))
            if line.startswith("Boulder "):
                current = None
                rock = line.split()[1]
                headings[page,rock] = line
                continue
            label, dot, header = line.partition(". ")
            if not (rock and dot and re.fullmatch(r"\d+[’'′]?",label)):
                if current and line and not line.startswith("DRAFT /"):
                    current["description"] = (current["description"] + " " + line).strip()
                continue
            # The last token of the printed cell is its grade, followed by
            # any quality stars. A project can occupy the whole cell.
            tokens = header.split()
            stars = tokens.pop() if tokens and set(tokens[-1])=={"*"} else None
            grade = tokens.pop() if tokens else None
            if tokens and tokens[-1] not in ("–","-","—"):
                continue
            name = " ".join(tokens[:-1])
            key = (page, rock, label)
            if key in cells:
                raise ValueError(f"ambiguous secondary entry {key}")
            cells[key] = current = {"description":"", "name":name, "grade":grade, "quality":stars, "source_label":label, "quote":line}
    return cells,headings,areas


def register_entities(db, graph, version):
    subjects = {}
    for entity in graph["entities"]:
        db.execute("""INSERT INTO entities(key,version_id,kind,name,source_label,parent_key,identity_path,citation)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
            (entity["key"],version["id"],entity["kind"],entity["name"],entity["label"],
             entity["parent_key"],Jsonb(entity["path"]),Jsonb(entity["citation"])))
        subjects[entity["key"]] = fact_revisions.bind_subject(db,str(version["source_id"]),entity)
    return subjects


def persist(db, version, unit, fact, subject, cell=None, *, recipe=RECIPE, slot=None):
    citation = {**fact["citation"]}
    if cell is not None:
        citation["locator"] = {**citation["locator"], "independentTextCheck":{
            "method":recipe, "originalSha256":version["sha256"], "printedHeader":cell["quote"]}}
    citation.pop("evidenceSha256",None)
    citation["evidenceSha256"] = digest(citation)
    identifier = stable_id(version["id"],recipe,fact["id"])
    prior = db.execute("SELECT id FROM facts WHERE id=%s",(identifier,)).fetchone()
    if not prior:
        saved = db.execute("""INSERT INTO facts(id,version_id,page_id,unit_id,subject_key,subject_kind,
            subject_name,field,value,citation,fact_sha256,evidence_sha256,uncertain,ready,recipe)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,false,true,%s) ON CONFLICT(id) DO NOTHING RETURNING *""",
            (identifier,version["id"],fact["page_id"],unit,fact["subject_key"],fact["subject_kind"],
             fact["subject_name"],fact["field"],Jsonb(fact["value"]),Jsonb(citation),fact["fact_sha256"],
             citation["evidenceSha256"],recipe)).fetchone()
        if saved:
            observation = fact_revisions.observation_id(db,str(version["source_id"]),subject,recipe+":"+(slot or fact["field"]))
            fact_revisions.materialize(db,saved,subject_id=subject,observation=observation,visibility="MEMBERS")


def verify(path, version, observations):
    cells,headings,areas = table_cells(path)
    counts = Counter()
    read = []
    labels,descriptions={},{}
    entries={(e["page"],e["rock"],e["number"]):e for e in observations["problems"]}
    from numbered_boulder_pdf import PRIMES
    with connect() as db:
        for graph in observations["observations"]:
            entities = {e["key"]:e for e in graph["entities"]}
            subjects = register_entities(db,graph,version)
            area = next((e for e in graph["entities"] if e["kind"]=="area"),None)
            for fact in graph["facts"]:
                subject_entity = entities[fact["subject_key"]]
                n = fact["citation"]["pageNumber"]
                label = subject_entity["label"]
                if subject_entity["kind"]=="boulder" and fact["field"] in {"name","source_label"}:
                    header = headings.get((n,label),"")
                    cell = {"quote":header}
                    matched = header==fact["citation"]["sourceText"] and str(fact["value"]) in header
                    rock,number = label,None
                elif subject_entity["kind"]=="problem" and fact["field"] in {"parent","name","source_label","grade","quality","description"}:
                    rock = entities[subject_entity["parent_key"]]["label"]
                    number = label
                    if not number:
                        variants=[(k,v) for k,e in entries.items() if k[:2]==(n,rock.translate(PRIMES))
                                  for v in e["variants"] if v["name"]==subject_entity["name"]]
                        if len(variants)!=1:
                            counts["unmatched"]+=1
                            continue
                        (_,_,main_number),v=variants[0]
                        main=next(e for e in entities.values() if e["parent_key"]==subject_entity["parent_key"]
                                  and e["label"].translate(PRIMES)==main_number)
                        cell=cells.get((n,rock,main["label"]),{})
                        if (v["quote"] not in cell.get("description","") or fact["citation"]["sourceText"]!=v["quote"]):
                            counts["unmatched"]+=1
                            continue
                        if fact["field"]=="parent":
                            fact={**fact,"field":"subject_relation","value":{"schemaVersion":1,"contract":"source.subject-relation.v1",
                                  "relation":"parent","targetSourceSubjectId":subjects[main["parent_key"]]}}
                        elif fact["value"]!={"grade":v["grade"],"name":v["name"],"description":v["start"]}[fact["field"]]:
                            counts["unmatched"]+=1
                            continue
                        unit=stable_id(version["id"],RECIPE,n)
                        subject=subjects[subject_entity["key"]]
                        persist(db,version,unit,fact,subject,cell)
                        if fact["field"]=="name":
                            relation={**fact,"id":stable_id(fact["id"],"variant-of"),"field":"source_variant_of",
                                "value":{"schemaVersion":1,"mainSourceSubjectId":subjects[main["key"]],
                                         "qualifier":v["start"],"printed":v["quote"]}}
                            persist(db,version,unit,relation,subject,cell)
                        read.append(dict(rock=rock,number=None,page=n,subjectId=subject,field=fact["field"],
                                         value=fact["value"],mainNumber=main_number))
                        counts["variantFields"]+=1
                        continue
                    cell = cells.get((n,rock,number),{})
                    matched = cell.get("quote")==fact["citation"]["sourceText"]
                    if fact["field"]=="description":
                        matched = cell.get("description") == fact["value"] == fact["citation"]["sourceText"]
                    elif fact["field"]=="parent":
                        matched = matched and fact["value"]["subjectKey"]==subject_entity["parent_key"]
                        fact = {**fact,"field":"subject_relation","value":{"schemaVersion":1,
                            "contract":"source.subject-relation.v1","relation":"parent",
                            "targetSourceSubjectId":subjects[subject_entity["parent_key"]]}}
                    else:
                        matched = matched and cell.get(fact["field"])==fact["value"]
                else:
                    continue
                if not matched:
                    counts["unmatched"]+=1
                    continue
                unit = stable_id(version["id"],RECIPE,n)
                db.execute("""INSERT INTO units(id,version_id,kind,input_key,input,receipt,completed_at)
                    VALUES(%s,%s,'foreground_text_check',%s,'{}',%s,now()) ON CONFLICT DO NOTHING""",
                    (unit,version["id"],str(n),Jsonb({"policy":RECIPE,"originalSha256":version["sha256"]})))
                subject = subjects[subject_entity["key"]]
                persist(db,version,unit,fact,subject,cell)
                counts[fact["field"]]+=1
                read.append({"rock":rock,"number":number,"page":n,"field":fact["field"],
                             "value":fact["value"],"subjectId":subject})
                if number:
                    key=rock.translate(PRIMES),number.translate(PRIMES)
                    if fact["field"]=="source_label":
                        labels[key]=subject
                    if fact["field"]=="description":
                        descriptions[key]=(subject,unit,fact,cell)
                if number is not None and fact["field"]=="source_label" and explicit_unnamed_header(cell["quote"]):
                    read[-1]["explicitUnnamedHeader"]=True
                if number and fact["field"]=="source_label":
                    raw=entries[n,rock.translate(PRIMES),number.translate(PRIMES)].get("placeholderDescription")
                    if raw and raw==cell["description"]:
                        withdraw_placeholder(db,version,subject,fact["subject_key"],raw)
                        counts["placeholderDescriptions"]+=1
                # A single named AREA heading locates the rocks of this guide coarsely.
                # The source does not give any of them the parking coordinates.
                if (subject_entity["kind"]=="boulder" and fact["field"]=="source_label" and area
                        and areas==[(area["citation"]["pageNumber"],area["name"])]):
                    citation={**area["citation"],"locator":{**area["citation"]["locator"],
                              "rockHeadingEvidence":fact["citation"]["evidenceSha256"]}}
                    where={**fact,"id":stable_id(subject,RECIPE,"guide-area"),"field":"location_description",
                           "value":area["name"],"citation":citation,"page_id":area["page_id"]}
                    persist(db,version,unit,where,subject,{"quote":area["citation"]["sourceText"]})
        for entry in observations["problems"]:
            key=entry["rock"],entry["number"]
            if key not in descriptions:
                continue
            subject,unit,description,cell=descriptions[key]
            for relation in entry["sharedSections"]:
                target=labels.get((entry["rock"],relation["target"]))
                quote=relation["quote"]
                if not target or quote not in cell["description"] or quote not in description["value"]:
                    continue
                field="start_position" if relation["part"]=="start" else "finish_rule"
                value={"text":quote,"relatedSourceSubjectId":target}
                fact={**description,"id":stable_id(description["id"],field,target),"field":field,
                      "value":value,"fact_sha256":digest([subject,field,value,description["citation"]])}
                persist(db,version,unit,fact,subject,cell,slot=field+":"+target)
                counts["documentedSharedSections"]+=1
                read.append(dict(rock=key[0],number=key[1],page=entry["page"],subjectId=subject,
                                 field=field,value=value))
    return read, approve(version, counts)


def withdraw_placeholder(db,version,subject,entity,raw):
    # Correct a previous automatic reading of this exact source cell while
    # retaining its immutable revision, decision and original evidence.
    from rockingest_engine.source_integrity import _withdraw_fact
    old=db.execute("""SELECT f.*,r.observation_id FROM facts f JOIN source_fact_revisions r ON r.id=f.delivery_revision_id
        WHERE f.version_id=%s AND f.subject_key=%s AND f.recipe=%s AND f.field='description'
        AND f.value=to_jsonb(%s::text) AND NOT f.removed AND NOT f.superseded AND NOT EXISTS(
        SELECT 1 FROM decisions d JOIN decision_requests q ON q.id=d.request_id
        WHERE d.fact_id=f.id AND NOT (q.input ? 'system')) FOR UPDATE OF f""",(version["id"],entity,RECIPE,raw)).fetchall()
    reason="The original cell contained keyboard filler in place of a climb description"
    for fact in old:
        _withdraw_fact(db,fact,subject,reason)
        revised=db.execute("SELECT * FROM facts WHERE id=%s",(fact["id"],)).fetchone()
        place_positions.deliver(db,version,[revised],reason,request_assembly=False)


def assess_name(unit, source, cells, original_sha):
    """Answer the native absence question only for a visibly blank or placeholder name cell."""
    from numbered_boulder_pdf import PRIMES
    data=unit["input"]
    if data["elements"]!=["name"] or not data.get("sourceCaptureClosed"):
        return None
    climb=data["climb"]
    parents=[p.get("printedLabel") for p in climb.get("context",[]) if p["kind"]=="BOULDER"]
    if len(parents)!=1 or not parents[0] or not climb.get("printedLabel"):
        return None
    rock,number=parents[0].translate(PRIMES),climb["printedLabel"].translate(PRIMES)
    if unit["kind"]=="climb_assess":
        found=[(v["page"],v["header"],v["description"] or "") for v in source["problems"]
               if v["rock"]==rock and v["number"]==number]
        method="pdfium-detailed-entry"
    else:
        found=[(page,v["quote"],v["description"]) for (page,boulder,label),v in cells.items()
               if boulder.translate(PRIMES)==rock and label.translate(PRIMES)==number]
        method="poppler-full-guide-cells"
    if len(found)!=1:
        return None
    page,header,description=found[0]
    if not explicit_unnamed_header(header) or re.search(r"\b(?:called|named|known as|chamad[oa])\b",description,re.I):
        return None
    evidence=data["evidence"]
    if any(e.get("originalLinks") or e.get("imageOmitted") or not e.get("imageSha256") for e in evidence):
        return None
    pages=[e["id"] for e in evidence if e["number"]==page and
           " ".join(header.split()) in " ".join(e["text"].split())]
    if not pages:
        return None
    return {"method":method,"originalSha256":original_sha,"assessments":[{"element":"name","status":"ABSENT",
            "reason":f"The source identifies Boulder {rock}, entry {number}, with the header “{header}”. It gives no climb name.",
            "pageIds":pages}]}


def approve(version, counts):
    # Run the native gate, then its real system decision function. No fixture
    # decisions, account IDs or seals are inserted by the reader.
    with connect() as db:
        mode = operation_modes.current(db)
        settings = db.execute("SELECT actor_id IS NOT NULL AS attributed FROM sources WHERE id=%s",
                              (version["source_id"],)).fetchone()
        if mode != "automatic":
            raise ValueError("isolated processing mode differs from the frozen automatic policy")
        eligible, granted = set(), []
        hold = None
        while candidates := auto_publish.clean_facts(db, str(version["id"]), limit=1000):
            revisions = {str(fact["fact_sha256"]) for fact in candidates}
            if eligible.intersection(revisions):
                hold = "Automatic approval left previously selected revisions eligible"
                break
            eligible.update(revisions)
            for offset in range(0, len(candidates), place_positions.BATCH):
                chunk = candidates[offset:offset + place_positions.BATCH]
                request = place_positions.deliver(db, version, chunk, auto_publish.reason(db), request_assembly=False)
                if not request:
                    hold = "Native automatic approval produced no committed request for the batch"
                    break
                granted.append(str(request))
            if hold:
                break
        requests = db.execute("SELECT count(*) AS n FROM decision_requests WHERE source_id=%s AND state='committed'",
                              (version["source_id"],)).fetchone()["n"]
        human = db.execute("""SELECT count(*) AS n FROM decisions d JOIN facts f ON f.id=d.fact_id
            WHERE f.version_id=%s AND d.note NOT LIKE 'Automatic:%%'""",(version["id"],)).fetchone()["n"]
    audit = {"fieldChecks":dict(counts), "autoEligible":len(eligible),"operationMode":mode,
             "recordedUploader":settings["attributed"], "previousHumanDecisions":human,
             "nativeSystemRequests":granted,"committedRequests":requests}
    if hold:
        audit["hold"] = hold
    return audit
