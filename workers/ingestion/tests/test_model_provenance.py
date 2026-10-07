import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from climbing_ingest_worker.model_provenance import qualified_model_manifest
from climbing_ingest_worker.parsers import _bbox_from_docling, normalize_bbox


class ModelProvenanceTest(unittest.TestCase):
    def test_exact_model_bytes_required_without_download_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            weights = root / "weights"
            weights.write_bytes(b"qualified model")
            lock = root / "lock.json"
            lock.write_text(json.dumps({"schemaVersion": "rockingest-docling-model-lock.v1",
                "models": [{"repository": "fixture", "revision": "a" * 40,
                            "files": [{"path": "weights", "bytes": weights.stat().st_size,
                                       "sha256": hashlib.sha256(weights.read_bytes()).hexdigest()}]}]}))
            manifest = qualified_model_manifest(directory=root, lock=lock)
            self.assertEqual(len(manifest["manifestSha256"]), 64)
            self.assertEqual(manifest["settings"]["device"], "cpu")
            weights.write_bytes(b"untrusted model")
            with self.assertRaisesRegex(RuntimeError, "missing or changed"):
                qualified_model_manifest(directory=root, lock=lock)
            weights.unlink()
            weights.symlink_to(lock)
            with self.assertRaisesRegex(RuntimeError, "missing or changed"):
                qualified_model_manifest(directory=root, lock=lock)

    def test_pdf_rounding_at_page_edges_cannot_overflow_normalized_bounds(self):
        box = normalize_bbox(-.5, 5, 101, 96, 100, 100)
        self.assertEqual(box, {"x": 0, "y": .05, "width": 1, "height": .95})
        self.assertIsNone(_bbox_from_docling({"l": 110, "t": 5, "r": 120, "b": 10}, page_width=100, page_height=100))
        self.assertEqual(normalize_bbox(float("nan"), 0, 1, 1, 100, 100)["width"], 0)


if __name__ == "__main__":
    unittest.main()
