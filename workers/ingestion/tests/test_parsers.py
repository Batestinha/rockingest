from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from climbing_ingest_worker.parsers import DoclingParser, parse_document


class FakeImage:
    size = (400, 600)

    def save(self, path: Path, *, format: str) -> None:
        path.write_bytes(f"fake {format}".encode("utf-8"))


class FakeConverter:
    def __init__(self, document: object):
        self.document = document

    def convert(self, path: Path) -> object:
        return SimpleNamespace(document=self.document, errors=[], status="success")


class TextItem:
    def __init__(self, text: str, page_no: int = 1):
        self.text = text
        self.label = "text"
        self.self_ref = "#/texts/0"
        self.prov = [
            SimpleNamespace(
                page_no=page_no,
                bbox=SimpleNamespace(l=10, t=20, r=110, b=40, coord_origin="TOPLEFT"),
            )
        ]


class TableItem:
    def __init__(self, cells: list[object], page_no: int = 1):
        self.data = SimpleNamespace(table_cells=cells)
        self.label = "table"
        self.self_ref = "#/tables/0"
        self.prov = [
            SimpleNamespace(
                page_no=page_no,
                bbox=SimpleNamespace(l=20, t=80, r=180, b=160, coord_origin="TOPLEFT"),
            )
        ]


class FakeDocument:
    def __init__(self, items: list[object]):
        self.items = items
        self.pages = {
            1: SimpleNamespace(
                page_no=1,
                size=SimpleNamespace(width=200, height=300),
                image=SimpleNamespace(pil_image=FakeImage()),
            )
        }

    def iterate_items(self):
        return [(item, 0) for item in self.items]

    def export_to_dict(self) -> dict[str, object]:
        return {"schema_name": "DoclingDocument", "pages": []}

    def export_to_markdown(self) -> str:
        return "# fallback markdown"


def cell(row: int, column: int, text: str) -> object:
    return SimpleNamespace(
        start_row_offset_idx=row,
        start_col_offset_idx=column,
        text=text,
        bbox=SimpleNamespace(l=10 + column * 50, t=80 + row * 20, r=50 + column * 50, b=95 + row * 20, coord_origin="TOPLEFT"),
    )


class DoclingParserTest(unittest.TestCase):
    def test_parse_normalizes_docling_text_tables_and_page_images(self) -> None:
        document = FakeDocument(
            [
                TextItem("Sector 1: North Wall"),
                TableItem(
                    [
                        cell(0, 0, "No"),
                        cell(0, 1, "Name"),
                        cell(0, 2, "Grade"),
                        cell(1, 0, "1"),
                        cell(1, 1, "Midnight Arete"),
                        cell(1, 2, "6b+"),
                    ]
                ),
            ]
        )

        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "guide.pdf"
            source.write_bytes(b"%PDF-1.7")
            parser = DoclingParser()
            parser._converter = lambda: FakeConverter(document)  # type: ignore[method-assign]

            pages = parser.parse("application/pdf", source, Path(tmp) / "storage", "22222222-2222-2222-2222-222222222222")

        self.assertEqual(len(pages), 1)
        page = pages[0]
        self.assertEqual(page.width, 200)
        self.assertEqual(page.height, 300)
        self.assertEqual(page.text_content, "Sector 1: North Wall")
        self.assertEqual(page.artifact["parser"], "docling")
        self.assertEqual(page.artifact["mode"], "docling_document")
        self.assertEqual(page.artifact["textBlocks"][0]["boundingBox"]["x"], 0.05)
        self.assertEqual(page.artifact["tables"][0]["rows"][1]["text"], "1 Midnight Arete 6b+")
        self.assertEqual(page.artifact["tables"][0]["rows"][1]["cells"][1]["text"], "Midnight Arete")
        self.assertIsNotNone(page.image_storage_path)

    def test_parse_document_uses_docling_parser_for_pdfs(self) -> None:
        document = FakeDocument([TextItem("1 Midnight Arete 6b+")])
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "guide.pdf"
            source.write_bytes(b"%PDF-1.7")
            with patch.object(DoclingParser, "_converter", return_value=FakeConverter(document)):
                pages = parse_document("application/pdf", source, Path(tmp) / "storage", "22222222-2222-2222-2222-222222222222")

        self.assertEqual(pages[0].artifact["parser"], "docling")
        self.assertEqual(pages[0].text_content, "1 Midnight Arete 6b+")


if __name__ == "__main__":
    unittest.main()
