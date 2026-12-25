"""Private RockDB adapter for a commissioned copy of a reader staging database.

The WSGI app accepts only the Platform bridge. No HTTP method can supply a
contribution, grant itself access, read the experiment's filesystem, or send
an unapproved draft to RockExplorer. Import the app behind the internal HTTPS listener.
"""
from __future__ import annotations

import os
import hashlib
import hmac
import json
import re
import sqlite3
import uuid
from http import HTTPStatus
from typing import Protocol

from matches import shortlist
from manual import Manual
from staging import Conflict, EMPTY, connect, dumps, require

STAGES = ("sources", "reconstruction", "drafts", "reconciliation", "publication", "history")
SCHEMA = """
CREATE TABLE IF NOT EXISTS review_actors(
 key TEXT, version INTEGER, actor TEXT NOT NULL, PRIMARY KEY(key,version),
 FOREIGN KEY(key,version) REFERENCES changes(key,version));
CREATE TABLE IF NOT EXISTS release_decisions(
 key TEXT, version INTEGER, digest TEXT, approval TEXT NOT NULL, receipt TEXT,
 PRIMARY KEY(key,version), FOREIGN KEY(key,version) REFERENCES changes(key,version));
"""


class Publisher(Protocol):
    """Owned by rehabilitation. Prepare must independently validate identity,
    evidence, completeness, service seals and every source binding.
    Send must revalidate them and return the verified owner receipt."""
    live: bool

    def prepare(self, key: str, version: int, evidence: dict, correction: dict) -> str: ...
    def send(self, payload: str, approval: dict) -> dict: ...


def text(value, maximum):
    require(isinstance(value, str) and len(value) <= maximum and
            not re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff]", value), "Invalid text")
    return value.strip()


def summary(row):
    title = row["name"] or row["label"] or row["kind"]
    return dict(id=row["key"], title=title, subtitle=row["source"],
                status=", ".join(row["issues"]) or row["kind"])


def current(c, key):
    table = "book_inventory" if key.startswith("book-") and c.execute(
        "SELECT 1 FROM sqlite_master WHERE type='view' AND name='book_inventory'").fetchone() else "evidence"
    row = c.execute(f"SELECT summary, original FROM {table} WHERE key=?", (key,)).fetchone()
    if not row:
        raise KeyError(key)
    changes = [dict(**json.loads(p), revision=v, at=stamp, actor=actor or "Private reader")
               for v, stamp, p, actor in c.execute("""
                 SELECT version, created, proposal, actor FROM changes
                 LEFT JOIN review_actors USING(key,version)
                 WHERE key=? ORDER BY version DESC LIMIT 100""", (key,))]
    for entry in changes:
        if entry["state"] == "held":
            entry["state"] = "aside"
    return json.loads(row[0]), json.loads(row[1]), changes


def correct(c, actor, p):
    require(set(p) == {"id", "revision", *EMPTY}, "Invalid correction")
    key = text(p["id"], 1000)
    _, _, changes = current(c, key)
    previous = changes[0] if changes else dict(**EMPTY, revision=0)
    if p["revision"] != previous["revision"]:
        raise Conflict("Changed draft")
    edit = {k: text(p[k], size) for k, size in (("name", 240), ("grade", 80), ("note", 2000), ("state", 12))}
    require(edit["state"] in ("aside", "checked", "open"), "Unknown state")
    if all(previous[k] == edit[k] for k in EMPTY):
        return
    if edit["state"] == "aside":
        edit["state"] = "held"
    v = p["revision"] + 1
    c.execute("INSERT INTO changes(key,version,proposal) VALUES(?,?,?)", (key, v, dumps(edit)))
    c.execute("INSERT INTO review_actors VALUES(?,?,?)", (key, v, actor))


def detail(c, key, stage, intake=None):
    row, original, changes = current(c, key)
    reading = original["reading"]
    facts = [{"label": label, "value": ", ".join(row[field])}
             for label, field in (("Sector", "sectors"), ("Rock", "rocks"), ("Grades", "grades"),
                                  ("Open questions", "issues")) if row[field]]
    if intake and key in intake.notes:
        _, row, annotations = intake.notes[key]
        facts.extend(annotations)
    if stage == "sources":
        if row.get("label"):
            facts.append(dict(label="Printed label", value=str(row["label"])))
        facts.append(dict(label="Observations", value=str(len(reading["observations"]))))
    if stage == "reconstruction":
        for field, title in (("printedLabel", "Printed label"), ("kind", "Interpreted kind"),
                             ("start", "Start"), ("finish", "Finish"), ("description", "Interpretation")):
            value = reading.get("fields", {}).get(field)
            if value and isinstance(value, (str, int)):
                facts.append(dict(label=title, value=str(value)[:4000]))
        if original.get("held"):
            facts.append(dict(label="Held for review", value=str(original["held"])[:2000]))
        for source in reading["observations"].values():
            place = [source.get(k) for k in ("sector", "block", "name")]
            if sum(bool(part) for part in place) > 1:
                facts.append(dict(label="Proposed placement", value=" › ".join(str(part) for part in place if part)))
    if changes and stage in ("reconciliation", "publication"):
        proposal = changes[0]
        facts.extend(dict(label=label, value=proposal[k]) for k,label in (
            ("name","Proposed name"), ("grade","Proposed grade"), ("note","Reviewer note")) if proposal[k])
    citations = []
    for ref, observation in list(reading["observations"].items())[:100]:
        parts = [str(observation.get(k) or "") for k in ("name", "grade", "sector", "block", "description", "detail", "text")]
        citations.append(dict(source=row["source"], location=str(observation.get("page") or ref),
                              text=" · ".join(filter(None, parts))[:4000]))
    links = [dict(id=key, stage=s, title=s.capitalize()) for s in STAGES if s != stage]
    if original.get("book") and key.startswith("book-"):
        facts.extend([dict(label="Guide", value=original["book"]),
                      dict(label="Printed number", value=row.get("label") or "Unknown"),
                      dict(label="Source SHA-256", value=original["sha256"])])
        for peer in original["peers"]:
            links.append(dict(id=peer, stage="drafts", title="Compare source row " + peer.split("/")[-1]))
    if stage == "reconciliation" and row["name"]:
        # Reuse the private reader's normalization, uncertainty and comparison rules.
        # Neither a name match nor a trial identity establishes a physical relationship.
        table = "inventory" if intake else "evidence"
        rows = [json.loads(s) for s, in c.execute(f"SELECT summary FROM {table} ORDER BY key")]
        by_key = {candidate["key"]:candidate for candidate in rows}
        candidates = shortlist([row], rows, between_sources=True).get(key, [])
        facts.append(dict(label="Cross-source name suggestions", value=str(len(candidates))))
        for match in candidates[:25]:
            other = by_key[match["key"]]
            title = other["source"] + " · " + other["name"]
            facts.append(dict(label=title, value=" · ".join(k.capitalize() + " " + match[k]
                                                           for k in ("sector", "rock", "grade"))))
            links.append(dict(id=other["key"], stage=stage, title=title))
    return dict(**summary(row), facts=facts, citations=citations, links=links,
                edit=changes[0] if changes else dict(**EMPTY, revision=0, actor="", at=""),
                history=changes, _original=original)


def publication(c, item, publisher):
    key, edit = item["id"], item["edit"]
    revision = edit["revision"]
    seal = dict(payload="", sha256="", revision=revision, approved=False, live=False, blockers=[])
    if isinstance(publisher, Manual):
        row = current(c,key)[0]
        return publisher.seal(c,item,row)
    if edit["state"] != "checked":
        seal["blockers"].append("Review the draft first.")
    if not publisher:
        seal["blockers"].append("The verified delivery service is unavailable.")
    if seal["blockers"]:
        return seal
    payload = publisher.prepare(key, revision, item["_original"], edit)
    require(isinstance(payload, str) and 0 < len(payload.encode()) <= 8_000_000, "Invalid contribution")
    data = json.loads(payload)
    require(data["contract"] == "rocksuite.source-contribution.v2" and data["schemaVersion"] == 2
            and data["operation"] == "UPSERT" and data["approvals"] and data["records"]
            and data["sourceSha256"] == item["_original"]["sha256"]
            and str(uuid.UUID(data["idempotencyKey"])) == data["idempotencyKey"], "Invalid contribution")
    digest = hashlib.sha256(payload.encode()).hexdigest()
    prior = c.execute("SELECT digest, receipt FROM release_decisions WHERE key=? AND version=?",
                      (key, revision)).fetchone()
    if prior and prior[0] != digest:
        raise Conflict("Evidence changed")
    seal.update(sha256=digest, payload=payload, approved=bool(prior), live=publisher.live is True)
    if prior and prior[1]:
        seal["receipt"] = json.loads(prior[1])["id"]
    return seal


def decide(c, actor, op, p, seal, grant, publisher):
    if seal.get("receipt") and isinstance(publisher,Manual):
        raise Conflict("Already published")
    if seal["blockers"] or (p["revision"], p["sha256"]) != (seal["revision"], seal["sha256"]):
        raise Conflict("Stale decision")
    data = json.loads(seal["payload"])
    identity = (p["id"], p["revision"])
    if op == "prepare":
        return dict(**p, payload=seal["payload"], idempotencyKey=data["idempotencyKey"],
                    live=seal["live"], approved=seal["approved"])
    require(isinstance(grant, dict) and grant.get("contract") == "platform.approved-delivery.v1"
            and grant.get("applicationKey") == "climbing-ingest" and grant.get("destination") == "rockdb"
            and grant.get("approvingUserId") == actor and grant.get("payloadSha256") == seal["sha256"]
            and grant.get("idempotencyKey") == data["idempotencyKey"] and grant.get("id"), "Wrong grant")
    if op == "approve":
        c.execute("""INSERT INTO release_decisions(key,version,digest,approval) VALUES(?,?,?,?)
                     ON CONFLICT(key,version) DO NOTHING""", (*identity, seal["sha256"], dumps(grant)))
    prior = c.execute("SELECT approval, receipt FROM release_decisions WHERE key=? AND version=?", identity).fetchone()
    if not prior or json.loads(prior[0]) != grant:
        raise Conflict("Approve the current revision first")
    seal["approved"] = True
    if op == "publish" and not prior[1]:
        require(seal["live"], "Publication disabled")
        # Serialize correction vs delivery. The commissioned adapter must impose a short deadline.
        # A lost response retries the same immutable owner key and bytes.
        receipt = publisher.send(seal["payload"], grant)
        require(receipt.get("schemaVersion") == 1 and receipt.get("contract") == "rocksuite.climb-receipt.v1"
                and receipt["complete"] is True and str(uuid.UUID(receipt["id"])) == receipt["id"]
                and re.fullmatch(r"[0-9]+",receipt["through"])
                and receipt["payloadSha256"] == seal["sha256"] and receipt.get("id")
                and all(receipt[k] == data[k] for k in ("idempotencyKey","climbId","revisionId","revision","operation")),
                "Owner receipt mismatch")
        c.execute("UPDATE release_decisions SET receipt=? WHERE key=? AND version=?", (dumps(receipt), *identity))
        seal["receipt"] = receipt["id"]



GUIDE_MAP = "/reviews/guide-map-v1.json"


def guide_pins():
    """Only serve the commissioned snapshot to the existing reader audience."""
    seal = os.getenv("READER_GUIDE_MAP_SHA256", "")
    if not seal:
        return []
    with os.fdopen(os.open(GUIDE_MAP, os.O_RDONLY | os.O_NOFOLLOW), "rb") as stream:
        raw = stream.read(4_000_001)
    require(len(raw) <= 4_000_000 and hashlib.sha256(raw).hexdigest() == seal,
            "Invalid guide snapshot")
    data = json.loads(raw)
    require(data["version"] == 1 and 0 < len(data["pins"]) <= 2000, "Invalid map")
    seen = set()
    for pin in data["pins"]:
        require(set(pin) == {"id", "title", "source", "kind", "lat", "lon", "cite", "keys"}
                and re.fullmatch(r"[a-z0-9-]{1,60}", pin["id"]) and pin["id"] not in seen
                and all(isinstance(pin[k], str) and 0 < len(pin[k]) <= 240
                        for k in ("title", "source", "cite"))
                and pin["kind"] in ("rock", "crag", "parking", "overview", "sector")
                and all(type(pin[k]) in (float, int) for k in ("lat", "lon"))
                and -85 <= pin["lat"] <= 85 and -180 <= pin["lon"] <= 180
                and isinstance(pin["keys"], list) and pin["keys"]
                and all(isinstance(k, str) and 0 < len(k) <= 1000 for k in pin["keys"])
                and len(set(pin["keys"])) == len(pin["keys"]), "Invalid guide pin")
        seen.add(pin["id"])
    return data["pins"]


def review(path, actor, op, p, grant=None, publisher=None, intake=None):
    require(str(uuid.UUID(actor)) == actor and isinstance(p, dict), "Invalid request")
    require(op in ("items","item","correct","prepare","approve","publish"), "Unknown operation")
    stage = p.get("stage", "drafts" if op == "correct" else "publication")
    require(stage in STAGES, "Unknown stage")
    if intake and p.get("id") == "native-guide-index":
        require(stage == "publication", "Unexpected stage")
        from guide_review import batch
        return batch(path, actor, op, p, grant)
    write = op in ("correct","approve","publish")
    secondary = bool(intake and op != "items" and text(p["id"], 1000) in intake.keys)
    book = False
    if intake and intake.books:
        intake.books.refresh()
        book = op != "items" and p["id"].startswith("book-")
    if book:
        path = intake.books.path
    elif secondary:
        path = intake.path
    with connect(path, "rw" if write else "ro") as c:
        if intake and (op == "items" or stage == "reconciliation"):
            intake.index(c, secondary=secondary, book=book)
        c.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        if op == "items":
            q = text(p.get("q", ""), 240)
            offset, limit = int(p.get("offset", 0)), int(p.get("limit", 30))
            require(0 <= offset <= 1000000 and 1 <= limit <= 100, "Invalid page")
            table = "inventory" if intake else "evidence"
            history = "reviewed" if intake else "changes"
            where = " WHERE instr(lower(summary), lower(?)) > 0"
            default_where = where
            if intake and stage == "sources" and q == "@guide-map-v1":
                pins = [dict({k: v for k, v in pin.items() if k != "keys"}, count=len(pin["keys"]))
                        for pin in guide_pins()]
                return {"total": 0, "items": [], "guideMap": {"version": 1, "pins": pins}}
            guide_preview = intake and stage == "sources" and q.startswith("@pin/")
            if intake and q.startswith("@pin/"):
                # A chapter link remains usable when its map reference splits into rocks.
                pins = guide_pins()
                tag = q[5:]
                keys = next((pin["keys"] for pin in pins if pin["id"] == tag), None)
                if keys is None:
                    keys = [k for pin in pins if pin["id"].startswith(tag + "--") for k in pin["keys"]]
                where = " WHERE key IN (SELECT value FROM json_each(?))"
                q = dumps(keys)
            if q == "Whole guide" and intake and intake.books:
                where = " WHERE json_extract(summary,'$.queue')=?"
            if q == "@attention" and intake and intake.books:
                q = "Needs review"
                where += """ AND key LIKE 'book-%' AND NOT EXISTS (
                     SELECT 1 FROM books.changes b WHERE b.key=inventory.key AND
                     b.version=(SELECT max(version) FROM books.changes WHERE key=b.key)
                     AND json_extract(b.proposal,'$.state')='checked')"""
            if stage == "history":
                where += f" AND key IN (SELECT key FROM {history})"
            if isinstance(publisher, Manual):
                custom = publisher.listing(c,table,q if where == default_where else "")
                if custom and stage != "history":
                    where,q = custom
                column = "summary, in_catalog(key)"
            else:
                column = "summary, 0"
            total = c.execute(f"SELECT count(*) FROM {table}" + where, (q,)).fetchone()[0]
            rows = c.execute(f"SELECT {column} FROM {table}" + where + " ORDER BY key LIMIT ? OFFSET ?", (q,limit,offset))
            items = []
            for raw, published in rows:
                row = json.loads(raw)
                item = summary(row)
                if published and isinstance(publisher, Manual) and item["id"] in publisher.index:
                    imported = publisher.index[item["id"]]
                    item["subtitle"] = imported["book"] + " · " + item["subtitle"]
                    if stage == "publication":
                        item["title"] = imported["name"]
                if published:
                    item["status"] = "Published · "+item["status"]
                if guide_preview:
                    item["grades"] = row.get("grades", [])
                items.append(item)
            page = dict(total=total, items=items)
            if intake and intake.books and os.getenv("READER_OPERATOR_URL"):
                page["intakeUrl"] = os.environ["READER_OPERATOR_URL"]+"/intake"
            return page
        if op != "item":
            require(type(p["revision"]) is int and p["revision"] >= 0, "Invalid revision")
        if op == "correct":
            correct(c, actor, p)
        item = detail(c, text(p["id"], 1000), stage, intake)
        if book and os.getenv("READER_OPERATOR_URL"):
            ref = item["id"].split("/")[-1].split(".")[0][1:]
            item["sourceImage"] = (os.environ["READER_OPERATOR_URL"]+"/inbox/"+
                                   item["_original"]["book"]+"/"+ref)
        if stage == "reconciliation":
            summary_row = current(c,item["id"])[0]
            item["lookup"] = dict(name=item["edit"]["name"] or summary_row["name"],
                                  kind=summary_row["kind"], sectors=summary_row["sectors"],
                                  grades=[item["edit"]["grade"]] if item["edit"]["grade"] else summary_row["grades"])
        if stage == "publication":
            item["seal"] = publication(c, item, publisher)
        if stage == "history":
            releases = c.execute("""SELECT version,digest,receipt FROM release_decisions
                WHERE key=? ORDER BY version DESC LIMIT 100""", (item["id"],))
            for version, digest, receipt in releases:
                item["facts"].append(dict(label=f"Approved revision {version}", value=digest))
                if receipt:
                    identifier = json.loads(receipt)["id"]
                    item["facts"].append(dict(label=f"Receipt for revision {version}", value=identifier))
                    if "seal" not in item:
                        item["seal"] = dict(sha256=digest, revision=version, payload="", receipt=identifier,
                                            approved=True, live=False, blockers=[])
        if op in ("prepare","approve","publish"):
            require(set(p) == {"id","revision","sha256"}, "Invalid decision")
            result = decide(c, actor, op, p, item["seal"], grant, publisher)
            if result:
                return result
        del item["_original"]
        return item


def application(path, token, publisher=None, intake=None):
    """Mount only on an isolated HTTPS listener, with the Platform service token."""
    require(not intake or ((publisher is None or isinstance(publisher,Manual)) and path == intake.base), "Unexpected publisher")
    require(re.fullmatch(r"[A-Za-z0-9._~-]{32,256}", token), "Invalid service credential")
    with connect(path, "rw") as c:
        c.executescript(SCHEMA)

    def serve(env, start_response):
        status, body = 403, {}
        try:
            if (env.get("REQUEST_METHOD") == "POST" and env.get("PATH_INFO") == "/internal/rockdb" and
                    hmac.compare_digest(env.get("HTTP_AUTHORIZATION", ""), "Bearer " + token)):
                size = int(env.get("CONTENT_LENGTH") or "0")
                require(0 < size <= 32768, "Invalid size")
                message = json.loads(env["wsgi.input"].read(size))
                body = review(path, message["userId"], message["op"], message["params"],
                              message.get("authorization"), publisher, intake)
                status = 200
        except Conflict:
            status = 409
        except KeyError:
            status = 404
        except (ValueError, TypeError, AttributeError):
            status = 400
        except (OSError, sqlite3.Error):
            status = 503
        raw = dumps(body).encode()
        start_response(f"{status} {HTTPStatus(status).phrase}", [
            ("Content-Type", "application/json"), ("Cache-Control", "no-store"), ("Content-Length", str(len(raw)))])
        return [raw]
    return serve
