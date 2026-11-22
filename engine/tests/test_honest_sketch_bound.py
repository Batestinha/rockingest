"""A sketch hung on a located sector states a doubt that is a real bound (sidecar-e7, 2026-11-22: 121 positions on Penoita's
and Obélix's sheets stated 166-273 m around the sector they were hung on, with scale and direction unknown)."""
import inspect
import unittest

from rockingest_engine import place_positions as positions
from rockingest_engine import sketch_inference as sketch

ANCHOR = {'name': 'Anti social', 'longitude': -7.95, 'latitude': 40.1, 'uncertainty': 165.0, 'ownMetres': 15.0, 'point': {'x': .4, 'y': .5}}


def placed(anchor=ANCHOR, **printed):
    return sketch.rough_placement(anchor, 1000, 800, anchor.get('point'), method=f"the sector {anchor['name']}, which the guide locates",
                                  **printed)


class ASectorAnchoredSketch(unittest.TestCase):
    def test_with_a_real_footprint_it_is_the_anchor_plus_the_sectors_extent_everywhere(self):
        bound = sketch.honest_sector_bound(placed(), {**ANCHOR, 'extentMetres': 120.0})
        self.assertEqual((bound['uncertainty'], bound['scaleError'], bound['bound']), (135.0, 0.0, 'sector_extent'))

    def test_without_a_real_extent_it_is_unknown_frame(self):
        bound = sketch.honest_sector_bound(placed(), {**ANCHOR, 'extentMetres': None})
        self.assertEqual(bound['bound'], 'unknown_frame')
        self.assertGreaterEqual(bound['uncertainty'], sketch.UNKNOWN_FRAME_METRES)
        self.assertGreater(bound['uncertainty'], 500, 'shown as very rough')

    def test_the_pages_own_scale_bar_and_north_arrow_keep_the_measured_growth(self):
        own = placed(scale=0.5, scale_error=sketch.SCALE_ERROR['bar'], north={'x1': .5, 'y1': .6, 'x2': .55, 'y2': .4})
        bound = sketch.honest_sector_bound(own, {**ANCHOR, 'extentMetres': None})
        self.assertEqual((bound['bound'], bound['uncertainty'], bound['scaleError']), ('page_frame', own['uncertainty'], own['scaleError']))

    def test_only_the_sector_branch_is_bounded_a_place_name_anchor_is_unchanged(self):
        source = inspect.getsource(sketch.conclude)
        self.assertEqual(source.count('honest_sector_bound('), 1)
        self.assertIn("rough_placement({'name': feature['name'], 'longitude': lon, 'latitude': lat, 'uncertainty': 1000.0}", source)


class AStoredFitIsBoundedTheSameWay(unittest.TestCase):
    def stored(self, **extra):
        return {**placed(), **extra}

    def test_a_stored_sector_fit_without_a_frame_is_unknown_frame_at_every_point(self):
        located = positions.sketch_located(self.stored())
        self.assertGreaterEqual(positions.uncertainty_at(located, .4, .5), sketch.UNKNOWN_FRAME_METRES)
        self.assertGreaterEqual(positions.uncertainty_at(located, .9, .1), sketch.UNKNOWN_FRAME_METRES)

    def test_a_fit_already_bounded_or_hung_on_a_named_place_is_left_as_it_is(self):
        bounded = sketch.honest_sector_bound(placed(), {**ANCHOR, 'extentMetres': 120.0})
        self.assertEqual(positions.sketch_located(bounded)['uncertainty'], 135.0)
        town = sketch.rough_placement({'name': 'Pedra do Urso', 'longitude': -7.5, 'latitude': 40.3, 'uncertainty': 1000.0}, 1000, 800)
        self.assertEqual(positions.sketch_located(town)['uncertainty'], 1000.0)


if __name__ == '__main__':
    unittest.main()
