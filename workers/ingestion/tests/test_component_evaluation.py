import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from climbing_ingest_worker.auto_patch import analysis_fixture_paths, analysis_verification_report
from climbing_ingest_worker.component_evaluation import SCHEMA_VERSION, evaluate_component, require_held_out_polarities, stage_fixture_crops
from climbing_ingest_worker.codex_environment import copy_storage_file_into_workspace


class ComponentEvaluationTest(unittest.TestCase):
    def fixture(self, source="document", partition="trigger", polarity="positive"):
        return {"schemaVersion": SCHEMA_VERSION, "id": source, "component": "coordinate_extraction", "sourceDocumentId": source,
            "partition": partition, "polarity": polarity, "input": {"text": "geo:38.7,-9.4", "format": "url"},
            "expected": {"coordinates": [-9.4, 38.7]}}

    def test_real_coordinate_parser_is_evaluated_and_wrong_output_fails(self):
        fixture = self.fixture()
        self.assertTrue(evaluate_component(fixture, workspace=Path.cwd())["ok"])
        fixture["expected"]["coordinates"] = [38.7, -9.4]
        self.assertFalse(evaluate_component(fixture, workspace=Path.cwd())["ok"])

    def test_component_guard_requires_both_polarities_and_other_sources(self):
        trigger = self.fixture()
        positive = self.fixture("held-positive", "held_out")
        negative = self.fixture("held-negative", "held_out", "negative")
        require_held_out_polarities([trigger, positive, negative])
        for fixtures in ([trigger], [trigger, positive], [trigger, positive, {**negative, "sourceDocumentId": "document"}]):
            with self.subTest(fixtures=fixtures), self.assertRaisesRegex(ValueError, "held-out"):
                require_held_out_polarities(fixtures)

    def test_held_out_evidence_and_results_are_not_exposed_to_patch_model(self):
        with tempfile.TemporaryDirectory() as directory:
            files = []
            for fixture in (self.fixture(), self.fixture("secret-held", "held_out")):
                path = Path(directory) / f"{fixture['id']}.json"
                path.write_text(json.dumps(fixture))
                files.append(path)
            self.assertEqual(analysis_fixture_paths(files), files[:1])
        report = {"commands": [{"name": "parser-eval", "stdout": json.dumps({"fixtures": [{"id": "trigger", "partition": "trigger"}, {"id": "secret-held", "partition": "held_out"}]}), "stderr": "secret crop detail"}]}
        self.assertNotIn("secret", json.dumps(analysis_verification_report(report)))
        self.assertIn("secret-held", json.dumps(report))

    def test_crop_is_ephemeral_read_only_and_digest_verified(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            storage, workspace = root / "storage", root / "workspace"
            storage.mkdir(); workspace.mkdir()
            source = storage / "source.png"
            image = Image.new("RGB", (100, 100), "white")
            image.save(source)
            crop = root / "expected.png"
            image.crop((10, 10, 60, 80)).save(crop)
            digest = hashlib.sha256(crop.read_bytes()).hexdigest()
            fixture = {**self.fixture(), "component": "ocr_region_classification", "sourceCrop": {"storagePath": str(source), "sha256": digest, "sourcePixelBox": [10, 10, 60, 80]}, "input": {"role": "picture"}, "expected": {"ordinaryProse": False, "admittedText": ""}}
            metadata = root / "fixture.json"
            metadata.write_text(json.dumps(fixture))
            before = source.read_bytes(), metadata.read_bytes()
            paths = stage_fixture_crops([metadata], workspace, storage_root=storage)
            self.assertEqual(paths[0].stat().st_mode & 0o222, 0)
            self.assertTrue(evaluate_component(fixture, workspace=workspace)["ok"])
            self.assertEqual(before, (source.read_bytes(), metadata.read_bytes()))
            paths[0].chmod(0o644); paths[0].write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "exact staged"):
                evaluate_component(fixture, workspace=workspace)

    def test_no_follow_and_byte_bound_before_copy(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            source.write_bytes(b"source evidence")
            source_link = root / "link"
            source_link.symlink_to(source)
            with self.assertRaises((RuntimeError, OSError)):
                copy_storage_file_into_workspace(root, source_link, root / "out")
            with self.assertRaisesRegex(RuntimeError, "bounded"):
                copy_storage_file_into_workspace(root, source, root / "out", max_bytes=1)
            self.assertFalse((root / "out").exists())


if __name__ == "__main__":
    unittest.main()
