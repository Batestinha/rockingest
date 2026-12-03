"""Verify an interrupted empty import from read-only observations of the isolated lane."""
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import re
import signal
from uuid import UUID

import managed_lost_ack as managed
from run_engine_lost_ack import MAX_ACKNOWLEDGEMENTS, RECEIPT_IDENTITY, acknowledgement_prefix


INTERRUPTED_EMPTY = "interrupted-empty"


def add_baseline_arguments(parser):
    parser.add_argument("--baseline", choices=("empty", "existing", INTERRUPTED_EMPTY), required=True)
    parser.add_argument("--fault-marker", type=Path, help="Four-event JSONL from run_engine_lost_ack.py")
    parser.add_argument("--interrupted-evidence", type=Path, help="Independent pre-intake, upload and final SQL evidence")


def check_baseline_arguments(parser, args):
    supplied = (args.fault_marker is not None, args.interrupted_evidence is not None)
    if args.baseline == INTERRUPTED_EMPTY and not all(supplied):
        parser.error("interrupted-empty requires --fault-marker and --interrupted-evidence")
    if args.baseline != INTERRUPTED_EMPTY and any(supplied):
        parser.error("--fault-marker and --interrupted-evidence require interrupted-empty")


def timestamp(value):
    result = datetime.fromisoformat(value)
    if result.utcoffset() is None:
        raise ValueError("interrupted-empty timestamps require a timezone")
    return result


def unique(rows, key, label):
    indexed = {row[key]: row for row in rows}
    if len(indexed) != len(rows):
        raise ValueError(f"duplicate {key} in {label}")
    return indexed


def receipt_identity(receipt):
    if (receipt["contract"] != "rocksuite.climb-receipt.v1"
            or type(receipt["schemaVersion"]) is not int or receipt["schemaVersion"] != 1
            or receipt["operation"] != "UPSERT" or type(receipt["revision"]) is not int or receipt["revision"] < 1
            or not isinstance(receipt["climbId"], str) or not receipt["climbId"]
            or type(receipt["complete"]) is not bool or not re.fullmatch(r"[0-9]+", receipt["through"])
            or not re.fullmatch(r"[a-f0-9]{64}", receipt["payloadSha256"])):
        raise ValueError("invalid owner climb receipt")
    for key in ("id", "idempotencyKey", "revisionId"):
        UUID(receipt[key])
    return {key: receipt[key] for key in RECEIPT_IDENTITY}


def verify_heads(snapshot, source_id, receipts, label):
    imports = unique(snapshot["imports"], "id", label)
    heads = unique(snapshot["heads"], "climb_id", label)
    if snapshot["sourceId"] != source_id or imports.keys() != receipts.keys() or heads.keys() != receipts.keys():
        raise ValueError(f"{label} climbs differ from the expected owner receipts")
    for climb, receipt in receipts.items():
        head = heads[climb]
        if (head["revision_id"], str(head["revision"]), head["operation"]) != (
                receipt["revisionId"], str(receipt["revision"]), receipt["operation"]):
            raise ValueError(f"{label} revision differs from the owner receipt for {climb}")


def verify_marker(events, binding, upload_completed, restarted_run, supervisor=None, reentries=()):
    if tuple(event["event"] for event in events) != managed.PHASES:
        raise ValueError("expected exactly four ordered lost-ack marker events")
    armed, witness, killed, restarted = events
    supervised = armed.get("contract") == managed.MARKER_CONTRACT
    if supervised:
        managed.validate_managed_phases(events, armed["attemptId"], complete=True)
        managed.verify_docker(events, supervisor, restarted_run.isoformat())
        if reentries:
            managed.validate_reentries(events, reentries)
            if managed.instant_ns(reentries[0]["at"]) <= managed.instant_ns(restarted_run.isoformat()):
                raise ValueError("the selected reader run began in a later service replacement")
    elif supervisor is not None or reentries or any("contract" in event for event in events):
        raise ValueError("Docker supervision evidence requires a managed lost-ack marker")
    delivery = witness["delivery"]
    receipt = witness["receipt"]
    if ({key: delivery[key] for key in binding} != binding or armed["sourceSha256"] != binding["sourceSha256"]
            or armed["sourceVersionId"] not in (None, binding["sourceVersionId"])
            or armed["climbId"] not in (None, delivery["climbId"])
            or receipt_identity(receipt) != {key: delivery[key] for key in RECEIPT_IDENTITY} or receipt["revision"] != 1
            or type(witness["responseStatus"]) is not int or not 200 <= witness["responseStatus"] < 300
            or not witness["responsePath"].endswith((
                "/v1/climbing/climb-deliveries", "/v1/climbing/climb-delivery-commit"))):
        raise ValueError("lost-ack witness does not bind a successful real contribution to this edition")
    producer = witness["producer"]
    if producer["state"] not in ("pending", "waiting") or producer["receipt"] is not None or producer["deliveredAt"] is not None:
        raise ValueError("producer already acknowledged the interrupted receipt")
    if "afterAcknowledgements" not in armed and "acknowledgedPrefix" not in producer:
        prefix = acknowledgement_prefix([])
    else:
        target = armed.get("afterAcknowledgements")
        prefix = producer.get("acknowledgedPrefix")
        if (type(target) is not int or not 0 <= target <= MAX_ACKNOWLEDGEMENTS
                or not isinstance(prefix, dict) or type(prefix.get("count")) is not int or prefix["count"] != target
                or not isinstance(prefix.get("sha256"), str) or not re.fullmatch(r"[a-f0-9]{64}", prefix["sha256"])):
            raise ValueError("lost-ack marker does not bind the requested acknowledged prefix")
    old_pid, new_pid = armed["workerPid"], restarted["workerPid"]
    if (any(type(event["workerPid"]) is not int or event["workerPid"] <= 0 for event in events)
            or new_pid == old_pid and not supervised
            or old_pid != witness["workerPid"] or old_pid != killed["workerPid"] or killed["returnCode"] != -signal.SIGKILL):
        raise ValueError("lost-ack marker does not show a deliberate kill and a distinct restarted worker")
    accepted = timestamp(receipt["receivedAt"])
    response = timestamp(witness["responseAt"])
    kill = timestamp(killed["faultAt"])
    if not (max(upload_completed, timestamp(armed["at"])) <= accepted <= response
            <= timestamp(producer["verifiedAt"]) <= timestamp(witness["at"]) <= kill
            <= timestamp(killed["at"]) <= timestamp(restarted["at"]) and kill <= restarted_run):
        raise ValueError("lost-ack marker timestamps do not show acceptance before the deliberate kill and restart")
    return receipt, prefix


def verify_interrupted_empty(run, before, run_after, owner, archive, pdf_size, events, evidence, reentries=()):
    """Bind the zero census and normal upload through one owner commit to final acknowledgements."""
    pre_intake = evidence["preIntake"]
    census = (
        ("producer", ("sources", "versions", "climbOutbox")),
        ("owner", ("records", "climbDeliveries")),
        ("drawings", ("topoLines", "drawingRevisions")),
    )
    counts = [pre_intake[service][key] for service, keys in census for key in keys]
    if any(type(count) is not int or count != 0 for count in counts):
        raise ValueError("independent pre-intake producer, owner and drawing counts must all be zero")

    upload = evidence["upload"]
    binding = {"sourceId": run["sourceId"], "sourceVersionId": run["versionId"], "sourceSha256": run["originalSha256"]}
    completed = timestamp(upload["completedAt"])
    UUID(upload["uploadId"])
    if (not timestamp(pre_intake["observedAt"]) <= timestamp(upload["startedAt"]) <= completed
            or upload["state"] != "completed" or upload["mediaType"] != "application/pdf"
            or type(upload["committedBytes"]) is not int or upload["committedBytes"] != pdf_size
            or {key: upload[key] for key in binding} != binding
            or run["archiveReceipt"] != archive or archive["sourceDocumentId"] != binding["sourceVersionId"]
            or archive["sha256"] != binding["sourceSha256"] or archive["sizeBytes"] != pdf_size):
        raise ValueError("the completed normal upload and source archive do not match this edition and pre-intake census")

    restarted_run = timestamp(run["startedAt"])
    interrupted, witnessed_prefix = verify_marker(
        events, binding, completed, restarted_run, evidence.get("supervisor"), reentries)
    lost_climb = interrupted["climbId"]
    interrupted_at = timestamp(interrupted["receivedAt"])

    owner_rows = evidence["ownerReceipts"]
    final = unique(owner_rows, "climbId", "owner commit receipts")
    unique(owner_rows, "idempotencyKey", "owner commit receipts")
    unique(owner_rows, "id", "owner commit receipts")
    unique(owner_rows, "revisionId", "owner commit receipts")
    if final.get(lost_climb) != interrupted:
        raise ValueError("the interrupted climb must retain its exact single owner commit")
    for label, snapshot in (("final owner snapshot", owner), ("worker owner-after snapshot", run_after)):
        verify_heads(snapshot, binding["sourceId"], final, label)

    producer = evidence["producer"]
    unique(producer, "idempotencyKey", "producer outbox")
    for row in producer:
        if ((row["sourceId"], row["sourceVersionId"]) != (binding["sourceId"], binding["sourceVersionId"])
                or not (row["state"] == "delivered" or
                        row["state"] == "superseded" and row["receipt"] is None and row["deliveredAt"] is None)):
            raise ValueError("producer outbox has an unacknowledged, unexpected or mismatched row")
    delivered = unique([row for row in producer if row["state"] == "delivered"], "climbId", "producer acknowledgements")
    worker = unique(run["delivery"]["receipts"], "climbId", "worker receipt audit")
    if delivered.keys() != final.keys() or worker.keys() - final.keys():
        raise ValueError("worker, producer and owner report different delivered climbs")

    prefix = {}
    for climb, receipt in final.items():
        row = delivered[climb]
        identity = receipt_identity(receipt)
        accepted = timestamp(receipt["receivedAt"])
        acknowledged = timestamp(row["deliveredAt"])
        if (type(row["revision"]) is not int or identity != {key: row[key] for key in RECEIPT_IDENTITY}
                or row["receipt"] != receipt or not completed <= accepted <= acknowledged
                or climb in worker and (worker[climb]["id"], worker[climb]["payloadSha256"]) !=
                (identity["idempotencyKey"], identity["payloadSha256"])):
            raise ValueError(f"producer acknowledgement differs from the exact owner commit for {climb}")
        if climb != lost_climb and acknowledged <= interrupted_at:
            prefix[climb] = row
        elif acknowledged < restarted_run or (climb != lost_climb and accepted < restarted_run):
            raise ValueError(f"producer acknowledgement differs from the required fault/restart order for {climb}")
    if acknowledgement_prefix(prefix.values()) != witnessed_prefix:
        raise ValueError("final producer acknowledgements differ from the witnessed prefix")
    if final.keys() - prefix.keys() - worker.keys():
        raise ValueError("the restarted worker is missing recovered or new receipts")
    restart_receipts = {climb: final[climb] for climb in (*prefix, lost_climb)}
    verify_heads(before, binding["sourceId"], restart_receipts, "restarted owner-before snapshot")
    return {
        "importsAtReaderRestart": len(restart_receipts),
        "acknowledgedBeforeFault": witnessed_prefix,
        "ownerCommits": len(final),
        "producerAcknowledgements": len(delivered),
        "interruptedDelivery": receipt_identity(interrupted),
        "interruptedOwnerCommits": 1,
    }


def score_interrupted_empty(args, run, before, run_after, owner):
    marker, events = managed.read_marker(args.fault_marker, len(managed.PHASES))
    sibling = managed.journal_path(args.fault_marker)
    journal, reentries = managed.read_marker(sibling, managed.MAX_REENTRIES) if sibling.exists() else (None, ())
    evidence = args.interrupted_evidence.read_bytes()
    archive = json.loads(args.copy_receipt.read_bytes())
    return {
        **verify_interrupted_empty(run, before, run_after, owner, archive, args.pdf.stat().st_size,
                                   events, json.loads(evidence), reentries),
        "faultMarkerSha256": sha256(marker).hexdigest(),
        "independentEvidenceSha256": sha256(evidence).hexdigest(),
        **({"faultIncarnationsSha256": sha256(journal).hexdigest()} if journal is not None else {}),
    }
