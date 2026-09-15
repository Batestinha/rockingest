import hashlib
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

from PIL import Image


class ReleaseComponentStagingTest(unittest.TestCase):
    def helper(self):
        filename = Path("ops/local-release/stage-component-evidence.py").resolve()
        spec = importlib.util.spec_from_file_location("installed_staging_fixture", filename)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_real_staging_retains_held_out_without_modifying_source_or_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            storage, fixtures, output = root / "storage", root / "fixtures", root / "output"
            storage.mkdir(); fixtures.mkdir()
            source = storage / "source.png"
            Image.new("RGB", (60, 60), "white").save(source)
            expected = root / "expected.png"
            with Image.open(source) as image:
                image.crop((10, 10, 30, 40)).save(expected)
            digest = hashlib.sha256(expected.read_bytes()).hexdigest()
            fixture = {"schemaVersion": "extraction-component-fixture.v1", "component": "ocr_region_classification",
                       "sourceDocumentId": "held-out", "partition": "held_out", "polarity": "negative",
                       "sourceWorkId":"independent-work","editionAssertionId":"confirmed-source-edition",
                       "input": {"role": "picture"}, "expected": {"ordinaryProse": False},
                       "sourceCrop": {"sha256": digest, "sourcePixelBox": [10, 10, 30, 40], "storagePath": str(source)}}
            filename = fixtures / "held-out.json"
            filename.write_text(json.dumps(fixture))
            original = source.read_bytes(), filename.read_bytes()
            result = self.helper().stage(roots=[fixtures], destination=output, storage_root=storage)
            self.assertEqual(result["crops"][0]["sha256"], digest)
            self.assertEqual(result["fixtures"][0]["sha256"],hashlib.sha256(original[1]).hexdigest())
            self.assertEqual(json.loads(filename.read_text())["sourceWorkId"],"independent-work")
            self.assertEqual(json.loads(filename.read_text())["editionAssertionId"],"confirmed-source-edition")
            self.assertEqual(original, (source.read_bytes(), filename.read_bytes()))
            self.assertEqual((output / "source-evidence" / (digest + ".png")).stat().st_mode & 0o222, 0)
            source.rename(storage / "original.png")
            source.symlink_to(storage / "original.png")
            with self.assertRaises((RuntimeError, OSError)):
                self.helper().stage(roots=[fixtures], destination=root / "rejected", storage_root=storage)


if __name__ == "__main__":
    unittest.main()
