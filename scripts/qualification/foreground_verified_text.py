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


def table_cells(path):
    result = subprocess.run(["pdftotext","-layout","-enc","UTF-8",str(path),"-"],
                            capture_output=True, check=True, timeout=45)
    if len(result.stdout)>8*1024*1024:
        raise ValueError("secondary text layer exceeds limit")
    cells, headings, areas = {}, {}, []
    for page,text in enumerate(result.stdout.decode("utf8").split("\f"),1):
        rock = None
        for line in text.splitlines():
            line = line.strip()
            title = re.fullmatch(r"AREA\s+(.+)",line)
            if title:
                areas.append((page,title[1].strip()))
            if line.startswith("Boulder "):
                rock = line.split()[1]
                headings[page,rock] = line
                continue
            label, dot, header = line.partition(". ")
            if not (rock and dot and re.fullmatch(r"\d+[’'′]?",label)):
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
            cells[key] = {"name":name, "grade":grade, "quality":stars, "source_label":label, "quote":line}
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


def persist(db, version, unit, fact, subject, cell):
    citation = {**fact["citation"]}
    citation["locator"] = {**citation["locator"], "independentTextCheck":{
        "method":RECIPE, "originalSha256":version["sha256"], "printedHeader":cell["quote"]}}
    citation.pop("evidenceSha256",None)
    citation["evidenceSha256"] = digest(citation)
    identifier = stable_id(version["id"],RECIPE,fact["id"])
    prior = db.execute("SELECT id FROM facts WHERE id=%s",(identifier,)).fetchone()
    if not prior:
        saved = db.execute("""INSERT INTO facts(id,version_id,page_id,unit_id,subject_key,subject_kind,
            subject_name,field,value,citation,fact_sha256,evidence_sha256,uncertain,ready,recipe)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,false,true,%s) RETURNING *""",
            (identifier,version["id"],fact["page_id"],unit,fact["subject_key"],fact["subject_kind"],
             fact["subject_name"],fact["field"],Jsonb(fact["value"]),Jsonb(citation),fact["fact_sha256"],
             citation["evidenceSha256"],RECIPE)).fetchone()
        observation = fact_revisions.observation_id(db,str(version["source_id"]),subject,RECIPE+":"+fact["field"])
        fact_revisions.materialize(db,saved,subject_id=subject,observation=observation,visibility="MEMBERS")


def verify(path, version, observations):
    cells,headings,areas = table_cells(path)
    counts = Counter()
    read = []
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
                elif subject_entity["kind"]=="problem" and fact["field"] in {"parent","name","source_label","grade","quality"}:
                    rock = entities[subject_entity["parent_key"]]["label"]
                    number = label
                    cell = cells.get((n,rock,number),{})
                    matched = cell.get("quote")==fact["citation"]["sourceText"]
                    if fact["field"]=="parent":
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
                # A single named AREA heading locates the rocks of this guide coarsely.
                # The source does not give any of them the parking coordinates.
                if (subject_entity["kind"]=="boulder" and fact["field"]=="source_label" and area
                        and areas==[(area["citation"]["pageNumber"],area["name"])]):
                    citation={**area["citation"],"locator":{**area["citation"]["locator"],
                              "rockHeadingEvidence":fact["citation"]["evidenceSha256"]}}
                    where={**fact,"id":stable_id(subject,RECIPE,"guide-area"),"field":"location_description",
                           "value":area["name"],"citation":citation,"page_id":area["page_id"]}
                    persist(db,version,unit,where,subject,{"quote":area["citation"]["sourceText"]})
    # Run the native gate, then its real system decision function. No fixture
    # decisions, account IDs or seals are inserted by the reader.
    with connect() as db:
        mode = operation_modes.current(db)
        settings = db.execute("SELECT actor_id IS NOT NULL AS attributed FROM sources WHERE id=%s",
                              (version["source_id"],)).fetchone()
        if mode != "automatic":
            raise ValueError("isolated processing mode differs from the frozen automatic policy")
        candidates = auto_publish.clean_facts(db,str(version["id"]),limit=1000)
        granted = []
        for offset in range(0,len(candidates),place_positions.BATCH):
            chunk = candidates[offset:offset+place_positions.BATCH]
            request = place_positions.deliver(db,version,chunk,auto_publish.reason(db),request_assembly=False)
            if request:
                granted.append(str(request))
        requests = db.execute("SELECT count(*) AS n FROM decision_requests WHERE source_id=%s AND state='committed'",
                              (version["source_id"],)).fetchone()["n"]
        human = db.execute("""SELECT count(*) AS n FROM decisions d JOIN facts f ON f.id=d.fact_id
            WHERE f.version_id=%s AND d.note NOT LIKE 'Automatic:%%'""",(version["id"],)).fetchone()["n"]
    audit = {"fieldChecks":dict(counts), "autoEligible":len(candidates),"operationMode":mode,
             "recordedUploader":settings["attributed"], "previousHumanDecisions":human,
             "nativeSystemRequests":granted,"committedRequests":requests}
    if candidates and not granted:
        audit["hold"] = "native automatic approval produced no committed requests"
    return read,audit
