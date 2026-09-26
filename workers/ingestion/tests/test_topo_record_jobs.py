from __future__ import annotations

import json
import os
from pathlib import Path
import hashlib
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from climbing_ingest_worker.topo_record_jobs import _stage_archive_evidence, parse_output, pass_timeout_seconds


class TopoRecordPassTest(unittest.TestCase):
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
        self.assertEqual(parse_output(json.dumps(extraction), "discrepancy_retry"), extraction)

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
            parse_output('{"observations":[{"sourceUnitKey":"a","kind":"sport_route",'
                         '"fields":{"grade":6.5}}],"imageRegions":[]}', "extraction")
        with self.assertRaises(ValueError):
            parse_output('{"observations":[],"observations":[],"imageRegions":[]}', "extraction")


if __name__ == "__main__":
    unittest.main()
