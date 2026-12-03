import argparse
from copy import deepcopy
from contextlib import redirect_stderr
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from uuid import UUID

from interrupted_foreground import (
    RECEIPT_IDENTITY, add_baseline_arguments, check_baseline_arguments,
    score_interrupted_empty, verify_interrupted_empty,
)


SOURCE = str(UUID(int=1))
VERSION = str(UUID(int=2))
SOURCE_SHA = "a" * 64
BYTES = 3903375
BINDING = {"sourceId": SOURCE, "sourceVersionId": VERSION, "sourceSha256": SOURCE_SHA}


def at(minute):
    return f"2026-12-03T14:{minute:02}:00+00:00"


def owner_receipt(index, received):
    return {
        "id": str(UUID(int=100 + index)), "idempotencyKey": str(UUID(int=200 + index)),
        "revisionId": str(UUID(int=300 + index)), "climbId": f"climb-{index}", "revision": 1,
        "payloadSha256": str(index) * 64, "operation": "UPSERT", "receivedAt": at(received),
        "contract": "rocksuite.climb-receipt.v1", "schemaVersion": 1, "complete": False, "through": str(index),
    }


def identity(receipt):
    return {key: receipt[key] for key in RECEIPT_IDENTITY}


def snapshot(*receipts):
    return {
        "sourceId": SOURCE, "imports": [{"id": receipt["climbId"]} for receipt in receipts],
        "heads": [{"climb_id": receipt["climbId"], "revision_id": receipt["revisionId"],
                   "revision": str(receipt["revision"]), "operation": receipt["operation"]} for receipt in receipts],
    }


def fixture():
    first, second = owner_receipt(1, 4), owner_receipt(2, 12)
    receipts = [first, second]
    archive = {"sourceDocumentId": VERSION, "sha256": SOURCE_SHA, "sizeBytes": BYTES}
    run = {
        "sourceId": SOURCE, "versionId": VERSION, "originalSha256": SOURCE_SHA, "startedAt": at(11),
        "archiveReceipt": dict(archive), "delivery": {"receipts": [
            {"id": row["idempotencyKey"], "climbId": row["climbId"], "payloadSha256": row["payloadSha256"]}
            for row in receipts
        ]},
    }
    return {
        "run": run, "archive": archive, "pdf_size": BYTES, "before": snapshot(first),
        "owner": snapshot(*receipts), "run_after": snapshot(*receipts),
        "events": [
            {"event": "armed", "at": at(1), "workerPid": 41, "sourceSha256": SOURCE_SHA,
             "sourceVersionId": None, "climbId": None},
            {"event": "owner_accepted_before_producer_ack", "at": at(7), "workerPid": 41,
             "responseAt": at(5), "responseStatus": 201, "responsePath": "/v1/climbing/climb-deliveries",
             "delivery": {**BINDING, **identity(first)}, "receipt": deepcopy(first),
             "producer": {"verifiedAt": at(6), "state": "pending", "receipt": None, "deliveredAt": None}},
            {"event": "worker_killed", "at": at(9), "workerPid": 41, "faultAt": at(8), "returnCode": -9},
            {"event": "worker_restarted", "at": at(10), "workerPid": 42},
        ],
        "evidence": {
            "preIntake": {"observedAt": at(0), "producer": {"sources": 0, "versions": 0, "climbOutbox": 0},
                          "owner": {"records": 0, "climbDeliveries": 0}, "drawings": {"topoLines": 0, "drawingRevisions": 0}},
            "upload": {**BINDING, "uploadId": str(UUID(int=3)), "startedAt": at(2), "completedAt": at(3),
                       "state": "completed", "mediaType": "application/pdf", "committedBytes": BYTES},
            "ownerReceipts": receipts,
            "producer": [
                {**BINDING, **identity(row), "state": "delivered", "receipt": deepcopy(row), "deliveredAt": at(13)}
                for row in receipts
            ],
        },
    }


class InterruptedEmptyTest(unittest.TestCase):
    def test_exact_owner_commit_is_acknowledged_on_restart(self):
        trial = fixture()
        for endpoint in ("/v1/climbing/climb-deliveries", "/v1/climbing/climb-delivery-commit"):
            with self.subTest(endpoint=endpoint):
                trial["events"][1]["responsePath"] = endpoint
                result = verify_interrupted_empty(**trial)
                self.assertEqual(result["importsAtReaderRestart"], 1)
                self.assertEqual(result["ownerCommits"], 2)
                self.assertEqual(result["producerAcknowledgements"], 2)
                self.assertEqual(result["interruptedOwnerCommits"], 1)
                self.assertEqual(result["interruptedDelivery"], identity(trial["events"][1]["receipt"]))

    def test_pre_intake_counts_must_be_zero_for_all_three_services(self):
        for service, key in (("producer", "climbOutbox"), ("owner", "climbDeliveries"), ("drawings", "drawingRevisions")):
            with self.subTest(service=service):
                trial = fixture()
                trial["evidence"]["preIntake"][service][key] = 1
                with self.assertRaisesRegex(ValueError, "must all be zero"):
                    verify_interrupted_empty(**trial)

    def test_pre_intake_census_must_predate_bound_normal_upload(self):
        for changes in ({"startedAt": at(4)}, {"sourceVersionId": str(UUID(int=999))}, {"sourceSha256": "b" * 64},
                        {"committedBytes": BYTES - 1}, {"state": "active"}, {"startedAt": "2026-12-03T13:59:00Z"}):
            with self.subTest(changes=changes):
                trial = fixture()
                trial["evidence"]["upload"].update(changes)
                with self.assertRaisesRegex(ValueError, "completed normal upload"):
                    verify_interrupted_empty(**trial)

    def test_marker_requires_real_success_pending_row_and_new_worker(self):
        for index, key, value in ((1, "responseStatus", 503), (1, "responsePath", "/v1/climbing/climb-delivery-pages"),
                                  (2, "returnCode", -15), (3, "workerPid", 41), (2, "faultAt", at(6))):
            with self.subTest(key=key):
                trial = fixture()
                trial["events"][index][key] = value
                with self.assertRaisesRegex(ValueError, "lost-ack"):
                    verify_interrupted_empty(**trial)
        trial = fixture()
        trial["events"][1]["producer"]["receipt"] = trial["events"][1]["receipt"]
        with self.assertRaisesRegex(ValueError, "already acknowledged"):
            verify_interrupted_empty(**trial)
        trial = fixture()
        trial["events"][2:] = reversed(trial["events"][2:])
        with self.assertRaisesRegex(ValueError, "exactly four ordered"):
            verify_interrupted_empty(**trial)

    def test_restarted_snapshot_rejects_spurious_preexisting_or_mismatched_climbs(self):
        trial = fixture()
        first, second = trial["evidence"]["ownerReceipts"]
        trial["before"] = snapshot(first, second)
        with self.assertRaisesRegex(ValueError, "restarted owner-before snapshot climbs"):
            verify_interrupted_empty(**trial)
        trial["before"] = snapshot({**first, "revisionId": second["revisionId"]})
        with self.assertRaisesRegex(ValueError, "restarted owner-before snapshot revision"):
            verify_interrupted_empty(**trial)

    def test_duplicate_owner_commits_producer_rows_or_worker_receipts_fail(self):
        for location in ("owner", "producer", "worker"):
            with self.subTest(location=location):
                trial = fixture()
                rows = {"owner": trial["evidence"]["ownerReceipts"], "producer": trial["evidence"]["producer"],
                        "worker": trial["run"]["delivery"]["receipts"]}[location]
                rows.append(dict(rows[0]))
                with self.assertRaisesRegex(ValueError, "duplicate"):
                    verify_interrupted_empty(**trial)
        trial = fixture()
        rows = trial["evidence"]["ownerReceipts"]
        rows[1]["idempotencyKey"] = rows[0]["idempotencyKey"]
        with self.assertRaisesRegex(ValueError, "duplicate idempotencyKey"):
            verify_interrupted_empty(**trial)
        trial = fixture()
        rows = trial["evidence"]["ownerReceipts"]
        rows.append({**owner_receipt(3, 13), "climbId": rows[0]["climbId"], "revision": 2})
        with self.assertRaisesRegex(ValueError, "duplicate climbId"):
            verify_interrupted_empty(**trial)
        trial = fixture()
        trial["owner"]["imports"].append(dict(trial["owner"]["imports"][0]))
        with self.assertRaisesRegex(ValueError, "duplicate id"):
            verify_interrupted_empty(**trial)

    def test_exact_interrupted_receipt_and_final_producer_acknowledgement_are_required(self):
        trial = fixture()
        trial["evidence"]["ownerReceipts"][0]["id"] = str(UUID(int=999))
        with self.assertRaisesRegex(ValueError, "exact single owner commit"):
            verify_interrupted_empty(**trial)
        for change in ({"payloadSha256": "b" * 64}, {"idempotencyKey": str(UUID(int=999))},
                       {"revision": 2}, {"deliveredAt": at(7)}, {"receipt": None}):
            with self.subTest(change=change):
                trial = fixture()
                trial["evidence"]["producer"][0].update(change)
                with self.assertRaisesRegex(ValueError, "acknowledgement differs"):
                    verify_interrupted_empty(**trial)
        trial = fixture()
        trial["owner"]["heads"][1]["revision"] = "2"
        with self.assertRaisesRegex(ValueError, "final owner snapshot revision"):
            verify_interrupted_empty(**trial)

    def test_read_only_file_path_retains_evidence_hashes(self):
        trial = fixture()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            args = SimpleNamespace(pdf=root/"source.pdf", fault_marker=root/"fault.jsonl",
                                   interrupted_evidence=root/"evidence.json", copy_receipt=root/"archive.json")
            args.pdf.write_bytes(b"mock")
            trial["archive"]["sizeBytes"] = trial["run"]["archiveReceipt"]["sizeBytes"] = 4
            trial["evidence"]["upload"]["committedBytes"] = 4
            marker = "".join(json.dumps(event) + "\n" for event in trial["events"])
            evidence = json.dumps(trial["evidence"])
            args.fault_marker.write_text(marker)
            args.interrupted_evidence.write_text(evidence)
            args.copy_receipt.write_text(json.dumps(trial["archive"]))
            result = score_interrupted_empty(args, trial["run"], trial["before"], trial["run_after"], trial["owner"])
            self.assertRegex(result["faultMarkerSha256"], r"^[a-f0-9]{64}$")
            self.assertRegex(result["independentEvidenceSha256"], r"^[a-f0-9]{64}$")
            self.assertEqual(args.fault_marker.read_text(), marker)
            self.assertEqual(args.interrupted_evidence.read_text(), evidence)
            args.fault_marker.write_text(marker.rstrip("\n"))
            with self.assertRaisesRegex(ValueError, "JSONL marker is incomplete"):
                score_interrupted_empty(args, trial["run"], trial["before"], trial["run_after"], trial["owner"])


class BaselineArgumentsTest(unittest.TestCase):
    def test_evidence_flags_are_exclusive_to_the_interrupted_empty_mode(self):
        parser = argparse.ArgumentParser()
        add_baseline_arguments(parser)
        paths = ["--fault-marker", "fault.jsonl", "--interrupted-evidence", "audit.json"]
        for mode, supplied in (("empty", []), ("existing", []), ("interrupted-empty", paths)):
            args = parser.parse_args(["--baseline", mode, *supplied])
            check_baseline_arguments(parser, args)
        for mode, supplied in (("interrupted-empty", []), ("interrupted-empty", paths[:2]), ("existing", paths), ("empty", paths)):
            args = parser.parse_args(["--baseline", mode, *supplied])
            with self.subTest(mode=mode, supplied=supplied), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                check_baseline_arguments(parser, args)


if __name__ == "__main__":
    unittest.main()
