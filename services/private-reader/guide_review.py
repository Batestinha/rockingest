"""Private, read-only index review with an exact Platform-authorized outbox.
No reader process can connect to the owner or mark its own delivery successful.
"""
import hashlib
import json
import os
import uuid
from pathlib import Path

from staging import Conflict, connect, dumps, require

ITEM = "native-guide-index"
MANIFEST = Path("/reviews/native-guide-index.json")
OUTBOX = "guide-outbox.sqlite"


def batch(state, actor, op, params, grant):
    require(op in ("item", "prepare", "approve", "publish"), "Unknown index action")
    expected = os.getenv("READER_INDEX_SHA256", "")
    if not expected:
        raise KeyError(ITEM)
    with os.fdopen(os.open(MANIFEST, os.O_RDONLY | os.O_NOFOLLOW), "rb") as stream:
        raw = stream.read(8_000_001)
    if len(raw) > 8_000_000 or hashlib.sha256(raw).hexdigest() != expected:
        raise Conflict("Changed index")
    data = json.loads(raw)
    require(data["contract"] == "rocksuite.reviewed-guide-index.v1"
            and data["mapSha256"] == os.environ.get("READER_GUIDE_MAP_SHA256")
            and data["climbs"] and data["places"], "Unexpected guide index")
    key = str(uuid.UUID(data["idempotencyKey"]))
    decision = dict(id=ITEM, revision=1, sha256=expected)
    if op != "item" and params != decision:
        raise Conflict("Changed index")
    payload = raw.decode("utf8")
    if os.getenv("READER_PUBLISHED_INDEX_SHA256") == expected:
        receipt = os.getenv("READER_INDEX_RECEIPT")
        if receipt != key or op != "item":
            raise Conflict("Guide index already delivered")
        return dict(id=ITEM, title="Native Explorer import", subtitle="Guide index",
                    status="Published", facts=[], citations=[], links=[],
                    seal=dict(payload=payload, sha256=expected, revision=1, approved=False,
                              live=False, blockers=[], queued=False, receipt=receipt))
    outbox = state.parent / OUTBOX
    prior = None
    if op in ("approve","publish"):
        require(isinstance(grant,dict) and grant.get("contract") == "platform.approved-delivery.v1"
                and grant.get("applicationKey") == "climbing-ingest" and grant.get("destination") == "rockdb"
                and grant.get("approvingUserId") == actor and grant.get("payloadSha256") == expected
                and grant.get("idempotencyKey") == key and str(uuid.UUID(grant["id"])) == grant["id"],
                "Incorrect grant")
        with connect(outbox,"rwc") as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS decisions (
                digest TEXT PRIMARY KEY, authorization TEXT NOT NULL, queued INTEGER NOT NULL DEFAULT 0,
                created TEXT DEFAULT CURRENT_TIMESTAMP)""")
            if op == "approve":
                db.execute("INSERT OR IGNORE INTO decisions(digest,authorization) VALUES (?,?)",
                           (expected,dumps(grant)))
            prior = db.execute("SELECT authorization, queued FROM decisions WHERE digest=?",(expected,)).fetchone()
            if not prior or json.loads(prior[0]) != grant:
                raise Conflict("Only the original reviewer may queue this index")
            if op == "publish":
                db.execute("UPDATE decisions SET queued=1 WHERE digest=? AND queued=0",(expected,))
    if outbox.is_file():
        with connect(outbox,"ro") as db:
            prior=db.execute("SELECT authorization, queued FROM decisions WHERE digest=?",(expected,)).fetchone()
    approved = bool(prior)
    queued = bool(prior and prior[1])
    if op == "prepare":
        if prior and json.loads(prior[0])["approvingUserId"] != actor:
            raise Conflict("Different reviewer")
        return dict(**decision, payload=payload, approved=approved, live=True, idempotencyKey=key)
    return dict(id=ITEM, title="Native Explorer import", subtitle="Guide index",
                status="Queued" if queued else "Awaiting review", facts=[], citations=[], links=[],
                seal=dict(payload=payload, sha256=expected, revision=1, approved=approved, live=True,
                          blockers=[], queued=queued))
