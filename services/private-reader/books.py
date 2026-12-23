"""Append-only projections from the offline worker. No HTTP import surface."""
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re

from staging import SCHEMA, connect, dumps, require

HEX = r"[a-f0-9]{64}"


def project(batch):
    require(batch["version"] == 1 and re.fullmatch(HEX, batch["source"]) and
            re.fullmatch(HEX, batch["manifest"]) and
            re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,62}", batch["book"]), "Unknown source")
    rows = batch["rows"]
    require(isinstance(rows, list) and len(rows) <= 20000, "Invalid inventory")
    prefix = "book-" + batch["source"] + "/"
    ids = {r["id"] for r in rows}
    require(len(ids) == len(rows), "Repeated source row")
    for r in rows:
        key = r["id"]
        require(re.fullmatch(r"[1-9][0-9]*/P[1-9][0-9]*\.[1-9][0-9]*", key) and
                isinstance(r["peers"],list) and len(r["peers"]) <= 100 and
                all(x in ids and x != key for x in r["peers"]), "Invalid reference")
        fields = ("name","grade","sector","parent","label","type","reason","basis","status")
        require(all(isinstance(r[k], str) and len(r[k]) <= 4000 for k in fields), "Invalid row")
        require(isinstance(r["issues"],list) and len(r["issues"]) <= 40 and
                all(isinstance(s,str) and len(s)<=4000 for s in r["issues"]), "Invalid findings")
        issues = (["Needs review"] + r["issues"] if r["issues"] else ["Provisional"])
        title = batch["book"] + (" · " + r["sector"] if r["sector"] else "")
        row = dict(key=prefix+key, source=title, name=r["name"], label=r["label"],
                   kind=r["type"].upper(), sectors=[r["sector"]] if r["sector"] else [],
                   rocks=[r["parent"]] if r["parent"] else [], grades=[r["grade"]] if r["grade"] else [],
                   issues=issues, queue="Whole guide")
        source = dict(page=key.split("/")[1], sector=r["sector"], name=r["name"],
                      grade=r["grade"], block=r["parent"], detail=r["basis"],
                      description=r["status"], text=r["reason"])
        original = dict(sha256=batch["source"], manifest=batch["manifest"], book=batch["book"],
                        peers=[prefix+other for other in r["peers"]],
                        reading=dict(observations={key:source}, fields=dict(
                            printedLabel=r["label"], kind=r["type"], description=r["reason"])))
        yield prefix+key, dumps(row), dumps(original)


@dataclass
class Books:
    path: Path
    directory: Path
    stamp: object = None
    reviews: Path | None = None

    def initialize(self, schema):
        require(not self.path.is_symlink() and self.directory.is_dir(), "Missing feed")
        with connect(self.path,"rwc") as db:
            db.executescript(SCHEMA + schema + """
                CREATE TABLE IF NOT EXISTS books(
                  source TEXT PRIMARY KEY, digest TEXT UNIQUE NOT NULL, count INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS book_versions(
                  source TEXT PRIMARY KEY REFERENCES books(source), version INTEGER NOT NULL,
                  digest TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS book_views(
                  key TEXT PRIMARY KEY REFERENCES evidence(key), summary TEXT NOT NULL);
                CREATE VIEW IF NOT EXISTS book_inventory AS
                  SELECT key,coalesce(v.summary,e.summary) summary,e.original
                  FROM evidence e LEFT JOIN book_views v USING(key);
            """)
        self.refresh()
        return self

    def refresh(self):
        stamp = (self.directory.stat().st_mtime_ns,
                 self.reviews.stat().st_mtime_ns if self.reviews else None)
        if stamp == self.stamp:
            return
        with connect(self.path,"rw") as db:
            known = {x[0] for x in db.execute("SELECT digest FROM books")}
            for path in sorted(self.directory.glob("*.json")):
                if path.stem in known:
                    continue
                require(not path.is_symlink() and path.is_file() and path.stat().st_size <= 32*1024**2,
                        "Invalid feed file")
                data = path.read_bytes()
                require(hashlib.sha256(data).hexdigest()==path.stem, "Feed integrity error")
                batch = json.loads(data)
                require(not db.execute("SELECT 1 FROM books WHERE source=?", (batch["source"],)).fetchone(),
                        "Cannot replace a commissioned edition")
                db.executemany("INSERT INTO evidence VALUES (?,?,?)", project(batch))
                db.execute("INSERT INTO books VALUES(?,?,?)",
                           (batch["source"],path.stem,len(batch["rows"])))
            if self.reviews:
                for source, base in db.execute("SELECT source,digest FROM books").fetchall():
                    path = self.reviews / (source + ".json")
                    if path.exists():
                        refresh_review(db, source, base, path)
        self.stamp = stamp


def refresh_review(db, source, base, path):
    """Refresh a derived view without editing source evidence or reviewer history."""
    require(path.is_file() and not path.is_symlink() and path.stat().st_size <= 32*1024**2,
            "Invalid review file")
    raw = path.read_bytes()
    fingerprint = hashlib.sha256(raw).hexdigest()
    prev = db.execute("SELECT version,digest FROM book_versions WHERE source=?", (source,)).fetchone()
    if prev and prev[1] == fingerprint:
        return
    state = json.loads(raw)
    version = state["version"]
    require(type(version) is int and version > (prev[0] if prev else 0)
            and state["base"] == base, "Stale or mismatched review")
    patches, edition = state["patches"], state["edition"]
    require(isinstance(patches, dict), "Bad review")
    prefix = "book-"+source+"/"
    records = db.execute("SELECT key,summary FROM evidence WHERE key GLOB ?", (prefix+"*",)).fetchall()
    require(patches.keys() <= {key[len(prefix):] for key,_ in records}, "Unknown row")
    label = ""
    if edition:
        require(all(isinstance(edition[k],str) and len(edition[k]) <= 160
                    for k in ("title","file")), "Bad edition")
        label = " · ".join([edition["title"], edition["file"], edition["role"]])
    for key, raw_summary in records:
        row = json.loads(raw_summary)
        patch = patches.get(key[len(prefix):])
        if patch and "reference" in patch:
            require(re.fullmatch(r"P[1-9][0-9]*[.][1-9][0-9]*", patch["reference"]),
                    "Bad overview reference")
            row.update(queue="Guide references", issues=["Overview reference to "+patch["reference"]])
        elif patch:
            require(all(isinstance(patch[k],str) and len(patch[k]) <= 4000
                        for k in ("sector","parent")) and patch["sector"]
                    and isinstance(patch["issues"],list) and len(patch["issues"]) <= 40
                    and all(isinstance(x,str) and len(x)<=4000 for x in patch["issues"]),
                    "Bad section")
            row.update(sectors=[patch["sector"]], rocks=[patch["parent"]] if patch["parent"] else [],
                       issues=(["Needs review"]+patch["issues"] if patch["issues"] else ["Provisional"]))
            row["source"] = row["source"].split(" · ")[0]+" · "+patch["sector"]
        if label:
            row["source"] = label+" · "+row["source"]
        db.execute("""INSERT INTO book_views VALUES(?,?) ON CONFLICT(key) DO UPDATE SET
                    summary=excluded.summary WHERE summary<>excluded.summary""", (key,dumps(row)))
    db.execute("INSERT OR REPLACE INTO book_versions VALUES(?,?,?)",(source,version,fingerprint))
