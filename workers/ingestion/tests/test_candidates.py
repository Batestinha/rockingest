from __future__ import annotations

import unittest

from climbing_ingest_worker.candidates import extract_candidates
from climbing_ingest_worker.db import IngestionJob
from climbing_ingest_worker.parsers import PageArtifact


class CandidateExtractionTest(unittest.TestCase):
    def setUp(self) -> None:
        self.job = IngestionJob(
            run_id="11111111-1111-1111-1111-111111111111",
            source_document_id="22222222-2222-2222-2222-222222222222",
            storage_path="/tmp/source.pdf",
            media_type="application/pdf",
            original_filename="fixture.pdf",
        )

    def page(self, text: str) -> PageArtifact:
        return PageArtifact(
            page_number=1,
            width=1000,
            height=1400,
            image_storage_path=None,
            text_content=text,
            artifact={},
        )

    def test_extracts_sport_route(self) -> None:
        candidates = extract_candidates(self.job, self.page("1. Midnight Arete 6b+ 25m 10 bolts"))

        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["entity_type"], "sport_route")
        self.assertEqual(candidates[0]["display_name"], "Midnight Arete")
        self.assertEqual(candidates[0]["raw_payload"]["grade"]["value"], "6b+")
        self.assertEqual(candidates[0]["raw_payload"]["lengthMeters"]["value"], 25)

    def test_extracts_boulder_problem(self) -> None:
        candidates = extract_candidates(self.job, self.page("The Wave 7A+ bloc sit start"))

        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["entity_type"], "boulder_problem")
        self.assertEqual(candidates[0]["raw_payload"]["gradeSystem"], "font_boulder")

    def test_extracts_multipitch_route_with_pitches(self) -> None:
        text = "\n".join(
            [
                "South Ridge 6a 3 pitches",
                "P1 5c 30m easy slab",
                "P2 6a 25m crux corner",
                "P3 5b 20m to anchor",
            ]
        )
        candidates = extract_candidates(self.job, self.page(text))

        self.assertEqual(candidates[0]["entity_type"], "multipitch_route")
        self.assertEqual(len(candidates[0]["raw_payload"]["pitches"]), 3)

    def test_extracts_notes(self) -> None:
        text = "\n".join(
            [
                "Approach from the parking in 20 minutes on the red trail.",
                "Access is restricted during nesting season.",
                "Loose rock near the second anchor.",
            ]
        )
        candidates = extract_candidates(self.job, self.page(text))
        entity_types = {candidate["entity_type"] for candidate in candidates}

        self.assertIn("approach", entity_types)
        self.assertIn("access_note", entity_types)
        self.assertIn("hazard_note", entity_types)


if __name__ == "__main__":
    unittest.main()

