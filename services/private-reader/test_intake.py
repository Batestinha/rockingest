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

    def test_guide_map_is_bound_and_drills_into_exact_reader_rows(self):
        import hashlib
        from unittest.mock import patch
        path = self.base.parent / "map.json"
        pin = dict(id="porto--1", title="A", source="Guide", kind="rock",
                   cite="p. 10", lat=41, lon=-8, keys=["new/1"])
        path.write_text(json.dumps(dict(version=1, pins=[pin])))
        sha = hashlib.sha256(path.read_bytes()).hexdigest()
        with patch("unified_review.GUIDE_MAP", path), patch.dict(
                "os.environ", READER_GUIDE_MAP_SHA256=sha):
            result = self.request("items", stage="sources", q="@guide-map-v1")
            marker, = result["guideMap"]["pins"]
            self.assertNotIn("keys", marker)
            self.assertEqual(marker["count"], 1)
            page = self.request("items", stage="drafts", q="@pin/porto--1")
            self.assertEqual([row["id"] for row in page["items"]], ["new/1"])
            self.assertNotIn("grades", page["items"][0])
            preview = self.request("items", stage="sources", q="@pin/porto--1")
            self.assertEqual(self.request("items", stage="sources", q="@pin/porto"), preview)
            self.assertEqual(preview["items"][0]["grades"], ["6a"])
            self.assertEqual(self.request("items", q="@pin/missing")["total"], 0)
            path.write_text("{}")
            with self.assertRaises(ValueError):
                self.request("items", stage="sources", q="@guide-map-v1")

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

class BookProjection(unittest.TestCase):
    def test_append_and_history(self):
        from books import Books
        import hashlib
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            for name in ["base","extra"]:
                with staging.connect(d/name, "rwc") as db:
                    db.executescript(staging.SCHEMA + SCHEMA)
                    db.execute("CREATE TABLE annotations(key TEXT PRIMARY KEY, binding TEXT, summary TEXT, facts TEXT)")
            intake = Intake.load(d/"base", d/"extra", digest([{},{}]), SCHEMA)
            intake.books = Books(d/"books.sqlite",d).initialize(SCHEMA)
            request = lambda op, **p: review(d/"base",ACTOR,op,p,intake=intake)
            self.assertEqual(request("items")["total"],0)
            row = dict(id="1/P1.1",name="A",grade="5",sector="Hill",parent="",label="1",
                       type="route",reason="",basis="printed",status="",issues=["conflict"],peers=["2/P12.1"])
            batch = dict(version=1, book="a", source="f"*64,manifest="e"*64,
                         rows=[row,dict(row,id="2/P12.1",issues=[],peers=[])])
            raw = staging.dumps(batch).encode()
            (d/(hashlib.sha256(raw).hexdigest()+".json")).write_bytes(raw)
            self.assertEqual(request("items")["total"],2)
            result = request("items",q="@attention")
            self.assertEqual(result["total"],1)
            key = result["items"][0]["id"]
            self.assertIn("Compare source row P12.1",
                          [x["title"] for x in request("item",stage="drafts",id=key)["links"]])
            request("correct",id=key,revision=0,name="B",grade="",note="OK",state="checked")
            self.assertEqual(request("items",q="@attention")["total"],0)
            self.assertEqual(request("items",stage="history")["total"],1)
            self.assertEqual(request("item",stage="reconciliation",id=key)["lookup"]["name"],"B")
            self.assertFalse(request("item",stage="publication",id=key)["seal"]["live"])
            intake.books.initialize(SCHEMA)
            self.assertEqual(request("item",stage="drafts",id=key)["edit"]["revision"],1)
            (d/("0"*64+".json")).write_bytes(raw)
            with self.assertRaises(ValueError):
                request("items")


class TestDerived(unittest.TestCase):
    def test_review_is_additive_bound_and_versioned(self):
        from books import Books
        import hashlib
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            rev=root/"reviews"
            rev.mkdir()
            entry=dict(id="1/P1.1",name="A",grade="5",sector="",parent="",label="1",
                       type="route",reason="",basis="printed",status="",issues=["location"],peers=[])
            batch=dict(version=1, book="a", source="f"*64,manifest="e"*64, rows=[entry])
            data=staging.dumps(batch).encode()
            base=hashlib.sha256(data).hexdigest()
            (root/(base+".json")).write_bytes(data)
            file=rev/(batch["source"]+".json")
            state=dict(base=base,version=1,edition=None,patches={"1/P1.1":dict(reference="P2.1")})
            def put():
                path=rev/"next"
                path.write_text(json.dumps(state))
                path.replace(file)
            put()
            b=Books(root/"books.sqlite",root,reviews=rev).initialize(SCHEMA)
            with staging.connect(b.path,"ro") as db:
                def get(table):
                    return json.loads(db.execute("SELECT summary FROM "+table).fetchone()[0])
                self.assertEqual(get("book_inventory")["queue"],"Guide references")
                self.assertIn("location",get("evidence")["issues"])
                state.update(version=2,patches={"1/P1.1":dict(sector="East",parent="",issues=[])})
                put()
                b.refresh()
                self.assertEqual(get("book_inventory")["sectors"],["East"])
                self.assertEqual(get("evidence")["sectors"],[])
                for version,digest in ((1,base),(3,"a"*64)):
                    state.update(version=version,base=digest)
                    put()
                    b.stamp=None
                    with self.assertRaises(ValueError):
                        b.refresh()
