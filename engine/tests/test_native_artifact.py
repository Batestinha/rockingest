import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from rockingest_engine import native_artifact as artifact


class NativeArtifactTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path=Path(self.temp.name)/'result.json'
        self.child=SimpleNamespace(uid=os.getuid(),gid=os.getgid())

    def write(self,data):
        self.path.write_bytes(data);self.path.chmod(0o600)

    def test_large_native_file_is_returned_exactly_using_only_a_small_receipt(self):
        body=json.dumps({'features':[{'id':str(i),'points':[[.1,.2],[.3,.4]]} for i in range(2000)]}).encode()
        self.write(body)
        snapshot=artifact.snapshot(self.path,self.child)
        receipt=json.dumps({'sha256':hashlib.sha256(body).hexdigest()})
        self.assertLess(len(receipt),100)
        self.assertEqual(artifact.validate_receipt(receipt,snapshot).encode(),body)

    def test_interrupted_write_is_not_a_complete_checkpoint(self):
        self.assertIsNone(artifact.snapshot(self.path,self.child))
        self.write(b'{"features":[')
        self.assertIsNone(artifact.snapshot(self.path,self.child))
        self.write(b'{"features":[]}')
        self.assertEqual(artifact.snapshot(self.path,self.child),b'{"features":[]}')

    def test_receipt_cannot_name_another_file_or_accept_changed_bytes(self):
        for receipt in ({'sha256':'0'*64},{'path':'/run/secrets/private','sha256':'0'*64}):
            with self.assertRaisesRegex(RuntimeError,'receipt_mismatch'):
                artifact.validate_receipt(json.dumps(receipt),b'{}')
        with self.assertRaisesRegex(RuntimeError,'receipt_mismatch'):
            artifact.validate_receipt('{"sha256":"'+'0'*64+'"}',None)

    def test_symlinks_hardlinks_shared_modes_and_wrong_owners_are_rejected(self):
        other=Path(self.temp.name)/'other.json';other.write_bytes(b'{}');other.chmod(0o600)
        self.path.symlink_to(other)
        with self.assertRaisesRegex(RuntimeError,'boundary_rejected'):artifact.snapshot(self.path,self.child)
        self.path.unlink();os.link(other,self.path)
        with self.assertRaisesRegex(RuntimeError,'boundary_rejected'):artifact.snapshot(self.path,self.child)
        self.path.unlink();self.write(b'{}');self.path.chmod(0o644)
        with self.assertRaisesRegex(RuntimeError,'boundary_rejected'):artifact.snapshot(self.path,self.child)
        self.path.chmod(0o600)
        with self.assertRaisesRegex(RuntimeError,'boundary_rejected'):
            artifact.snapshot(self.path,SimpleNamespace(uid=self.child.uid+1,gid=self.child.gid))

    def test_oversized_and_non_object_artifacts_cannot_enter_recovery(self):
        self.write(b'[]');self.assertIsNone(artifact.snapshot(self.path,self.child))
        with self.path.open('wb') as f:f.truncate(artifact.MAX_BYTES+1)
        with self.assertRaisesRegex(RuntimeError,'boundary_rejected'):artifact.snapshot(self.path,self.child)
