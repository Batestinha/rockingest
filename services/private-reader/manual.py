"""Publish a checked guide entry over the dedicated owner socket."""
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import socket
import uuid

from guide_review import MANIFEST
from staging import Conflict, dumps, require


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def identity(*parts):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "rockingest:review:v1:" + dumps(parts)))


class Local(http.client.HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(self.timeout)
        self.sock.connect("/delivery/publish.sock")


def call(path, body=None):
    client = Local("owner", timeout=65 if path == "/publish" else 2)
    try:
        client.request("GET" if body is None else "POST", path,
                       body=dumps(body).encode() if body is not None else None,
                       headers={"Content-Type": "application/json"})
        response = client.getresponse()
        if response.status == 409:
            raise Conflict("Catalog changed")
        if response.status != 200:
            raise OSError("Owner unavailable")
        return json.loads(response.read(8192))
    except http.client.HTTPException as exc:
        raise OSError("Owner unavailable") from exc
    finally:
        client.close()


class Manual:
    def __init__(self):
        raw = MANIFEST.read_bytes()
        plan = json.loads(raw)
        require(digest(raw) == os.environ["READER_PUBLISHED_INDEX_SHA256"] and
                plan["idempotencyKey"] == os.environ["READER_INDEX_RECEIPT"] and
                plan["contract"] == "rocksuite.reviewed-guide-index.v1", "Changed guide index")
        self.receipt = plan["idempotencyKey"]
        self.index = {r["key"]: r for r in plan["climbs"]}
        require(len(self.index) == len(plan["climbs"]), "Duplicate review key")
        self.titles = {r["sha256"]:r["book"] for r in self.index.values()}

    @property
    def live(self):
        try:
            return call("/ready") == {"ready": True}
        except (OSError, ValueError):
            return False

    def listing(self, c, table, q):
        # The approved index uses book titles where the private intake has only a PDF ID.
        published = set(self.index)
        for _, db, _ in c.execute("PRAGMA database_list"):
            if db not in ("main", "extra", "books", "base"):
                continue
            published.update(k for k, in c.execute(
                f"SELECT key FROM {db}.release_decisions WHERE receipt IS NOT NULL"))
        c.create_function("in_catalog", 1, lambda k: int(k in published))
        if q in ("@published", "@unpublished"):
            return " WHERE in_catalog(key)=?", int(q == "@published")
        if q and not q.startswith("@") and q != "Whole guide":
            folded = q.casefold()
            keys = {k for k, r in self.index.items() if folded in (r["book"]+" "+r["name"]).casefold()}
            prefixes = {"book-"+sha for sha,title in self.titles.items() if folded in title.casefold()}
            c.create_function("guide_match", 2, lambda k,s: int(k in keys or k.split("/")[0] in prefixes
                                                                or folded in s.casefold()))
            return " WHERE guide_match(key,summary)=?", 1
        return None

    def seal(self, c, item, row):
        key, edit, source = item["id"], item["edit"], item["_original"]
        version = edit["revision"]
        prior = self.index.get(key)
        latest = c.execute("""SELECT receipt FROM release_decisions WHERE key=? AND receipt IS NOT NULL
                            ORDER BY version DESC LIMIT 1""",(key,)).fetchone()
        if latest or prior:
            uid = json.loads(latest[0])["climbId"] if latest else prior["id"]
            item["facts"].append(dict(label="RockDB catalog ID",value=uid))
            item["status"] = "Published · "+item["status"]
        if prior and prior.get("sha256") != source["sha256"]:
            raise Conflict("Changed source")
        live = self.live
        seal = dict(payload="",sha256="",revision=version,approved=False,live=live,blockers=[])
        if not live:
            seal["blockers"].append("Catalog service unavailable. Reopen this entry to retry.")
        if edit["state"] != "checked":
            if prior and not version:
                # The receipt is for the sealed batch. Never offer to publish the same row again.
                summary = dumps(dict(guide=prior["book"],name=prior["name"],grade=prior["grade"],
                                     catalogId=prior["id"],source=key,delivery="Original guide index"))
                seal.update(payload=summary,sha256=digest(summary.encode()),receipt=self.receipt,approved=True)
            else:
                seal["blockers"].append("Check the original page and save the draft as Checked first.")
            return seal
        if row.get("queue") == "Guide references" or row["kind"].upper() not in ("ROUTE","PROBLEM"):
            seal["blockers"].append("Select an individual route or problem, not a reference or a group.")
            return seal
        name = edit["name"] or (prior["name"] if prior else row["name"])
        grade = edit["grade"] or (prior["grade"][1] if prior else
                                 row["grades"][0] if len(row["grades"]) == 1 else "")
        if not name or len(name)>240 or not grade or len(grade)>80:
            seal["blockers"].append("Save a name and a single grade on the checked draft.")
            return seal
        kind = prior["kind"] if prior else row["kind"].upper()
        system = "V" if re.fullmatch(r"V[0-9]+[+-]?", grade, re.I) else "Font" if kind=="PROBLEM" else "French"
        if re.fullmatch(r"[0-9][abcABC]?[+-]?", grade):
            grade = grade.upper() if system=="Font" else grade.lower()
        elif system=="V":
            grade = grade.upper()
        if prior and not latest and prior["name"] == name and prior["grade"] == [system,grade]:
            summary = dumps(dict(guide=prior["book"],name=name,grade=prior["grade"],
                                 catalogId=prior["id"],source=key,delivery="Original guide index"))
            seal.update(payload=summary,sha256=digest(summary.encode()),receipt=self.receipt,approved=True)
            return seal
        uid = prior["id"] if prior else identity(source["sha256"],key)
        title = prior["book"] if prior else self.titles.get(source["sha256"], row["source"].split(" · ")[0])
        evidence = digest(dumps([key,source,row,edit]).encode())
        payload = dict(contract="rocksuite.reviewed-guide-entry.v1",entry=key,revision=version,
                       sourceSha256=source["sha256"], evidence=evidence, climbId=uid, kind=kind,
                       name=name,grade=dict(system=system,value=grade),guide=title[:500].strip(),
                       locationHint=" · ".join([*row["sectors"],*row["rocks"]])[:4000].strip(),
                       printedLabel=str(row.get("label") or "")[:100].strip(),
                       operation="UPSERT",revisionId=identity("revision",uid,version,evidence),
                       idempotencyKey=identity("publish",uid,version,evidence))
        raw = dumps(payload)
        sha = digest(raw.encode())
        decision = c.execute("SELECT digest,receipt FROM release_decisions WHERE key=? AND version=?",
                             (key,version)).fetchone()
        if decision and decision[0]!=sha:
            seal["blockers"].append("Evidence changed. Check and save a new revision.")
            return seal
        seal.update(payload=raw,sha256=sha,approved=bool(decision))
        if decision and decision[1]:
            seal.update(receipt=json.loads(decision[1])["id"])
        return seal

    def send(self, raw, grant):
        return call("/publish", dict(payload=raw,grant=grant))
