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

    def test_a_line_with_no_colour_is_left_rather_than_guessed(self):
        self.assertIsNone(repair.ink_mask(photo((20, 20, 20)), [LINE]))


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


if __name__ == '__main__':
    unittest.main()
