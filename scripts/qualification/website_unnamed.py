"""Answer a single missing-name question from explicit publisher placeholders on a mapped rock."""
import json
import re
from collections import defaultdict
from xml.etree import ElementTree
from zipfile import ZipFile

from bs4 import BeautifulSoup

from rockingest_engine import climb_assessment
from rockingest_engine.db import connect
from rockingest_engine.web_sector_reading import caption_rows, normalized
from read_website_photos import body


def raw_rows(archive, doc):
    tables = defaultdict(list)
    page = BeautifulSoup(body(archive, doc["originalSha256"]), "html.parser")
    for table in page.select("table"):
        rows = table.select("tr")
        if not rows:
            continue
        headers = [c.get_text(" ", strip=True) for c in rows[0].select("th,td")]
        if not {"#", "Sub Sector", "Route Name", "Grade"} <= set(headers) or len(set(headers)) != len(headers):
            continue
        for tr in rows[1:]:
            cells = [c.get_text(" ", strip=True) for c in tr.select("td")]
            if len(cells) == len(headers):
                row = dict(zip(headers, cells))
                tables[(row["Sub Sector"], row["#"])].append((row["Route Name"], row["Grade"]))
    return tables


def name_evidence(archive, docs, entries, faces, plates, bundle, *, boulders=()):
    if not bundle or not (faces or boulders):
        return {}
    pages = {d["language"]: d for _, d in docs}
    if set(pages) != {"pt", "en"}:
        return {}
    # The independent check reads the original English HTML without the table reader
    # or its inventory. A paginated row absent from this HTML cannot use this proof.
    english = raw_rows(archive, pages["en"])
    with ZipFile(bundle) as z:
        meta = json.loads(z.read("manifest.json"))
        raw = body(z, meta["sha256"])
    descriptions = defaultdict(list)
    for mark in ElementTree.fromstring(raw).findall(".//{*}Placemark"):
        title = mark.findtext("{*}name", "")
        content = BeautifulSoup(mark.findtext("{*}description", ""), "html.parser")
        for br in content.find_all("br"):
            br.replace_with("\n")
        descriptions[title].append(content.get_text())
    result = {}
    for entry in entries:
        place, label = entry["place"], entry["label"]
        if entry["name"] or place not in faces or not re.fullmatch(r"\d+", label):
            continue
        face = faces[place]
        values = {(r["fields"]["Route Name"], r["fields"]["Grade"]) for r in entry["table"]}
        if len(values) != 1:
            continue
        name, grade = values.pop()
        # Paginated rows may only appear in the captured dataset. In that case
        # require the publisher's explicit statement of name absence as well.
        missing_names = re.search(r"\bnomes originais(?: das vias)? não foram (?:registrados|registados)\b",face["text"],re.I)
        row_sources = {(r["citation"]["language"],r["publisherRecord"]["sourceRowId"]) for r in entry["table"]}
        dataset = ({lang for lang,_ in row_sources}==set(pages) and len({key for _,key in row_sources})==1)
        original = english[(place,label)]
        if name!="?" or (original!=[(name,grade)] and (original or not (missing_names and dataset))):
            continue
        refs = entry["legends"]
        if ({r["citation"]["language"] for r in refs} != set(pages) or
                any(r["name"] or r["slot"] != face["slot"] or r["label"] != label for r in refs)):
            continue
        pattern = re.compile(r"^\s*" + re.escape(label) + r"\s+\?\s+" + re.escape(grade) + r"\s*$")
        marker = face["markerName"]
        if len(descriptions[marker]) != 1 or not any(pattern.fullmatch(line) for line in descriptions[marker][0].splitlines()):
            continue
        plate = plates[face["slot"]]
        if (face["mapSha256"] != meta["sha256"] or
                not any(pattern.fullmatch(line) for line in plate["gallery"]["caption"].splitlines())):
            continue
        # A separately named feature on another plate of the same rock can resolve an
        # apparent placeholder. Competing numbers or named labels stay open.
        other = [r for _, d in docs for b in d["blocks"] if (g := b.get("galleryItem")) and
                 normalized(place) in normalized(g["title"]) for r in caption_rows(g["caption"])
                 if r["label"] == label and r["name"]]
        if other:
            continue
        result[(place, label)] = dict(place=place, label=label, grade=grade, pt=pages["pt"]["originalSha256"],
            en=pages["en"]["originalSha256"], photo=face["originalSha256"], map=face["mapSha256"],
            sourceRowId=entry["table"][0]["publisherRecord"]["sourceRowId"])
        if missing_names:
            result[(place,label)]["publisherNameStatement"] = missing_names[0]
    for rock in boulders:
        place = rock["subsection"]
        rows = [e for e in entries if e["place"]==place and e["label"] in rock["routes"]]
        marker_names = [name for name in descriptions if normalized(name) in
                        {normalized(place),normalized("Boulder "+place),normalized("Bloco "+place)}]
        if len(marker_names)!=1 or len(descriptions[marker_names[0]])!=1 or len(rows)!=len(rock["routes"]):
            continue
        marker, = marker_names
        map_lines = descriptions[marker][0].splitlines()
        plate = plates[rock["slot"]]
        caption = list(caption_rows(plate["gallery"]["caption"]))
        for row in rows:
            label = row["label"]
            original = english[(place,label)]
            same_row = {v["publisherRecord"]["sourceRowId"] for v in row["table"]}
            if (row["name"] or not re.fullmatch(r"\d+",label) or len(same_row)!=1 or
                    {v["citation"]["language"] for v in row["table"]}!=set(pages) or
                    any(v["fields"]["Route Name"]!="?" or v["fields"]["Grade"]!="?" for v in row["table"]) or
                    (original and original!=[("?","?")])):
                continue
            numbered_map_row = re.compile(r"^\s*"+re.escape(label)+r"\s+\?\s+\?\s*$")
            numbered_rows = [line for line in map_lines if re.match(r"^\s*"+re.escape(label)+r"\s+",line)]
            if (len(numbered_rows)!=1 or not numbered_map_row.fullmatch(numbered_rows[0]) or
                    [(v["name"],v["grade"]) for v in caption if v["label"]==label]!=[(None,"?")]):
                continue
            result[place,label] = dict(place=place,boulder=rock["name"],label=label,grade="?",
                                       pt=pages["pt"]["originalSha256"],en=pages["en"]["originalSha256"],
                                       photo=rock["originalSha256"],map=meta["sha256"],marker=marker,
                                       sourceRowId=same_row.pop())
    return result


def check_names(version, candidates, readings, tried):
    by_id = {c["id"]:proof for c in candidates if (proof:=readings.get(c["subjectId"])) and
             "name" in c["missing"] and ("boulder" in proof or c["missing"]==["name"])}
    if not by_id:
        return False
    with connect() as db:
        tasks = db.execute("""SELECT * FROM units WHERE version_id=%s AND receipt IS NULL
            AND kind IN ('climb_assess','climb_verify_absence') AND input->'elements'='["name"]'::jsonb
            AND input->'climb'->>'id'=ANY(%s) ORDER BY ordinal""", (version, list(by_id))).fetchall()
        done = False
        for unit in tasks:
            key, data = str(unit["id"]), unit["input"]
            if key in tried or not data.get("sourceCaptureClosed"):
                continue
            climb = data["climb"]
            proof = by_id[climb["id"]]
            if "pitch" in proof:
                if climb.get("kind")!="PITCH" or not proof["routeName"] or not proof["views"]:
                    continue
                source_pages={p["sha256"] for p in data["scopeManifest"]}
                evidence={p["sha256"]:p["id"] for p in data["evidence"]}
                table_languages={r["language"] for r in proof["tableCitations"]}
                if len(table_languages)<2 or not evidence or not source_pages<=set(proof["originals"]) or not evidence.keys()<=source_pages:
                    continue
                secondary=unit["kind"]=="climb_verify_absence"
                basis="numbered photo legend and the station-to-station drawing" if secondary else "bilingual route table and its pitch-grade cell"
                reason=f"The {basis} identifies pitch {proof['pitch']} of {proof['routeName']} by position and grade {proof['grade']}, without a separate pitch name."
                answer={"method":"numbered-stations" if secondary else "publisher-pitch-list","sourceEvidence":proof,
                        "assessments":[{"element":"name","status":"ABSENT","reason":reason,"pageIds":list(dict.fromkeys(evidence.values()))}]}
                climb_assessment.commit(db,unit,answer,dispatch=False)
                tried[key]={"climbId":climb["id"],"check":unit["kind"],"sourceEvidence":proof}
                done=True
                continue
            rock = proof.get("boulder",proof["place"])
            kind = "BOULDER" if "boulder" in proof else "CLIFF"
            context = [v for v in climb.get("context", []) if v["kind"]==kind and v["name"]==rock]
            originals = {proof["pt"], proof["en"], proof["photo"]}
            scope = {p["sha256"] for p in data["scopeManifest"]}
            evidence = {p["sha256"]:p["id"] for p in data["evidence"]}
            if len(context) != 1 or scope != originals or not evidence or not evidence.keys() <= originals:
                continue
            secondary = unit["kind"] == "climb_verify_absence"
            if kind=="BOULDER" and (climb.get("kind")!="PROBLEM" or climb.get("printedLabel")!=proof["label"]):
                continue
            basis = ("The publisher's explicit name statement and the independently captured map marker"
                     if secondary and proof.get("publisherNameStatement") else
                     "The English original table and the independently captured map marker" if secondary else
                     "The Portuguese source table, its catalogue row and the numbered photo legend")
            if kind=="BOULDER":
                basis = ("The numbered photo caption and independently captured map roster" if secondary
                         else "The publisher's bilingual catalogue rows")
            reason = f"{basis} identify {rock} route {proof['label']} with a question mark in the name column."
            answer = {"method": ("numbered-caption-and-kml" if kind=="BOULDER" else "original-html-and-kml")
                      if secondary else "publisher-row-and-gallery",
                      "sourceEvidence": proof, "assessments": [{"element":"name", "status":"ABSENT",
                      "reason":reason, "pageIds":list(dict.fromkeys(evidence.values()))}]}
            climb_assessment.commit(db, unit, answer, dispatch=False)
            tried[key] = {"climbId":climb["id"], "check":unit["kind"], "sourceEvidence":proof}
            done = True
        return done
