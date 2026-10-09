from __future__ import annotations

import unittest
from copy import deepcopy

from climbing_ingest_worker.parsers import PageArtifact
from climbing_ingest_worker.rendered_tables import (
    RECOVERED_GRADE_CELL_RE,
    _clean_recovered_grade_text,
    _recover_empty_grade_cell_text,
    _recover_source_font_grade_glyph,
    _is_likely_grade_column,
    rendered_table_is_plausible,
    should_extract_rendered_tables,
    with_rendered_tables,
)


class RenderedTableExtractionTest(unittest.TestCase):
    def test_complete_rule_grid_retains_narrow_outside_columns_and_rejects_incomplete_rules(self):
        from PIL import Image, ImageDraw
        from climbing_ingest_worker.rendered_tables import ruled_region_table_structure
        image=Image.new("RGB",(901,601),"white")
        draw=ImageDraw.Draw(image)
        for x in (0,220,450,700,840,900):
            draw.line((x,0,x,600),fill="black",width=1)
        for y in range(0,601,40):
            draw.line((0,y,900,y),fill="black",width=1)
        result=ruled_region_table_structure(image)
        self.assertEqual(len(result),1)
        self.assertEqual(len(result[0]["rows"]),15)
        self.assertTrue(all(len(row)==5 for row in result[0]["rows"]))
        self.assertEqual(result[0]["rows"][0][-1],[840,0,900,40])
        draw.rectangle((890,0,900,600),fill="white")
        self.assertEqual(ruled_region_table_structure(image),[])
        image=Image.new("RGB",(900,600),"white")
        draw=ImageDraw.Draw(image)
        for y in range(0,601,40):
            draw.line((0,y,899,y),fill="black")
        self.assertEqual(ruled_region_table_structure(image),[])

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

    def test_generated_html_print_does_not_repeat_table_ocr_but_preserves_source_assets(self):
        page = self.page("Nome Grau\n" + "History of routes graded 6a 6b 6c 7a\n" * 131)
        page.artifact.update({"mode": "http_ssr_dom", "textBlocks": [{"text": page.text_content}],
            "imageRegions": [{"archiveStoragePath": "blobs/sha256/aa/" + "a" * 64, "sha256": "a" * 64}],
            "webSnapshot": {"visualEvidenceKind": "source_derived",
                            "visualEvidence": {"renderer": "captured-html-print-v1"}}})
        before = deepcopy(page.artifact)
        self.assertFalse(should_extract_rendered_tables(page, [], sparse_text_line_threshold=24))
        self.assertEqual(page.artifact, before)
        # Independent screenshots and scanned PDFs still need their pixel-based
        # table extraction, even when the accompanying text looks like HTML.
        page.artifact["webSnapshot"]["visualEvidenceKind"] = "captured_screenshot"
        self.assertTrue(should_extract_rendered_tables(page, [], sparse_text_line_threshold=24))
        page.artifact["webSnapshot"]["visualEvidenceKind"] = "source_derived"
        page.artifact["mode"] = "pdf"
        self.assertTrue(should_extract_rendered_tables(page, [], sparse_text_line_threshold=24))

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

    def test_recovers_source_font_slash_one_shape_from_empty_grade_cell(self) -> None:
        from PIL import Image, ImageDraw

        crop = Image.new("L", (120, 32), "white")
        draw = ImageDraw.Draw(crop)
        draw.line((54, 6, 46, 27), fill="black", width=2)
        draw.line((66, 6, 66, 27), fill="black", width=2)

        self.assertEqual(_recover_source_font_grade_glyph(crop), "/1")

    def test_rejects_two_vertical_strokes_as_source_font_grade(self) -> None:
        from PIL import Image, ImageDraw

        crop = Image.new("L", (120, 32), "white")
        draw = ImageDraw.Draw(crop)
        draw.line((50, 6, 50, 27), fill="black", width=2)
        draw.line((66, 6, 66, 27), fill="black", width=2)

        self.assertEqual(_recover_source_font_grade_glyph(crop), "")

    def test_empty_grade_cell_recovery_records_source_font_template_method(self) -> None:
        from PIL import Image, ImageDraw

        image = Image.new("L", (140, 44), "white")
        draw = ImageDraw.Draw(image)
        draw.rectangle((0, 0, 139, 43), outline="black", width=2)
        draw.line((70, 12, 62, 33), fill="black", width=2)
        draw.line((82, 12, 82, 33), fill="black", width=2)

        recovered, recovered_by = _recover_empty_grade_cell_text(image, {"x": 0, "y": 0, "width": 1, "height": 1})

        self.assertEqual(recovered, "/1")
        self.assertEqual(recovered_by, "source-font-grade-cell-template")


if __name__ == "__main__":
    unittest.main()
