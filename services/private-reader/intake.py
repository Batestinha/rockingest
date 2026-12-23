"""Commission a separate evidence snapshot alongside the original draft archive.

Only the offline operator supplies these files. The seal covers immutable inputs,
leaving the two independent reviewer histories writable across restarts.
"""
import hashlib
import json
from pathlib import Path
from dataclasses import dataclass

from staging import connect, dumps, require


def digest(value):
    return hashlib.sha256(dumps(value).encode()).hexdigest()


def binding(summary, original):
    return digest([json.loads(summary), json.loads(original)])


@dataclass
class Intake:
    base: Path
    path: Path
    keys: set
    notes: dict
    books: object = None

    @classmethod
    def load(cls, base, path, expected, review_schema):
        require(path.is_file() and not path.is_symlink() and path.resolve() != base.resolve(),
                "Missing intake snapshot")
        with connect(base, "ro") as existing, connect(path, "ro") as extra:
            extra.execute("BEGIN")
            original_keys = {k for k, in existing.execute("SELECT key FROM evidence")}
            rows = {}
            for key, summary, original in extra.execute("SELECT * FROM evidence"):
                require(key not in original_keys and json.loads(summary)["key"] == key,
                        "Duplicate or mismatched draft")
                rows[key] = binding(summary, original)
            notes = {}
            for key, bound, summary, facts in extra.execute(
                    "SELECT key, binding, summary, facts FROM annotations"):
                db = extra if key in rows else existing
                record = db.execute("SELECT summary, original FROM evidence WHERE key=?", (key,)).fetchone()
                require(record and binding(*record) == bound and json.loads(summary)["key"] == key,
                        "Intake evidence mismatch")
                notes[key] = [bound, json.loads(summary), json.loads(facts)]
            require(digest([rows, notes]) == expected, "Intake seal mismatch")
        with connect(path, "rw") as extra:
            extra.executescript(review_schema)
        return cls(base, path, set(rows), notes)

    def index(self, c, *, secondary=False, book=False):
        # The attached file is always read-only. Only the owning database handles edits.
        sources = {"base":self.base, "extra":self.path}
        if self.books:
            sources["books"] = self.books.path
        current = "books" if book else "extra" if secondary else "base"
        for name, path in sources.items():
            if name != current:
                c.execute(f"ATTACH DATABASE ? AS {name}", (path.resolve().as_uri() + "?mode=ro",))
        annotation = "main" if secondary else "extra"
        def union(columns, table):
            return " UNION ALL ".join(
                f"SELECT {columns} FROM {'main' if name == current else name}."
                + ("book_inventory" if name == "books" and table == "evidence" else table)
                for name in sources)
        c.execute(f"""CREATE TEMP VIEW inventory AS
            SELECT e.key, coalesce(a.summary, e.summary) AS summary
            FROM ({union("key, summary","evidence")}) e
            LEFT JOIN {annotation}.annotations a ON a.key=e.key""")
        c.execute("CREATE TEMP VIEW reviewed AS " + union("key","changes"))
