"""A walk routed for written directions to a sector with no border must agree with the guide's own words (2026-11-20)."""
import inspect
import unittest

from rockingest_engine import climb_approach_routing as routing


def candidate(routed_metres, *, minutes=None, metres=None, footprint=None, generated=True, compared=True, original=None):
    # A routed line due east of the parking, routed_metres long, at latitude 38.
    east = routed_metres / (111320 * 0.788010753606722)
    segment = {'id': 'seg-1', 'fields': {'kind': 'PATH_SEGMENT', 'generated': generated,
               'line': {'type': 'LineString', 'coordinates': [[-9.0, 38.0], [-9.0 + east / 2, 38.0], [-9.0 + east, 38.0]]},
               **({'traceComparisons': [{'outcome': 'ROUTED'}]} if compared else {})}}
    approach = {'id': 'appr-1', 'fields': {'kind': 'APPROACH', 'sectorId': 'sector-1', 'segmentIds': ['seg-1'],
                'sourceAccess': {'minutes': minutes, 'metres': metres, **({'originalLine': original} if original else {})}}}
    sector = {'id': 'sector-1', 'fields': {'kind': 'SECTOR', 'spatial': {'footprint': footprint, 'point': None}}}
    return {'access': {'sectorId': 'sector-1'}, 'records': [sector, approach, segment], 'errors': []}


class TheGuidesWordsBoundTheRoutedWalk(unittest.TestCase):
    def test_a_stated_time_bounds_the_length_between_brisk_and_steep_walking(self):
        self.assertEqual(routing.disagreeing_walks(candidate(600, minutes=10)), [])
        self.assertEqual(routing.disagreeing_walks(candidate(250, minutes=10)), [])
        found = routing.disagreeing_walks(candidate(311, minutes=30))  # Blackwoods: "30 minutes from parking P1"
        self.assertEqual([(a, s) for a, s, _m in found], [('appr-1', ['seg-1'])])
        self.assertEqual(found[0][2], {'routedMetres': 311, 'statedMetres': None, 'statedMinutes': 30})
        self.assertTrue(routing.disagreeing_walks(candidate(1500, minutes=10)), 'faster than 6 km/h')

    def test_a_stated_distance_bounds_it_between_half_and_double(self):
        self.assertEqual(routing.disagreeing_walks(candidate(400, metres=250)), [])
        self.assertTrue(routing.disagreeing_walks(candidate(600, metres=250)))
        self.assertTrue(routing.disagreeing_walks(candidate(100, metres=250)))

    def test_nothing_stated_a_drawn_walk_a_border_or_an_unrouted_connector_is_not_measured_here(self):
        self.assertEqual(routing.disagreeing_walks(candidate(5000)), [])
        self.assertEqual(routing.disagreeing_walks(candidate(5000, minutes=5, original=[[-9, 38], [-8.9, 38]])), [])
        self.assertEqual(routing.disagreeing_walks(candidate(5000, minutes=5, footprint={'type': 'Polygon'})), [])
        self.assertEqual(routing.disagreeing_walks(candidate(5000, minutes=5, generated=False)), [])
        self.assertEqual(routing.disagreeing_walks(candidate(5000, minutes=5, compared=False)), [])

    def test_a_disagreeing_walk_is_withheld_and_said(self):
        source = inspect.getsource(routing.prepare)
        self.assertIn("'approach_route_disagrees:' + approach", source)
        self.assertLess(source.index('disagreeing_walks(candidate)'), source.index('withhold(candidate, withheld)'))


if __name__ == '__main__':
    unittest.main()
