"""Display suggestions within a single private snapshot."""
import re
import unicodedata
from collections import defaultdict


def normalize(value):
    parts = unicodedata.normalize("NFKD", value.casefold())
    text = "".join(ch for ch in parts if not unicodedata.combining(ch))
    return re.sub(r"[^\w+]+", " ", text).strip()


def index_key(row):
    name = normalize(row["name"])
    if not any(c.isalpha() for c in name) or name in {
        "project",
        "projecto",
        "projeto",
        "unnamed",
        "sem nome",
        "unknown",
        "nn",
    }:
        return None
    return row["kind"], name


def compare_values(a, b, normalizer):
    left = {normalizer(x) for x in a if x.strip()}
    right = {normalizer(x) for x in b if x.strip()}
    if not left or not right:
        return "missing"
    if len(left) > 1 or len(right) > 1:
        return "multiple"
    return "same" if left == right else "different"


def compare(row, other):
    sector = compare_values(row["sectors"], other["sectors"], normalize)
    rock = compare_values(row["rocks"], other["rocks"], normalize)
    grade = compare_values(
        row["grades"], other["grades"], lambda s: s.strip().casefold()
    )
    if any("?" in value for value in row["grades"] + other["grades"]):
        grade = "uncertain"
    # Matching text in two fields is still a lead. Labels, grades, normalized
    # names and numbering are neither stable identifiers nor proof of position.
    if sector in ("different", "multiple") or rock in ("different", "multiple"):
        basis = "place differs"
    elif sector == "same" and rock == "same":
        basis = "sector and rock"
    elif sector == "same":
        basis = "sector"
    else:
        basis = "name only"
    return {
        "key": other["key"],
        "basis": basis,
        "sector": sector,
        "rock": rock,
        "grade": grade,
    }


def shortlist(rows, targets, *, between_sources=False):
    index = defaultdict(list)
    for t in targets:
        key = index_key(t)
        if key:
            index[key].append(t)
    result = {}
    for row in rows:
        possible = []
        for t in index.get(index_key(row), ()):
            if between_sources and row["key"].split("/")[0] == t["key"].split("/")[0]:
                continue
            possible.append(compare(row, t))
        if possible:
            result[row["key"]] = possible
    return result
