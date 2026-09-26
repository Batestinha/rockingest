from __future__ import annotations

import json
import io
import tempfile
import unittest
from pathlib import Path
from contextlib import redirect_stdout
from unittest.mock import patch

from climbing_ingest_worker.eval_parser import _matches, evaluate, evaluate_fixture, main


class ParserEvalTest(unittest.TestCase):
    def test_captured_html_route_fixture_does_not_require_pdf_ocr_regions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fixture = self.write_fixture(Path(tmp), "web-route.json", {
                "schemaVersion": "captured-route-fixture.v1",
                "mediaType": "application/vnd.rockingest.web-snapshot+zip",
                "page": {"pageNumber": 1, "text": "", "artifact": {"source": {"kind": "web_snapshot"},
                         "tables": []}},
                "expected": {"mustInclude": [{"entityType": "sport_route", "displayName": "Cova da Estreia"}]},
            })
            report = evaluate_fixture(fixture)
        self.assertFalse(report["ok"])
        self.assertEqual(report["missedExpected"][0]["displayName"], "Cova da Estreia")

    def test_route_field_assertions_reject_blank_or_altered_parser_claims(self) -> None:
        candidate = {
            'entity_type':'boulder_problem', 'display_name':'Trikini',
            'raw_payload':{'description':{'value':'Sair pela direita.'},
                           'firstAscent':{'value':'Ricardo Alves'}},
            'normalized_payload':{'safetyWarnings':['EXPO']},
            'source_citations':[{'sourceText':'3 Trikini 6c+ EXPO! Sair pela direita. Ricardo Alves'}],
        }
        expectation = {'entityType':'boulder_problem','displayName':'Trikini',
                       'sourceTextContains':'3 Trikini 6c+ EXPO! Sair pela direita. Ricardo Alves',
                       'rawPayloadTextContains':{'description':'Sair pela direita.',
                                                 'firstAscent':'Ricardo Alves'},
                       'normalizedPayloadContains':{'safetyWarnings':['EXPO']}}
        self.assertTrue(_matches(candidate, expectation))
        self.assertFalse(_matches({**candidate, 'raw_payload':{'description':{'value':''}}}, expectation))
        self.assertFalse(_matches({**candidate, 'normalized_payload':{}}, expectation))

    def test_pdf_route_fields_reject_missing_number_or_wrong_star_rating(self) -> None:
        candidate = {'entity_type':'boulder_problem','display_name':'Sensual Visions',
                     'raw_payload':{'sourceLabel':{'value':'1'},'sitStart':{'value':True},
                                    'classification':{'value':'∗∗'}},
                     'source_citations':[{'sourceText':'1 Sensual Visions CS 6a+ ∗∗'}]}
        expectation = {'entityType':'boulder_problem','displayName':'Sensual Visions',
                       'rawPayloadFieldEquals':{'sourceLabel':'1','sitStart':True,'classification':'∗∗'}}
        self.assertTrue(_matches(candidate, expectation))
        self.assertFalse(_matches({**candidate, 'raw_payload':{'sitStart':{'value':True},
                        'classification':{'value':'∗∗'}}}, expectation))
        self.assertFalse(_matches({**candidate, 'raw_payload':{**candidate['raw_payload'],
                        'classification':{'value':'∗'}}}, expectation))

    def test_route_table_columns_are_checked_as_exact_source_values(self) -> None:
        columns = [{'columnIndex':0, 'header':'Route Name', 'rawValue':'Cova da Estreia'},
                   {'columnIndex':1, 'header':'Grade', 'rawValue':'?'}]
        candidate = {'entity_type':'sport_route', 'display_name':'Cova da Estreia',
                     'raw_payload':{'tableContext':{'sourceColumns':columns}}}
        expectation = {'entityType':'sport_route', 'displayName':'Cova da Estreia',
                       'rawPayloadSourceColumns':columns}
        self.assertTrue(_matches(candidate, expectation))
        self.assertFalse(_matches({**candidate, 'raw_payload':{'tableContext':{'sourceColumns':columns[:1]}}}, expectation))

    def test_repeated_source_rows_require_distinct_candidates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            source_rows = ["1 | ? | ? | Traditional", "2 | ? | ? | Traditional"]
            fixture = self.write_fixture(Path(tmp), "repeated-placeholder.json", {
                "schemaVersion": "captured-route-fixture.v1",
                "mediaType": "application/vnd.rockingest.web-snapshot+zip",
                "page": {"pageNumber": 1, "text": "", "artifact": {"source": {"kind": "web_snapshot"}}},
                "expected": {"mustInclude": [
                    {"entityType": "sport_route", "displayName": "?", "sourceTextContains": row}
                    for row in source_rows
                ]},
            })
            merged = {"entity_type": "sport_route", "display_name": "?",
                      "raw_payload": {"grade": {"value": "?"}},
                      "normalized_payload": {"sourceNameState": "source_placeholder"},
                      "source_citations": [{"sourceText": row} for row in source_rows]}
            with patch("climbing_ingest_worker.eval_parser.extract_candidates", return_value=[merged]):
                report = evaluate_fixture(fixture)
            self.assertEqual(len(report["missedExpected"]), 1)
            distinct = [{**merged, "source_citations": [{"sourceText": row}],
                         "normalized_payload": {"sourceNameState": "source_placeholder",
                                                "tableKey": "table-1", "renderedTableRowIndex": index}}
                        for index, row in enumerate(source_rows)]
            with patch("climbing_ingest_worker.eval_parser.extract_candidates", return_value=distinct):
                report = evaluate_fixture(fixture)
            self.assertTrue(report["ok"])
            self.assertEqual(report["duplicateFingerprints"], [])

    def write_fixture(self, directory: Path, name: str, fixture: dict) -> Path:
        path = directory / name
        path.write_text(json.dumps(fixture), encoding="utf-8")
        return path

    def test_passes_matching_expected_candidate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fixture = self.write_fixture(
                Path(tmp),
                "route.json",
                {
                    "id": "route",
                    "sourceDocumentId": "22222222-2222-2222-2222-222222222222",
                    "page": {
                        "pageNumber": 1,
                        "text": "1 Midnight Arete 6b+ 25m",
                        "artifact": {},
                    },
                    "expected": {
                        "mustInclude": [
                            {
                                "entityType": "sport_route",
                                "displayName": "Midnight Arete",
                                "grade": "6b+",
                            }
                        ],
                        "mustNotInclude": [],
                    },
                },
            )

            report = evaluate([fixture])

        self.assertTrue(report["ok"])
        self.assertEqual(report["fixtureCount"], 1)
        self.assertEqual(report["totals"]["missedExpected"], 0)

    def test_fails_missing_expected_candidate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fixture = self.write_fixture(
                Path(tmp),
                "missing.json",
                {
                    "id": "missing",
                    "sourceDocumentId": "22222222-2222-2222-2222-222222222222",
                    "page": {
                        "pageNumber": 1,
                        "text": "This page has no route rows.",
                        "artifact": {},
                    },
                    "expected": {
                        "mustInclude": [
                            {
                                "entityType": "sport_route",
                                "displayName": "Midnight Arete",
                            }
                        ]
                    },
                },
            )

            report = evaluate([fixture])

        self.assertFalse(report["ok"])
        self.assertEqual(report["failedFixtures"], 1)
        self.assertEqual(report["totals"]["missedExpected"], 1)

    def test_promotion_cli_requires_independent_work_bindings_before_evaluation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            directory=Path(tmp)
            fixtures=[]
            for name,partition,polarity,work in (("trigger","trigger","positive","work-a"),
                    ("positive","held_out","positive","work-b"),("negative","held_out","negative","work-b")):
                fixtures.append(self.write_fixture(directory,name+".json",{
                    "schemaVersion":"extraction-component-fixture.v1","id":name,"component":"coordinate_extraction",
                    "sourceDocumentId":name,"sourceWorkId":work,"editionAssertionId":"edition-"+work,
                    "partition":partition,"polarity":polarity,"input":{"text":"geo:38.7,-9.4","format":"url"},
                    "expected":{"coordinates":[-9.4,38.7]}}))
            args=["--require-component-work-context","--fixtures",*[str(path) for path in fixtures]]
            with redirect_stdout(io.StringIO()):
                self.assertEqual(main(args),0)
            value=json.loads(fixtures[1].read_text())
            value["sourceWorkId"]="work-a"
            fixtures[1].write_text(json.dumps(value))
            with self.assertRaisesRegex(ValueError,"different source work"):
                main(args)
            del value["sourceWorkId"]
            fixtures[1].write_text(json.dumps(value))
            with self.assertRaisesRegex(ValueError,"source work identity"):
                main(args)


if __name__ == "__main__":
    unittest.main()
