from __future__ import annotations

import unittest

from climbing_ingest_worker.llm import (
    candidate_fingerprint,
    compact_runtime_review_artifact,
    pdf_route_label_audit,
    source_route_table_audit,
    with_deterministic_provenance,
)
from climbing_ingest_worker.parsers import PageArtifact


class DeterministicProvenanceTest(unittest.TestCase):
    def test_candidate_fingerprint_matches_equivalent_payloads(self) -> None:
        payload = {
            "entityType": "sport_route",
            "name": {"value": "Midnight Arete"},
            "grade": {"value": "6b+"},
            "description": {
                "value": "Steep start.",
                "citation": {"sourceText": "1 Midnight Arete 6b+ 25m"},
            },
        }
        first = candidate_fingerprint(
            entity_type="sport_route", payload=payload, display_name="Midnight Arete", page_number=1,
        )
        second = candidate_fingerprint(
            entity_type="sport_route", payload=payload, display_name=None, page_number=1,
        )
        self.assertEqual(first, second)

    def test_identical_printed_rows_have_distinct_persistence_identity(self) -> None:
        def route(row_index: int) -> dict:
            return {
                "entityType": "sport_route",
                "name": {"value": "?", "citation": {
                    "sourceText": "2 | Sector Maminhas | ? | ? | Traditional | Single",
                    "sourceLocator": {"tableKey": "captured-routes", "rowIndex": row_index},
                }},
                "grade": {"value": "?"},
            }
        first = candidate_fingerprint(entity_type="sport_route", payload=route(2),
                                      display_name="?", page_number=14)
        second = candidate_fingerprint(entity_type="sport_route", payload=route(6),
                                       display_name="?", page_number=14)
        self.assertNotEqual(first, second)
        self.assertEqual(first, candidate_fingerprint(entity_type="sport_route", payload=route(2),
                                                      display_name="?", page_number=14))

    def test_deterministic_provenance_never_claims_model_truth(self) -> None:
        page = PageArtifact(
            page_number=1,
            width=100,
            height=100,
            image_storage_path=None,
            text_content="Midnight Arete 6b+",
            artifact={"confidence": 0.9},
        )
        candidate = with_deterministic_provenance(
            {
                "entity_type": "sport_route",
                "display_name": "Midnight Arete",
                "raw_payload": {"grade": {"value": "6b+"}},
                "normalized_payload": {},
            },
            page,
        )
        self.assertEqual(candidate["normalized_payload"]["extractionSource"], "deterministic")
        self.assertNotIn("provider", candidate["normalized_payload"])

    def test_web_snapshot_metadata_survives_compact_review_context(self) -> None:
        compacted = compact_runtime_review_artifact(
            {
                "parser": "web-snapshot",
                "source": {
                    "kind": "web_snapshot",
                    "sourceUrl": "https://example.test/crag",
                    "snapshotSha256": "a" * 64,
                    "semanticSha256": "c" * 64,
                },
                "webSnapshot": {
                    "schemaVersion": "web-capture-v1",
                    "capture": {"renderer": "http-ssr", "discoveryMode": "sitemap"},
                    "pageKey": "crag-1",
                    "pageIndex": 0,
                    "pageCount": 2,
                },
            }
        )
        self.assertEqual(compacted["source"]["snapshotSha256"], "a" * 64)
        self.assertEqual(compacted["webSnapshot"]["capture"]["discoveryMode"], "sitemap")

    def test_source_route_audit_points_agent_at_lost_rows_and_columns(self) -> None:
        artifact = {"source": {"kind": "web_snapshot"}, "tables": [{"tableKey": "routes",
            "headers": ["Route Name", "Grade", "Opened by"], "rows": [
                {"rowIndex": 0, "text": "Stone | 6b | Alice", "cells": [
                    {"columnIndex": 0, "text": "Stone"}, {"columnIndex": 1, "text": "6b"},
                    {"columnIndex": 2, "text": "Alice"}]},
                {"rowIndex": 1, "text": "Wall | 7a | Bob", "cells": [
                    {"columnIndex": 0, "text": "Wall"}, {"columnIndex": 1, "text": "7a"},
                    {"columnIndex": 2, "text": "Bob"}]}]}]}
        candidates = [{"id": "candidate-1", "entity_type": "sport_route",
            "normalized_payload": {"tableKey": "routes", "renderedTableRowIndex": 0},
            "raw_payload": {"name": {"value": "Stone"}}}]
        audit = source_route_table_audit(artifact, candidates)
        self.assertEqual(audit["sourceRouteRows"], 2)
        self.assertEqual([issue["reason"] for issue in audit["issues"]],
                         ["source_columns_missing_or_changed", "source_grade_changed", "missing_route"])

    def test_source_route_audit_exposes_single_pitch_mislabeled_as_boulder(self) -> None:
        artifact = {"source": {"kind": "web_snapshot", "sourceUrl": "https://www.cabodaroca.pt/sport"},
                    "tables": [{"tableKey": "sport", "headers": ["Route Name", "Grade", "Single/Multipitch"],
                                "rows": [{"rowIndex": 1, "text": "Maria Mariposa | 6c+ | Single", "cells": [
                                    {"columnIndex": 0, "text": "Maria Mariposa"},
                                    {"columnIndex": 1, "text": "6c+"},
                                    {"columnIndex": 2, "text": "Single"}]}]}]}
        candidate = {"id": "maria", "entity_type": "boulder_problem",
                     "normalized_payload": {"tableKey": "sport", "renderedTableRowIndex": 1},
                     "raw_payload": {"grade": {"value": "6c+"}, "tableContext": {"sourceColumns": [
                         {"columnIndex": 0, "header": "Route Name", "rawValue": "Maria Mariposa"},
                         {"columnIndex": 1, "header": "Grade", "rawValue": "6c+"},
                         {"columnIndex": 2, "header": "Single/Multipitch", "rawValue": "Single"}]}}}
        audit = source_route_table_audit(artifact, [candidate])
        self.assertEqual([issue["reason"] for issue in audit["issues"]], ["source_route_kind_changed"])

    def test_source_route_audit_points_agent_at_extra_route_claims(self) -> None:
        artifact = {"source": {"kind": "web_snapshot"}, "tables": [{"tableKey": "routes",
            "headers": ["Route Name", "Grade"], "rows": [{"rowIndex": 0,
                "text": "Corredor 8 | Proj.", "cells": [{"columnIndex": 0, "text": "Corredor 8"},
                                                   {"columnIndex": 1, "text": "Proj."}]}]}]}
        candidates = [{"id": "table-route", "entity_type": "sport_route", "display_name": "Corredor 8",
                       "normalized_payload": {"tableKey": "routes", "renderedTableRowIndex": 0}},
                      {"id": "extra-route", "entity_type": "boulder_problem", "display_name": "Corredor",
                       "normalized_payload": {}, "source_citations": [{"sourceText": "Corredor 8 is a project."}]}]
        audit = source_route_table_audit(artifact, candidates)
        self.assertEqual([item["candidateId"] for item in audit["unmatchedRouteCandidates"]], ["extra-route"])
        self.assertEqual(audit["unmatchedRouteCandidates"][0]["sourceText"], "Corredor 8 is a project.")

    def test_sector_page_audit_distinguishes_heading_from_subsector(self) -> None:
        artifact = {"source": {"kind": "web_snapshot",
                               "sourceUrl": "https://www.cabodaroca.pt/sectores/baia-das-quatro-pedras"},
                    "textBlocks": [{"tag": "h1", "text": "Baía das Quatro Pedras"}],
                    "tables": [{"tableKey": "routes", "headers": ["Route Name", "Grade", "Sub Sector"],
                                "rows": [{"rowIndex": 1, "text": "? | ? | Sector Maminhas", "cells": [
                                    {"columnIndex": 0, "text": "?"}, {"columnIndex": 1, "text": "?"},
                                    {"columnIndex": 2, "text": "Sector Maminhas"}]}]}]}
        candidate = {"id": "route-1", "entity_type": "sport_route",
                     "normalized_payload": {"tableKey": "routes", "renderedTableRowIndex": 1},
                     "raw_payload": {"sectorName": {"value": "Sector Maminhas"}}}
        audit = source_route_table_audit(artifact, [candidate])
        self.assertEqual(audit["pageSectorHeading"], "Baía das Quatro Pedras")
        self.assertEqual(audit["routesMissingPageSectorName"], 1)
        self.assertEqual(audit["sectorNameSamples"][0]["rowIndex"], 1)

    def test_pdf_native_layout_reaches_runtime_reviewer(self) -> None:
        layout = "7  Traverse  6b  EXPO!  First ascent 2007"
        compacted = compact_runtime_review_artifact({"nativeLayoutText": layout})
        self.assertEqual(compacted["nativeLayoutText"], layout)

    def test_pdf_label_audit_requires_image_check_for_candidate_without_label(self) -> None:
        candidates = [{"id": "american", "entity_type": "boulder_problem",
                       "display_name": "Americanóide", "raw_payload": {},
                       "source_citations": [{"sourceText": "Americanóide 7c EXPO!"}]},
                      {"id": "portuguese", "entity_type": "boulder_problem",
                       "display_name": "Portuguesóide",
                       "raw_payload": {"sourceLabel": {"value": "7"}}}]
        audit = pdf_route_label_audit({"nativeLayoutText": "Americanóide 7c EXPO!"}, candidates)
        self.assertEqual(audit["candidatesMissingSourceLabel"], [{
            "candidateId": "american", "displayName": "Americanóide",
            "sourceText": "Americanóide 7c EXPO!"}])
        self.assertIsNone(pdf_route_label_audit({"source": {"kind": "web_snapshot"}}, candidates))


if __name__ == "__main__":
    unittest.main()
