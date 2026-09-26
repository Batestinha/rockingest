"""Source-only Baía do Mexilhoeiro route inventory from Poppler layout text.

The PDF's four route tables are reviewed independently of Rockingest output.
Two names share printed number 7 on the Endomorfismo page. Blank numbered
topo markers are intentionally excluded from route expectations.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path

SECTORS = ("Bikini", "Endomorfismo", "Porco Voador", "Preto e Branco")
END_MARKERS = (21, 25, 18, 15)
GRADE = re.compile(r"^(?:Proj\.|[IVX]+\+?|[1-9][abc]\+?(?:/(?:[1-9][abc]\+?|[abc]\+?))?)$", re.I)
STARS = re.compile(r"^[∗*]+$")


def route(line: str, sector: str, page_number: int, label: str | None = None) -> dict | None:
    pieces = [piece.strip() for piece in re.split(r"\s{2,}", line.strip()) if piece.strip()]
    if not pieces:
        return None
    if label is None:
        if not pieces[0].isdigit():
            return None
        label = pieces.pop(0)
    else:
        pieces = pieces[:]
    if not pieces:
        return None
    name = pieces.pop(0)
    if name == "CS":
        name = "?"
        sit_start = True
    else:
        sit_start = pieces[0] == "CS" if pieces else False
        if sit_start:
            pieces.pop(0)
    if GRADE.fullmatch(name):
        pieces.insert(0, name)
        name = "?"
    grade = pieces.pop(0) if pieces and GRADE.fullmatch(pieces[0]) else None
    stars = pieces.pop(0) if pieces and STARS.fullmatch(pieces[0]) else None
    first_ascent = pieces.pop() if pieces and re.search(r"\b(?:19|20)\d{2}\b", pieces[-1]) else None
    description = " ".join(pieces).strip() or None
    return {"pageNumber": page_number, "sector": sector, "label": label,
            "name": name, "grade": grade, "sitStart": sit_start, "stars": len(stars) if stars else None,
            "description": description, "firstAscent": first_ascent,
            "expo": bool(description and "EXPO!" in description),
            "sourceLine": line.strip()}


def inventory(text: str) -> list[dict]:
    pages = text.split("\f")
    if len(pages) < 5:
        raise ValueError("expected the map plus four route table pages")
    all_routes: list[dict] = []
    for index, (sector, end) in enumerate(zip(SECTORS, END_MARKERS, strict=True), start=1):
        lines = pages[index].splitlines()
        table_started = False
        for line in lines:
            if "1ª Ascensão" in line and "Descrição" in line:
                table_started = True
                continue
            if not table_started:
                continue
            match = re.match(r"^\s*(\d{1,2})\s*$", line)
            if match and int(match.group(1)) == end:
                break
            if index == 2 and re.match(r"^\s*(?:Americanóide|Portuguesóide)\s{2,}", line):
                # The printed 7 spans both name cells; a/b suffixes are not printed.
                parsed = route(line, sector, index + 1, "7")
            else:
                parsed = route(line, sector, index + 1)
            if parsed:
                all_routes.append(parsed)
            elif all_routes and index == 4 and line.strip().startswith("travessia para a direita usando buracos."):
                previous = all_routes[-1]
                previous["description"] = f"{previous['description']} {line.strip()}"
                previous["expo"] = "EXPO!" in previous["description"]
                previous["sourceLine"] += " " + line.strip()
    return all_routes


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--layout-text", required=True)
    parser.add_argument("--pdf", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    routes = inventory(Path(args.layout_text).read_text(encoding="utf-8"))
    manifest = {"schemaVersion": 1, "pdfSha256": hashlib.sha256(Path(args.pdf).read_bytes()).hexdigest(),
                "expectedRouteCount": len(routes), "routes": routes}
    Path(args.output).write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"routes": len(routes), "bySector": {sector: sum(row["sector"] == sector for row in routes)
                for sector in SECTORS}, "descriptions": sum(bool(row["description"]) for row in routes),
                "firstAscents": sum(bool(row["firstAscent"]) for row in routes),
                "expoWarnings": sum(row["expo"] for row in routes)}))


if __name__ == "__main__":
    main()
