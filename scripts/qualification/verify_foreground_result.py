"""Score one Baía foreground run against the same independently observed Rockexplorer publication."""
import argparse
from collections import Counter
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path

from compare_foreground_guide import (
    CURRENT_BAIA_REFERENCE, compare_owner, compare_photos, norm,
    registered_reference, reference_photos, reference_text_discrepancies,
)
from interrupted_foreground import (
    INTERRUPTED_EMPTY, add_baseline_arguments, check_baseline_arguments, score_interrupted_empty,
)


def load_json(path):
    return json.loads(path.read_bytes())


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def score(args):
    reference = registered_reference(args.gold,args.pdf,getattr(args,'copy_receipt',None))
    field_path = args.gold.with_name(reference["fieldReference"]["file"])
    fields = [json.loads(line) for line in field_path.read_bytes().splitlines()]
    run = load_json(args.run / "run.json")
    reading = load_json(args.run / "source-reading.json")
    owner = load_json(args.snapshot)
    photos = load_json(args.photos)
    tapes = load_json(args.recordings)
    if (digest(field_path) != reference["fieldReference"]["sha256"] or
            digest(args.gold) != photos["referenceSha256"] or
            photos["referenceSha256"] != tapes["referenceSha256"] or
            digest(args.snapshot) != photos["ownerSnapshotSha256"] or
            photos["ownerSnapshotSha256"] != tapes["ownerSnapshotSha256"] or
            digest(args.photos) != tapes["photoAuditSha256"]):
        raise ValueError("the field, map, photo and native recording evidence belongs to different inputs")
    if (run["originalSha256"] != reference["originalSha256"] or photos['sourceVersion']!=run['versionId'] or
            run["versionId"] != reference["sourceVersionId"] or owner["sourceId"] != run["sourceId"]):
        raise ValueError("the source edition or receiver differs from the foreground run")
    before = load_json(args.run / "owner-before.json")
    if before["sourceId"] != run["sourceId"]:
        raise ValueError("the starting snapshot belongs to a different source")
    run_after = load_json(args.run / "owner-after.json")
    interrupted = (score_interrupted_empty(args, run, before, run_after, owner)
                   if args.baseline == INTERRUPTED_EMPTY else None)

    originals = reference_photos(reference, args.pdf)
    comparisons = compare_owner(reference, fields, owner, originals)
    source_lines = compare_photos(reference, reading)
    text_errors = reference_text_discrepancies(fields, args.pdf)
    source_keys = Counter((norm(p["rock"]), norm(p["number"])) for p in reading["problems"])
    expected = set(originals)
    owner_records = {row["record"]["id"]: row["record"] for row in owner["records"]}
    native = {(row["climbId"], row["revision"]): row for row in tapes["checked"]}
    entries = []
    for climb in photos["checked"]:
        appearances = []
        for view in climb["firstHandPhotoChecks"]:
            publication = view.get("publication") or {}
            tape = native.get((climb["climbId"], publication.get("revisionId")), {})
            appearances.append({
                "original": view["assetSha256"]["ORIGINAL"], "cleaned": view["assetSha256"]["CLEANED"],
                "remainingAtPrintedInk": view["remainingAtOriginalInk"],
                "publishedPngSha256": publication.get("sha256"), "nativeRevision": publication.get("revisionId"),
                "displayNumber": publication.get("routeNumber"), "lowerAnchorError": publication.get("bottomAnchorErrorPagePixels"),
                "publishedInkError": publication.get("maxDistanceToRenderedInkPagePixels"),
                "ownRecordingSha256": tape.get("recordingSha256"), "nativeLineId": tape.get("nativeLineId"),
                "layerPixels": tape.get("verifiedLayerPixels"), "orderedPathError": tape.get("orderedTraceError"),
                "maxGuideToOwnBrush": tape.get("maxGuideToAttributedBrush"), "passed": tape.get("passed", False) and not climb["issues"],
            })
        entries.append({"rock": climb["printedRock"], "number": climb["printedNumber"], "climbId": climb["climbId"],
                        "ownerComplete": climb["ownerComplete"], "verifiedSourceNameOmission": climb["verifiedSourceNameOmission"],
                        "appearances": appearances})
    variants = []
    for variant in reference["inlineVariants"]:
        for record in owner_records.values():
            if norm(record.get("name")) == norm(variant["name"]) and record.get("stage") != "ARCHIVED":
                details = record.get("climb") or {}
                variants.append({"name": record["name"], "climbId": record["id"], "grade": record["grade"],
                                 "variantOf": record.get("variantOfId"), "parentName": owner_records.get(record.get("variantOfId"), {}).get("name"),
                                 "drawings": len(details.get("drawings", [])), "omissions": details.get("omissions", [])})
    owner_counts = {k: comparisons[k] for k in ("expected", "ownerImports", "correct", "missing", "duplicated",
                    "incorrect", "unexpected", "ownerComplete", "verifiedSourceNameOmissions")}
    count = reference["lineAppearances"]
    source_inventory_matches = source_keys == Counter({key: 1 for key in expected})
    actual_appearances = Counter((e["rock"], e["number"], v["original"]) for e in entries for v in e["appearances"])
    expected_appearances = Counter((rock, number, p[0]) for (rock, number), views in originals.items() for p in views)
    before_ids = [row["id"] for row in before["imports"]]
    after_ids = {row["id"] for row in owner["imports"]}
    run_after_ids = {row["id"] for row in run_after["imports"]}
    admitted = run.get("delivery", {})
    receipts = admitted.get("receipts", [])
    baseline_matches = interrupted is not None or args.baseline == "existing" or (not before_ids and
        len(receipts) == len(after_ids) and {row["climbId"] for row in receipts} == after_ids)
    publication_finished_later=bool(getattr(args,'copy_receipt',None) and after_ids and
        set(run.get('awaitingPublicationIds',()))==after_ids and not run.get('error') and not run.get('readbackError'))
    passed = all((
        baseline_matches, run["status"] == "delivered" or publication_finished_later, not admitted.get("refusals"),
        after_ids == run_after_ids, len(after_ids) == len(expected) + len(reference["inlineVariants"]),
        not text_errors, source_inventory_matches, not source_lines["discrepancies"],
        source_lines["counts"].get("matched") == count, not source_lines["counts"].get("extra"),
        comparisons["correct"] == len(expected), not comparisons["unexpected"], all(comparisons["sourceContext"].values()),
        photos["numberedPassed"] == len(expected), not photos["issues"], photos["mapChecks"]["passed"],
        photos["inspectedAppearances"] == tapes["expected"] == len(native) == len(tapes["checked"]) == count,
        not tapes["issues"], actual_appearances == expected_appearances,
        all(v["passed"] for e in entries for v in e["appearances"]),
    ))
    return {
        "observedAt": datetime.now(timezone.utc).isoformat(),
        "scope": "isolated Baía registered PDF import" if getattr(args,'copy_receipt',None) else "isolated Baía foreground import",
        "baseline": args.baseline, "importsAtStart": 0 if interrupted else len(before_ids),
        **({"interruptedEmpty": interrupted} if interrupted else {}),
        "engineeringSourceChecksPassed": passed,
        "sourceId": run["sourceId"], "sourceVersion": run["versionId"], "originalSha256": run["originalSha256"],
        "photoReferenceSha256": photos["referenceSha256"], "fieldsSha256": digest(field_path),
        "ownerSnapshotSha256": photos["ownerSnapshotSha256"],
        "guide": {"pages": reference["pageCount"], "rocks": len({r for r, _ in expected}), "photoPanels": reference["photoPanels"],
                  "numberedClimbs": len(expected), "fieldReferenceRows": len(fields), "referenceTextDiscrepancies": text_errors,
                  "sourceReadingSha256": digest(args.run / "source-reading.json"), "numberedInventoryMatches": source_inventory_matches,
                  "printedPhotoComparisons": source_lines},
        "owner": owner_counts, "context": comparisons["sourceContext"], "maps": photos["mapChecks"],
        "photoChecks": {"numberedPassed": photos["numberedPassed"], "appearances": photos["inspectedAppearances"],
                        "issues": photos["issues"], "auditSha256": tapes["photoAuditSha256"]},
        "attributedInk": {"appearances": len(tapes["checked"]), "issues": tapes["issues"],
                          "exportSha256": tapes["sourceReceiptExportSha256"]},
        "variants": variants, "findings": comparisons["findings"], "entries": entries,
        "runner": {**{key: run.get(key) for key in ("startedAt", "finishedAt", "elapsedSeconds", "status", "owner", "provider")},
                   "posts": admitted.get("posts"), "receipts": len(receipts), "refusals": admitted.get("refusals")},
    }


def publication_rows(result, owner):
    records={s['record']['id']:s['record'] for s in owner['records']}
    rows=[]
    for entry in result['entries']:
        cid=entry['climbId']
        for view in entry['appearances']:
            if not view['passed']:
                continue
            prep,={m['preparation']['verificationId'] for m in records[cid]['media'] if m.get('preparation')
                   and m['sha256']==view['cleaned'] and m['preparation']['originalSha256']==view['original']}
            rows.append(dict(climbId=cid,number=entry['number'],passed=True,preparation=prep,originalSha256=view['original'],
                             cleanedSha256=view['cleaned'],
                             publication={'revisionId':view['nativeRevision'],'sha256':view['publishedPngSha256']},
                             nativeRecording={'recordingSha256':view['ownRecordingSha256']}))
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gold", type=Path, default=CURRENT_BAIA_REFERENCE)
    for name in ("pdf", "run", "snapshot", "photos", "recordings", "output"):
        parser.add_argument("--"+name, type=Path, required=True)
    add_baseline_arguments(parser)
    parser.add_argument("--copy-receipt",type=Path,help="RockDB archive receipt for a new registration of the frozen PDF")
    parser.add_argument("--record-version",help="Record passing appearances against the current published owner revisions")
    args = parser.parse_args()
    check_baseline_arguments(parser, args)
    if args.baseline == INTERRUPTED_EMPTY and args.copy_receipt is None:
        parser.error("interrupted-empty requires --copy-receipt")
    result = score(args)
    with args.output.open("x", encoding="utf-8") as out:
        json.dump(result, out, ensure_ascii=False, indent=2)
        out.write("\n")
    if args.record_version:
        from record_publication_checks import record_views
        if args.record_version!=result['sourceVersion']:
            raise ValueError('Selected version differs from the scored PDF')
        owner=load_json(args.snapshot)
        record_views(args.record_version,result['photoReferenceSha256'],publication_rows(result,owner),owner)
    print(json.dumps({k: result[k] for k in ("engineeringSourceChecksPassed", "importsAtStart", "owner", "runner")}))
    raise SystemExit(0 if result["engineeringSourceChecksPassed"] else 1)
