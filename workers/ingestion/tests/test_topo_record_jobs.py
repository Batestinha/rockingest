from __future__ import annotations

import json
import unittest

from climbing_ingest_worker.topo_record_jobs import parse_output


class TopoRecordPassTest(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
