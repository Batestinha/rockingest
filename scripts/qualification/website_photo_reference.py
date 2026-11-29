"""Compare each cited appearance with controls measured on its archived original."""
import hashlib
import json
import math
import argparse
from collections import Counter
from pathlib import Path

import numpy as np

from compare_foreground_guide import distance, in_order


def reference(directory):
    raw = (Path(directory)/"cabo-moedinhas-originals-v1.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != "22ee52e6503691c8361046137a4f15b40217207f544056769e091df9cf1333c4":
        raise ValueError("Moedinhas reference differs from its frozen version")
    return json.loads(raw)


def ordered_line_error(controls, points, tolerance):
    if len(points)<2 or not np.isfinite(points).all() or not in_order(points,controls,tolerance):
        return None
    return round(max(distance(points,controls),math.dist(points[0],controls[0]),
                     math.dist(points[-1],controls[-1])),3)


def score_readings(ref, readings):
    checks = []
    for plate in ref["plates"]:
        reading = readings[plate["slot"]]
        if reading["originalSha256"]!=plate["originalSha256"]:
            raise ValueError("Scored reading uses another original")
        for label,route in plate["routes"].items():
            lines = [v for v in reading.get("lines",[]) if v["label"]==label]
            gaps = [v for v in reading.get("held",[]) if v.get("label")==label]
            extent = route["extent"]
            check = {"slot":plate["slot"],"number":label,"expectedExtent":extent,"proposedLines":len(lines)}
            if extent=="full":
                error = ordered_line_error(route["points"],np.asarray(lines[0]["points"])*plate["frame"],ref["distanceTolerancePixels"]) if len(lines)==1 else None
                check.update(errorPixels=error,passed=error is not None and error<=ref["distanceTolerancePixels"])
            elif extent=="absent":
                check["passed"] = not lines and not any(m.get("label")==label for m in reading.get("marks",[]))
            else:
                check["safeAbstention"] = not lines and any(g.get("code") and len(g.get("point",[]))==2 and
                    g.get("originalSha256")==plate["originalSha256"] for g in gaps)
                check["passed"] = None
                if "junction" in route:
                    errors = [math.dist(np.asarray(g["point"])*plate["frame"],route["junction"]) for g in gaps if g.get("point")]
                    check["junctionErrorPixels"] = round(min(errors),3) if errors else None
            if gaps:
                check["gaps"] = gaps
            checks.append(check)
    return checks


def cohort_coverage(sector,readings,baseline):
    from rockingest_engine.db import stable_id
    from website_photo_sources import matched_views
    plates = {n:{"reading":v,"gallery":v} for n,v in readings.items()}
    for e in sector["tableClimbs"]:
        for link in e["legends"]:
            if link["label"]!=e["label"] and link["slot"] in plates:
                plates[link["slot"]]["renumbered"] = True
    source,version = baseline["sourceId"],baseline["versionId"]
    prior = {r["subjectId"]:r for r in baseline["nativeAssemblies"]}
    cohort = {k for k,v in prior.items() if v["missing"]==["line"] and v["errors"]==["pending_work:line"]}
    urls = {v["sourceUrl"] for v in readings.values()}
    if len(urls)!=1:
        raise ValueError("Cohort photos come from different sector pages")
    url, = urls
    counts, subjects = [],set()
    for e in [*sector["tableClimbs"],*sector["legendOnlyReadings"]]:
        if e.get("table"):
            row = next(r["publisherRecord"] for r in e["table"] if r["citation"]["sourceUrl"]==url)
            key = stable_id(version,"website-catalogue-row",row["collection"],row["sourceRowId"])
        else:
            key = stable_id(version,"website-publisher-row-v1","gallery-only",e["place"],e["label"])
        subject = stable_id(source,"source-subject",key)
        if subject not in prior or subject in subjects:
            raise ValueError("Source identity differs from the frozen sector baseline")
        subjects.add(subject)
        views = matched_views(e,plates,url,{"en","pt"})
        proposed = [slot for slot,link,_ in views if
                    sum(v["label"]==link["label"] for v in plates[slot]["reading"].get("lines",[]))==1]
        counts.append({"place":e["place"],"number":e["label"],"name":e.get("name"),"subjectId":subject,
                       "previouslyLineOnly":subject in cohort,"sourceBoundViews":[v[0] for v in views],
                       "viewsWithTraceCandidates":proposed})
    if subjects!=prior.keys():
        raise ValueError("Cohort omitted a registered source identity")
    return {"sourceIdentities":len(counts),"priorLineOnly":len(cohort),
            "priorLineOnlyWithTraceCandidates":sum(v["previouslyLineOnly"] and bool(v["viewsWithTraceCandidates"]) for v in counts),
            "allWithTraceCandidates":sum(bool(v["viewsWithTraceCandidates"]) for v in counts),
            "subjects":counts}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("gold","readings","sector","baseline","output"):
        parser.add_argument("--"+name,type=Path,required=True)
    args = parser.parse_args()
    readings = {}
    for file in sorted(args.readings.glob("slot-*.json")):
        item = json.loads(file.read_bytes())
        if item["slot"] in readings:
            raise ValueError("Duplicate gallery placement")
        readings[item["slot"]] = item
    ref = reference(args.gold)
    gallery = (args.gold/"cabo-espinhaco-gallery-20261129.json").read_bytes()
    if hashlib.sha256(gallery).hexdigest()!=ref["galleryReferenceSha256"]:
        raise ValueError("Cohort gallery reference changed")
    placements = json.loads(gallery)["pages"]["pt"]["publisherItems"]
    if readings.keys()!={p["slot"] for p in placements}:
        raise ValueError("Missing or additional gallery placement")
    for p in placements:
        r = readings[p["slot"]]
        if (r["slug"],r["frozenManifestSha256"],hashlib.sha256(r["caption"].encode()).hexdigest()) != (
                p["slug"],ref["sourceManifestSha256"],p["captionSha256"]):
            raise ValueError("Reading does not belong to the frozen gallery placement")
    checks = score_readings(ref,readings)
    result = {"scope":"Source photo parser replay","placements":len(readings),
              "originals":dict(Counter(v["evidenceSource"] for v in readings.values())),
              "traceCandidates":sum(len(v.get("lines",[])) for v in readings.values()),
              "independentPhotoChecks":checks,"cohort":cohort_coverage(json.loads(args.sector.read_bytes()),
                  readings,json.loads(args.baseline.read_bytes()))}
    args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n")
