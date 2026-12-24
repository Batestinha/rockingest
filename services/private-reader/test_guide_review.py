import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import uuid

import guide_review as g
from unified_review import review, Conflict


class IndexTest(unittest.TestCase):
    def test_exact_authorization_and_replay(self):
        actor=str(uuid.uuid4())
        key=str(uuid.uuid4())
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            raw=json.dumps(dict(contract="rocksuite.reviewed-guide-index.v1", idempotencyKey=key,
                                mapSha256="b"*64,places=[{}],climbs=[{}])).encode()
            seal=hashlib.sha256(raw).hexdigest()
            path=root/"index.json"
            path.write_bytes(raw)
            arg=dict(id=g.ITEM,revision=1,sha256=seal)
            def call(op,grant=None,who=actor,params=arg):
                return review(root/"state.sqlite",who,op,params,grant,intake=object())
            grant=dict(contract="platform.approved-delivery.v1",applicationKey="climbing-ingest",
                       id=str(uuid.uuid4()),approvingUserId=actor,destination="rockdb",
                       idempotencyKey=key,payloadSha256=seal)
            with patch.object(g,"MANIFEST",path),patch.dict(os.environ,
                  READER_INDEX_SHA256=seal,READER_GUIDE_MAP_SHA256="b"*64):
                self.assertEqual(call("prepare")["payload"].encode(),raw)
                with self.assertRaises(Conflict):
                    call("publish",grant)
                with self.assertRaises(ValueError):
                    call("approve",dict(grant,payloadSha256="a"*64))
                self.assertFalse(call("approve",grant)["seal"]["queued"])
                with self.assertRaises(Conflict):
                    call("prepare",who=str(uuid.uuid4()))
                with self.assertRaises(Conflict):
                    call("publish",dict(grant,id=str(uuid.uuid4())))
                self.assertTrue(call("publish",grant)["seal"]["queued"])
                self.assertTrue(call("publish",grant)["seal"]["queued"])
                with patch.dict(os.environ,READER_PUBLISHED_INDEX_SHA256=seal,READER_INDEX_RECEIPT=key):
                    item=call("item")
                    self.assertEqual(item["status"],"Published")
                    self.assertEqual(item["seal"]["receipt"],key)
                    for flag in ("live","approved","queued"):
                        self.assertFalse(item["seal"][flag])
                    for op in ("prepare","approve","publish"):
                        with self.assertRaises(Conflict):
                            call(op,grant)
                    with patch.dict(os.environ,READER_INDEX_RECEIPT=str(uuid.uuid4())):
                        with self.assertRaises(Conflict):
                            call("item")
                path.write_bytes(raw+b" ")
                with self.assertRaises(Conflict):
                    call("prepare")
