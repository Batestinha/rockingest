from __future__ import annotations

import json
import os
from pathlib import Path
import hashlib
import tempfile
import unittest
from contextlib import nullcontext
from unittest.mock import MagicMock, patch
from zipfile import ZipFile

from climbing_ingest_worker.topo_record_jobs import (TopoPassStageError,_prompt,_retry_assignments,
    _page_pass,_stage_archive_evidence,_topo_failure_diagnostic,_web_output_schema,parse_output,pass_timeout_seconds)


class TopoRecordPassTest(unittest.TestCase):
    def test_native_web_schema_preserves_blank_cells_unknown_grades_and_typed_scope(self) -> None:
        from jsonschema import Draft202012Validator, ValidationError, validate

        fields={"areaName":"Guincho","sectorName":"Boulder Abano","sourceScope":"",
                "sourceColumns":[{"columnIndex":0,"header":"Nome","rawValue":""},
                                 {"columnIndex":1,"header":"Grau","rawValue":"?"}]}
        semantics=[{"sourceUnitKey":"a"*64,"contextKind":"history","notes":[]}]
        extraction={"observations":[{"sourceUnitKey":"b"*64,"kind":"boulder_problem","fields":fields},
                                    {"sourceUnitKey":"c"*64,"kind":"sector","fields":{"name":"Guincho"}}],
                    "semantics":semantics,"imageRegions":[]}
        census={"rows":[{"ordinal":0,"fields":{"routeKind":"boulder_problem",**fields}}],
                "headings":["Guincho"],"notes":[],"semantics":semantics,"imageRegions":[]}
        for is_census,value in ((False,extraction),(True,census)):
            schema=_web_output_schema(is_census)
            Draft202012Validator.check_schema(schema)
            validate(value,schema)
            self.assertEqual(parse_output(json.dumps(value),"source_census" if is_census else "extraction",
                                          semantic_web=True),value)
            invalid=json.loads(json.dumps(value))
            del invalid["semantics"]
            with self.assertRaises(ValidationError):
                validate(invalid,schema)
        with self.assertRaises(ValidationError):
            validate({**extraction,"ready":True},_web_output_schema(False))
        invalid=json.loads(json.dumps(census))
        invalid["rows"][0]["fields"]["sectorName"]=None
        with self.assertRaises(ValidationError):
            validate(invalid,_web_output_schema(True))

    def test_web_pass_supplies_native_schema_including_census_retry(self) -> None:
        for kind,retry_kind,census in (("extraction",None,False),("source_census",None,True),
                                       ("discrepancy_retry","source_census",True)):
            with self.subTest(kind=kind),tempfile.TemporaryDirectory() as temporary:
                workspace=Path(temporary)
                conn=MagicMock()
                conn.execute.return_value.fetchone.return_value=None
                page={"id":"page-1","pageNumber":50,"recipe":"web-semantic-review-v1","retryKind":retry_kind}
                def inspect_call(*args,**kwargs):
                    self.assertEqual(json.loads(kwargs["output_schema"].read_text()),_web_output_schema(census))
                    self.assertEqual(kwargs["task"],"topo_verification" if census else "topo_extraction")
                    raise RuntimeError("stop before provider call")
                with patch("climbing_ingest_worker.topo_record_jobs.disposable_codex_directory",return_value=nullcontext(workspace)),\
                     patch("climbing_ingest_worker.topo_record_jobs._staged_page",return_value=("page.png","source.html",[])),\
                     patch("climbing_ingest_worker.topo_record_jobs.prepare_codex_workspace"),\
                     patch("climbing_ingest_worker.topo_record_jobs.codex_child_process_config"),\
                     patch("climbing_ingest_worker.topo_record_jobs._run_codex_exec_locked",side_effect=inspect_call),\
                     self.assertRaisesRegex(TopoPassStageError,"stop before provider call"):
                    _page_pass(conn,{"id":"job-1"},page,kind,owned=MagicMock())

    def test_web_semantic_recipe_requires_complete_typed_classification(self) -> None:
        value = {"observations":[],"imageRegions":[],"semantics":[{"sourceUnitKey":"a"*64,
            "contextKind":"history","notes":[]}]}
        self.assertEqual(parse_output(json.dumps(value),"extraction",semantic_web=True),value)
        with self.assertRaises(ValueError):
            parse_output(json.dumps(value),"extraction")
        value["semantics"][0]["notes"]=[{"kind":"safety_note","text":"Bring long slings.","placeName":"",
            "temporalScope":"operational","rationale":"Equipment instruction"}]
        self.assertEqual(parse_output(json.dumps(value),"extraction",semantic_web=True),value)
        del value["semantics"][0]["notes"][0]["temporalScope"]
        with self.assertRaises(ValueError):
            parse_output(json.dumps(value),"extraction",semantic_web=True)

    def test_web_census_has_raw_text_context_without_extraction_answers(self) -> None:
        page={"pageNumber":10,"recipe":"web-semantic-review-v1","units":[{"key":"private-inventory"}],
              "textUnits":[{"key":"a"*64,"rawText":"History"}],"sourceContext":[{"title":"Guincho"}]}
        instruction,raw=_prompt("source_census",page,"page.png","source.html",[]).split("\n",1)
        context=json.loads(raw)
        self.assertIsNone(context["units"])
        self.assertEqual(context["textUnits"],page["textUnits"])
        self.assertNotIn("private-inventory",raw)
        self.assertIn("historical scope",instruction)
        self.assertIn("h4-h6",instruction)

    def test_failure_diagnostics_keep_only_fixed_stage_and_bounded_metadata(self) -> None:
        class DatabaseFailure(RuntimeError):
            sqlstate = "23514"

        secret = "private-model-output-must-not-be-logged"
        code, diagnostic = _topo_failure_diagnostic(
            TopoPassStageError("persist", DatabaseFailure(secret)),
            "job-1", "page-1", "source_census", 1,
        )
        self.assertEqual(code, "topo_pass_persist_failed")
        self.assertEqual(diagnostic, {
            "phase": "topo_pass_failure",
            "jobId": "job-1",
            "sourcePageId": "page-1",
            "passKind": "source_census",
            "passNumber": 1,
            "stage": "persist",
            "errorCode": "topo_pass_persist_failed",
            "exceptionType": "DatabaseFailure",
            "sqlstate": "23514",
        })
        self.assertNotIn(secret, json.dumps(diagnostic))

    def test_parse_failure_preserves_malformed_topo_code(self) -> None:
        parse_error = json.JSONDecodeError("private response", "private response", 0)
        code, diagnostic = _topo_failure_diagnostic(
            TopoPassStageError("parse", parse_error), "job-1", "page-1", "extraction", 1,
        )
        self.assertEqual(code, "malformed_topo_pass")
        self.assertEqual(diagnostic["stage"], "parse")
        self.assertNotIn("private response", json.dumps(diagnostic))

    def test_image_regions_stage_only_hash_bound_archive_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            workspace = root / "workspace"
            workspace.mkdir()
            content = b"image-region-evidence"
            digest = hashlib.sha256(content).hexdigest()
            entry = f"blobs/sha256/{digest[:2]}/{digest}"
            raw_html = b"<main><h1>Captured heading</h1></main>"
            raw_digest = hashlib.sha256(raw_html).hexdigest()
            raw_entry = f"blobs/sha256/{raw_digest[:2]}/{raw_digest}"
            archive_path = root / "capture.zip"
            with ZipFile(archive_path, "w") as archive:
                archive.writestr(entry, content)
                archive.writestr(raw_entry, raw_html)
            page = {"sourceStoragePath": str(archive_path), "imageRegions": [
                {"regionKey": "0", "sha256": digest, "archiveStoragePath": entry,
                 "mediaType": "image/png"},
                {"regionKey": "1", "sha256": digest, "archiveStoragePath": entry,
                 "mediaType": "image/png"}], "rawArchiveStoragePath": raw_entry,
                "rawSha256": raw_digest}
            raw_name, staged = _stage_archive_evidence(page, workspace, root, include_raw_html=True)
            self.assertEqual(raw_name, "source.html")
            self.assertEqual((workspace / "source.html").read_bytes(), raw_html)
            self.assertEqual(staged, [{"regionKey": "0", "imagePath": "region-000.png",
                                       "sha256": digest},
                                      {"regionKey": "1", "imagePath": "region-000.png",
                                       "sha256": digest}])
            self.assertEqual((workspace / "region-000.png").read_bytes(), content)
            page["imageRegions"][0]["sha256"] = "0" * 64
            with self.assertRaises(ValueError):
                _stage_archive_evidence(page, workspace, root, include_raw_html=False)

    def test_model_pass_fits_host_work_quantum(self) -> None:
        with patch.dict(os.environ, {"TOPOMARE_WORK_QUANTUM_SECONDS": "780"}):
            self.assertEqual(pass_timeout_seconds(), 690)
        with patch.dict(os.environ, {"TOPOMARE_WORK_QUANTUM_SECONDS": "300"}):
            self.assertEqual(pass_timeout_seconds(), 210)
        with patch.dict(os.environ, {"TOPOMARE_WORK_QUANTUM_SECONDS": "900"}):
            with self.assertRaises(ValueError):
                pass_timeout_seconds()

    def test_strict_extraction_and_source_census(self) -> None:
        extraction = {"observations": [{"sourceUnitKey": "a" * 64,
                        "kind": "sport_route", "fields": {"name": "Same", "grade": "6a"}}],
                      "imageRegions": [{"regionKey": "page", "decision": "no_route_labels", "labels": []}]}
        census = {"rows": [{"ordinal": 0, "fields": {"routeKind": "sport_route", "sourceColumns": [
                    {"columnIndex": 0, "header": "Route Name", "rawValue": "Same"}]}}],
                  "headings": ["Sector"], "notes": [], "imageRegions": extraction["imageRegions"]}
        self.assertEqual(parse_output(json.dumps(extraction), "extraction"), extraction)
        self.assertEqual(parse_output(json.dumps(census), "source_census"), census)
        missing_kind = json.loads(json.dumps(census))
        del missing_kind["rows"][0]["fields"]["routeKind"]
        self.assertEqual(parse_output(json.dumps(missing_kind), "source_census"), missing_kind)
        self.assertEqual(parse_output(json.dumps(extraction), "discrepancy_retry"), extraction)
        unlinked = {"observations": [], "imageRegions": [
            {"regionKey": "0", "decision": "unlinked_labels", "labels": ["3", "7C"]}]}
        self.assertEqual(parse_output(json.dumps(unlinked), "extraction"), unlinked)

    def test_discrepancy_retry_can_recheck_the_source_only_census(self) -> None:
        prompt = _prompt("discrepancy_retry", {"pageNumber": 3, "retryKind": "source_census",
                "imageRegions": [{"regionKey": "0"}], "retryIssues": [{"field": "name", "routeOrdinal": 7}]},
                "page.png", "layout.txt", [])
        instruction, context = prompt.split("\n", 1)
        self.assertIn("Return exactly JSON {rows:", instruction)
        self.assertIn("single discrepancy-directed retry", instruction)
        self.assertIsNone(json.loads(context)["units"])
        self.assertEqual(json.loads(context)["discrepancies"][0]["routeOrdinal"], 7)

    def test_both_passes_cover_captured_access_headings_and_link_labels(self) -> None:
        page = {"pageNumber": 11, "imageRegions": []}
        for kind in ("extraction", "source_census"):
            with self.subTest(kind=kind):
                instruction = _prompt(kind, page, "page.png", "source.html", []).split("\n", 1)[0]
                self.assertIn("How to Get There", instruction)
                self.assertIn("Anchor Safety Guidelines", instruction)
                self.assertIn("Acesso e Restrições", instruction)
        census = _prompt("source_census", page, "page.png", "source.html", []).split("\n", 1)[0]
        self.assertIn("'mais info'", census)
        self.assertIn("COMMENTS, and Legends when they are h1–h3", census)
        self.assertIn("For PDFs, do not count map scale, legend", census)
        extraction = _prompt("extraction", page, "page.png", "source.html", []).split("\n", 1)[0]
        self.assertIn("Sport, Boulder and SECTORS index pages", extraction)
        self.assertIn("without placeKind", extraction)
        self.assertIn("unlinked_labels", extraction)
        self.assertIn("unlinked_labels", census)

    def test_single_retry_cycle_directs_each_affected_page_to_its_own_pass(self) -> None:
        job_input = {"retryPlan": [
            {"pageId": "page-1", "kind": "source_census", "issues": [
                {"pageId": "page-1", "code": "source_census_notes"}]},
            {"pageId": "page-7", "kind": "extraction", "issues": [
                {"pageId": "page-7", "code": "model_field_mismatch"}]}]}
        self.assertEqual(_retry_assignments(job_input, "page-1")[0][0], "source_census")
        self.assertEqual(_retry_assignments(job_input, "page-7")[0][0], "extraction")
        self.assertEqual(_retry_assignments(job_input, "page-2"), [])
        combined = {"retryPlan": [job_input["retryPlan"][0],
                                  {"pageId": "page-1", "kind": "extraction", "issues": [
                                      {"pageId": "page-1", "code": "unsupported_model_kind"}]}]}
        self.assertEqual({kind for kind, _ in _retry_assignments(combined, "page-1")},
                         {"extraction", "source_census"})
        with self.assertRaisesRegex(ValueError, "repeats a pass kind"):
            _retry_assignments({"retryPlan": [job_input["retryPlan"][0]] * 2}, "page-1")

    def test_malformed_output_cannot_be_recorded_as_a_pass(self) -> None:
        for text in ('```json\n{}\n```', '{"observations":[]}',
                     '{"observations":[],"imageRegions":[],"ready":true}',
                     '{"observations":[{"sourceUnitKey":"a"}],"imageRegions":[]}'):
            with self.subTest(text=text), self.assertRaises((ValueError, json.JSONDecodeError)):
                parse_output(text, "extraction")
        with self.assertRaises(ValueError):
            parse_output(json.dumps({"observations": [], "imageRegions": [
                {"regionKey": "page", "decision": "cited_labels", "labels": []}]}), "extraction")
        with self.assertRaises(ValueError):
            parse_output(json.dumps({"observations": [], "imageRegions": [
                {"regionKey": "0", "decision": "unlinked_labels", "labels": []}]}), "extraction")
        with self.assertRaises(ValueError):
            parse_output('{"observations":[{"sourceUnitKey":"a","kind":"sport_route",'
                         '"fields":{"grade":6.5}}],"imageRegions":[]}', "extraction")
        with self.assertRaises(ValueError):
            parse_output('{"observations":[],"observations":[],"imageRegions":[]}', "extraction")


if __name__ == "__main__":
    unittest.main()
