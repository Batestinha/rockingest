"""Compare candidate sector identities with independently frozen table cells and selected photo legends."""
import argparse
import hashlib
import json
from pathlib import Path
from urllib.parse import urlsplit


def compare(reading, tables, photos, sector_url):
    path = urlsplit(sector_url).path
    pages = [p for p in tables["pages"] if urlsplit(p["url"]).path in (path, "/en" + path)]
    entries = reading["tableClimbs"]
    by_key = {(r["place"], r["label"]): r for r in entries}
    issues = []
    if len(by_key) != len(entries):
        issues.append("duplicate source identity")
    matched, named_overview = {}, []
    for page in pages:
        rows = [r for table in page["tables"] for r in table["rows"]]
        matches = 0
        for row in rows:
            f = row["fields"]
            entry = by_key.get((f["Sub Sector"], f["#"]))
            actual = [v for v in entry["table"] if v["citation"]["language"] == page["language"]] if entry else []
            if len(actual) == 1 and actual[0]["fields"] == f and actual[0]["citation"]["sourceSha256"] == page["sha256"]:
                matches += 1
            else:
                issues.append({"tableRow": row["rowIndex"], "language": page["language"]})
        if len(rows) != len(entries):
            issues.append("unexpected table identities in " + page["language"])
        matched[page["language"]] = matches
    if set(matched) != {"pt", "en"}:
        issues.append("missing source language")
    feature = photos["overview"]
    for entry in entries:
        if entry["name"] == feature["name"] and entry["place"] == feature["subsector"]:
            named_overview.append(sorted(urlsplit(s["citation"]["sourceUrl"]).path for s in entry["table"] + entry["overview"]))
    if named_overview != [sorted(feature["sourceTablePages"])]:
        issues.append("cross-page named climb identity")
    expected = photos["extraPrintedClimb"]
    additional = [v for v in reading["legendOnlyReadings"] if v["place"] == photos["subsector"] and v["label"] == expected["label"]]
    caption_refs = [(s["citation"]["language"], s["slot"]) for v in additional for s in v["legends"]]
    if (len(additional) != 1 or additional[0]["name"] != expected["name"] or additional[0]["grade"] != expected["printedGrade"]
            or sorted(caption_refs) != sorted((lang, n) for lang in matched for n in expected["captionSlots"])):
        issues.append("photo-only climb from published captions")
    featured = next(r for r in photos["photoLocalLabels"] if r.get("pairs"))
    local_pairs = []
    for local, table_label, name in featured["pairs"]:
        entry = by_key.get((photos["sector"], table_label))
        if (not entry or entry["name"].casefold() != name.casefold() or
                {s["citation"]["language"] for s in entry["legends"] if s["slot"] == featured["slot"]
                 and s["label"] == local} != {"pt", "en"}):
            issues.append({"photoLocalLabel": local, "expectedTableLabel": table_label})
        else:
            local_pairs.append([local, table_label, entry["name"]])
    unresolved = {(r["slug"], r["label"], r["quote"]) for r in reading["unresolvedLegends"]}
    return {"scope": "Source reading in the foreground importer before delivery", "matchedFullTableRows": matched,
            "distinctSubsectors": len({k[0] for k in by_key}), "distinctNumberOnes": sum(k[1] == "1" for k in by_key),
            "tableIdentityCount": len(entries), "questionMarkNames": sum(e["name"] is None for e in entries),
            "additionalLegendReadings": len(reading["legendOnlyReadings"]), "checkedGalleryPlacements": caption_refs,
            "featuredPhotoLabelsWithTableIdentity": local_pairs, "namedClimbCitationPaths": named_overview,
            "unresolvedLegendPlacements": len(unresolved), "issues": issues}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("reading", "tables", "photos", "output"):
        parser.add_argument(key, type=Path)
    parser.add_argument("--sector-url", required=True)
    args = parser.parse_args()
    result = compare(*(json.loads(p.read_bytes()) for p in (args.reading, args.tables, args.photos)), args.sector_url)
    result["hashes"] = {key: hashlib.sha256(getattr(args, key).read_bytes()).hexdigest() for key in ("reading", "tables", "photos")}
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    if result["issues"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
