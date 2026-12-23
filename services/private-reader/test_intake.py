"""Private intake fixtures. No network, owner or production credentials."""
import json
import tempfile
import unittest
import uuid
from pathlib import Path

import staging
from intake import Intake, digest
from unified_review import SCHEMA, application, review

ACTOR = str(uuid.uuid4())


class TestIntake(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name) / "base.sqlite"
        self.path = Path(tmp.name) / "intake.sqlite"
        self.rows, self.notes = {}, {}
        for path, key in [(self.base, "base/1"), (self.path, "new/1")]:
            row = dict(key=key, source=key, kind="PROBLEM", name="North",
                       issues=[], grades=["6a"], sectors=["East"], rocks=[])
            original = dict(sha256="0"*64, reading=dict(observations={}))
            bound = digest([row, original])
            with staging.connect(path, "rwc") as db:
                db.executescript(staging.SCHEMA)
                db.execute("INSERT INTO evidence VALUES (?,?,?)",
                           (key, staging.dumps(row), staging.dumps(original)))
            if path == self.path:
                self.rows[key] = bound
            self.notes[key] = [bound, dict(row, issues=["Map evidence only"]),
                               [dict(label="Interpretation", value="Two starts")]]
        with staging.connect(self.path, "rw") as db:
            db.execute("CREATE TABLE annotations(key TEXT PRIMARY KEY, binding TEXT, summary TEXT, facts TEXT)")
            for key, (bound, summary, facts) in self.notes.items():
                db.execute("INSERT INTO annotations VALUES (?,?,?,?)",
                           (key, bound, staging.dumps(summary), staging.dumps(facts)))
        self.seal = digest([self.rows, self.notes])
        self.data = self.load()
        application(self.base, "x"*40, intake=self.data)

    def load(self):
        return Intake.load(self.base, self.path, self.seal, SCHEMA)

    def request(self, op, **params):
        return review(self.base, ACTOR, op, params, intake=self.data)

    def test_paging_history_and_search_both_ways(self):
        for i, key in enumerate(["base/1", "new/1"]):
            page = self.request("items", stage="drafts", q="Map evidence", limit=1, offset=i)
            self.assertEqual(page["total"], 2)
            self.assertEqual(page["items"][0]["id"], key)
            detail = self.request("item", stage="reconciliation", id=key)
            self.assertIn(self.notes[key][2][0], detail["facts"])
            self.assertIn(["new/1", "base/1"][i], [link["id"] for link in detail["links"]])
            self.request("correct", id=key, revision=0, state="checked", name="", grade="", note="Keep")
            self.assertFalse(self.request("item", id=key)["seal"]["live"])
            self.assertEqual(self.request("items", stage="history")["total"], i+1)
        self.data = self.load()
        for path, key in [(self.base, "base/1"), (self.path, "new/1")]:
            with staging.connect(path, "ro") as db:
                self.assertEqual([r[0] for r in db.execute("SELECT key FROM changes")], [key])
            self.assertEqual(self.request("item", id=key)["edit"]["note"], "Keep")

    def test_changed_evidence_is_refused(self):
        with staging.connect(self.base, "rw") as db:
            db.execute("UPDATE evidence SET original=?", (json.dumps({"new":True}),))
        with self.assertRaisesRegex(ValueError, "evidence mismatch"):
            self.load()

    def test_seal_and_publisher_guards(self):
        with self.assertRaises(ValueError):
            application(self.base, "x"*40, publisher=object(), intake=self.data)
        self.seal = "1"*64
        with self.assertRaisesRegex(ValueError, "seal mismatch"):
            self.load()
