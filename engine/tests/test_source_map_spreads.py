"""Whole/split delivery policy, without a provider call or production evidence writes."""
import hashlib
import unittest
from unittest.mock import patch

from PIL import Image

from rockingest_engine import source_map_spreads as spreads, source_maps


def context(number=3):
    return {'pageId': f'p{number}', 'targetCrop': [.1, .2, .8, .6],
            'pages': [{'id': f'p{n}', 'number': n} for n in range(number - 1, number + 2)]}


def reading(**changes):
    return {'classification': 'SPLIT', 'confidence': .97, 'targetPrintedPage': 27, 'facingPage': 2,
            'facingPrintedPage': 26, 'targetMapBox': [0, .1, .95, .8], 'facingMapBox': [.05, .1, .95, .8],
            'gutterContact': True, 'continuesDrawing': True, 'facingHasMapContent': True,
            'continuity': 'The road and clipped label continue across the facing gutter at the same height.',
            'evidence': 'Both supplied images show the matching ends of the same map drawing.', **changes}


class SpreadDecisions(unittest.TestCase):
    def test_new_readings_are_off_until_provider_and_bounded_count_are_authorized(self):
        with patch.object(spreads, 'pending') as pending:
            self.assertEqual(spreads.due(None, {}), [])
        pending.assert_not_called()
    def test_a_proven_spread_keeps_pdf_identity_and_printed_citation_separate(self):
        # The reported Malveira example: PDF pages 2–3, printed pages 26–27.
        decided = spreads.decision(context(), reading())
        self.assertEqual(decided['classification'], 'SPLIT')
        self.assertEqual(decided['pages'], [2, 3])
        self.assertEqual(decided['printedPages'], [26, 27])
        self.assertFalse(decided['reviewRequired'])
        self.assertIn('pp. 26–27', source_maps.citation('Guide', {'page': 2, 'spread': decided}))

    def test_full_bleed_and_edge_contact_do_not_make_a_whole_map_a_spread(self):
        for number in (14, 24):
            with self.subTest(number=number):
                decided = spreads.decision(context(number), reading(classification='WHOLE', facingPage=None,
                    facingPrintedPage=None, facingMapBox=None, continuesDrawing=False, targetPrintedPage=None,
                    gutterContact=True, evidence='The map ends at the page edge; the adjacent map is a separate drawing.'))
                self.assertEqual(decided['classification'], 'WHOLE')
                self.assertEqual(decided['pages'], [number])
                self.assertFalse(decided['reviewRequired'])

    def test_low_confidence_or_missing_continuation_keeps_the_original_and_records_why(self):
        for change, why in (({'confidence': .7}, 'low_confidence'), ({'continuity': ''}, 'continuation_not_proven'),
                            ({'facingHasMapContent': False}, 'continuation_not_proven'),
                            ({'gutterContact': False}, 'continuation_not_proven'),
                            ({'facingMapBox': None}, 'continuation_not_proven')):
            with self.subTest(change=change):
                decided = spreads.decision(context(), reading(**change))
                self.assertEqual(decided['classification'], 'WHOLE')
                self.assertEqual(decided['pages'], [3])
                self.assertEqual(decided['crops']['3'], [.1, .2, .8, .6])
                self.assertTrue(decided['reviewRequired'])
                self.assertEqual(decided['reason'], why)

    def test_a_neighbour_is_not_enough_and_page_labels_must_agree(self):
        for change, why in (({'facingPage':42},'facing_page_not_shown'),
                            ({'facingPage':4,'facingPrintedPage':30,'targetMapBox':[.05,.1,.95,.8],
                              'facingMapBox':[0,.1,.95,.8]},'nonconsecutive_printed_pages')):
            with self.subTest(change=change):
                decided = spreads.decision(context(), reading(**change))
                self.assertEqual(decided['classification'], 'WHOLE')
                self.assertEqual(decided['reason'], why)

    def test_unreadable_printed_labels_are_not_invented(self):
        decided = spreads.decision(context(), reading(targetPrintedPage=None, facingPrintedPage=None))
        self.assertEqual(decided['classification'], 'SPLIT')
        self.assertIsNone(decided['printedPages'])
        self.assertIn('PDF pp. 2–3', source_maps.citation('Guide', {'page': 2, 'spread': decided}))

    def test_pending_reading_does_not_guess_which_way_the_map_continues(self):
        decided = spreads.decision(context(30))
        self.assertEqual(decided['pages'], [30])
        self.assertTrue(decided['reviewRequired'])
        self.assertEqual(decided['reason'], 'reading_pending')

    def test_invalid_boxes_and_contradictory_whole_readings_cannot_change_delivery(self):
        self.assertEqual(spreads.decision(context(), reading(targetMapBox=[.9, .1, .2, .8]))['reason'], 'invalid_map_box')
        self.assertEqual(spreads.decision(context(), reading(classification='WHOLE'))['reason'], 'contradictory_whole_reading')
        self.assertEqual(spreads.decision(context(), reading(targetMapBox=[.2, .1, .7, .8]))['reason'], 'map_boxes_do_not_touch_the_gutter')

    def test_perform_supplies_all_neighbouring_images_and_immutable_input_order(self):
        value = context()
        for page in value['pages']:
            page['image_blob'] = 'image-' + page['id']
        unit = {'id': 'test-unit', 'attempt': 0, 'input': value}
        with patch('rockingest_engine.provider.invoke', return_value={'output': reading(), 'provider': 'test'}) as invoke:
            result = spreads.perform(unit, {})
        self.assertEqual(invoke.call_args.kwargs['image_blobs'], ['image-p2', 'image-p3', 'image-p4'])
        self.assertIn('"targetPdfPage": 3', invoke.call_args.args[1])
        self.assertEqual(result['reading'], reading())


class SpreadImages(unittest.TestCase):
    def test_a_single_map_page_retains_ink_outside_the_estimated_model_box(self):
        chosen = {'page': 3, 'spread': {'pages': [3], 'crops': {'3': [.1, .1, .8, .8]},
                                       'fullPagePresentation': True}}
        original = Image.new('RGB', (100, 200), 'white')
        original.putpixel((99, 199), (0, 0, 0))
        cache = {}
        with patch.object(source_maps, '_render', return_value=original):
            full, crop = source_maps.render_map(None, chosen, cache)
            same, cached_crop = source_maps.render_map(None, chosen, cache)
        try:
            self.assertIsNone(crop)
            self.assertIsNone(cached_crop)
            self.assertIs(same, full)
            self.assertEqual(full.getpixel((99, 199)), (0, 0, 0))
        finally:
            original.close()

    def test_an_unchanged_map_gets_no_new_revision_or_blob_write(self):
        class Rows:
            def __init__(self, value): self.value = value
            def fetchone(self): return self.value
            def fetchall(self): return self.value
        class Db:
            def __init__(self, previous): self.previous, self.inserts = previous, []
            def execute(self, sql, params):
                if 'display_name' in sql: return Rows({'display_name': 'Guide'})
                if 'DISTINCT ON' in sql: return Rows([self.previous])
                self.inserts.append((sql, params))
                return Rows(None)
        chosen = {'page': 3, 'crop': [.1, .2, .8, .6], 'markers': 4}
        chosen['spread'] = spreads.decision(context())  # Unread evidence keeps the previous crop and citation.
        full = Image.new('RGB', (100, 200), 'white')
        full_meta, _ = source_maps._jpeg(full)
        cropped = full.crop((10, 40, 90, 160))
        crop_meta, _ = source_maps._jpeg(cropped)
        cropped.close()
        map_id = source_maps.stable_id('version', 'source-map', '3', crop_meta['imageSha256'])
        content = hashlib.sha256(repr([(map_id, chosen['crop'], full_meta['imageSha256'])]).encode()).hexdigest()
        db = Db({'subject_key': 'S', 'content_sha256': content, 'revision': 7,
                 'payload': {'maps': [{'mapId':map_id,'page':3,'citation':'Guide, PDF p. 3 (original guide map)',
                              'crop':chosen['crop'],'markers':4,'full':full_meta,'cropped':crop_meta}]}})
        with patch('pypdfium2.PdfDocument'), patch.object(source_maps.blobs, 'path'), \
             patch.object(source_maps, 'held', return_value=True), \
             patch.object(source_maps, 'render_map', return_value=(full, chosen['crop'])), \
             patch.object(source_maps.blobs, 'put') as put:
            count = source_maps.build(db, {'id': 'version', 'source_id': 'source', 'original_blob': 'blob', 'media_type':'application/pdf'},
                                      {'S': {'kind': 'sector', 'subject': 'subject', 'maps': [chosen]}})
        self.assertEqual(count, 0)
        self.assertEqual(db.inserts, [])
        put.assert_not_called()
        full.close()

    def test_a_new_printed_page_citation_is_delivered_even_when_the_image_did_not_change(self):
        from unittest.mock import Mock
        chosen = {'page': 3, 'crop': [.1, .2, .8, .6], 'markers': 4}
        decided = spreads.decision(context())
        decided.update(printedPages=[27], reviewRequired=False, confidence=.99)
        chosen['spread'] = decided
        full = Image.new('RGB', (100, 200), 'white')
        full_meta, _ = source_maps._jpeg(full)
        cropped = full.crop((10, 40, 90, 160))
        crop_meta, _ = source_maps._jpeg(cropped)
        cropped.close()
        map_id = source_maps.stable_id('version', 'source-map', '3', crop_meta['imageSha256'])
        content = hashlib.sha256(repr([(map_id, chosen['crop'], full_meta['imageSha256'])]).encode()).hexdigest()
        previous = {'subject_key': 'S', 'content_sha256': content, 'revision': 7,
                    'payload': {'maps': [{'citation': 'Guide, p. 3 (original guide map)'}]}}
        db = Mock()
        db.execute.return_value.fetchone.return_value = {'display_name': 'Guide'}
        db.execute.return_value.fetchall.return_value = [previous]
        with patch('pypdfium2.PdfDocument'), patch.object(source_maps.blobs, 'path'), \
             patch.object(source_maps, 'held', return_value=True), \
             patch.object(source_maps, 'render_map', return_value=(full, chosen['crop'])), \
             patch.object(source_maps.blobs, 'put', return_value='blob'), \
             patch('rockingest_engine.climb_assembly.request') as wake:
            # The climb wake-up reads the version's own rows (an attachment never assembles, 43bbf1b), which this
            # catch-all fake database cannot answer: only that the map's climbs are woken is checked here.
            count = source_maps.build(db, {'id': 'version', 'source_id': 'source', 'original_blob': 'blob', 'media_type':'application/pdf'},
                                      {'S': {'kind': 'sector', 'subject': 'subject', 'maps': [chosen]}})
        full.close()
        self.assertEqual(count, 1)
        wake.assert_called_once_with(db, 'version', subjects=['subject'])
        insert = next(call for call in db.execute.call_args_list if 'INSERT INTO source_maps' in call.args[0])
        self.assertEqual(insert.args[1][3], 8)
        self.assertEqual(insert.args[1][5].obj['maps'][0]['citation'], 'Guide, p. 27 (original guide map)')

    def test_several_figures_from_one_page_reuse_one_bounded_render(self):
        cache = {}
        with patch.object(source_maps, '_render', return_value=Image.new('RGB', (100, 200), 'white')) as render:
            one, crop = source_maps.render_map(None, {'page': 3, 'crop': [.1, .1, .2, .2]}, cache)
            two, other = source_maps.render_map(None, {'page': 3, 'crop': [.5, .5, .2, .2]}, cache)
        try:
            self.assertIs(one, two)
            self.assertEqual(render.call_count, 1)
            self.assertNotEqual(crop, other)
        finally:
            one.close()

    def test_both_figure_regions_are_transformed_into_the_joined_image(self):
        crop = source_maps.spread_crop([2, 3], {2: (100, 200), 3: (200, 200)}, {'2': [.5, .1, .5, .8], '3': [0, .2, .5, .6]})
        self.assertEqual(crop, [.1667, .1, .5, .8])

    def test_an_unlocated_half_is_kept_in_full_instead_of_cropped_away(self):
        crop = source_maps.spread_crop([2, 3], {2: (100, 200), 3: (100, 200)}, {'3': [0, .2, .5, .6]})
        self.assertEqual(crop, [0, 0, .75, 1])

    def test_rendering_uses_the_same_scale_and_keeps_left_right_order(self):
        scales = []
        class Bitmap:
            def __init__(self, size, colour): self.size, self.colour = size, colour
            def to_pil(self): return Image.new('RGB', self.size, self.colour)
            def close(self): pass
        class Page:
            def __init__(self, width, colour): self.width, self.colour = width, colour
            def get_size(self): return (self.width, 20)
            def render(self, scale):
                scales.append(scale)
                return Bitmap((round(self.width * scale), round(20 * scale)), self.colour)
            def close(self): pass
        doc = [Page(10, 'red'), Page(20, 'blue')]
        chosen = {'page': 1, 'spread': {'pages': [1, 2], 'crops': {'1': [0, 0, 1, 1], '2': [0, 0, 1, 1]}}}
        with patch.object(source_maps, 'PDF_RENDER_SCALE', 2):
            full, crop = source_maps.render_map(doc, chosen)
        try:
            self.assertEqual(scales, [2, 2])
            self.assertEqual(full.size, (60, 40))
            self.assertEqual(full.getpixel((0, 20)), (255, 0, 0))
            self.assertEqual(full.getpixel((59, 20)), (0, 0, 255))
            self.assertEqual(crop, [0, 0, 1, 1])
        finally:
            full.close()


if __name__ == '__main__':
    unittest.main()
