import unittest

import cv2
import numpy as np

from rockingest_engine import topo_repair as repair


def photo(colour=(240, 220, 40)):
    """An invented grey rock with a line drawn across it in the given ink."""
    image = np.full((400, 600, 3), 120, 'uint8')
    image[:, :, 2] = 110
    cv2.line(image, (100, 350), (500, 50), colour, 5)
    cv2.putText(image, '7', (520, 60), cv2.FONT_HERSHEY_SIMPLEX, 1, colour, 3)
    return image


LINE = {'points': [{'x': 100 / 599, 'y': 350 / 399}, {'x': 500 / 599, 'y': 50 / 399}]}


class PlacingLines(unittest.TestCase):
    def test_a_line_sits_on_the_photo_holding_it(self):
        photos = [{'box': (0, 0, .5, .5)}, {'box': (.5, .5, 1, 1)}]
        points = [{'x': .6, 'y': .6}, {'x': .9, 'y': .9}]
        self.assertIs(repair.best_photo(points, photos), photos[1])
        self.assertEqual(repair.photo_points(points, photos[1]['box'])[0], {'x': .2, 'y': .2})

    def test_a_line_across_two_photos_is_left(self):
        self.assertIsNone(repair.best_photo([{'x': .1, 'y': .1}, {'x': .9, 'y': .9}], [{'box': (0, 0, .5, .5)}, {'box': (.5, .5, 1, 1)}]))


class FindingInk(unittest.TestCase):
    def test_the_ink_goes_whatever_its_colour_and_the_rock_stays(self):
        for colour in ((240, 220, 40), (230, 30, 40), (40, 90, 230), (240, 120, 30)):
            image = photo(colour)
            mask = repair.ink_mask(image, [LINE])
            self.assertTrue(mask[200, 300], colour)
            self.assertFalse(mask[20, 40], colour)
            self.assertLess(mask.mean(), .1, colour)

    def test_a_similar_colour_away_from_the_line_stays(self):
        image = photo()
        image[20:60, 20:120] = (240, 220, 40)
        self.assertFalse(repair.ink_mask(image, [LINE])[40, 70])

    def test_a_printed_numeral_in_the_same_ink_goes_too(self):
        self.assertTrue(repair.ink_mask(photo(), [LINE])[50:60, 525:540].any())

    def test_a_black_line_goes_as_a_stroke_rather_than_by_colour(self):
        self.assertIsNotNone(repair.ink_mask(photo((10, 10, 10)), [LINE]))

    def test_white_endpoint_centres_and_black_numbers_are_part_of_the_marker(self):
        image = photo((40, 190, 80))
        cv2.circle(image, (100, 350), 12, (5, 5, 5), -1)
        cv2.circle(image, (100, 350), 9, (255, 255, 255), -1)
        cv2.circle(image, (100, 350), 9, (40, 190, 80), 3)
        cv2.putText(image, '1', (96, 354), cv2.FONT_HERSHEY_SIMPLEX, .3, (0, 0, 0), 1)
        mask = repair.ink_mask(image, [LINE])
        self.assertTrue(mask[350, 100], 'The original left a white disc and its number behind')
        self.assertTrue(mask[350, 112], 'Dark marker borders must not seed a new disc during inpainting')
        self.assertFalse(mask[350, 130], 'Nearby rock must survive')

    def test_a_coloured_loop_mid_route_does_not_erase_the_rock_inside(self):
        strokes = np.zeros((400, 600), 'uint8')
        cv2.circle(strokes, (300, 200), 10, 1, 3)
        self.assertFalse(repair.marker_interiors(strokes > 0, LINE, 21)[200, 300])

    def test_moss_beside_a_black_line_is_not_taken_for_its_ink(self):
        # Penha: green moss and blue sky are the most saturated things along a black line.
        image = photo((10, 10, 10))
        for x, y in ((160, 290), (240, 250), (330, 165), (420, 130), (300, 220)):
            cv2.circle(image, (x, y), 9, (60, 170, 50), -1)
        h, w = image.shape[:2]
        reach = max(repair.CORRIDOR_SMALLEST, round(max(h, w) * repair.CORRIDOR_SHARE))
        strokes, colour = repair.line_strokes(image, cv2.cvtColor(image, cv2.COLOR_RGB2HSV), LINE, reach)
        self.assertIsNone(colour, 'the black stroke is the ink, not the moss')
        mask = repair.ink_mask(image, [LINE])
        self.assertTrue(mask[200, 300], 'the black line goes')
        self.assertFalse(mask[290, 160], 'moss off the line stays')

    def test_a_green_line_beside_brighter_foliage_is_taken_by_its_own_green(self):
        # Penha p10: bright leaves beside a green line set the corridor's colour; the line's own green is on the trace.
        image = photo((40, 150, 90))
        for x, y in ((150, 300), (250, 245), (350, 170), (440, 115), (300, 220), (200, 285)):
            cv2.circle(image, (x, y), 10, (120, 255, 0), -1)
        h, w = image.shape[:2]
        reach = max(repair.CORRIDOR_SMALLEST, round(max(h, w) * repair.CORRIDOR_SHARE))
        hsv = cv2.cvtColor(image, cv2.COLOR_RGB2HSV)
        strokes, colour = repair.line_strokes(image, hsv, LINE, reach)
        self.assertIsNotNone(colour)
        self.assertTrue(strokes[200, 300], 'the green line goes')
        self.assertFalse(strokes[300, 150], 'the leaves stay')

    def test_a_coloured_line_through_moss_is_still_taken_by_its_colour(self):
        image = photo((240, 220, 40))
        cv2.circle(image, (330, 165), 9, (60, 170, 50), -1)
        h, w = image.shape[:2]
        reach = max(repair.CORRIDOR_SMALLEST, round(max(h, w) * repair.CORRIDOR_SHARE))
        _, colour = repair.line_strokes(image, cv2.cvtColor(image, cv2.COLOR_RGB2HSV), LINE, reach)
        self.assertIsNotNone(colour)


class OverlappingPredictions(unittest.TestCase):
    class Model:
        def __init__(self): self.inputs = []

        def get_inputs(self):
            from types import SimpleNamespace
            return [SimpleNamespace(name='image'), SimpleNamespace(name='mask')]

        def run(self, _, inputs):
            image = inputs['image']
            self.inputs.append(image.copy())
            # Different window contexts produce different fills. A last-tile
            # overwrite has a hard step; overlap blending must remove it.
            return [np.full_like(image, .2 if image[0, 0, 0, 0] < .3 else .8)]

    def test_overlaps_use_unchanged_context_and_have_no_tile_boundary_step(self):
        image = np.repeat(np.linspace(0, 255, 928, dtype='uint8')[None, :, None], 200, axis=0)
        image = np.repeat(image, 3, axis=2)
        before = image.copy()
        mask = np.zeros(image.shape[:2], 'uint8'); mask[80:120, 350:580] = 1
        model = self.Model()
        result = repair.paint_out(model, image, mask)
        np.testing.assert_array_equal(image, before)
        corners = sorted(repair.windows(mask))
        for given, (x, y) in zip(model.inputs, corners, strict=True):
            expected = cv2.resize(image[y:y+512, x:x+512], (512, 512), interpolation=cv2.INTER_CUBIC)
            np.testing.assert_allclose(given[0], expected.transpose(2, 0, 1).astype('float32') / 255)
        self.assertLessEqual(np.abs(np.diff(result[100, 413:515, 0].astype('int16'))).max(), 3)
        untouched = cv2.dilate(mask, np.ones((5, 5), 'uint8')) == 0
        np.testing.assert_array_equal(result[untouched], before[untouched])
        reversed_result = repair.paint_out(self.Model(), image, mask, corners=list(reversed(corners)))
        np.testing.assert_array_equal(result, reversed_result)

    def test_a_small_image_and_empty_mask_preserve_unmasked_pixels(self):
        image = np.full((80, 120, 3), 100, 'uint8')
        empty = np.zeros(image.shape[:2], 'uint8')
        model = self.Model()
        np.testing.assert_array_equal(repair.paint_out(model, image, empty), image)
        self.assertEqual(model.inputs, [])
        empty[0:5, 0:5] = 1
        result = repair.paint_out(model, image, empty)
        self.assertFalse(np.array_equal(result[0, 0], image[0, 0]))
        np.testing.assert_array_equal(result[10:, 10:], image[10:, 10:])


class FindingPhotos(unittest.TestCase):
    def page(self):
        """An invented scan: two rows of photo beside plain paper, split by a pale gutter."""
        rng = np.random.default_rng(1)
        image = np.full((1000, 800, 3), (170, 150, 125), 'uint8')
        image[480:500] = 240
        image[:480, :400] = rng.integers(0, 110, (480, 400, 3))
        image[500:, :400] = rng.integers(0, 110, (500, 400, 3))
        return image

    def test_a_scanned_page_splits_into_its_photos(self):
        found = repair.panels(self.page())
        self.assertEqual(len(found), 2)
        self.assertEqual((found[0][0], found[0][1], found[0][3]), (0, 0, 480))
        self.assertLess(abs(found[0][2] - 400), 12)
        self.assertEqual(found[1][1], 500)

    def test_dark_photos_are_not_taken_for_paper(self):
        """Forest shadow outnumbers the paper, and the text box is tinted: photos stay whole."""
        rng = np.random.default_rng(3)
        image = np.full((1000, 800, 3), 245, 'uint8')
        image[470:530] = 245
        for top, bottom in ((20, 470), (530, 980)):
            image[top:bottom, 20:520] = 8
            image[top:bottom, 220:320] = rng.integers(90, 200, (bottom - top, 100, 3))
            image[top:bottom, 540:780] = (216, 140, 120)
        found = repair.panels(image)
        self.assertEqual(len(found), 2)
        for left, top, right, bottom in found:
            self.assertLess(abs(left - 20), 12)
            self.assertLess(abs(right - 520), 12)

    def test_a_plain_photo_stays_whole(self):
        image = np.random.default_rng(2).integers(0, 255, (400, 600, 3)).astype('uint8')
        self.assertEqual(repair.panels(image), [(0, 0, 600, 400)])

    def test_windows_cover_only_where_the_ink_is(self):
        mask = np.zeros((1200, 1500), 'uint8')
        mask[100, 100] = 1
        mask[1100, 1400] = 1
        corners = repair.windows(mask)
        self.assertEqual(len(corners), 2)
        for y, x in ((100, 100), (1100, 1400)):
            self.assertTrue(any(cx <= x < cx + repair.WINDOW and cy <= y < cy + repair.WINDOW for cx, cy in corners))


def dashed(colour, offset=0):
    """An invented rock with a dashed printed line, and a trace that has wandered off it by `offset` pixels."""
    image = np.full((400, 600, 3), 120, 'uint8')
    image[:, :, 2] = 110
    for start in range(50, 340, 30):
        cv2.line(image, (300, start), (300, start + 20), colour, 5)
    return image, {'points': [{'x': (300 + offset) / 599, 'y': 50 / 399}, {'x': (300 + offset) / 599, 'y': 200 / 399}, {'x': (300 + offset) / 599, 'y': 340 / 399}]}


class FollowingTheInk(unittest.TestCase):
    def test_a_wide_search_corridor_does_not_erase_a_printed_bend(self):
        image=np.full((400,600,3),120,'uint8')
        pixels=np.array([[300,50],[300,180],[310,200],[300,220],[300,350]],'int32')
        cv2.polylines(image,[pixels],False,(240,220,40),2)
        line={'points':[{'x':float(x)/599,'y':float(y)/399} for x,y in pixels]}
        followed=repair.follow_ink(image,line,40)
        drawn=np.zeros(image.shape[:2],'uint8')
        points=np.array([[round(p['x']*599),round(p['y']*399)] for p in followed],'int32')
        cv2.polylines(drawn,[points],False,1,1)
        ink=np.zeros_like(drawn);cv2.polylines(ink,[pixels],False,1,2)
        distance=cv2.distanceTransform(1-ink,cv2.DIST_L2,5)
        self.assertLessEqual(float(distance[drawn>0].max()),2.0,'Recovered line must stay on its printed bend')
        self.assertGreater(max(p['x']*599 for p in followed),307)

    def test_a_wandering_trace_comes_back_to_the_printed_line(self):
        image, line = dashed((240, 220, 40), offset=9)
        followed = repair.follow_ink(image, line, 14)
        for point in followed:
            self.assertLess(abs(point['x'] * 599 - 300), 4)
        self.assertLess(len(followed), 6, 'a straight printed line is not a staircase')
        self.assertLess(followed[0]['y'] * 399, 70)
        self.assertGreater(followed[-1]['y'] * 399, 320)

    def test_with_no_ink_to_follow_the_trace_stands(self):
        image = np.full((400, 600, 3), 120, 'uint8')
        line = {'points': [{'x': .5, 'y': .1}, {'x': .5, 'y': .9}]}
        self.assertEqual(repair.follow_ink(image, line, 14), line['points'])

    def test_it_stays_with_its_own_line_beside_another_of_the_same_colour(self):
        image, line = dashed((240, 220, 40))
        cv2.line(image, (340, 50), (340, 340), (240, 220, 40), 5)
        for point in repair.follow_ink(image, line, 14):
            self.assertLess(abs(point['x'] * 599 - 300), 4)


class PlainInk(unittest.TestCase):
    def test_a_black_or_white_line_is_told_from_the_rock_as_a_thin_stroke(self):
        for colour in ((10, 10, 10), (250, 250, 250)):
            image, line = dashed(colour)
            mask = repair.ink_mask(image, [line])
            self.assertIsNotNone(mask, colour)
            self.assertTrue(mask[60, 300], colour)
            self.assertFalse(mask[60, 450], colour)

    def test_no_line_to_be_seen_leaves_the_print_alone(self):
        image = np.full((400, 600, 3), 120, 'uint8')
        self.assertIsNone(repair.ink_mask(image, [{'points': [{'x': .5, 'y': .1}, {'x': .5, 'y': .9}]}]))


class Leftovers(unittest.TestCase):
    def test_ink_still_showing_beside_removed_ink_is_found_and_clean_rock_is_not(self):
        image, line = dashed((240, 220, 40))
        mask = repair.ink_mask(image, [line])
        painted = np.full((400, 600, 3), 120, 'uint8')
        painted[:, :, 2] = 110
        self.assertFalse(repair.leftover_specks(image, painted, mask, [line]).any())
        cv2.circle(painted, (303, 120), 4, (240, 220, 40), -1)
        self.assertTrue(repair.leftover_specks(image, painted, mask, [line])[120, 303])

    def test_one_window_per_cluster_of_specks(self):
        specks = np.zeros((900, 1400), 'uint8')
        cv2.circle(specks, (100, 100), 3, 1, -1)
        cv2.circle(specks, (140, 120), 3, 1, -1)
        cv2.circle(specks, (1200, 800), 3, 1, -1)
        corners = repair.speck_windows(specks)
        self.assertEqual(len(corners), 2)
        for cx, cy in ((100, 100), (140, 120), (1200, 800)):
            self.assertTrue(any(x <= cx < x + repair.WINDOW and y <= cy < y + repair.WINDOW for x, y in corners))


class ClearingLeftovers(unittest.TestCase):
    """Only ink left right beside what the first pass removed is painted again, and only while it shrinks."""
    def setUp(self):
        self.calls = []
        self.real = repair.paint_out

        def paint(session, rgb, mask, checkpoint=None, corners=None):
            self.calls.append(int(np.count_nonzero(mask)))
            out = rgb.copy()
            out[mask > 0] = (120, 120, 110)
            return out
        repair.paint_out = paint

    def tearDown(self):
        repair.paint_out = self.real

    def scene(self):
        image, line = dashed((240, 220, 40))
        mask = repair.ink_mask(image, [line])
        painted = image.copy()
        painted[mask > 0] = (120, 120, 110)
        return image, line, mask, painted

    def test_a_speck_beside_removed_ink_is_painted(self):
        image, line, mask, painted = self.scene()
        ys, xs = np.nonzero(mask)
        cv2.circle(painted, (int(xs[0]) + 6, int(ys[0])), 4, (240, 220, 40), -1)
        repair.clear_leftovers(None, image, painted, mask, [line])
        self.assertEqual(len(self.calls), 1)

    def test_ink_coloured_rock_away_from_the_line_is_left_alone(self):
        image, line, mask, painted = self.scene()
        cv2.circle(painted, (335, 100), 4, (240, 220, 40), -1)  # the old passes repainted this
        self.assertFalse(repair.leftover_specks(image, painted, mask, [line]).any())
        clean = repair.clear_leftovers(None, image, painted, mask, [line])
        self.assertEqual(self.calls, [])
        self.assertTrue((clean == painted).all())

    def test_a_leftover_that_does_not_shrink_stops(self):
        image, line, mask, painted = self.scene()
        ys, xs = np.nonzero(mask)
        cv2.circle(painted, (int(xs[0]) + 6, int(ys[0])), 4, (240, 220, 40), -1)

        def stubborn(session, rgb, hole, checkpoint=None, corners=None):
            self.calls.append(int(np.count_nonzero(hole)))
            return rgb
        repair.paint_out = stubborn
        repair.clear_leftovers(None, image, painted, mask, [line])
        self.assertEqual(len(self.calls), 1)


if __name__ == '__main__':
    unittest.main()


class SharedNumberTests(unittest.TestCase):
    """A sit start and its stand start printed under one number share the drawn line."""

    def test_problem_takes_the_line_of_its_own_boulder_number(self):
        line = {'kind': 'route_line', 'label': '2', 'geometry': {'points': [{'x': .1, 'y': .9}, {'x': .2, 'y': .1}]}}
        other = {'kind': 'route_line', 'label': '2', 'geometry': {'points': [{'x': .6, 'y': .9}, {'x': .7, 'y': .1}]}}
        rows = [{'number': 12, 'subject_key': 'sit', 'subject_name': 'Mito sit', 'value': line, 'source_subject_id': 'S-sit'},
                {'number': 12, 'subject_key': 'twilight', 'subject_name': 'Twilight', 'value': other, 'source_subject_id': 'S-tw'}]
        labelled = [
            {'number': 12, 'subject_key': 'sit', 'subject_name': 'Mito sit', 'label': '2', 'parent': 'mito', 'source_subject_id': 'S-sit'},
            {'number': 12, 'subject_key': 'stand', 'subject_name': 'Mito', 'label': '2', 'parent': 'mito', 'source_subject_id': 'S-stand'},
            {'number': 12, 'subject_key': 'twilight', 'subject_name': 'Twilight', 'label': '2', 'parent': 'other', 'source_subject_id': 'S-tw'},
            # Same number on another boulder, or the same boulder on another page: no line of theirs here.
            {'number': 12, 'subject_key': 'lone', 'subject_name': 'Lone', 'label': '3', 'parent': 'mito', 'source_subject_id': 'S-lone'},
            {'number': 13, 'subject_key': 'later', 'subject_name': 'Later', 'label': '2', 'parent': 'mito', 'source_subject_id': 'S-later'},
            # The same problem read twice is not a stand start of itself.
            {'number': 12, 'subject_key': 'twice', 'subject_name': 'mito sit ', 'label': '2', 'parent': 'mito', 'source_subject_id': 'S-twice'},
        ]

        class Db:
            def execute(self, *_):
                return self

            def fetchall(self):
                return labelled

        shared = repair._shared_numbers(Db(), 'version', rows)
        self.assertEqual([(row['subject_name'], row['source_subject_id'], row['value']) for row in shared], [('Mito', 'S-stand', line)])


class ModelSession(unittest.TestCase):
    """The model runs as background work: no spun CPU, and one session per process."""
    def setUp(self):
        import sys
        import types
        self.created = []
        created = self.created

        class Options:
            def __init__(self):
                self.entries = {}
                self.intra_op_num_threads = None

            def add_session_config_entry(self, key, value):
                self.entries[key] = value

        class Session:
            def __init__(self, model, providers, sess_options):
                created.append((model, sess_options))

        self.fake = types.SimpleNamespace(SessionOptions=Options, InferenceSession=Session)
        self.saved = sys.modules.get('onnxruntime')
        sys.modules['onnxruntime'] = self.fake
        repair._SESSIONS.clear()

    def tearDown(self):
        import sys
        if self.saved is None:
            sys.modules.pop('onnxruntime', None)
        else:
            sys.modules['onnxruntime'] = self.saved
        repair._SESSIONS.clear()

    def test_idle_threads_do_not_spin(self):
        options = repair.session_options(self.fake)
        self.assertEqual(options.entries['session.intra_op.allow_spinning'], '0')
        self.assertEqual(options.entries['session.inter_op.allow_spinning'], '0')

    def test_pages_share_one_session(self):
        first, second = repair._session('/model.onnx'), repair._session('/model.onnx')
        self.assertIs(first, second)
        self.assertEqual(len(self.created), 1)
