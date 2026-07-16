from __future__ import annotations

import unittest

from climbing_ingest_worker.parsers import PageArtifact
from climbing_ingest_worker.rendered_tables import should_extract_rendered_tables, with_rendered_tables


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


if __name__ == "__main__":
    unittest.main()
