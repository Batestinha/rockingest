"""Read numbered entries and their evidence from a two-column bouldering guide.

This reader consumes the captured source. It knows no source identities, expected
counts or answer keys. Native semantics validates the cited graph page by page.
"""
import re
import unicodedata

from rockingest_engine import semantics

PRIMES = str.maketrans({"’": "'", "‘": "'", "′": "'"})
HEADING = re.compile(r"^Boulder\s+([A-Z]+['’′]?)(?:\s+[-–—]\s+(.+))?$")
UNSUPPORTED_HEADING = re.compile(r"(?:Boulder\s+[0-9]{1,8}[A-Z]?|(?:North|South|East|West)\s+(?:face|wall)):?", re.I)
ENTRY = re.compile(r"^(\d+['’′]?)\.\s+(.+)$")
GRADE = r"(?:[1-9][abc]?[+−-]?|[IVX]+[+-]?)"
GRADE_CELL = re.compile(rf"^(?:{GRADE}|\?+|Proj\.?)$", re.I)
UNPANELLED_ROUTE = "unrecognized_pdf_route_panel"
EXPLICIT_ROUTE_GRADE = re.compile(r"\s+[-–—]\s+((?:[1-9][abc]|V(?:B|[0-9]{1,2}))[+−-]?)(?:\s*\*+)?$", re.I)
FOOTER = re.compile(r"^DRAFT\s*/\s*NOT FOR DISTRIBUTION.*$")
VARIANT = re.compile(rf"\b((?:Stand|Sit|Low|Crouch) start[^.!?]*?)\s+is\s+({GRADE})\s+and is called\s+([^.!?]+)", re.I)
SHARED = re.compile(r"""\b(?:same\s+(?P<first>start|exit|finish)\s+as|(?P<last>start|exit|finish)\s+(?:the\s+)?same\s+as)
                    \s+(?:[“"«](?P<name>[^”"»]+)[”"»]|(?P<number>\d+[’'′]?)(?!\w))""",re.I|re.X)
OPTIONAL_EXIT=re.compile(r"\bdrop[ -]?off\s+or\s+(?:exit|finish)\s+(?:to\s+)?(?:the\s+)?top(?:\s+(left|right))?\b",re.I)


def lines(text):
    return [s.strip() for s in text.splitlines() if s.strip() and not FOOTER.match(s.strip())]


def unpanelled_route(line):
    entry = ENTRY.fullmatch(line) if len(line) <= 512 else None
    if (entry and len(entry[1]) <= 12 and (grade := EXPLICIT_ROUTE_GRADE.search(entry[2]))
            and entry[2][:grade.start()].strip()):
        return {"code": UNPANELLED_ROUTE, "number": entry[1], "grade": grade[1], "quote": line[:200],
                "missingReaderCapability": "numbered_route_panel_context"}
    return None


def read_panels(content):
    """Split off unsupported blocks before parsing entries under a known Boulder heading."""
    recognized = []
    panel_slots = []
    slot = 0
    in_panel = False
    hold = None
    for index, line in enumerate(content):
        if HEADING.fullmatch(line):
            slot += 1
            panel_slots.append(slot)
            in_panel = True
        elif UNSUPPORTED_HEADING.fullmatch(line) and index + 1 < len(content):
            # A physical heading and an adjacent graded row distinguish a new block from route prose.
            if example := unpanelled_route(content[index + 1]):
                slot += 1
                in_panel = False
                if hold is None:
                    hold = {**example, "heading": line[:200]}
        if in_panel:
            recognized.append(line)
        elif hold is None:
            hold = unpanelled_route(line)
    return _panel_entries(recognized), hold, panel_slots


def placeholder_description(text):
    word=text.strip().casefold()
    return bool(re.fullmatch(r"[asdfghjkl]{8,32}",word) and len(set(word))<=4)


def shared_sections(problems):
    def key(value):
        return unicodedata.normalize("NFC",value or "").casefold().translate(PRIMES).strip()
    for entry in problems:
        sections=[]
        for m in SHARED.finditer(entry["description"] or ""):
            label=m["number"]; target=m["name"] if label is None else label
            matches=[e for e in problems if e["rock"]==entry["rock"] and e is not entry
                     and key(e["name"] if label is None else e["number"])==key(target)]
            sections.append(dict(part="start" if (m["first"] or m["last"]).lower()=="start" else "finish",
                                 quote=m[0],printedTarget=target,target=matches[0]["number"] if len(matches)==1 else None))
        entry["sharedSections"]=sections
        optional=OPTIONAL_EXIT.search(entry["description"] or "")
        entry["optionalFinish"]={"quote":optional[0],"side":(optional[1] or "").lower()} if optional else None


def entries(text):
    return read_panels(lines(text))[0]


def _panel_entries(content):
    panels = []
    for line in content:
        header = HEADING.fullmatch(line)
        if header:
            panels.append({"rock": header[1].translate(PRIMES), "printedRock": header[1], "rockName": header[2],
                           "heading": line, "entries": []})
            continue
        match = ENTRY.fullmatch(line)
        if not match:
            if panels[-1]["entries"]:
                panels[-1]["entries"][-1]["body"].append(line)
            else:
                raise ValueError(f"unexpected text below {panels[-1]['heading']}: {line}")
            continue
        body = match[2]
        stars = re.search(r"\s*(\*+)\s*$", body)
        if stars:
            body = body[:stars.start()].strip()
        cells = re.split(r"\s+[-–—]\s+", body)
        if not GRADE_CELL.fullmatch(cells[-1]):
            raise ValueError(f"unrecognized numbered entry: {line}")
        name = " - ".join(cells[:-1])
        panels[-1]["entries"].append({"number": match[1].translate(PRIMES), "printedNumber": match[1], "header": line,
            "name": name if name and not semantics.placeholder(name) else None,
            "grade": cells[-1] if not semantics.placeholder_grade(cells[-1]) else None,
            "quality": stars[1] if stars else None, "body": []})
    for panel in panels:
        if not panel["entries"]:
            raise ValueError(f"no entries under {panel['heading']}")
        for entry in panel["entries"]:
            body = " ".join(entry.pop("body"))
            entry["description"] = body or None
            if placeholder_description(body):
                entry["placeholderDescription"]=body
                entry["description"]=None
            entry["variants"] = [{"start": m[1], "grade": m[2], "name": m[3].strip(), "quote":m[0]}
                                 for m in VARIANT.finditer(body)]
    return panels


def attribute(field, value, page_number, quote):
    return {"field": field, "sourceField": "", "value": value, "pageNumber": page_number,
            "quote": quote, "region": None, "uncertain": False, "note": ""}


def entity(ref, kind, label, name, parent, number, quote):
    return {"ref": ref, "kind": kind, "name": name or "", "label": label, "parentRef": parent,
            "citation": {"pageNumber": number, "quote": quote, "region": None}, "facts": []}


def structure(page, panels, area, sector):
    members = {area["ref"]: area, sector["ref"]: sector}
    for panel in panels:
        rock = "rock:" + panel["rock"]
        members.setdefault(rock, entity(rock, "boulder", panel["printedRock"], panel["rockName"],
                                        sector["ref"], page, panel["heading"]))
        for entry in panel["entries"]:
            key = rock + "/" + entry["number"]
            if key in members:
                raise ValueError(f"repeated printed entry in the same rock: {key}")
            problem = entity(key, "problem", entry["printedNumber"], entry["name"], rock, page, entry["header"])
            for field in ("grade", "quality", "description"):
                value = entry[field]
                if value:
                    problem["facts"].append(attribute(field, value, page, value if field == "description" else entry["header"]))
            members[key] = problem
            for v in entry["variants"]:
                ref=key+"/variant/"+v["name"]
                child=entity(ref,"problem","",v["name"],rock,page,v["quote"])
                child["facts"].append(attribute("grade",v["grade"],page,v["quote"]))
                child["facts"].append(attribute("description",v["start"],page,v["quote"]))
                members[ref]=child
    return {"entities": list(members.values())}
