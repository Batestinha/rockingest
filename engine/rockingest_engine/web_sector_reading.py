"""Read a published sector list and its gallery legends with their separate numbering."""
import re
import unicodedata
from collections import defaultdict
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from . import semantics


NUMBERED = re.compile(r"^(\d{1,3}(?:[.][0-9a-z]+)*)[ \t]+(.+)$", re.I)
GRADE = re.compile(r"(?:[IVX]+[+-]?|[1-9][abcABC]?[+-]?(?:[/,;(+ ].*)?|Proj[.]?|\?)$")
ROLE = re.compile(r"\b(?:boulders?|blocos?|setor(?:es)?|sector(?:es|s)?|cliffs?|fal[eé]sias?)\b", re.I)
CATALOGUE_FIELDS = {"#": "viaNr", "Sub Sector": "sector2", "Route Name": "route", "Grade": "grade",
                    "Quality": "qualidade", "Style": "typeSportTradAdventureMultipitch", "Type": "singleMultipitch",
                    "Rock Type": "tipoDeRocha", "Opened by": "openedBy", "Date": "opened",
                    "Bolt Conditions": "boltConditions", "Rebolted": "rebolted"}


def normalized(value):
    plain = unicodedata.normalize("NFKD", value.casefold())
    return " ".join(re.findall(r"[a-z0-9]+", "".join(c for c in plain if not unicodedata.combining(c))))


def place_name(value):
    return normalized(ROLE.sub(" ", value))


def published_restrictions(doc, record):
    """Keep the publisher's complete, scoped restrictions from the printed sector page."""
    headings = {"pt": ("Restrições", "Outros comentários"), "en": ("Restrictions", "Other comments")}
    labels = headings.get(doc["language"])
    if not labels:
        return None
    start, end = labels
    matches = []
    for key, value in record.items():
        if not isinstance(value, str):
            continue
        lines = [line.strip() for line in value.splitlines() if line.strip()]
        if lines.count(start) != 1 or lines.count(end) != 1:
            continue
        section = lines[lines.index(start)+1:lines.index(end)]
        text = " ".join(" ".join(section).split())
        if not text:
            continue
        blocks = [b for b in doc["blocks"] if b["kind"] == "text" and
                  f"{start} {text} {end}" in " ".join(b["text"].split())]
        if len(blocks) == 1:
            matches.append({"text": text, "field": key, "citation": cited(blocks[0], doc)})
    return matches[0] if len(matches) == 1 else None


def described_rocks(blocks):
    """Find lettered place descriptions that explicitly introduce one physical rock."""
    upper = r"[A-ZÀ-ÖØ-Þ0-9]+"
    sections = re.compile(r"(?:^|\s)[A-Z]\s*/\s*(" + upper + r"(?:\s+" + upper + r")*)(?=\s+[A-ZÀ-ÖØ-Þ][a-zà-ÿ])")
    result = {}
    for block in blocks:
        if block["kind"] != "text":
            continue
        text = block["text"]
        markers = list(sections.finditer(text))
        for i, marker in enumerate(markers):
            end = markers[i+1].start() if i+1 < len(markers) else len(text)
            body = text[marker.end():end].strip()
            rock = re.match(r"(?i)^(?:(?:um|uma)\s+(?:grande\s+)?)(bloco|parede|falésia)\b", body)
            if rock:
                result[place_name(marker[1])] = {"kind": "boulder" if rock[1].casefold() == "bloco" else "cliff",
                    "text": text[marker.start():end].strip(), "block": block["key"]}
    return result


def cited(block, document):
    return {key: block[key] for key in ("sourceUrl", "sourceSha256", "domPath", "stateSha256", "stateRow") if key in block} | {
        "block": block["key"], "language": document["language"]}


def table_fields(block):
    if "cellValues" in block:
        headings = block["headers"]
        if len(headings) != len(set(headings)) or any(not isinstance(s, str) for s in block["cellValues"]):
            raise ValueError("Inconsistent table cells")
        return dict(zip(headings, block["cellValues"], strict=True))
    pairs = BeautifulSoup(block["html"], "html.parser").find("dl")
    if pairs is None:
        raise ValueError("Captured table row lacks labelled cells")
    headings = [h.get_text(" ", strip=True) for h in pairs.find_all("dt", recursive=False)]
    values = [v.get_text(" ", strip=True) for v in pairs.find_all("dd", recursive=False)]
    if headings != block["headers"] or len(headings) != len(set(headings)):
        raise ValueError("Inconsistent table headers")
    return dict(zip(headings, values, strict=True))


def sector_identity(doc):
    """The publisher's default edition of a page with the sector route table."""
    required = {'#', 'Sub Sector', 'Route Name', 'Grade'}
    if any(block['kind']=='row' and required <= set(block['headers']) for block in doc['blocks']):
        return next((entry['url'] for entry in doc['alternates'] if entry['language']=='x-default'),doc['url'])
    return None


def published_rows(items):
    result = defaultdict(list)
    for sha, body in items:
        for record in body.get("dataItems", []):
            data = record.get("data", {})
            if "viaNr" in data and data.get("sector2") and record.get("id") == data.get("_id"):
                values = {}
                for heading, field in CATALOGUE_FIELDS.items():
                    value = data.get(field)
                    if isinstance(value, float) and value.is_integer():
                        value = int(value)
                    values[heading] = "" if value is None else str(value)
                key = (values["Sub Sector"], values["#"])
                result[key].append((values, {"sourceRowId": record["id"], "collection": record["dataCollectionId"],
                                             "sourceSectorId": data.get("sector1"), "datasetSha256": sha}))
    return result


def published_pitch_links(items, source_url):
    """Keep authored PDF hrefs from the structured route-details field."""
    from .capture import CaptureError, normalized_url, pdf_url

    result = {}
    for sha, body in items:
        for record in body.get("dataItems", []):
            data = record.get("data", {})
            value = data.get("maisInfoVias")
            if not isinstance(value, str) or not 0 < len(value) <= 16_000 or not record.get("id"):
                continue
            links = {}
            for link in BeautifulSoup(value, "html.parser").find_all("a", href=True):
                try:
                    url = normalized_url(urljoin(source_url, link["href"]))
                except (CaptureError, ValueError):
                    continue
                if pdf_url(url):
                    links[url] = link.get_text(" ", strip=True)[:240]
            if links:
                result[sha, record["id"]] = links
    return result


def caption_rows(caption):
    lines = [line.strip() for line in caption.splitlines()]
    for index, line in enumerate(lines):
        found = NUMBERED.match(line)
        if not found:
            continue
        label, body = found.groups()
        raw_cells = body.split("\t")
        occupied = [index for index, cell in enumerate(raw_cells) if cell.strip()]
        cells = [raw_cells[index].strip() for index in occupied]
        if len(cells) > 1:
            name, grade = cells[0], "\t".join(cells[1:])
            printed_grade = "\t".join(raw_cells[occupied[1]:]).strip()
        else:
            first, sep, last = body.rpartition(" ")
            has_grade = sep and GRADE.fullmatch(last)
            name, grade = (first.rstrip(" -"), last) if has_grade else (body.strip(), "")
            printed_grade = grade
        # Featured lists print the length alongside the name and the grade below.
        length = re.search(r"\s*\(\d+\s*m\)\s*$", name)
        quote = line
        if length and not grade:
            # In a featured list the date and grade occupy the following lines.
            continuation = []
            for part in lines[index+1:index+8]:
                if NUMBERED.match(part):
                    break
                if part:
                    continuation.append(part)
            if len(continuation) >= 2 and re.fullmatch(r"(?:\d{1,2}/\d{1,2}/\d{4}|[^\W\d_]+\s+\d{4}|\d{4})", continuation[0]):
                printed = " ".join(continuation[1:])
                if re.match(r"^(?:[1-9][abcа][+-]?|[IVX]+|A[0-5])(?:\s|[,;/+(]|$)", printed, re.I):
                    grade = printed
                    printed_grade = "\n".join(continuation[1:])
                    quote = "\n".join([line, *continuation])
        name = name[:length.start()].strip() if length else name.strip()
        if name:
            yield {"label": label, "name": None if semantics.placeholder(name) else name,
                   "grade": grade, "printedGrade": printed_grade, "quote": quote}


def name_variant(entry, item):
    if not entry["name"] or not item["name"] or entry["label"] != item["label"]:
        return False
    if not item["grade"] or not all(r["fields"]["Grade"].casefold() == item["grade"].casefold() for r in entry["table"]):
        return False
    def wording(raw):
        raw = re.sub(r"\s*\(pro(?:j(?:ect)?)?\.?\)\s*$", "", raw, flags=re.I)
        raw = re.sub(r"^" + re.escape(item["label"]) + r"\s+", "", raw)
        return re.sub(r"\bd[aeo]\b", "de", normalized(raw))
    table, legend = wording(entry["name"]), wording(item["name"])
    if table == legend:
        return True
    if item["grade"] == "?" and re.sub(r"\s+[ivx]+$", "", legend) == table:
        return True
    if len(table) != len(legend) or len(table) < 6:
        return False
    difference = [i for i, (a, b) in enumerate(zip(table, legend)) if a != b]
    return (len(difference) == 2 and difference[0] + 1 == difference[1]
            and table[difference[0]:difference[1]+1] == legend[difference[0]:difference[1]+1][::-1])


def read_sector(documents, overviews=()):
    entries, groups = {}, defaultdict(dict)
    duplicates=set()
    seen=set()
    unresolved=[]
    # A repeated number on one wall cannot identify a climb by itself. Keep
    # each printed row so that other numbers on the page can still be imported.
    table=[]
    for doc in documents:
        for block in doc["blocks"]:
            if block["kind"] != "row" or not {"#", "Sub Sector", "Route Name", "Grade"} <= set(block["headers"]):
                continue
            fields = table_fields(block)
            place, label = fields["Sub Sector"], fields["#"]
            identity=(normalized(place),label)
            key=(*identity,doc["language"])
            if key in seen:
                duplicates.add(identity)
            seen.add(key)
            table.append((doc,block,fields))
    for doc,block,fields in table:
        place, label = fields["Sub Sector"], fields["#"]
        if not place or not label:
            unresolved.append({"code":"unscoped_source_row","fields":fields,"citation":cited(block,doc)})
            continue
        key = (normalized(place), label)
        name = fields["Route Name"]
        source_rows = doc.get("datasetRows", {}).get((place, label), [])
        matched = [origin for values, origin in source_rows if all(
            fields[h] == values[h].strip() for h in CATALOGUE_FIELDS)]
        repeated=key in duplicates
        if repeated:
            evidence=matched[0]["sourceRowId"] if len(matched)==1 else (doc["language"],block["key"])
            key=(*key,evidence)
        entry = entries.setdefault(key, {"place": place, "label": label,
                "name": None if not name or semantics.placeholder(name) else name,
                "table": [], "legends": [], "overview": []})
        reading = {"fields": fields, "citation": cited(block, doc)}
        if len(matched) == 1:
            reading["publisherRecord"] = matched[0]
        entry["table"].append(reading)
        if repeated:
            entry["identityHold"]="repeated_number_within_subsector"
        else:
            groups[key[0]][label] = entry

    missing = {}
    for doc in documents:
        for block in doc["blocks"]:
            g = block.get("galleryItem")
            if not g:
                continue
            title = " " + normalized(g["title"]) + " "
            places = [key for key in groups if " " + key + " " in title]
            if not places:
                # The publisher also abbreviates place names by dropping a Portuguese
                # preposition. Use this hint only when it identifies a single place.
                def words(s):
                    return " " + " ".join(w for w in s.split() if w not in {"de", "da", "do", "das", "dos"}) + " "
                possible = [k for k in groups if words(k).strip() and words(k) in words(title)]
                if len(possible) == 1:
                    places = possible
            # A legend may span multiple subsectors. Only a unique source name can
            # bind its numbered line in that case. Never assign by number alone.
            for item in caption_rows(g["caption"]):
                evidence = {"slot": g["index"] + 1, "slug": g["slug"], **item, "citation": cited(block, doc)}
                if any(number==item["label"] and (not places or place in places) for place,number in duplicates):
                    unresolved.append({**evidence,"code":"repeated_number_within_subsector"})
                    continue
                allowed = [entry for entry in entries.values() if not entry.get("identityHold") and
                           (not places or normalized(entry["place"]) in places)]
                by_name = [e for e in allowed if item["name"] and e["name"] and
                           normalized(e["name"]) == normalized(item["name"])]
                if len(by_name) == 1:
                    by_name[0]["legends"].append(evidence)
                    continue
                variants = [e for e in allowed if name_variant(e, item)] if places else []
                if len(variants) == 1:
                    variants[0]["legends"].append({**evidence, "binding": "number, place, grade and spelling variant"})
                    continue
                exact = groups[places[0]].get(item["label"]) if len(places) == 1 else None
                if exact and exact["name"] is None and item["name"] is None:
                    exact["legends"].append(evidence)
                elif len(places) == 1 and not exact and not by_name:
                    k = (places[0], item["label"], item["name"], item["grade"])
                    entry = missing.setdefault(k, {"place": next(iter(groups[places[0]].values()))["place"],
                            "label": item["label"], "name": item["name"], "grade": item["grade"], "legends": []})
                    entry["legends"].append(evidence)
                else:
                    unresolved.append(evidence)

    for doc in overviews:
        for block in doc["blocks"]:
            if block["kind"] != "row" or not {"#", "Grade", "Opened by"} <= set(block["headers"]):
                continue
            fields = table_fields(block)
            name_field=next((key for key in ("Name","Route Name") if key in fields),None)
            if not name_field or "Sub Sector" in fields:
                continue
            heading = place_name(block["headings"][-1]) if block["headings"] else ""
            matches = []
            for key, group in groups.items():
                if heading != place_name(next(iter(group.values()))["place"]):
                    continue
                entry = group.get(fields["#"])
                if entry is None:
                    continue
                own = next((r["fields"] for r in entry["table"] if r["citation"]["language"] == doc["language"]), None)
                if own and all(semantics.identity(own[a]) == semantics.identity(fields[b]) for a, b in (
                        ("Route Name", name_field), ("Grade", "Grade"), ("Opened by", "Opened by"))):
                    matches.append(entry)
            if len(matches) == 1:
                matches[0]["overview"].append({"fields": fields, "heading": block["headings"][-1],
                                                "citation": cited(block, doc)})
    return {"tableClimbs": list(entries.values()), "legendOnlyReadings": list(missing.values()),
            "unresolvedLegends": unresolved}
