import json
import unittest

from rockingest_engine.web_inventory import inventory


def item(slug, caption=""):
    return {"type": "image", "src": "wix:image://v1/" + slug + "/picture",
            "slug": slug, "title": "Photo", "description": caption}


def page(records):
    data = {"appsWarmupData": {"dataBinding": {"dataStore": {"recordsByCollectionId": {"places": records}}}}}
    return ('<html><head><script type="application/json" id="wix-warmup-data">' + json.dumps(data) + '</script></head>'
            '<body><main><h1>Place</h1><div class="pro-gallery" id="pro-gallery-container-23">'
            '<div data-hook="item-container" data-idx="0"><img data-hook="gallery-item-image-img" '
            'src="https://static.wixstatic.com/media/one.jpg/v1/fit/one.jpg"></div></div></main></body></html>').encode()


class PublishedGalleryTests(unittest.TestCase):
    def test_only_images_from_the_bound_gallery_are_added_with_captions(self):
        result = inventory(page({"this": {"photos": [item("one.jpg", "1\tNamed\t6c"), item("two.png", "<label>")]},
                                 "another": {"photos": [item("elsewhere.jpg")]}}), "https://example.org/sector", original_sha="0" * 64)
        self.assertEqual(result["assets"], ["https://static.wixstatic.com/media/one.jpg/v1/fit/one.jpg",
                                            "https://static.wixstatic.com/media/two.png"])
        self.assertEqual(result["coverage"]["galleries"], {"components": 1, "items": 2, "initiallyRendered": 1})
        rows = [block for block in result["blocks"] if "galleryItem" in block]
        self.assertEqual([r["assets"] for r in rows], [[url] for url in result["assets"]])
        self.assertTrue(all("<img " in r["html"] and "<figcaption>" in r["html"] for r in rows))
        self.assertEqual([r["galleryItem"]["binding"] for r in rows], [["places", "this", "photos"]] * 2)
        self.assertEqual([r["galleryItem"]["caption"] for r in rows], ["1\tNamed\t6c", "<label>"])
        self.assertIn("&lt;label&gt;", rows[-1]["html"])
        self.assertEqual(rows[-1]["sourceSha256"], "0" * 64)
        self.assertIn("div", rows[-1]["domPath"])

    def test_two_different_tails_with_the_same_visible_prefix_are_ambiguous(self):
        with self.assertRaisesRegex(ValueError, "ambiguous_binding"):
            inventory(page({"a": {"photos": [item("one.jpg"), item("two.jpg")]},
                            "b": {"photos": [item("one.jpg"), item("three.jpg")]}}),
                      "https://example.org/sector", original_sha="0" * 64)

    def test_a_bad_original_reference_cannot_supply_the_next_image(self):
        other = item("two.png")
        other["src"] = "wix:image://v1/something-else.png/picture"
        with self.assertRaisesRegex(ValueError, "unresolved_item"):
            inventory(page({"a": {"photos": [item("one.jpg"), other]}}),
                      "https://example.org/sector", original_sha="0" * 64)
