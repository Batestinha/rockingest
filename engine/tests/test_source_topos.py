import io
import unittest
from unittest.mock import patch

from PIL import Image

from rockingest_engine import source_topos as topos
from rockingest_engine.db import connect, migrate


def line(*points):
    return [{'x': x, 'y': y} for x, y in points]


class Reading(unittest.TestCase):
    def test_only_saturated_colours_count_as_problem_lines(self):
        self.assertTrue(topos.coloured((255, 255, 0)))
        self.assertTrue(topos.coloured((255, 153, 0)))
        for rgb in ((0, 0, 0), (255, 255, 255), (242, 242, 242)):
            self.assertFalse(topos.coloured(rgb))

    def test_dashes_are_walked_from_one_end_to_the_other(self):
        points = [(0, 2), (0, 0), (0, 3), (0, 1)]
        ordered = topos.chain(points)
        self.assertEqual(sorted(ordered), sorted(points))
        steps = [abs(a[1] - b[1]) for a, b in zip(ordered, ordered[1:])]
        self.assertEqual(steps, [1, 1, 1])


class Matching(unittest.TestCase):
    def test_each_line_goes_to_its_own_nearest_problem(self):
        drawn = [{'page': line((0.5, 0.1), (0.5, 0.2))}, {'page': line((0.3, 0.1), (0.3, 0.2))}]
        traced = [{'subject': 'a', 'points': line((0.3, 0.1), (0.31, 0.2))}, {'subject': 'b', 'points': line((0.5, 0.1), (0.51, 0.2))}]
        self.assertEqual({index: item['subject'] for index, item in topos.match(drawn, traced).items()}, {0: 'b', 1: 'a'})

    def test_two_lines_never_claim_one_problem_and_a_far_line_stays_unmatched(self):
        drawn = [{'page': line((0.5, 0.1))}, {'page': line((0.505, 0.1))}, {'page': line((0.9, 0.9))}]
        traced = [{'subject': 'a', 'points': line((0.5, 0.1))}]
        matched = topos.match(drawn, traced)
        self.assertEqual(list(matched), [0])


class Delivering(unittest.TestCase):
    def setUp(self):
        migrate()

    def test_nothing_is_sent_without_a_configured_destination(self):
        with patch.dict('os.environ', {}, clear=False):
            import os
            os.environ.pop('ROCKDB_APPROVED_DELIVERY_ORIGIN', None)
            self.assertEqual(topos.deliver_pending(), 0)

    def test_schema_tracks_each_photo_once_per_document(self):
        with connect() as db:
            rows = db.execute("""SELECT 1 FROM pg_constraint WHERE conrelid='source_topos'::regclass AND contype='u'""").fetchall()
        self.assertEqual(len(rows), 1)


class DisplayPhotoTests(unittest.TestCase):
    def photo(self, size):
        output = io.BytesIO()
        Image.new('RGB', size, 'grey').save(output, 'JPEG')
        return output.getvalue()

    def test_small_photo_is_enlarged_keeping_its_shape(self):
        with Image.open(io.BytesIO(topos.display_photo(self.photo((501, 376))))) as image:
            self.assertEqual(image.size, (1503, 1128))
            self.assertEqual(image.format, 'JPEG')

    def test_large_photo_is_left_alone(self):
        data = self.photo((1500, 2000))
        self.assertEqual(topos.display_photo(data), data)


if __name__ == '__main__':
    unittest.main()
