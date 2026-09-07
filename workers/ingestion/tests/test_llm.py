from __future__ import annotations

import unittest

from climbing_ingest_worker.llm import (
    candidate_fingerprint,
    compact_runtime_review_artifact,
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


if __name__ == "__main__":
    unittest.main()
