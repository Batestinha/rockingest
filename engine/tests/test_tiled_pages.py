import io
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw

from rockingest_engine import interpretation_evidence as evidence

POSTER = 'Sub Sector Vivac 1. Bruce Lee, V8. ' * 10


def page(identifier, text, spans):
    return {'id': identifier, 'text': text, 'web_evidence': None,
            'geometry': {'layers': [{'text': text, 'spans': [{'start': start, 'end': end} for start, end in spans]}]}}


class TiledPages(unittest.TestCase):
    def test_the_poster_is_the_page_showing_much_more_than_any_crop(self):
        pages = [page('poster', POSTER, [(i, i + 1) for i in range(30)]), page('a', POSTER, [(0, 10)]), page('b', POSTER, [(10, 20), (20, 30)])]
        tiled, poster = evidence.tiled_pages(pages)
        self.assertEqual(poster['id'], 'poster')
        self.assertEqual(tiled, {'poster', 'a', 'b'})

    def test_crops_with_no_clear_poster_are_all_kept(self):
        pages = [page(name, POSTER, [(0, 10), (10, 20)]) for name in 'abc']
        tiled, poster = evidence.tiled_pages(pages)
        self.assertIsNone(poster)
        self.assertEqual(len(tiled), 3)

    def test_an_ordinary_guide_is_untouched(self):
        pages = [page(str(number), f'Page {number} ' * 40, [(0, 5)]) for number in range(5)]
        self.assertEqual(evidence.tiled_pages(pages), (set(), None))
        short = [page(str(number), 'tiny', [(0, 2)]) for number in range(5)]
        self.assertEqual(evidence.tiled_pages(short), (set(), None))

    def test_a_crop_keeps_only_its_own_text_with_true_offsets(self):
        text = 'one two three four five six seven eight'
        found = list(evidence.visible_text(page('a', text, [(4, 7), (8, 13), (24, 27)])))
        self.assertEqual(found, [(4, 13, 'two three'), (24, 27, 'six')])

    def inked_page(self, text, spans):
        picture = Image.new('RGB', (100, 100), 'white')
        ImageDraw.Draw(picture).rectangle((40, 40, 60, 50), fill='black')
        data = io.BytesIO()
        picture.save(data, 'PNG')
        item = page('a', text, [])
        item['image_blob'] = 'picture'
        item['geometry']['layers'][0]['spans'] = spans
        return item, data.getvalue()

    def test_a_crop_drops_hidden_text_lying_over_blank_paper(self):
        text = 'printed entry and hidden neighbour'
        spans = [{'start': 0, 'end': 13, 'box': {'x': .42, 'y': .42, 'width': .1, 'height': .05}},
                 {'start': 18, 'end': 34, 'box': {'x': .9, 'y': .9, 'width': .09, 'height': .05}}]
        item, picture = self.inked_page(text, spans)
        with patch.object(evidence.blobs, 'read', return_value=picture):
            self.assertEqual(list(evidence.visible_text(item)), [(0, 13, 'printed entry')])

    def test_a_crop_keeps_all_its_text_when_the_picture_cannot_be_read(self):
        text = 'printed entry and hidden neighbour'
        spans = [{'start': 18, 'end': 34, 'box': {'x': .9, 'y': .9, 'width': .09, 'height': .05}}]
        item, _ = self.inked_page(text, spans)
        with patch.object(evidence.blobs, 'read', return_value=b'not a picture'):
            self.assertEqual(list(evidence.visible_text(item)), [(18, 34, 'hidden neighbour')])

    def test_text_that_differs_from_its_layer_is_kept_whole(self):
        item = page('a', 'whole text', [(0, 2)])
        item['geometry']['layers'][0]['text'] = 'other'
        self.assertEqual(list(evidence.visible_text(item)), [(0, 10, 'whole text')])


class ReadingAgain(unittest.TestCase):
    def test_a_new_reading_is_held_back_and_the_old_identity_stays_with_the_old_source(self):
        import inspect
        from rockingest_engine import source_rerun
        source = inspect.getsource(source_rerun.restart)
        self.assertIn('auto_publish=false', source)
        self.assertIn(":{generation}", source)

    def test_a_source_with_deliveries_on_their_way_is_not_retired_yet(self):
        import inspect
        from rockingest_engine import source_rerun
        self.assertIn('if not withdrawn:', inspect.getsource(source_rerun.rerun))


class SavedRowWait(unittest.TestCase):
    def row(self, reason):
        return {'sourceId': 'a', 'progress': {'facts': {}, 'interpretation': {'units': 3, 'throughput': {'waitReason': reason, 'workersAvailable': 2}}}}

    def test_a_row_saved_during_a_pause_shows_the_current_wait(self):
        from rockingest_engine.views import _with_current_wait
        saved = self.row('administrative_pause')
        fresh = _with_current_wait(saved, 'inference_capacity')
        self.assertEqual(fresh['progress']['interpretation']['throughput'], {'waitReason': 'inference_capacity', 'workersAvailable': 2})
        self.assertEqual(fresh['progress']['interpretation']['units'], 3)
        # The saved row stays untouched: other requests share it.
        self.assertEqual(saved['progress']['interpretation']['throughput']['waitReason'], 'administrative_pause')

    def test_a_host_limit_is_also_refreshed(self):
        from rockingest_engine.views import _with_current_wait
        fresh = _with_current_wait(self.row('host_io_pressure'), 'administrative_pause')
        self.assertEqual(fresh['progress']['interpretation']['throughput']['waitReason'], 'administrative_pause')

    def test_a_source_specific_wait_and_no_wait_are_left_alone(self):
        from rockingest_engine.views import _with_current_wait
        for reason in ('provider_rate_limited', 'provider_authentication_required', None):
            saved = self.row(reason)
            self.assertIs(_with_current_wait(saved, 'administrative_pause'), saved)
        plain = {'sourceId': 'a', 'progress': {'facts': {}}}
        self.assertIs(_with_current_wait(plain, 'administrative_pause'), plain)
