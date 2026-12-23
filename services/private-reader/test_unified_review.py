"""Isolated bridge tests. This fixture never opens the experiment database."""
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
import uuid

import staging
from unified_review import application, review, Conflict

ACTOR = str(uuid.uuid4())
TOKEN = 'x' * 40
KEY = 'local/42'
DIGEST = '2' * 64


class FixturePublisher:
    live = False
    mismatch = False
    sent = 0

    def __init__(self):
        self.payload = dict(schemaVersion=2, contract="rocksuite.source-contribution.v2", sourceSha256=DIGEST,
                            operation="UPSERT", approvals=[1], records=[1], climbId="fixture", revision=6,
                            revisionId=str(uuid.uuid4()), idempotencyKey=str(uuid.uuid4()))

    def prepare(self, key, revision, original, edit):
        return staging.dumps(self.payload)

    def send(self, raw, grant):
        self.sent += 1
        data = json.loads(raw)
        digest = hashlib.sha256(raw.encode()).hexdigest()
        return dict(contract="rocksuite.climb-receipt.v1", schemaVersion=1, complete=not self.mismatch,
                    id=str(uuid.uuid4()), payloadSha256=digest, receivedAt="2026-12-01T10:00:00Z", through="1",
                    **{k: data[k] for k in ("idempotencyKey", "climbId", "revisionId", "revision", "operation")})


class ReviewTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = Path(directory.name) / "fixture.sqlite"
        row = dict(key=KEY, source="Fixture", name="Fern", sectors=["Hill"], grades=["6a","6b"],
                   rocks=[], issues=["Different grades"], kind="Route")
        original = dict(sha256=DIGEST, reading=dict(observations={"one":dict(page=3, grade="6a")}))
        with staging.connect(self.db, "rwc") as c:
            c.executescript(staging.SCHEMA)
            c.execute("INSERT INTO evidence VALUES (?,?,?)", (KEY, staging.dumps(row), staging.dumps(original)))
        self.app = application(self.db, TOKEN)
        self.edit = dict(id=KEY, revision=0, state="checked", name="Fern", grade="6a", note="Page three")
        self.publisher = FixturePublisher()

    def call(self, operation, params, grant=None):
        return review(self.db, ACTOR, operation, params, grant, self.publisher)

    def test_requires_platform_and_never_returns_raw_documents(self):
        body = json.dumps(dict(userId=ACTOR, op="item", params=dict(id=KEY,stage="sources"))).encode()
        for token, status in [("", "403"), (TOKEN, "200")]:
            env = dict(PATH_INFO="/internal/rockdb", REQUEST_METHOD="POST", HTTP_AUTHORIZATION="Bearer "+token,
                       CONTENT_LENGTH=str(len(body)), **{"wsgi.input":io.BytesIO(body)})
            raw = b"".join(self.app(env, lambda s,h: self.assertEqual(s[:3],status)))
            self.assertNotIn(DIGEST.encode(), raw)
            if status == "200":
                self.assertEqual(json.loads(raw)["citations"][0]["location"],"3")

    def test_compares_source_observations_without_merging_or_importing(self):
        with staging.connect(self.db, "rw") as c:
            summary, original = c.execute("SELECT summary, original FROM evidence").fetchone()
            for key, name in (("other/9", "Férn"), ("local/1", "Fern")):
                row = {**json.loads(summary), "key":key, "name":name, "sectors":["Other hill"]}
                c.execute("INSERT INTO evidence VALUES (?,?,?)", (key, staging.dumps(row), original))
        result = self.call("item", {"id":KEY,"stage":"reconciliation"})
        self.assertEqual([link["id"] for link in result["links"] if link["id"] != KEY], ["other/9"])
        self.assertIn("Sector different", result["facts"][-1]["value"])
        self.assertEqual(result["history"], [])

    def test_revision_and_disabled_publication(self):
        self.assertEqual(self.call("correct", self.edit)["edit"]["actor"], ACTOR)
        with self.assertRaises(Conflict):
            self.call("correct", self.edit)
        self.call("correct", {**self.edit, "revision":1})
        self.assertEqual(self.call("items", {"stage":"history"})["total"], 1)
        item = review(self.db, ACTOR, "item", {"id":KEY})
        self.assertTrue(item["seal"]["blockers"])
        self.assertEqual(len(item["history"]), 1)

    def test_exact_approval_and_retry(self):
        self.call("correct", self.edit)
        seal = self.call("item", {"id":KEY})["seal"]
        decision = dict(id=KEY, revision=1, sha256=seal["sha256"])
        prepared = self.call("prepare", decision)
        self.assertFalse(prepared["approved"])
        grant = dict(id=str(uuid.uuid4()), contract="platform.approved-delivery.v1", applicationKey="climbing-ingest",
                     destination="rockdb", approvingUserId=ACTOR, payloadSha256=decision["sha256"],
                     idempotencyKey=prepared["idempotencyKey"], schemaVersion=1)
        with self.assertRaises(Conflict):
            self.call("publish", decision, grant)
        with self.assertRaises(ValueError):
            self.call("approve", decision, {**grant, "approvingUserId":str(uuid.uuid4())})
        self.call("approve", decision, grant)
        with self.assertRaises(ValueError):
            self.call("publish", decision, grant)
        self.assertEqual(self.publisher.sent,0)
        self.publisher.live = True
        self.publisher.mismatch = True
        with self.assertRaises(ValueError):
            self.call("publish", decision, grant)
        self.assertNotIn("receipt", self.call("item", {"id":KEY})["seal"])
        self.publisher.mismatch = False
        receipt = self.call("publish", decision, grant)["seal"]["receipt"]
        self.assertEqual(self.call("publish", decision, grant)["seal"]["receipt"], receipt)
        self.assertEqual(self.publisher.sent,2)
        self.assertEqual(self.call("item", {"id":KEY,"stage":"history"})["seal"]["receipt"], receipt)
        self.call("correct", {**self.edit, "revision":1, "grade":"6b"})
        with self.assertRaises(Conflict):
            self.call("publish", decision, grant)
        self.assertEqual(self.publisher.sent,2)

class ChannelTest(unittest.TestCase):
    def test_channel(self):
        import multiprocessing
        import socket
        import time
        from http.client import HTTPConnection
        from serve import serve
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        with staging.connect(root/'state.sqlite','rwc') as c:
            c.executescript(staging.SCHEMA)
        (root/'token').write_text(TOKEN)
        process = multiprocessing.Process(target=serve,args=(root,root))
        process.start()
        self.addCleanup(process.join, 3)
        self.addCleanup(process.terminate)
        for _ in range(50):
            if (root/'review.sock').is_socket():
                break
            time.sleep(.02)
        for token,status in [('other',403),(TOKEN,200)]:
            channel = HTTPConnection('localhost',timeout=3)
            channel.sock = socket.socket(socket.AF_UNIX)
            channel.sock.settimeout(3)
            channel.sock.connect(str(root/'review.sock'))
            channel.request('POST','/internal/rockdb',json.dumps(dict(op='items',userId=ACTOR,params={})),
                {'Authorization':'Bearer '+token,'Content-Type':'application/json'})
            response = channel.getresponse()
            self.assertEqual(response.status,status)
            self.assertEqual(response.getheader('cache-control'),'no-store')
            if status==200:
                self.assertEqual(json.loads(response.read()),dict(total=0,items=[]))
            channel.close()
