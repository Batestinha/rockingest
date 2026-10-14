from __future__ import annotations

import unittest
from pathlib import Path

from climbing_web_capture.html_extract import extract_html


FIXTURES = Path(__file__).parent / "fixtures"


class HtmlExtractionTests(unittest.TestCase):
    def test_inline_words_retain_their_visible_separating_spaces(self):
        result=extract_html(b'<main><p>Start <strong>with</strong> crimps and <b>straight</b> <em>exit</em></p></main>','https://guide.example/')
        self.assertIn(b'Start <strong>with</strong> crimps and <b>straight</b> <em>exit</em>',result.normalized_html)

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
        self.assertTrue(any(link['kind']=='document' and link['url']=='https://guide.example/history.pdf' for link in extracted.asset_links))

    def test_pdf_link_keeps_local_context_and_separates_navigation(self):
        html=b'''<title>Climbing website</title><nav><a href="/privacy.pdf">Privacy</a></nav>
          <main><h1>Sea cliff</h1><p>Download the climbing topo: <a href="/a8b7.pdf" title="Topo guide">PDF</a></p>
          <p>National plant reference <a href="/plants.pdf">Flora vascular</a></p></main>'''
        links={item['url']:item for item in extract_html(html,'https://example.test/').asset_links}
        self.assertIn('climbing topo',links['https://example.test/a8b7.pdf']['context'])
        self.assertIn('Topo guide',links['https://example.test/a8b7.pdf']['text'])
        self.assertNotIn('climbing',links['https://example.test/plants.pdf']['context'])
        self.assertEqual(links['https://example.test/privacy.pdf']['placement'],'navigation')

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

    def test_discovery_keeps_every_rendition_and_identifies_displayed_source(self):
        base = 'https://static.wixstatic.com/media/topo.jpg/v1/fit/'
        urls = [f'{base}w_{size},h_{size},q_90,enc_avif,quality_auto/topo.jpg' for size in (100, 500, 1000, 2000)]
        html = f'<main><img src="{urls[0]}" srcset="'+', '.join(f'{url} {i+1}x' for i,url in enumerate(urls))+'"></main>'
        result = extract_html(html.encode(), 'https://guide.example/')
        self.assertEqual({item['url'] for item in result.asset_links}, set(urls))
        self.assertEqual([item['url'] for item in result.asset_links if item.get('displayed')=='true'],[urls[0]])
        self.assertIn(urls[0].encode(), result.normalized_html)

    def test_does_not_discard_crops_effects_query_variants_or_incomparable_sizes(self):
        base = 'https://static.wixstatic.com/media/topo.jpg/v1/'
        variants = ['fit/w_2000,h_1000,q_90/topo.jpg', 'fit/w_1000,h_2000,q_90/topo.jpg',
                    'fit/w_500,h_500,q_100/topo.jpg', 'fit/w_500,h_500,q_90/topo.jpg?version=2',
                    'fill/w_500,h_500,q_90/topo.jpg', 'crop/x_10,y_10,w_500,h_500/topo.jpg']
        urls = [base + variant for variant in variants]
        html = '<main><picture><source srcset="'+', '.join(f'{url} {i+1}x' for i,url in enumerate(urls))+'"></picture></main>'
        result = extract_html(html.encode(), 'https://guide.example/')
        self.assertEqual({item['url'] for item in result.asset_links}, set(urls))


if __name__ == "__main__":
    unittest.main()
