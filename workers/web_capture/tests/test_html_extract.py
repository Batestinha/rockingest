from __future__ import annotations

import unittest
from pathlib import Path

from climbing_web_capture.html_extract import extract_html


FIXTURES = Path(__file__).parent / "fixtures"


class HtmlExtractionTests(unittest.TestCase):
    def test_extracts_semantic_content_tables_locales_and_links(self) -> None:
        extracted = extract_html((FIXTURES / "index.html").read_bytes(), "https://guide.example/")

        self.assertEqual(extracted.title, "Sector Demo")
        self.assertEqual(extracted.locale, "pt-PT")
        self.assertEqual(extracted.canonical_url, "https://guide.example/")
        self.assertEqual(
            extracted.hreflang,
            [
                {"language": "en-gb", "url": "https://guide.example/en/"},
                {"language": "pt-pt", "url": "https://guide.example/"},
            ],
        )
        self.assertEqual(extracted.next_links, ["https://guide.example/page/2"])
        self.assertNotIn("volatileBuild", extracted.normalized_html.decode())
        self.assertNotIn("Site navigation", extracted.normalized_text)
        self.assertNotIn("Donation", extracted.normalized_text)
        self.assertEqual(extracted.tables[0]["headers"], ["#", "Route", "Grade"])
        self.assertEqual(extracted.tables[0]["rows"][2]["cells"][1]["text"], "Sea Wall")
        self.assertIn({"kind": "document", "url": "https://guide.example/history.pdf"}, extracted.asset_links)

    def test_volatile_scripts_classes_ids_and_boilerplate_do_not_change_semantic_hash(self) -> None:
        first = extract_html((FIXTURES / "index.html").read_bytes(), "https://guide.example/")
        second = extract_html(
            (FIXTURES / "index_semantically_same.html").read_bytes(),
            "https://guide.example/",
        )
        self.assertEqual(first.normalized_html, second.normalized_html)
        self.assertEqual(first.semantic_sha256, second.semantic_sha256)

    def test_srcset_keeps_commas_inside_wix_image_url(self) -> None:
        url = "https://static.wixstatic.com/media/topo.jpg/v1/fill/w_800,h_600,al_c,q_80/topo.jpg"
        extracted = extract_html(
            f'<main><img srcset="{url} 1x, {url}?scale=2 2x"></main>'.encode(),
            "https://guide.example/",
        )
        self.assertIn({"kind": "image", "url": url}, extracted.asset_links)
        self.assertNotIn(
            {"kind": "image", "url": "https://guide.example/h_600"},
            extracted.asset_links,
        )


if __name__ == "__main__":
    unittest.main()
