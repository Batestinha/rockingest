"""Answer a single missing-name question from explicit publisher placeholders on a mapped rock."""
import json
import re
from collections import defaultdict
from xml.etree import ElementTree
from zipfile import ZipFile

from bs4 import BeautifulSoup

from rockingest_engine import climb_assessment
from rockingest_engine.db import connect
from rockingest_engine.web_sector_reading import caption_rows, described_rocks, normalized, place_name, table_fields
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


def roster_name_omission(entry, pages, plates, english, descriptions, rock, map_sha):
    """Read the name column independently of the grade on this exact numbered entry."""
    place, label = entry["place"], entry["label"]
    if entry.get("name") or not re.fullmatch(r"\d+(?:\.\d+)*", label):
        return None
    aliases = {normalized(place), normalized("Boulder "+place), normalized("Bloco "+place)}
    markers = [key for key in descriptions if normalized(key) in aliases]
    if len(markers) != 1 or len(descriptions[markers[0]]) != 1:
        return None
    numeral = re.compile(r"^\s*"+re.escape(label)+r"\s+")
    row_text = re.compile(numeral.pattern+r"\?\s+(.+?)\s*$")
    map_rows = [line for line in descriptions[markers[0]][0].splitlines() if numeral.match(line)]
    if len(map_rows) != 1 or not (value := row_text.fullmatch(map_rows[0])):
        return None
    grade = value[1]
    placements = defaultdict(set)
    photos = set()
    for ref in entry["legends"]:
        slot = ref["slot"]
        plate = plates.get(slot)
        if not plate or ref.get("name") or ref["label"] != label or ref["slug"] != plate["gallery"]["slug"]:
            return None
        rows = [line for line in plate["gallery"]["caption"].splitlines() if numeral.match(line)]
        if (len(rows)!=1 or not (match:=row_text.fullmatch(rows[0])) or match[1]!=grade or
                not (citation:=row_text.fullmatch(ref["quote"])) or citation[1]!=grade):
            return None
        placements[slot].add(ref["citation"]["language"])
        photos.add(plate["reading"]["originalSha256"])
    if not photos or any(langs != set(pages) for langs in placements.values()):
        return None
    table = entry.get("table", [])
    identifiers = {r["publisherRecord"]["sourceRowId"] for r in table}
    if table:
        if (len(identifiers) != 1 or {r["citation"]["language"] for r in table} != set(pages)
                or any((r["fields"]["Route Name"],r["fields"]["Grade"]) != ("?",grade) for r in table)):
            return None
    elif len(photos) < 2:
        return None
    if english and english != [("?",grade)]:
        return None
    # A name column belongs to the publisher's entry even if the physical
    # rock has not yet been established. Keep those claims independent.
    return dict(place=place,catalogueRoster=True,**({"boulder":rock} if rock else {}),label=label,grade=grade,pt=pages["pt"]["originalSha256"],
                en=pages["en"]["originalSha256"],photos=sorted(photos),photo=sorted(photos)[0],
                map=map_sha,marker=markers[0],sourceRowId=next(iter(identifiers),None))


def overview_name_pages(entry, grade, documents):
    """Bind each separately captured overview row to the numbered entry and its literal name cell."""
    refs=entry.get("overview",[])
    result=set()
    for ref in refs:
        cite=ref["citation"]
        doc=documents.get(cite["sourceUrl"])
        if not doc or doc["originalSha256"]!=cite["sourceSha256"]:
            return None
        rows=[b for b in doc["blocks"] if b["kind"]=="row" and b.get("headings") and
              place_name(b["headings"][-1])==place_name(entry["place"]) and
              {"#","Grade"}.issubset(b["headers"]) and table_fields(b).get("#")==entry["label"]]
        if len(rows)!=1 or rows[0]["key"]!=cite["block"]:
            return None
        fields=table_fields(rows[0])
        if fields!=ref["fields"] or fields.get("Name",fields.get("Route Name"))!="?" or fields["Grade"]!=grade:
            return None
        result.add(doc["originalSha256"])
    return sorted(result)


def name_evidence(archive, docs, entries, faces, plates, bundle, *, boulders=(),overviews=(),point_rosters=None):
    if not bundle:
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
    for ordinal,mark in enumerate(ElementTree.fromstring(raw).findall(".//{*}Placemark"),1):
        title = mark.findtext("{*}name", "")
        content = BeautifulSoup(mark.findtext("{*}description", ""), "html.parser")
        for br in content.find_all("br"):
            br.replace_with("\n")
        text = content.get_text()
        descriptions[title].append(text)
        if point_rosters is not None and title.strip() and mark.find("{*}Point/{*}coordinates") is not None:
            point_rosters.append({"markerName":title.strip(),"ordinal":ordinal,"mapSha256":meta["sha256"],"description":text})
    result = {}
    for entry in entries:
        place, label = entry["place"], entry["label"]
        if entry["name"] or not entry.get("table") or place not in faces or not re.fullmatch(r"\d+", label):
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
        marker = face.get("markerName")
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
    parents = {(rock["subsection"],label):rock["name"] for rock in boulders for label in rock["routes"]}
    described = described_rocks(pages["pt"]["blocks"])
    overview_docs={d["url"]:d for _,d in overviews}
    for entry in entries:
        place, label = entry["place"], entry["label"]
        parent = parents.get((place,label))
        if not parent and described.get(place_name(place),{}).get("kind")!="boulder":
            continue
        if any(r["label"]==label and r["name"] for _,doc in docs for block in doc["blocks"]
               if (g:=block.get("galleryItem")) and normalized(place) in normalized(g["title"])
               for r in caption_rows(g["caption"])):
            continue
        if proof := roster_name_omission(entry,pages,plates,english[place,label],descriptions,parent,meta["sha256"]):
            overview=overview_name_pages(entry,proof["grade"],overview_docs)
            if overview is None:
                continue
            if overview:
                proof["overviewOriginals"]=overview
            result[place,label] = proof
    return result


def pitch_name_evidence(proof, scope_manifest, supplied):
    scope = {page['id']:page for page in scope_manifest}
    if (len({citation['language'] for citation in proof['tableCitations']})<2 or not supplied or
            any(page['sha256'] not in proof['originals'] for page in scope.values()) or
            any(page['id'] not in scope or scope[page['id']]['sha256']!=page['sha256'] for page in supplied)):
        return []
    pdf_pages = proof.get('linkedNumberedPages', [])
    for source in pdf_pages:
        page = scope.get(source['id'],{})
        if (page.get('sha256'),page.get('textSha256'))!=(source['sha256'],source['textSha256']):
            return []
    pdf_ids = {source['id'] for source in pdf_pages}
    pdf_digests = {source['sha256'] for source in pdf_pages}
    if any(page['sha256'] in pdf_digests and page['id'] not in pdf_ids for page in scope.values()):
        return []
    return list(dict.fromkeys(page['id'] for page in supplied))


def check_names(version, candidates, readings, tried):
    by_id = {c["id"]:proof for c in candidates if (proof:=readings.get(c["subjectId"])) and
             "name" in c["missing"] and (proof.get("catalogueRoster") or "boulder" in proof or c["missing"]==["name"])}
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
                page_ids = pitch_name_evidence(proof,data['scopeManifest'],data['evidence'])
                if not page_ids:
                    continue
                secondary=unit["kind"]=="climb_verify_absence"
                basis="numbered photo legend and the station-to-station drawing" if secondary else "bilingual route table and its pitch-grade cell"
                if proof.get('linkedNumberedPages'):
                    basis += ", with the separately numbered publisher PDF paragraph"
                reason=f"The {basis} identifies pitch {proof['pitch']} of {proof['routeName']} by position and grade {proof['grade']}, without a separate pitch name."
                answer={"method":"numbered-stations" if secondary else "publisher-pitch-list","sourceEvidence":proof,
                        "assessments":[{"element":"name","status":"ABSENT","reason":reason,"pageIds":page_ids}]}
                climb_assessment.commit(db,unit,answer,dispatch=False)
                tried[key]={"climbId":climb["id"],"check":unit["kind"],"sourceEvidence":proof}
                done=True
                continue
            rock = proof.get("boulder",proof["place"])
            kind = "BOULDER" if "boulder" in proof or proof.get("catalogueRoster") else "CLIFF"
            context = [v for v in climb.get("context", []) if v["kind"]==kind and v["name"]==rock]
            photos = set(proof.get("photos",[proof["photo"]]))
            originals = {proof["pt"], proof["en"]} | photos | set(proof.get("overviewOriginals",()))
            scope = {p["sha256"] for p in data["scopeManifest"]}
            evidence = {p["sha256"]:p["id"] for p in data["evidence"]}
            identity=(len(context)==1 or (proof.get("catalogueRoster") and "boulder" not in proof and
                       not climb.get("context") and proof.get("sourceRowId")))
            if (not identity or not {proof["pt"],proof["en"]} <= scope or not scope & photos
                    or not scope <= originals or not evidence or not evidence.keys() <= scope):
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
                         else "The publisher's bilingual catalogue rows" if proof.get("sourceRowId")
                         else "The bilingual gallery captions on distinct original photographs")
            reason = f"{basis} identify the {rock} entry numbered {proof['label']} with a question mark in the name column."
            answer = {"method": ("numbered-caption-and-kml" if kind=="BOULDER" else "original-html-and-kml")
                      if secondary else "publisher-row-and-gallery",
                      "sourceEvidence": proof, "assessments": [{"element":"name", "status":"ABSENT",
                      "reason":reason, "pageIds":list(dict.fromkeys(evidence.values()))}]}
            climb_assessment.commit(db, unit, answer, dispatch=False)
            tried[key] = {"climbId":climb["id"], "check":unit["kind"], "sourceEvidence":proof}
            done = True
        return done
