from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from climbing_web_capture.storage import ContentAddressedStore


class ContentAddressedStorageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.storage_dir = Path(self.temporary.name)
        self.store = ContentAddressedStore(self.storage_dir)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def test_repeated_archive_publication_preserves_the_first_inode(self) -> None:
        manifest = self.store.put_manifest({"schemaVersion": "test.v1"})
        evidence = self.store.put_blob(b"immutable evidence")

        first = self.store.put_archive(manifest_content=manifest, evidence=[evidence])
        first_inode = first.storage_path.stat().st_ino
        second = self.store.put_archive(manifest_content=manifest, evidence=[evidence])

        self.assertEqual(second.sha256, first.sha256)
        self.assertEqual(second.storage_path.stat().st_ino, first_inode)

    def test_blob_publication_rejects_an_existing_symlink(self) -> None:
        content = b"immutable evidence"
        outside = self.storage_dir / "outside"
        outside.write_bytes(content)
        digest = self.store.put_blob(content).sha256
        target = self.store.root / "blobs" / "sha256" / digest[:2] / digest
        target.unlink()
        os.symlink(outside, target)

        with self.assertRaisesRegex(RuntimeError, "Content-addressed path collision"):
            self.store.put_blob(content)


if __name__ == "__main__":
    unittest.main()
