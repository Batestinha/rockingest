"""Private reader snapshot schema and SQLite transactions."""
import json
import sqlite3
from contextlib import contextmanager


def dumps(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True)


SCHEMA = """
CREATE TABLE IF NOT EXISTS snapshot(
 id INTEGER PRIMARY KEY CHECK(id=1), readings TEXT NOT NULL, trial TEXT NOT NULL,
 count INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS evidence(
 key TEXT PRIMARY KEY, summary TEXT NOT NULL, original TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS changes(
 key TEXT NOT NULL REFERENCES evidence(key), version INTEGER NOT NULL CHECK(version>0),
 created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, proposal TEXT NOT NULL,
 PRIMARY KEY(key,version));
"""
STATES = ("open", "held", "checked")
EMPTY = {"state": "open", "name": "", "grade": "", "note": ""}


class Conflict(ValueError):
    pass


def require(ok, message):
    if not ok:
        raise ValueError(message)


@contextmanager
def connect(path, mode):
    c = sqlite3.connect(path.resolve().as_uri() + "?mode=" + mode, uri=True, timeout=4)
    c.row_factory = sqlite3.Row
    try:
        c.execute("PRAGMA foreign_keys=ON")
        c.execute("PRAGMA temp_store=MEMORY")
        with c:
            yield c
    finally:
        c.close()
