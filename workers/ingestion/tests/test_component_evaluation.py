import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from climbing_ingest_worker.auto_patch import analysis_fixture_paths, analysis_verification_report
from climbing_ingest_worker.component_evaluation import SCHEMA_VERSION, component_fixture, evaluate_component, require_held_out_polarities, stage_fixture_crops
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

    def test_rating_chart_and_legend_evaluate_extraction_not_input_shape(self):
        examples = [
            ("rating_extraction", {"criterion":"beauty", "filled":[1,1,.5,0,0], "direction":"higher_is_more",
              "declaredScale":"five stars", "sourceWording":"Beleza", "subjectName":"Crag"},
             {"numerator":2.5,"denominator":5,"subjective":True,"disposition":"unresolved"}),
            ("chart_extraction", {"title":"Grades", "scope":"sector", "horizontalAxis":"grade", "verticalAxis":"count", "unit":"routes",
              "categories":[{"category":"6a","barPixels":25}],"axisPixels":100,"axisMax":40,"subjectName":"Crag","sourceWording":"Vias"},
             {"values":[{"category":"6a","value":10.0,"uncertainty":.8,"basis":"estimated"}],"disposition":"unresolved"}),
            ("legend_extraction", {"mode":"resolve","symbolId":"sun","legends":[],"sourceWorkId":"work","editionAssertionId":"edition"},
             {"status":"unresolved","reason":"unknown_or_conflicting_legend","alternatives":[]}),
        ]
        for component, data, expected in examples:
            with self.subTest(component=component):
                fixture = {**self.fixture(),"component":component,"input":data,"expected":expected}
                self.assertTrue(evaluate_component(fixture,workspace=Path.cwd())["ok"])
                fixture["expected"] = {**expected,"invented":True}
                self.assertFalse(evaluate_component(fixture,workspace=Path.cwd())["ok"])

    def test_novel_transcription_fixture_binds_exact_target_crop_and_role(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.png"
            image = Image.new("RGB",(100,100),"white")
            image.save(source)
            region = {"role":"picture","boundingBox":{"x":0,"y":0,"width":1,"height":1},
                      "sourcePixelBox":[0,0,100,100],"cropSha256":hashlib.sha256(source.read_bytes()).hexdigest()}
            gap = {"component":"ocr_text","polarity":"positive","evidenceText":"Pedra","targetRole":"text",
                   "targetBoundingBox":{"x":.1,"y":.2,"width":.4,"height":.2}}
            fixture = component_fixture(gap,region,source_document_id="document",source_page_id="page",image_storage_path=str(source))
            self.assertEqual(fixture["input"]["role"],"text")
            self.assertEqual(fixture["expectationVerification"]["state"],"human_review_required")
            self.assertTrue(fixture["expectationVerification"]["independentOfFailedExtraction"])
            self.assertEqual(fixture["sourceCrop"]["sourcePixelBox"],[10,20,50,40])
            self.assertNotEqual(fixture["sourceCrop"]["sha256"],region["cropSha256"])
            metadata=root/"fixture.json"; metadata.write_text(json.dumps(fixture))
            workspace=root/"workspace"; workspace.mkdir()
            stage_fixture_crops([metadata],workspace,storage_root=root)
            image.putpixel((0,0),(0,0,0)); image.save(source)
            with self.assertRaisesRegex(ValueError,"reviewed crop"):
                component_fixture(gap,region,source_document_id="document",source_page_id="page",image_storage_path=str(source))

    def test_ambiguous_visual_expectation_cannot_enter_patch_synthesis(self):
        trigger={**self.fixture(),"expectationVerification":{"state":"human_review_required","machine":None,
          "independentOfFailedExtraction":True}}
        with self.assertRaisesRegex(ValueError,"human confirmation"):
            require_held_out_polarities([trigger,self.fixture("positive","held_out"),self.fixture("negative","held_out","negative")])

    def test_visual_origin_marks_only_fields_citing_the_transcription(self):
        from climbing_ingest_worker.ocr_adjudication import _mark_visual_fields
        value={"name":{"value":"Pedra","citation":{"sourceText":"1 Pedra 6a"}},
               "area":{"value":"Sintra","citation":{"sourceText":"Sintra"}}}
        result=_mark_visual_fields(value,{"origin":"codex_visual_transcription","observedInOcr":False},"1 Pedra 6a")
        self.assertFalse(result["name"]["evidenceOrigin"]["observedInOcr"])
        self.assertNotIn("evidenceOrigin",result["area"])

    def test_component_guard_requires_both_polarities_and_other_sources(self):
        trigger = self.fixture()
        positive = self.fixture("held-positive", "held_out")
        negative = self.fixture("held-negative", "held_out", "negative")
        require_held_out_polarities([trigger, positive, negative])
        for fixtures in ([trigger], [trigger, positive], [trigger, positive, {**negative, "sourceDocumentId": "document"}]):
            with self.subTest(fixtures=fixtures), self.assertRaisesRegex(ValueError, "held-out"):
                require_held_out_polarities(fixtures)

    def test_new_component_promotion_requires_different_works_and_confirmed_editions(self):
        trigger={**self.fixture(),"sourceWorkId":"work-a","editionAssertionId":"edition-a"}
        positive={**self.fixture("other-pdf","held_out"),"sourceWorkId":"work-b","editionAssertionId":"edition-b"}
        negative={**self.fixture("other-page","held_out","negative"),"sourceWorkId":"work-b","editionAssertionId":"edition-b"}
        require_held_out_polarities([trigger,positive,negative],require_work_context=True)
        with self.assertRaisesRegex(ValueError,"different source work"):
            require_held_out_polarities([trigger,{**positive,"sourceWorkId":"work-a","editionAssertionId":"new-edition"},negative],require_work_context=True)
        for missing in ("sourceWorkId","editionAssertionId"):
            incomplete={key:value for key,value in positive.items() if key!=missing}
            with self.subTest(missing=missing), self.assertRaisesRegex(ValueError,"requires"):
                require_held_out_polarities([trigger,incomplete,negative],require_work_context=True)
        # Legacy corpus files remain readable but cannot qualify a new patch.
        legacy=[self.fixture(),self.fixture("positive","held_out"),self.fixture("negative","held_out","negative")]
        require_held_out_polarities(legacy)
        with self.assertRaisesRegex(ValueError,"source work identity"):
            require_held_out_polarities(legacy,require_work_context=True)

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
