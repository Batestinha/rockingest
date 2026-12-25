import json
from unittest.mock import patch
from unittest import TestCase
import test_unified_review as tests
from test_unified_review import ACTOR, KEY, DIGEST
import manual
from unified_review import Conflict

class ManualTest(TestCase):
    def setUp(self):
        fixture=tests.ReviewTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.fixture=fixture
        x=manual.Manual.__new__(manual.Manual)
        x.receipt="base-receipt"
        x.index={}
        x.titles={}
        fixture.publisher=x
        ready=patch('manual.call',return_value={"ready":True})
        self.owner=ready.start()
        self.addCleanup(ready.stop)

    def test_existing(self):
        f=self.fixture
        f.publisher.index[KEY]=dict(id="prior",sha256=DIGEST,book="Old",grade=["French","6b"],name="Fern")
        result=f.call("item",dict(stage="publication",id=KEY))
        self.assertEqual(result["seal"]["receipt"],"base-receipt")
        self.assertIn("prior",result["seal"]["payload"])
        listing=f.call("items",dict(q="@published",stage="publication"))
        self.assertEqual(listing["total"],1)
        self.assertIn("Published",listing["items"][0]["status"])

    def test_manual(self):
        f=self.fixture
        detail=lambda:f.call("item",dict(stage="publication",id=KEY))["seal"]
        self.assertTrue(detail()["live"])
        self.assertTrue(detail()["blockers"])
        f.call("correct",dict(f.edit,note="private"))
        seal=detail()
        self.assertNotIn("private",seal["payload"])
        data=json.loads(seal["payload"])
        self.assertEqual(data["sourceSha256"],DIGEST)
        params=dict(id=KEY,revision=1,sha256=seal["sha256"])
        grant=dict(contract="platform.approved-delivery.v1",applicationKey="climbing-ingest",
                   destination="rockdb",approvingUserId=ACTOR,payloadSha256=seal["sha256"],
                   idempotencyKey=data["idempotencyKey"],id="test")
        with self.assertRaises(Conflict): f.call("publish",params,grant)
        f.call("approve",params,grant)
        self.assertTrue(detail()["approved"])
        self.assertFalse(any(c.args[0]=="/publish" for c in self.owner.call_args_list))
        receipt=dict(contract="rocksuite.climb-receipt.v1",schemaVersion=1,complete=True,
                    id=data["idempotencyKey"],payloadSha256=seal["sha256"],through="1",
                    **{k:data[k] for k in ("idempotencyKey","climbId","revisionId","revision","operation")})
        self.owner.side_effect=lambda path,*a: receipt if path=="/publish" else {"ready":True}
        self.assertEqual(f.call("publish",params,grant)["seal"]["receipt"],receipt["id"])
        self.assertEqual(detail()["receipt"],receipt["id"])
        with self.assertRaises(Conflict): f.call("publish",params,grant)
        self.assertEqual(f.call("items",dict(q="@published"))["total"],1)
        f.call("correct",dict(f.edit,revision=1,name="Revised"))
        with self.assertRaises(Conflict): f.call("publish",params,grant)
