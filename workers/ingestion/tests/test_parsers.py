from __future__ import annotations

import base64
import hashlib
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from climbing_ingest_worker.parsers import (
    WEB_SNAPSHOT_MEDIA_TYPE,
    DoclingParser,
    WebSnapshotParser,
    parse_document,
    web_snapshot_evidence_sha256,
)


class FakeImage:
    size = (400, 600)

    def save(self, path: Path, *, format: str) -> None:
        path.write_bytes(f"fake {format}".encode("utf-8"))


class ChangedFakeImage(FakeImage):
    def save(self, path: Path, *, format: str) -> None:
        path.write_bytes(f"changed {format}".encode("utf-8"))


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
    def test_oversized_original_is_rejected_before_model_or_document_loading(self):
        from climbing_ingest_worker.parsers import MAX_SOURCE_PDF_BYTES
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/"oversized.pdf"
            with path.open("wb") as handle:
                handle.truncate(MAX_SOURCE_PDF_BYTES+1)
            with patch.object(DoclingParser,"_converter") as converter, \
                 patch("climbing_ingest_worker.ocr_regions.engine_manifest") as manifest:
                with self.assertRaisesRegex(ValueError,"10 GB"):
                    next(DoclingParser().iter_parse("application/pdf",path,Path(directory),"source"))
                converter.assert_not_called()
                manifest.assert_not_called()

    def test_native_column_header_role_survives_cell_normalization(self):
        from climbing_ingest_worker.parsers import _table_rows_from_cells
        header=cell(0,0,"Route Name")
        header.column_header=True
        rows=_table_rows_from_cells(TableItem([header,cell(1,0,"North Face")]),page_width=200,page_height=300)
        self.assertTrue(rows[0]["cells"][0]["columnHeader"])
        self.assertNotIn("columnHeader",rows[1]["cells"][0])

    def test_rendered_page_retry_never_overwrites_immutable_bytes(self) -> None:
        document = FakeDocument([TextItem("1 Midnight Arete 6b+")])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "guide.pdf"
            source.write_bytes(b"%PDF-1.7")
            parser = DoclingParser()
            parser._converter = lambda: FakeConverter(document)  # type: ignore[method-assign]
            first = parser._layout_pages(
                "application/pdf",
                source,
                root / "storage",
                "22222222-2222-2222-2222-222222222222",
                "11111111-1111-1111-1111-111111111111",
            )[0]
            rendered = Path(first.image_storage_path or "")
            self.assertEqual(rendered.read_bytes(), b"fake PNG")

            # An exact retry is idempotent, but changed rendering output for
            # the same run/page identity is a hard collision.
            parser._layout_pages(
                "application/pdf",
                source,
                root / "storage",
                "22222222-2222-2222-2222-222222222222",
                "11111111-1111-1111-1111-111111111111",
            )
            document.pages[1].image.pil_image = ChangedFakeImage()
            with self.assertRaisesRegex(RuntimeError, "Immutable rendered evidence collision"):
                parser._layout_pages(
                    "application/pdf",
                    source,
                    root / "storage",
                    "22222222-2222-2222-2222-222222222222",
                    "11111111-1111-1111-1111-111111111111",
                )
            self.assertEqual(rendered.read_bytes(), b"fake PNG")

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

            pages = parser._layout_pages("application/pdf", source, Path(tmp) / "storage", "22222222-2222-2222-2222-222222222222")

        self.assertEqual(len(pages), 1)
        page = pages[0]
        self.assertEqual(page.width, 400)
        self.assertEqual(page.height, 600)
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
            with patch.object(DoclingParser, "_converter", return_value=FakeConverter(document)), \
                 patch.object(DoclingParser, "parse", DoclingParser._layout_pages):
                pages = parse_document("application/pdf", source, Path(tmp) / "storage", "22222222-2222-2222-2222-222222222222")

        self.assertEqual(pages[0].artifact["parser"], "docling")
        self.assertEqual(pages[0].text_content, "1 Midnight Arete 6b+")


class WebSnapshotParserTest(unittest.TestCase):
    tiny_png = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
    )

    def _write_snapshot(
        self,
        root: Path,
        *,
        normalized_text: str = "1 | Força na Verga | Hard-grito | 6c | Traditional",
        normalized_html_override: bytes | None = None,
        text_blocks_override: list[dict[str, object]] | None = None,
        raw_hash_override: str | None = None,
        capture_renderer: str = "http-ssr",
        visual_evidence: bool = False,
        wix_variants: bool = False,
    ) -> Path:
        raw_html = b"<html><body><table><tr><td>Hard-grito</td></tr></table></body></html>"
        normalized_html = normalized_html_override or b"<main><table><tr><td>Hard-grito</td></tr></table></main>"
        robots_txt = b"User-agent: *\nAllow: /\n"
        relevant_image = b"captured-image-evidence"

        def reference(value: bytes, *, hash_override: str | None = None) -> dict[str, object]:
            sha256 = hash_override or hashlib.sha256(value).hexdigest()
            return {
                "storagePath": f"blobs/sha256/{sha256[:2]}/{sha256}",
                "sha256": sha256,
                "sizeBytes": len(value),
            }

        raw_reference = reference(raw_html, hash_override=raw_hash_override)
        normalized_reference = reference(normalized_html)
        screenshot_reference = reference(self.tiny_png)
        discovery_reference = reference(robots_txt)
        relevant_image_reference = reference(relevant_image)
        larger_image = b"larger captured image rendition for one Wix media object"
        larger_image_reference = reference(larger_image)
        page = {
            "pageNumber": 1,
            "pageKey": "sector-espinhaco-page-1",
            "url": "https://www.cabodaroca.pt/sectores/espinhaco?table_page=1",
            "normalizedUrl": "https://www.cabodaroca.pt/sectores/espinhaco?table_page=1",
            "finalUrl": "https://www.cabodaroca.pt/sectores/espinhaco?table_page=1",
            "canonicalUrl": "https://www.cabodaroca.pt/sectores/espinhaco",
            "sourceTitle": "Espinhaço routes",
            "statusCode": 200,
            "contentType": "text/html; charset=utf-8",
            "capturedAt": "2026-08-10T10:16:00Z",
            "rawHtml": raw_reference,
            "normalizedHtml": normalized_reference,
            "normalizedText": normalized_text,
            "semanticSha256": "c" * 64,
            "textBlocks": text_blocks_override if text_blocks_override is not None else [
                {
                    "kind": "html_text",
                    "text": normalized_text,
                    "domPath": "main > table > tbody > tr:nth-child(1)",
                    "boundingBox": {"x": 0.1, "y": 0.2, "width": 0.8, "height": 0.1},
                }
            ],
            "tables": [
                {
                    "kind": "html_table",
                    "tableIndex": 0,
                    "domPath": "main > table",
                    "headers": ["#", "Sub Sector", "Route Name", "Grade", "Style"],
                    "rows": [
                        {
                            "rowIndex": 0,
                            "domPath": "main > table > tbody > tr:nth-child(1)",
                            "cells": [
                                {"columnIndex": 0, "text": "1"},
                                {"columnIndex": 1, "text": "Força na Verga"},
                                {"columnIndex": 2, "text": "Hard-grito"},
                                {"columnIndex": 3, "text": "6c"},
                                {"columnIndex": 4, "text": "Traditional"},
                            ],
                        }
                    ],
                }
            ],
            "links": {
                "next": ["https://www.cabodaroca.pt/sectores/espinhaco?table_page=2"],
                "assets": [
                    {
                        "kind": "image",
                        "url": "https://www.cabodaroca.pt/assets/espinhaco.jpg",
                        "alt": "Espinhaço topo",
                    }
                ],
            },
            "relevantAssets": [
                {
                    **relevant_image_reference,
                    "kind": "image",
                    "url": "https://www.cabodaroca.pt/assets/espinhaco.jpg",
                    "finalUrl": "https://www.cabodaroca.pt/assets/espinhaco.jpg",
                    "mediaType": "image/jpeg",
                }
            ],
            "visualEvidence" if visual_evidence else "screenshot":
                {**screenshot_reference, "width": 1, "height": 1},
            "warnings": [],
        }
        if wix_variants:
            media_base = "https://static.wixstatic.com/media/demo~mv2.jpg/v1/fill/"
            small_url = media_base + "w_100,h_75/demo.jpg"
            large_url = media_base + "w_1000,h_750/demo.jpg"
            page["links"]["assets"] = [{"kind": "image", "url": small_url},
                                          {"kind": "image", "url": large_url}]
            page["relevantAssets"] = [
                {**relevant_image_reference, "kind": "image", "url": small_url,
                 "finalUrl": small_url, "mediaType": "image/jpeg"},
                {**larger_image_reference, "kind": "image", "url": large_url,
                 "finalUrl": large_url, "mediaType": "image/jpeg"},
            ]
        manifest = {
            "schemaVersion": "web-capture-v1",
            "sourceUrl": "https://www.cabodaroca.pt/",
            "canonicalUrl": "https://www.cabodaroca.pt/",
            "retrievedAt": "2026-08-10T10:15:00Z",
            "capture": {"renderer": capture_renderer},
            "discoveryArtifacts": [
                {
                    **discovery_reference,
                    "kind": "robots",
                    "url": "https://www.cabodaroca.pt/robots.txt",
                    "statusCode": 200,
                    "mediaType": "text/plain",
                }
            ],
            "pages": [page],
        }
        manifest["snapshotSha256"] = web_snapshot_evidence_sha256(manifest)
        archive_path = root / "cabodaroca.web-snapshot.zip"
        with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))
            archive.writestr(str(raw_reference["storagePath"]), raw_html)
            archive.writestr(str(normalized_reference["storagePath"]), normalized_html)
            archive.writestr(str(screenshot_reference["storagePath"]), self.tiny_png)
            archive.writestr(str(discovery_reference["storagePath"]), robots_txt)
            archive.writestr(str(relevant_image_reference["storagePath"]), relevant_image)
            if wix_variants:
                archive.writestr(str(larger_image_reference["storagePath"]), larger_image)
        return archive_path

    def test_parse_verifies_snapshot_and_normalizes_browser_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = self._write_snapshot(root)
            pages = parse_document(
                WEB_SNAPSHOT_MEDIA_TYPE,
                source,
                root / "storage",
                "22222222-2222-2222-2222-222222222222",
                "11111111-1111-1111-1111-111111111111",
            )

            self.assertEqual(len(pages), 1)
            page = pages[0]
            self.assertEqual(page.artifact["parser"], "web-snapshot")
            self.assertEqual(page.artifact["mode"], "http_ssr_dom")
            self.assertEqual(page.artifact["source"]["captureRenderer"], "http-ssr")
            self.assertEqual(page.artifact["source"]["sourceTitle"], "Espinhaço routes")
            self.assertEqual(
                page.artifact["source"]["sourceUrl"],
                "https://www.cabodaroca.pt/sectores/espinhaco?table_page=1",
            )
            self.assertEqual(
                page.artifact["source"]["canonicalUrl"],
                "https://www.cabodaroca.pt/sectores/espinhaco",
            )
            self.assertEqual(page.artifact["source"]["capturedAt"], "2026-08-10T10:16:00Z")
            self.assertEqual(page.artifact["source"]["contentSha256"], page.artifact["source"]["rawHtmlSha256"])
            self.assertEqual(page.artifact["source"]["semanticSha256"], "c" * 64)
            self.assertEqual(page.artifact["textBlocks"][0]["domPath"], "main > table > tbody > tr:nth-child(1)")
            self.assertEqual(page.artifact["tables"][0]["kind"], "html_table")
            self.assertEqual(page.artifact["tables"][0]["headers"][2], "Route Name")
            self.assertEqual(page.artifact["webSnapshot"]["nextLinks"], ["https://www.cabodaroca.pt/sectores/espinhaco?table_page=2"])
            self.assertEqual(page.artifact["webSnapshot"]["discoveryArtifactCount"], 1)
            self.assertEqual(page.artifact["imageRegions"][0]["archiveStoragePath"], page.artifact["webSnapshot"]["relevantAssets"][0]["storagePath"])
            self.assertIn("11111111-1111-1111-1111-111111111111", page.image_storage_path or "")
            self.assertEqual(Path(page.image_storage_path or "").read_bytes(), self.tiny_png)

    def test_web_screenshot_retry_never_repairs_or_overwrites_changed_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = self._write_snapshot(root)
            arguments = (
                WEB_SNAPSHOT_MEDIA_TYPE,
                source,
                root / "storage",
                "22222222-2222-2222-2222-222222222222",
                "11111111-1111-1111-1111-111111111111",
            )
            rendered = Path(WebSnapshotParser().parse(*arguments)[0].image_storage_path or "")
            WebSnapshotParser().parse(*arguments)
            rendered.chmod(0o600)
            rendered.write_bytes(b"changed-rendered-evidence")

            with self.assertRaisesRegex(RuntimeError, "Immutable rendered evidence collision"):
                WebSnapshotParser().parse(*arguments)
            self.assertEqual(rendered.read_bytes(), b"changed-rendered-evidence")

    def test_source_derived_visual_evidence_keeps_its_provenance(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = self._write_snapshot(root, visual_evidence=True)
            page = WebSnapshotParser().parse(
                WEB_SNAPSHOT_MEDIA_TYPE, source, root / "storage",
                "22222222-2222-2222-2222-222222222222",
                "11111111-1111-1111-1111-111111111111",
            )[0]
            self.assertEqual(page.artifact["webSnapshot"]["visualEvidenceKind"], "source_derived")
            self.assertIsNone(page.artifact["webSnapshot"]["screenshot"])
            self.assertEqual(Path(page.image_storage_path or "").read_bytes(), self.tiny_png)

    def test_wix_renditions_are_one_image_region_using_largest_captured_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = self._write_snapshot(root, wix_variants=True)
            page = WebSnapshotParser().parse(
                WEB_SNAPSHOT_MEDIA_TYPE, source, root / "storage",
                "22222222-2222-2222-2222-222222222222",
                "11111111-1111-1111-1111-111111111111",
            )[0]
            self.assertEqual(len(page.artifact["imageRegions"]), 1)
            self.assertEqual(page.artifact["imageRegions"][0]["sha256"],
                             hashlib.sha256(b"larger captured image rendition for one Wix media object").hexdigest())

    def test_parse_supplements_leaf_div_sections_from_immutable_normalized_html(self) -> None:
        approach = "Dirigir até Forte do Guincho e estacionar. Em seguida, seguir o trilho bem marcado."
        comments = (
            "Restrições Sem restrições. Outros comentários A rocha é muito quebradiça e a proteção "
            "é escassa e espaçada."
        )
        normalized_html = (
            "<main><section><h1>Guincho</h1></section><section>"
            f"<h2>COMO CHEGAR</h2><div><div>{approach}</div></div>"
            f"<h2>COMENTÁRIOS</h2><div><div>{comments}</div></div>"
            "<table><tbody><tr><td><div>Hard-grito</div></td></tr></tbody></table>"
            "</section></main>"
        ).encode("utf-8")
        captured_blocks = [
            {"kind": "html_text", "tag": "h1", "text": "Guincho", "domPath": "body > main > h1"},
            {
                "kind": "html_text",
                "tag": "h2",
                "text": "COMO CHEGAR",
                "domPath": "body > main > section:nth-of-type(2) > h2:nth-of-type(1)",
            },
            {
                "kind": "html_text",
                "tag": "h2",
                "text": "COMENTÁRIOS",
                "domPath": "body > main > section:nth-of-type(2) > h2:nth-of-type(2)",
            },
        ]

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = self._write_snapshot(
                root,
                normalized_text=f"Guincho COMO CHEGAR {approach} COMENTÁRIOS {comments} Hard-grito",
                normalized_html_override=normalized_html,
                text_blocks_override=captured_blocks,
            )
            page = parse_document(
                WEB_SNAPSHOT_MEDIA_TYPE,
                source,
                root / "storage",
                "22222222-2222-2222-2222-222222222222",
                "11111111-1111-1111-1111-111111111111",
            )[0]

        self.assertEqual(
            page.text_content,
            "\n".join(["Guincho", "COMO CHEGAR", approach, "COMENTÁRIOS", comments]),
        )
        self.assertEqual(page.artifact["webSnapshot"]["textContentSource"], "normalized_html_blocks")
        by_text = {block["text"]: block for block in page.artifact["textBlocks"]}
        approach_block = by_text[approach]
        self.assertEqual(approach_block["kind"], "normalized_html_text")
        self.assertNotIn("domPath", approach_block)
        self.assertEqual(
            approach_block["normalizedHtmlDomPath"],
            "main:nth-of-type(1) > section:nth-of-type(2) > div:nth-of-type(1) > div:nth-of-type(1)",
        )
        self.assertEqual(approach_block["normalizedHtmlSha256"], hashlib.sha256(normalized_html).hexdigest())
        self.assertIn("blobs/sha256/", approach_block["normalizedHtmlStoragePath"])
        self.assertNotIn("Hard-grito", by_text)
        sections = {section["heading"]: section for section in page.artifact["sections"]}
        self.assertEqual(sections["COMO CHEGAR"]["bodyText"], approach)
        self.assertEqual(sections["COMENTÁRIOS"]["bodyText"], comments)

    def test_evidence_digest_matches_capture_contract(self) -> None:
        manifest = {
            "sourceUrl": "https://www.cabodaroca.pt/start",
            "canonicalUrl": "https://www.cabodaroca.pt/canonical-root",
            "pages": [
                {
                    "normalizedUrl": "https://www.cabodaroca.pt/sector?page=2",
                    "canonicalUrl": "https://www.cabodaroca.pt/sector",
                    "rawHtml": {"sha256": "a" * 64},
                    "normalizedHtml": {"sha256": "b" * 64},
                }
            ],
        }
        expected_payload = {
            "schemaVersion": "web-capture-evidence-v1",
            "sourceUrl": "https://www.cabodaroca.pt/start",
            "pages": [
                {
                    "url": "https://www.cabodaroca.pt/sector?page=2",
                    "rawHtmlSha256": "a" * 64,
                    "normalizedHtmlSha256": "b" * 64,
                }
            ],
        }
        expected = hashlib.sha256(
            json.dumps(expected_payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
        ).hexdigest()

        self.assertEqual(web_snapshot_evidence_sha256(manifest), expected)

    def test_parse_rejects_content_hash_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = self._write_snapshot(root, raw_hash_override="0" * 64)
            with self.assertRaisesRegex(ValueError, "hash mismatch"):
                WebSnapshotParser().parse(
                    WEB_SNAPSHOT_MEDIA_TYPE,
                    source,
                    root / "storage",
                    "22222222-2222-2222-2222-222222222222",
                )

    def test_parse_rejects_unsupported_capture_renderer(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = self._write_snapshot(root, capture_renderer="headless-browser")
            with self.assertRaisesRegex(ValueError, "Unsupported web snapshot capture renderer"):
                WebSnapshotParser().parse(
                    WEB_SNAPSHOT_MEDIA_TYPE,
                    source,
                    root / "storage",
                    "22222222-2222-2222-2222-222222222222",
                )

    def test_long_text_has_deterministic_review_segments(self) -> None:
        long_text = "A" * 120_000
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = self._write_snapshot(root, normalized_text=long_text)
            page = WebSnapshotParser().parse(
                WEB_SNAPSHOT_MEDIA_TYPE,
                source,
                root / "storage",
                "22222222-2222-2222-2222-222222222222",
            )[0]

        segments = page.artifact["webSnapshot"]["contentSegments"]
        self.assertEqual([(item["startCharacter"], item["endCharacter"]) for item in segments], [(0, 50000), (50000, 100000), (100000, 120000)])


if __name__ == "__main__":
    unittest.main()
