from __future__ import annotations

import unittest

from climbing_ingest_worker.parsers import PageArtifact
from climbing_ingest_worker.rendered_tables import (
    RECOVERED_GRADE_CELL_RE,
    _clean_recovered_grade_text,
    _is_likely_grade_column,
    rendered_table_is_plausible,
    should_extract_rendered_tables,
    with_rendered_tables,
)


class RenderedTableExtractionTest(unittest.TestCase):
    def page(self, text: str, *, image_storage_path: str | None = "/tmp/page.png") -> PageArtifact:
        return PageArtifact(
            page_number=1,
            width=1000,
            height=1400,
            image_storage_path=image_storage_path,
            text_content=text,
            artifact={"tables": [], "warnings": []},
        )

    def test_gates_sparse_rendered_pages_without_route_candidates(self) -> None:
        self.assertTrue(
            should_extract_rendered_tables(
                self.page("Nome Grau\n1 Sakana\n2 Ponto Morto"),
                [],
                sparse_text_line_threshold=24,
            )
        )

    def test_skips_pages_without_rendered_images(self) -> None:
        self.assertFalse(
            should_extract_rendered_tables(
                self.page("Nome Grau\n1 Sakana", image_storage_path=None),
                [],
                sparse_text_line_threshold=24,
            )
        )

    def test_adds_tables_and_summary_to_page_artifact(self) -> None:
        page = with_rendered_tables(
            self.page("BLOCO DO CAVALO"),
            {
                "attempted": True,
                "selectedOrientationDegrees": 90,
                "orientationScores": [{"orientationDegrees": 90, "score": 12, "rowCount": 2, "tableCount": 1}],
                "tables": [
                    {
                        "renderedTableKey": "page-0001-rot-90-table-0",
                        "confidence": 0.84,
                        "rows": [],
                    }
                ],
                "warnings": ["minor OCR warning"],
            },
        )

        self.assertEqual(len(page.artifact["tables"]), 1)
        self.assertEqual(page.artifact["renderedTableExtraction"]["selectedOrientationDegrees"], 90)
        self.assertEqual(page.artifact["renderedTableExtraction"]["confidence"], 0.84)
        self.assertIn("minor OCR warning", page.artifact["warnings"])

    def test_rejects_repeated_long_cell_ocr_noise(self) -> None:
        noisy_text = "E be po Y A ae Lo 4 1 io q a Pg Ge pia Ras fed me ney A se hs"
        self.assertFalse(
            rendered_table_is_plausible(
                [
                    {
                        "rowIndex": 0,
                        "text": " ".join([noisy_text] * 6),
                        "cells": [{"text": noisy_text} for _ in range(6)],
                    },
                    {
                        "rowIndex": 1,
                        "text": "ae VA " + " ".join([noisy_text] * 5),
                        "cells": [{"text": "ae VA"}, *({"text": noisy_text} for _ in range(5))],
                    },
                ]
            )
        )

    def test_accepts_structured_rendered_table_rows(self) -> None:
        self.assertTrue(
            rendered_table_is_plausible(
                [
                    {
                        "rowIndex": 0,
                        "text": "No Nome Grau No Nome Grau",
                        "cells": [{"text": "No"}, {"text": "Nome"}, {"text": "Grau"}, {"text": "No"}, {"text": "Nome"}, {"text": "Grau"}],
                    },
                    {
                        "rowIndex": 1,
                        "text": "1 Sakana 6b 2 Ponto Morto 7a/a+",
                        "cells": [{"text": "1"}, {"text": "Sakana"}, {"text": "6b"}, {"text": "2"}, {"text": "Ponto Morto"}, {"text": "7a/a+"}],
                    },
                ]
            )
        )

    def test_identifies_grade_columns_for_cell_crop_recovery(self) -> None:
        self.assertTrue(_is_likely_grade_column(2, 6))
        self.assertTrue(_is_likely_grade_column(5, 6))
        self.assertTrue(_is_likely_grade_column(1, 4))
        self.assertTrue(_is_likely_grade_column(3, 4))
        self.assertFalse(_is_likely_grade_column(1, 6))
        self.assertFalse(_is_likely_grade_column(4, 6))

    def test_recovered_grade_cell_filter_accepts_only_grade_like_tokens(self) -> None:
        self.assertTrue(RECOVERED_GRADE_CELL_RE.fullmatch(_clean_recovered_grade_text(" Vv\n")))
        self.assertTrue(RECOVERED_GRADE_CELL_RE.fullmatch(_clean_recovered_grade_text("Tv")))
        self.assertTrue(RECOVERED_GRADE_CELL_RE.fullmatch(_clean_recovered_grade_text("7b+ Cs")))
        self.assertTrue(RECOVERED_GRADE_CELL_RE.fullmatch(_clean_recovered_grade_text("$1%")))
        self.assertTrue(RECOVERED_GRADE_CELL_RE.fullmatch(_clean_recovered_grade_text("/1")))
        self.assertTrue(RECOVERED_GRADE_CELL_RE.fullmatch(_clean_recovered_grade_text("Al")))
        self.assertFalse(RECOVERED_GRADE_CELL_RE.fullmatch(_clean_recovered_grade_text("Bikini")))
        self.assertFalse(RECOVERED_GRADE_CELL_RE.fullmatch(_clean_recovered_grade_text("aT")))


if __name__ == "__main__":
    unittest.main()
