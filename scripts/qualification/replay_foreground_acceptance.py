"""Interrupt an isolated foreground delivery after owner acceptance, then replay it."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys

import httpx

from foreground_boulder_guide import deliver_ready, save
from foreground_delivery import deliver
from rockingest_engine import climb_assembly
from rockingest_engine.db import connect
from rockingest_engine.delivery import checked_json, token


def read(path):
    return json.loads(path.read_bytes())


def interrupt(run, climb):
    original_send = climb_assembly.send_contribution
    posted = {}

    def send(client, origin, headers, body, digest):
        response = original_send(client, origin, headers, body, digest)
        if response.is_success:
            posted.update(id=body["idempotencyKey"], digest=digest)
        return response

    def exit_before_local_commit(db, row, receipt):
        if (str(row["id"]) != posted.get("id") or row["payload_sha256"] != posted.get("digest")
                or receipt["payloadSha256"] != posted["digest"]):
            raise RuntimeError("fault point requires a newly accepted real POST")
        os._exit(78)

    climb_assembly.send_contribution = send
    climb_assembly.accepted = exit_before_local_commit
    report = read(run/"run.json")
    result = deliver_ready(report["sourceId"], report["versionId"], read(run/"checked-fields.json"),
                           read(run/"source-reading.json"), read(run/"checked-appearances.json"),
                           report["context"], climb_id=climb)
    raise RuntimeError(f"fault point not reached: {result['refusals']}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--climb-id")
    parser.add_argument("--interrupt", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    version = read(args.run/"run.json")["versionId"]
    with connect() as db:
        if db.execute("SELECT current_setting('rockingest.qualification', true) AS mode").fetchone()["mode"] != "foreground":
            raise ValueError("requires an isolated foreground qualification database")
        pending = db.execute("""SELECT DISTINCT climb_id FROM climb_outbox WHERE version_id=%s
            AND state IN ('pending','waiting') ORDER BY climb_id""", (version,)).fetchall()
    if args.interrupt:
        interrupt(args.run, args.climb_id)
    if args.output.exists():
        raise ValueError("preserve the previous replay observation")
    source = read(args.run/"run.json")["sourceId"]
    before = {row["id"] for row in climb_assembly.snapshot(source)["imports"]}
    candidate = next((row["climb_id"] for row in pending if row["climb_id"] not in before
                      and (not args.climb_id or row["climb_id"] == args.climb_id)), None)
    if not candidate:
        raise ValueError("no sealed, previously unimported candidate")
    proc = subprocess.run([sys.executable, "-B", __file__, "--interrupt", "--run", str(args.run),
                           "--output", str(args.output), "--climb-id", candidate], timeout=130)
    if proc.returncode != 78:
        raise RuntimeError(f"delivery process exited with {proc.returncode} before the chosen fault point")
    with connect() as db:
        row, = db.execute("""SELECT id,payload_sha256,state,receipt FROM climb_outbox WHERE version_id=%s
            AND climb_id=%s AND state IN ('pending','waiting')""", (version, candidate)).fetchall()
    if row["receipt"] is not None:
        raise ValueError("an acknowledgement already exists locally")
    key = str(row["id"])
    with httpx.Client(timeout=15, follow_redirects=False) as client:
        receipt = checked_json(client.get(os.environ["ROCKDB_APPROVED_DELIVERY_ORIGIN"] +
            f"/v1/climbing/climb-deliveries/{key}/receipt", params={"payloadSha256":row["payload_sha256"]},
            headers={"authorization":"Bearer "+token("ROCKDB_APPROVED_DELIVERY_TOKEN_FILE")}))
    if (receipt["climbId"], receipt["idempotencyKey"], receipt["payloadSha256"]) != (candidate, key, row["payload_sha256"]):
        raise ValueError("owner's saved receipt differs from the interrupted delivery")
    recovered = deliver(version, climb_id=candidate)
    with connect() as db:
        local = db.execute("SELECT state,receipt FROM climb_outbox WHERE id=%s", (key,)).fetchone()
    matches = [v for v in climb_assembly.snapshot(source)["imports"] if v["id"] == candidate]
    if (recovered["posts"] or len(recovered["receipts"]) != 1 or recovered["refusals"]
            or local["state"] != "delivered" or local["receipt"] != receipt or len(matches) != 1):
        raise ValueError("replay failed to recover the exact receipt once")
    result = dict(observedAt=datetime.now(timezone.utc).isoformat(), sourceId=source, sourceVersionId=version,
                  climbId=candidate, deliveryId=key, payloadSha256=row["payload_sha256"], ownerRevision=receipt["revision"],
                  receiverConfirmedBeforeReplay=True, interruptedExitCode=proc.returncode,
                  localStateAfterInterruption=row["state"], localReceiptAfterInterruption=None,
                  recoveryPosts=recovered["posts"], localStateAfterReplay=local["state"], matchingOwnerImports=len(matches))
    save(args.output, result)
    print(json.dumps(result))


if __name__ == "__main__":
    main()
