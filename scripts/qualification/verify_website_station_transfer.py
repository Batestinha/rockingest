"""Score the two frozen Assentiz routes against the first producer run and the native receiver."""
import argparse
import json
from pathlib import Path
from xml.etree import ElementTree
from zipfile import ZipFile

import numpy as np

from rockingest_engine.db import stable_id
from rockingest_engine.web_sector_reading import normalized
from verify_foreground_photo import read
from verify_website_caption_faces import score_faces, sealed
from verify_website_receiver import address, publication_check
from website_photo_reference import ordered_line_error


REFERENCE = "d47bed4275e547b7a36b8d07a639c8f27c1eaccf5b718e10e86e74d5aa52c48f"


def document(path):
    return json.loads(path.read_bytes())


def source_subjects(tables, reference, source, edition):
    subjects = []
    for number, route in reference["routes"].items():
        entry, = [e for e in tables["tableClimbs"] if (e["place"], e["label"]) == (reference["place"], number)]
        rows = entry["table"]
        publisher, = {(r["publisherRecord"]["collection"], r["publisherRecord"]["sourceRowId"]) for r in rows}
        if ({r["citation"]["language"] for r in rows} != {"pt", "en"} or
                not all((r["fields"]["Route Name"], r["fields"]["Grade"]) == (route["name"], route["grade"]) for r in rows)):
            raise ValueError("Source identities or grades differ from the frozen routes")
        key = stable_id(edition, "website-catalogue-row", *publisher)
        subjects.append({"place":entry["place"], "number":number, "subjectId":stable_id(source, "source-subject", key)})
    return subjects


def expected_plate(reference, bundle):
    with ZipFile(bundle) as archive:
        raw = archive.read("sha256/" + reference["mapSha256"])
    if address(raw) != reference["mapSha256"]:
        raise ValueError("Source map differs from the freeze")
    names = []
    for marker in ElementTree.fromstring(raw).findall(".//{*}Placemark"):
        coords = marker.findtext(".//{*}Point/{*}coordinates")
        if coords and [float(v) for v in coords.strip().split(",")[:2]] == reference["mapPoint"]:
            names.append(marker.findtext("{*}name","").strip())
    name, = [v for v in names if normalized(v) == normalized(reference["place"])]
    return {"slot":reference["slot"], "frame":reference["frame"], "originalSha256":reference["originalSha256"],
            "place":reference["place"], "naturalRock":reference["naturalRock"],
            "location":{"marker":name,"point":reference["mapPoint"]},
            "routes":{n:{**route, "gradeBox":route["printedGradeBox"], "photoGrade":route["grade"],
                         "tableGrade":route["grade"]} for n,route in reference["routes"].items()}}


def score(args):
    reference = sealed(args.reference, REFERENCE)
    settings = document(args.settings)
    if settings["sha256"] != reference["sourceArchiveSha256"]:
        raise ValueError("Source edition differs from the freeze")
    trial = {"sourceArchiveSha256":settings["sha256"], "sourceVersionId":settings["sourceVersionId"]}
    root = args.directory
    args.readings = root/"gallery-plates"
    args.png_dir = root/"rendered"
    args.png_dir.mkdir(exist_ok=True)
    plate = expected_plate(reference, args.linked_map)
    subjects = source_subjects(document(root/"sector-rows.json"), reference, settings["sourceId"], trial["sourceVersionId"])
    reading = document(args.readings/f"slot-{reference['slot']:02d}.json")
    if (reading["originalSha256"], reading["sourceUrl"]) != (reference["originalSha256"], reference["url"]):
        raise ValueError("Optical results identify a different source")
    optical = {}
    for number, route in reference["routes"].items():
        lines = [line for line in reading.get("lines",[]) if line["label"] == number]
        measured = lines[0] if len(lines) == 1 else {}
        distance = ordered_line_error(route["points"], np.asarray(measured["points"])*reference["frame"],
                                      reference["distanceTolerancePixels"]) if measured else None
        kind = measured.get("stationProof",{}).get("finishKind")
        optical[number] = {"name":route["name"], "orderedTraceErrorPixels":distance, "finishKind":kind,
                           "holds":[v for v in reading.get("held",[]) if v.get("label")==number],
                           "passed":distance is not None and distance<=reference["distanceTolerancePixels"] and kind==route["finish"]}
    snapshot = document(root/"receiver-http.json")
    before = document(args.before)
    deliveries = document(root/"receiver-deliveries.json")
    if snapshot["sourceId"]!=settings["sourceId"] or before["sourceId"]!=settings["sourceId"]:
        raise ValueError("Owner snapshot belongs to a different source")
    records = {e["record"]["id"]:e["record"] for e in snapshot["records"]}
    imports = {e["id"]:e["complete"] for e in snapshot["imports"]}
    latest = {e["climbId"]:e for e in sorted(deliveries["deliveries"],key=lambda e:e["receivedAt"])}
    heads = {e["climb_id"]:e for e in snapshot["heads"]}
    if imports.keys()!=latest.keys() or heads.keys()!=latest.keys():
        raise ValueError("Owner API and SQL disagree about received climbs")
    for cid, row in latest.items():
        if (int(heads[cid]["revision"]),cid,row["payloadSha256"]) != (
                row["revision"],row["receipt"]["climbId"],row["receipt"]["payloadSha256"]):
            raise ValueError("Owner receipt differs from its head")
    foreground_path = root/"foreground.json"
    base = {"sourceId":settings["sourceId"], "sourceArchiveSha256":settings["sha256"], "referenceSha256":REFERENCE,
            "sector":reference["sector"], "place":reference["place"], "slot":reference["slot"], "optical":optical,
            "expected":len(subjects), "ownerSnapshotSha256":address((root/"receiver-http.json").read_bytes()),
            "ownerSqlSha256":address((root/"receiver-deliveries.json").read_bytes())}
    if not foreground_path.exists():
        names = {r["name"] for r in reference["routes"].values()}
        if any(records[cid].get("name") in names for cid in imports):
            raise ValueError("An interrupted run left an owner record that requires individual scoring")
        return {**base, "received":0, "matched":0, "passed":False, "runError":(root/"foreground-error.txt").read_text().strip()}

    foreground = document(foreground_path)
    if foreground["linkedMap"]["sha256"] != reference["mapSha256"]:
        raise ValueError("Producer cited a different map")
    sector_records = [r for r in records.values() if r["kind"]=="SECTOR" and normalized(r["name"])==normalized(reference["sector"])]
    if len(sector_records)>1:
        raise ValueError("Owner split one sector")
    tapes = {}
    for line in (root/"recordings.jsonl").read_bytes().splitlines():
        tape = json.loads(line)
        key = tuple(tape[k] for k in ("climb","revision","png","background"))
        if key in tapes:
            raise ValueError("Duplicate attributed tape")
        tapes[key] = tape
    all_media = {m["id"]:m for r in records.values() for m in r["media"]}
    def media_body(origin, path, credential):
        data = read(origin,path,credential,args.ca,32*1024**2)
        if address(data)!=path.rsplit("/",1)[-1]:
            raise ValueError("Published media bytes differ from the receiver address")
        return data
    ref = {"plates":[plate],"tolerancePixels":reference["distanceTolerancePixels"],
           "maximumRemainingInkFraction":reference["maximumRemainingInkFraction"]}
    checks = score_faces(ref,args,trial,foreground,{"subjects":subjects},records,imports,latest,
                         sector_records[0] if sector_records else {"id":None},media_body,all_media,tapes,publication_check)
    old_ids = {e["id"] for e in before["imports"]}
    if any(c["candidateClimbId"] in old_ids for c in checks):
        raise ValueError("The held-out climb was already present at the receiver")
    matched=sum(bool(c["matchesReference"] and optical[c["number"]]["passed"]) for c in checks)
    return {**base,"received":sum(c["received"] for c in checks),"matched":matched,"checks":checks,
            "passed":matched==len(subjects) and foreground["provider"]["attempts"]==0,
            "provider":foreground["provider"]}


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ("directory","reference","settings","before","archive","linked-map","ca","projection-token","rockdev-token"):
        parser.add_argument("--"+name,type=Path,required=True)
    parser.add_argument("--catalog",required=True)
    parser.add_argument("--rockdev",required=True)
    args=parser.parse_args()
    result=score(args)
    (args.directory/"score.json").write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n")
    print(json.dumps({k:result[k] for k in ("expected","received","matched","passed")}))
