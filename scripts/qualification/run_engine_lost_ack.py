#!/usr/bin/env python3
"""Run the isolated engine, lose one climb acknowledgement, and restart the engine.

Run inside the foreground qualification environment with its ordinary engine
configuration. --source-sha256 selects the original bytes, so the engine can
start before upload. --source-version-id and --climb-id can narrow the match.
--after-acknowledgements selects the number of already acknowledged climbs.
--marker names a new JSONL file in a writable evidence directory.
"""
import argparse
from datetime import datetime, timezone
import fcntl
from functools import partial
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
import selectors
import signal
import subprocess
import sys
import threading
import time
from uuid import UUID

import managed_lost_ack as managed


DEFAULT_FAULT_TIMEOUT_SECONDS = 7200
MAX_FAULT_EVENT_BYTES = 128 * 1024
MAX_ACKNOWLEDGEMENTS = 1024
IDENTITY = ("idempotencyKey", "climbId", "revisionId", "revision", "operation")
RECEIPT_IDENTITY = (*IDENTITY, "payloadSha256")


def now():
    return datetime.now(timezone.utc).isoformat()


def guarded_database():
    from rockingest_engine import source_imports
    from rockingest_engine.db import connect

    with connect(5000) as db:
        source_imports.check_lane(db)


def receipt_matches(receipt, delivery):
    return isinstance(receipt, dict) and all(
        receipt.get(key) == delivery[key] for key in RECEIPT_IDENTITY
    )


def acknowledgement_prefix(rows):
    """Bind the exact sealed receipts and their producer acknowledgement times."""
    acknowledgements = []
    for row in sorted(rows, key=lambda row: row["idempotencyKey"]):
        acknowledged = row["deliveredAt"]
        if isinstance(acknowledged, str):
            acknowledged = datetime.fromisoformat(acknowledged)
        if acknowledged.utcoffset() is None or not receipt_matches(row["receipt"], row):
            raise ValueError("invalid acknowledged prefix receipt")
        acknowledgements.append({"receipt": row["receipt"],
                                 "deliveredAt": acknowledged.astimezone(timezone.utc).isoformat()})
    canonical = json.dumps(acknowledgements, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return {"count": len(acknowledgements), "sha256": sha256(canonical.encode()).hexdigest()}


def acknowledged_count(delivery, limit):
    from rockingest_engine.db import connect

    with connect(5000) as db:
        return db.execute("""SELECT count(*) AS count FROM (
            SELECT DISTINCT climb_id FROM climb_outbox WHERE source_id=%s AND version_id=%s
                AND state='delivered' AND receipt IS NOT NULL AND delivered_at IS NOT NULL LIMIT %s
        ) acknowledged""", (delivery["sourceId"], delivery["sourceVersionId"], limit)).fetchone()["count"]


def intercept(send, checked_json, args, report, count=acknowledged_count):
    target = getattr(args, "after_acknowledgements", 0)

    def send_and_interrupt(client, origin, headers, payload, payload_sha256):
        response = send(client, origin, headers, payload, payload_sha256)
        if (not response.is_success or payload.get("operation") != "UPSERT"
                or payload.get("sourceSha256") != args.source_sha256
                or args.source_version_id and payload.get("sourceDocumentId") != args.source_version_id
                or args.climb_id and payload.get("climbId") != args.climb_id):
            return response
        response_at = now()
        try:
            receipt = checked_json(response)
        except (ValueError, RuntimeError):
            return response
        delivery = {
            **{key: payload[key] for key in IDENTITY},
            "sourceId": payload["sourceId"],
            "sourceVersionId": payload["sourceDocumentId"],
            "sourceSha256": payload["sourceSha256"],
            "payloadSha256": payload_sha256,
        }
        if not receipt_matches(receipt, delivery):
            return response
        if target and count(delivery, target + 1) < target:
            return response
        report({
            "workerPid": os.getpid(),
            "responseAt": response_at,
            "responseStatus": response.status_code,
            "responsePath": response.request.url.path,
            "delivery": delivery,
            "receipt": receipt,
        })
        raise RuntimeError("qualification report unexpectedly returned")

    return send_and_interrupt


def fault_worker(args):
    guarded_database()
    from rockingest_engine import climb_assembly
    from rockingest_engine.delivery import checked_json
    from rockingest_engine.main import main as engine_main

    os.set_inheritable(args.worker_fd, False)
    with os.fdopen(args.worker_fd, "w", encoding="utf-8") as events:
        lock = threading.Lock()

        def park_at_response(event):
            # Keep the caller inside send_contribution until the parent verifies the loss and kills us.
            with lock:
                events.write(json.dumps(event) + "\n")
                events.flush()
                threading.Event().wait()

        climb_assembly.send_contribution = intercept(climb_assembly.send_contribution, checked_json, args, park_at_response)
        sys.argv[1:] = []
        engine_main()


def outbox_identity(row):
    return {
        "idempotencyKey": str(row["id"]), "climbId": row["climb_id"], "revisionId": row["revision_id"],
        "revision": row["revision"], "operation": row["operation"], "payloadSha256": row["payload_sha256"],
        "sourceId": str(row["source_id"]), "sourceVersionId": str(row["version_id"]), "sourceSha256": row["sha256"],
    }


def read_outbox(db, key):
    return db.execute("""SELECT o.id,o.climb_id,o.revision,o.payload_sha256,o.source_id,o.version_id,
                   o.state,o.receipt,o.delivered_at,o.payload->>'revisionId' AS revision_id,
                   o.payload->>'operation' AS operation,v.sha256,
                   v.current AND s.retired_at IS NULL AS current_edition
            FROM climb_outbox o JOIN versions v ON v.id=o.version_id AND v.source_id=o.source_id
            JOIN sources s ON s.id=v.source_id WHERE o.id=%s""", (key,)).fetchone()


def validate_identity(event, owner_receipt, row):
    delivery = event["delivery"]
    if owner_receipt != event["receipt"] or not receipt_matches(owner_receipt, delivery):
        raise RuntimeError("saved owner receipt differs from the successful contribution")
    if (row is None or row["state"] not in ("pending", "waiting") or row["receipt"] is not None
            or row["delivered_at"] is not None):
        raise RuntimeError("producer outbox row is missing or no longer awaits acknowledgement")
    if outbox_identity(row) != delivery:
        raise RuntimeError("unacknowledged producer outbox row differs from the successful contribution")


def verify_prefix(rows, target, delivery, accepted_at):
    if len(rows) != target or len({row["climbId"] for row in rows}) != target:
        raise RuntimeError("expected exactly the requested number of distinct producer acknowledgements")
    if any(row["climbId"] == delivery["climbId"] or row["operation"] != "UPSERT"
           or row["deliveredAt"] is None or row["deliveredAt"] > accepted_at for row in rows):
        raise RuntimeError("the successful contribution does not follow the acknowledged prefix")
    return acknowledgement_prefix(rows)


def verify_boundary(event, target=0):
    import httpx

    from rockingest_engine import climb_assembly, source_imports
    from rockingest_engine.db import connect
    from rockingest_engine.delivery import checked_json, token

    if not 200 <= event["responseStatus"] < 300 or not event["responsePath"].endswith((
            "/v1/climbing/climb-deliveries", "/v1/climbing/climb-delivery-commit")):
        raise RuntimeError("fault witness did not come from a successful contribution or paged commit")
    delivery = event["delivery"]
    key = delivery["idempotencyKey"]
    origin = os.environ["ROCKDB_APPROVED_DELIVERY_ORIGIN"]
    with httpx.Client(timeout=15, follow_redirects=False) as client:
        saved = checked_json(client.get(
            f"{origin}/v1/climbing/climb-deliveries/{key}/receipt",
            params={"payloadSha256": delivery["payloadSha256"]},
            headers={"authorization": "Bearer " + token("ROCKDB_APPROVED_DELIVERY_TOKEN_FILE")},
        ))
    climb_assembly.compiler("receipt", saved)
    with connect(5000) as db:
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        source_imports.check_lane(db)
        row = read_outbox(db, key)
        validate_identity(event, saved, row)
        prior = db.execute("""SELECT id::text AS "idempotencyKey", climb_id AS "climbId",
                   payload->>'revisionId' AS "revisionId", revision, payload->>'operation' AS operation,
                   payload_sha256 AS "payloadSha256", receipt, delivered_at AS "deliveredAt"
            FROM climb_outbox WHERE source_id=%s AND version_id=%s AND state='delivered' LIMIT %s""",
            (delivery["sourceId"], delivery["sourceVersionId"], target + 1)).fetchall()
    prefix = verify_prefix(prior, target, delivery, datetime.fromisoformat(saved["receivedAt"]))
    return {"verifiedAt": now(), "state": row["state"], "receipt": None, "deliveredAt": None,
            "acknowledgedPrefix": prefix}


def append_event(marker, name, **details):
    marker.write(json.dumps({"event": name, "at": now(), **details}) + "\n")
    marker.flush()
    os.fsync(marker.fileno())


def read_fault_event(fd, deadline):
    buffer = bytearray()
    with selectors.DefaultSelector() as selector:
        selector.register(fd, selectors.EVENT_READ)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                reason = "incomplete fault witness" if buffer else "no fault witness"
                raise TimeoutError(f"{reason} before the observation deadline")
            if not selector.select(min(remaining, 60)) or time.monotonic() >= deadline:
                continue
            # Read available bytes. A partial write must not block waiting for a newline.
            chunk = os.read(fd, 65536)
            if not chunk:
                raise EOFError("fault witness pipe closed before a complete event")
            buffer.extend(chunk)
            if len(buffer) > MAX_FAULT_EVENT_BYTES:
                raise RuntimeError("fault witness exceeds the event size limit")
            end = buffer.find(b"\n")
            if end >= 0:
                return json.loads(buffer[:end])


def await_fault_event(pipe, worker, timeout, deadline, emit):
    try:
        return read_fault_event(pipe.fileno(), deadline)
    except TimeoutError as error:
        emit("fault_timeout", workerPid=worker.pid, timeoutSeconds=timeout, reason=str(error))
        raise RuntimeError(f"engine {worker.pid}: {error} ({timeout:g}s)") from None
    except EOFError as error:
        # A normal child exit can close the pipe just before its process status becomes available.
        try:
            status = worker.wait(timeout=max(0, min(0.1, deadline - time.monotonic())))
        except subprocess.TimeoutExpired:
            reason = f"engine {worker.pid} closed the fault witness pipe while still running"
        else:
            reason = f"engine {worker.pid} exited before the fault (status {status})"
        emit("fault_observation_failed", workerPid=worker.pid, reason=f"{reason}: {error}")
        raise RuntimeError(reason) from None


def stop_worker(worker):
    if worker is not None and worker.poll() is None:
        worker.terminate()
        try:
            worker.wait(timeout=10)
        except subprocess.TimeoutExpired:
            worker.kill()
            worker.wait()


def arm_binding(args):
    return {"sourceSha256": args.source_sha256, "sourceVersionId": args.source_version_id,
            "climbId": args.climb_id, "timeoutSeconds": args.fault_timeout_seconds,
            "afterAcknowledgements": args.after_acknowledgements}


def interrupt_once(args, emit, incarnation=None):
    worker = None
    read_fd, write_fd = os.pipe()
    command = [sys.executable, "-B", str(Path(__file__).resolve()), *sys.argv[1:], "--worker-fd", str(write_fd)]
    try:
        with os.fdopen(read_fd, "rb") as pipe:
            try:
                worker = subprocess.Popen(command, env=os.environ.copy(), pass_fds=(write_fd,))
            finally:
                os.close(write_fd)
            timeout = args.fault_timeout_seconds
            deadline = time.monotonic() + timeout
            service = {"incarnation": incarnation} if incarnation else {}
            emit("armed", workerPid=worker.pid, **arm_binding(args), **service)
            event = await_fault_event(pipe, worker, timeout, deadline, emit)
        if event["workerPid"] != worker.pid or worker.poll() is not None:
            raise RuntimeError(f"engine {worker.pid} was unavailable at the reported fault (status {worker.poll()})")
        producer = verify_boundary(event, args.after_acknowledgements)
        if worker.poll() is not None:
            raise RuntimeError(f"engine {worker.pid} exited before deliberate interruption (status {worker.returncode})")
        emit("owner_accepted_before_producer_ack", **event, producer=producer)
        killed_at = now()
        worker.kill()
        status = worker.wait()
        if status != -signal.SIGKILL:
            raise RuntimeError(f"engine {worker.pid} exited unexpectedly (status {status})")
        if incarnation:
            service["plannedExitCode"] = managed.EXIT_AFTER_KILL
        emit("worker_killed", workerPid=worker.pid, faultAt=killed_at, returnCode=status, **service)
    finally:
        stop_worker(worker)


def ordinary_command():
    return [sys.executable, "-B", "-m", "rockingest_engine.main"]


def supervise(args, marker):
    interrupt_once(args, partial(append_event, marker))
    worker = None
    try:
        worker = subprocess.Popen(ordinary_command(), env=os.environ.copy())
        append_event(marker, "worker_restarted", workerPid=worker.pid)
        raise RuntimeError(f"restarted engine {worker.pid} exited (status {worker.wait()})")
    finally:
        stop_worker(worker)


def verify_reentry_source(witness):
    from rockingest_engine import source_imports
    from rockingest_engine.db import connect

    delivery = witness["delivery"]
    with connect(5000) as db:
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        source_imports.check_lane(db)
        row = read_outbox(db, delivery["idempotencyKey"])
    if row is None or not row["current_edition"] or outbox_identity(row) != delivery:
        raise ValueError("the managed attempt's exact interrupted envelope or current edition differs")
    if not ((row["state"] in ("pending", "waiting") and row["receipt"] is None and row["delivered_at"] is None)
            or (row["state"] == "delivered" and row["receipt"] == witness["receipt"] and row["delivered_at"] is not None)):
        raise ValueError("the managed attempt no longer has the exact pending or acknowledged contribution")


def managed_reentry(args, incarnation, marker, journal):
    _, events = managed.read_marker(marker, len(managed.PHASES))
    managed.validate_managed_phases(events, args.supervised_attempt)
    armed, witness, killed = events[:3]
    delivery = witness["delivery"]
    producer = witness["producer"]
    if (any(armed[key] != value for key, value in arm_binding(args).items())
            or delivery["sourceSha256"] != args.source_sha256
            or args.source_version_id not in (None, delivery["sourceVersionId"])
            or args.climb_id not in (None, delivery["climbId"])
            or incarnation == armed["incarnation"] or incarnation["hostname"] != armed["incarnation"]["hostname"]
            or not receipt_matches(witness["receipt"], delivery) or producer["state"] not in ("pending", "waiting")
            or producer["receipt"] is not None or producer["deliveredAt"] is not None
            or producer["acknowledgedPrefix"]["count"] != args.after_acknowledgements):
        raise ValueError("the armed source selection or replacement service incarnation differs")
    verify_reentry_source(witness)

    if len(events) == 3:
        if journal.exists():
            raise ValueError("later service incarnations precede the first restart")
        current = verify_boundary(witness, args.after_acknowledgements)
        if current["acknowledgedPrefix"] != producer["acknowledgedPrefix"]:
            raise ValueError("the pending boundary no longer has the exact acknowledged prefix")
        write = managed.EventWriter(marker, args.supervised_attempt, now, killed["eventSha256"])
        write("worker_restarted", workerPid=incarnation["processPid"], incarnation=incarnation)
        return

    reentries = managed.read_marker(journal, managed.MAX_REENTRIES)[1] if journal.exists() else []
    seen = managed.validate_reentries(events, reentries)
    if incarnation == seen[-1]:
        return
    if incarnation in seen or len(reentries) >= managed.MAX_REENTRIES:
        raise ValueError("managed lost-ack service incarnation is repeated or exceeds its bound")
    previous = (reentries[-1] if reentries else events[-1])["eventSha256"]
    write = managed.EventWriter(journal, args.supervised_attempt, now, previous)
    write("ordinary_reentry", ordinal=len(seen), incarnation=incarnation)


def run_managed(args):
    marker = args.marker
    journal = managed.journal_path(marker)
    lock_path = marker.with_name(marker.name + ".lock")
    try:
        fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
        new_attempt = True
    except FileExistsError:
        fd = os.open(lock_path, os.O_RDWR)
        new_attempt = False
    with os.fdopen(fd, "rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        incarnation = managed.process_incarnation()
        if not marker.exists():
            if not new_attempt or journal.exists():
                raise ValueError("the reserved managed lost-ack attempt is missing its marker")
            # Reserve the attempt before a child can run. A crash before arming fails closed.
            with os.fdopen(os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as stream:
                os.fsync(stream.fileno())
            managed.sync_parent(marker)
            write = managed.EventWriter(marker, args.supervised_attempt, now)
            interrupt_once(args, write, incarnation)
            return managed.EXIT_AFTER_KILL
        managed_reentry(args, incarnation, marker, journal)
        os.set_inheritable(lock.fileno(), True)
        command = ordinary_command()
        os.execv(command[0], command)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-sha256", required=True, help="SHA-256 of the uploaded original")
    parser.add_argument("--source-version-id", type=UUID, help="narrow the fault to a registered edition")
    parser.add_argument("--climb-id", help="narrow the fault to one climb")
    parser.add_argument("--marker", type=Path, required=True, help="private durable JSONL witness file")
    parser.add_argument("--supervised-attempt", type=UUID,
                        help="leave replacement to the service manager with this durable attempt ID")
    parser.add_argument("--after-acknowledgements", type=int, default=0,
                        help="number of distinct climbs already acknowledged in this edition (default 0)")
    parser.add_argument("--fault-timeout-seconds", type=float, default=DEFAULT_FAULT_TIMEOUT_SECONDS,
                        help="maximum wait for a complete fault witness (default %(default)s seconds)")
    parser.add_argument("--worker-fd", type=int, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not re.fullmatch(r"[a-f0-9]{64}", args.source_sha256):
        parser.error("--source-sha256 requires 64 lowercase hexadecimal characters")
    if not math.isfinite(args.fault_timeout_seconds) or args.fault_timeout_seconds <= 0:
        parser.error("--fault-timeout-seconds requires a finite positive number")
    if not 0 <= args.after_acknowledgements <= MAX_ACKNOWLEDGEMENTS:
        parser.error(f"--after-acknowledgements requires an integer from 0 to {MAX_ACKNOWLEDGEMENTS}")
    if args.source_version_id is not None:
        args.source_version_id = str(args.source_version_id)
    if args.worker_fd is not None:
        fault_worker(args)
        return
    guarded_database()
    signal.signal(signal.SIGTERM, lambda _signum, _frame: sys.exit(128 + signal.SIGTERM))
    signal.signal(signal.SIGINT, lambda _signum, _frame: sys.exit(128 + signal.SIGINT))
    if args.supervised_attempt is not None:
        args.supervised_attempt = str(args.supervised_attempt)
        try:
            raise SystemExit(run_managed(args))
        except (ValueError, KeyError, TypeError, OSError, RuntimeError) as error:
            print(f"managed lost-ack worker: {error}", file=sys.stderr)
            raise SystemExit(2) from None
    with open(args.marker, "x", encoding="utf-8", opener=lambda path, flags: os.open(path, flags, 0o600)) as marker:
        supervise(args, marker)


if __name__ == "__main__":
    main()
