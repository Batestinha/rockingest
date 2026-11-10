import unittest

from rockingest_engine.source_maps import crop_of, select


def marker(page, number, key, kind, parent, x, y):
    return {'page_id': page, 'number': number, 'key': key, 'kind': kind, 'parent_key': parent,
            'points': [{'x': x - .01, 'y': y - .01}, {'x': x + .01, 'y': y + .01}]}


class SourceMaps(unittest.TestCase):
    """Each place's own maps (user, 2026-11-10): a sector its boulders' map pages, an area its sectors' locator map."""

    def test_a_sector_takes_pages_drawing_two_or_more_of_its_boulders_most_first(self):
        markers = [marker('p4', 4, 'b1', 'boulder', 'S', .2, .2), marker('p4', 4, 'b2', 'boulder', 'S', .4, .3),
                   marker('p4', 4, 'b3', 'boulder', 'S', .3, .5),
                   marker('p5', 5, 'b1', 'boulder', 'S', .5, .5), marker('p5', 5, 'b2', 'boulder', 'S', .6, .6),
                   marker('p9', 9, 'b1', 'boulder', 'S', .5, .5)]  # one boulder only: not the sector's map
        chosen = select(markers, {'S': 'sector'})
        self.assertEqual([(m['page'], m['markers']) for m in chosen['S']], [(4, 3), (5, 2)])
        self.assertEqual(chosen['S'][0]['crop'], [0.11, 0.11, 0.38, 0.48])

    def test_an_area_takes_its_sectors_locator_map_before_its_own_boulders(self):
        markers = [marker('p2', 2, 's1', 'sector', 'A', .3, .3), marker('p2', 2, 's2', 'sector', 'A', .7, .6),
                   marker('p8', 8, 'b1', 'boulder', 'A', .2, .2), marker('p8', 8, 'b2', 'boulder', 'A', .3, .3),
                   marker('p8', 8, 'x1', 'boulder', 'S', .3, .3), marker('p8', 8, 'x2', 'boulder', 'S', .4, .3)]
        chosen = select(markers, {'A': 'area', 'S': 'sector'})
        self.assertEqual([m['page'] for m in chosen['A']], [2])
        self.assertEqual([m['page'] for m in chosen['S']], [8])  # each place only its own maps
        only_boulders = select([m for m in markers if m['kind'] == 'boulder'], {'A': 'area'})
        self.assertEqual([m['page'] for m in only_boulders['A']], [8])

    def test_at_most_three_maps_and_crops_stay_on_the_page(self):
        markers = [marker(f'p{n}', n, f'b{i}', 'boulder', 'S', .05 + .1 * i, .9) for n in range(1, 6) for i in range(n + 1)]
        chosen = select(markers, {'S': 'sector'})
        self.assertEqual([m['page'] for m in chosen['S']], [5, 4, 3])
        x, y, w, h = chosen['S'][0]['crop']
        self.assertTrue(0 <= x and 0 <= y and x + w <= 1 and y + h <= 1.0001)
        self.assertIsNone(crop_of([None]))


if __name__ == '__main__':
    unittest.main()
