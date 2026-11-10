"""Fitting uses invented maps: no real source's names or positions belong here."""
import math
import unittest
from unittest.mock import patch

import jsonschema

from rockingest_engine import place_positions as positions
from rockingest_engine import sketch_inference as sketch

WIDTH, HEIGHT = 1000, 1400
ORIGIN = (-8.5, 41.0)
EAST = 111320 * math.cos(math.radians(ORIGIN[1]))


def true_world(x, y, degrees=35.0, metres=900.0):
    """Where a page fraction really is, on an invented world with a known answer."""
    scale = metres / max(WIDTH, HEIGHT)
    u, v = (x - .5) * WIDTH * scale, -(y - .5) * HEIGHT * scale
    c, s = math.cos(math.radians(degrees)), math.sin(math.radians(degrees))
    return ORIGIN[0] + (c * u - s * v) / EAST, ORIGIN[1] + (s * u + c * v) / 110540


def wobble(index, size):
    return size * math.sin(index * 2.1)


def feature(name, kind, page, *, noise=0.0, extend=0.0):
    points = [{'x': x, 'y': y} for x, y in page]
    world = [true_world(x + wobble(i, noise), y + wobble(i + 3, noise)) for i, (x, y) in enumerate(page)]
    if extend:
        (ax, ay), (bx, by) = world[0], world[-1]
        world = [(ax - (bx - ax) * extend, ay - (by - ay) * extend), *world, (bx + (bx - ax) * extend, by + (by - ay) * extend)]
    return {'name': name, 'kind': kind, 'points': points, 'lines': [[list(point) for point in world]]}


ROAD = [(.3, .95), (.32, .7), (.4, .5), (.55, .3), (.7, .1)]
SECOND_ROAD = [(.45, .98), (.6, .88), (.8, .84), (.98, .8)]
BUILDING = [(.7, .75)]


class FittingASketch(unittest.TestCase):
    def assert_near(self, found, x, y, metres):
        lon, lat = sketch.locator(found)(x, y)
        want = true_world(x, y)
        self.assertLess(math.hypot((lon - want[0]) * EAST, (lat - want[1]) * 110540), metres)

    def test_a_road_and_a_building_place_a_marker_with_unknown_direction_and_scale(self):
        found = sketch.fit_sketch([feature('Test Road', 'road', ROAD, extend=.5), feature('Test Building', 'point', BUILDING)], WIDTH, HEIGHT)
        self.assertEqual(found['level'], 'fitted')
        self.assert_near(found, .5, .4, 120)

    def test_two_roads_are_enough_and_a_drawing_need_not_be_exact(self):
        found = sketch.fit_sketch([feature('Road A', 'road', ROAD, noise=.01, extend=.5), feature('Road B', 'road', SECOND_ROAD, noise=.01, extend=.5)], WIDTH, HEIGHT)
        self.assertIsNotNone(found)
        self.assert_near(found, .6, .6, found['uncertainty'] + 60)
        self.assertGreaterEqual(found['uncertainty'], 50)

    def test_one_feature_cannot_fix_a_sketch(self):
        self.assertIsNone(sketch.fit_sketch([feature('Road A', 'road', ROAD, extend=.5)], WIDTH, HEIGHT))

    def test_landmarks_that_contradict_the_sketch_are_refused_or_stated_as_poor(self):
        far = {'name': 'Elsewhere', 'kind': 'point', 'points': [{'x': .7, 'y': .75}], 'lines': [[[ORIGIN[0] + .4, ORIGIN[1] + .4]]]}
        found = sketch.fit_sketch([feature('Road A', 'road', ROAD, extend=.5), far], WIDTH, HEIGHT)
        self.assertTrue(found is None or found['uncertainty'] > 500)

    def test_a_trail_alone_with_one_road_does_not_count_as_two_features(self):
        trail = feature(None, 'trail', [(.2, .2), (.3, .4)])
        self.assertIsNone(sketch.fit_sketch([feature('Road A', 'road', ROAD, extend=.5), trail], WIDTH, HEIGHT))


class NamesakesInOtherTowns(unittest.TestCase):
    def test_a_namesake_far_away_does_not_spoil_the_fit(self):
        road = feature('Test Road', 'road', ROAD, extend=.5)
        road['lines'].append([[ORIGIN[0] + .3, ORIGIN[1] + .3], [ORIGIN[0] + .31, ORIGIN[1] + .3]])
        far = {'name': 'Second Road', 'kind': 'road', 'points': [{'x': .5, 'y': .8}, {'x': .6, 'y': .9}], 'lines': [[[ORIGIN[0] - .4, ORIGIN[1] + .2], [ORIGIN[0] - .39, ORIGIN[1] + .2]]]}
        building = feature('Test Building', 'point', BUILDING)
        kept = sketch.agreeing([road, far, building])
        self.assertEqual([len(f['lines']) for f in kept], [1, 0, 1])
        found = sketch.fit_sketch(kept, WIDTH, HEIGHT)
        self.assertEqual(found['level'], 'fitted')
        lon, lat = sketch.locator(found)(.5, .4)
        want = true_world(.5, .4)
        self.assertLess(math.hypot((lon - want[0]) * EAST, (lat - want[1]) * 110540), 150)

    def test_a_named_place_wins_when_nothing_else_agrees(self):
        road = {'name': 'Shared Road Name', 'kind': 'road', 'points': [{'x': .1, 'y': .1}], 'lines': [[[ORIGIN[0] + .5, ORIGIN[1]], [ORIGIN[0] + .51, ORIGIN[1]]]]}
        kept = sketch.agreeing([road, feature('Test Building', 'point', BUILDING)])
        self.assertEqual([len(f['lines']) for f in kept], [0, 1])

    def test_a_road_is_searched_for_again_close_to_the_agreed_landmarks(self):
        here = {'geojson': {'type': 'LineString', 'coordinates': [[1.0, 2.0], [1.001, 2.0]]}}
        with patch.object(sketch, 'search', return_value=[here]) as lookup, patch.object(sketch, '_fetch', side_effect=AssertionError('no fallback is needed')):
            self.assertEqual(sketch.road_nearby('Test Road', 1.0, 2.0), [[[1.0, 2.0], [1.001, 2.0]]])
        west, _, east, _ = lookup.call_args.kwargs['around']
        self.assertLess(east - west, .2)

    def test_a_climbing_sector_is_never_looked_up_on_a_general_map(self):
        read = {'landmarks': [{'name': 'Test Sector', 'kind': 'sector', 'points': [{'x': .5, 'y': .5}]}]}
        with patch.object(sketch, 'resolve', side_effect=AssertionError('sectors are not map lookups')):
            self.assertEqual(sketch._features(read, {'longitude': 0, 'latitude': 0, 'uncertainty': 1}, {})[0]['lines'], [])


class TheGuideBeatsANameSearch(unittest.TestCase):
    rows = [{'subject_name': 'Test Area', 'geometry': {'coordinates': [-9.0, 40.0]}, 'own': False},
            {'subject_name': 'TEST AREA', 'geometry': {'coordinates': [-9.002, 40.002]}, 'own': True}]

    def test_a_place_the_guide_located_is_used(self):
        found = sketch.guide_anchor(self.rows, [None, 'Test Area, Some Town, Some Country'])
        self.assertEqual((found['name'], found['uncertainty']), ('Test Area', sketch.GUIDE_AREA_REACH_METRES))
        self.assertAlmostEqual(found['longitude'], -9.001)

    def test_a_place_the_guide_does_not_know_falls_through_to_the_map(self):
        self.assertIsNone(sketch.guide_anchor(self.rows, ['Elsewhere, Some Country']))

    def test_rough_guesses_are_not_trusted_as_anchors(self):
        seen = {}
        class Result:
            def fetchall(self): return []
        class Db:
            def execute(self, sql, values):
                seen.update(values)
                return Result()
        sketch._guide_positions(Db(), 'v')
        self.assertEqual(seen['trusted'], sketch.TRUSTED_UNCERTAINTY_METRES)
        self.assertLess(sketch.TRUSTED_UNCERTAINTY_METRES, 1000)


class PrintedCoordinatesBeatFallback(unittest.TestCase):
    def anchor(self):
        value = {'role': 'unknown', 'raw': {'coordinateText': '41 N 8.5 W'},
                 'normalized': {'geometry': {'type': 'Point', 'coordinates': list(ORIGIN)}},
                 'positionalUncertainty': None}
        class Result:
            def fetchall(self): return [{'id': 'observation', 'fact_sha256': 'a' * 64, 'value': value}]
        class Db:
            def execute(self, *args): return Result()
        found = sketch.page_coordinate_anchor(Db(), 'version', 'page')
        self.assertEqual(value['role'], 'unknown')
        self.assertEqual(found['observations'][0]['role'], 'unknown')
        self.assertEqual(found['observations'][0]['sha256'], 'a' * 64)
        return found

    def test_an_unknown_role_still_places_the_page_but_does_not_claim_boulder_precision(self):
        anchor = self.anchor()
        wrong = {'name': 'Town in the directions', 'longitude': -7.0, 'latitude': 40.0, 'uncertainty': 15000.0}
        found = sketch.conclude({}, [], wrong, None, WIDTH, HEIGHT, printed_anchor=anchor)
        self.assertEqual(found['level'], 'rough')
        self.assertGreaterEqual(found['uncertainty'], sketch.NOMINAL_SKETCH_METRES)
        self.assertLess(sketch._distance(sketch.locator(found)(.5, .5), ORIGIN), .001)
        self.assertIn('exact map anchor, scale and direction are unknown', found['method'])

    def test_even_a_fitted_namesake_cannot_replace_conflicting_printed_coordinates(self):
        features = [feature('Road', 'road', ROAD), feature('Building', 'point', BUILDING)]
        for item in features:
            for line in item['lines']:
                for point in line:
                    point[0] += .2
        found = sketch.conclude({}, features, None, None, WIDTH, HEIGHT, printed_anchor=self.anchor())
        self.assertEqual(found['level'], 'rough')
        self.assertLess(sketch._distance(sketch.locator(found)(.5, .5), ORIGIN), .001)

    def test_a_completed_rough_map_recovers_without_repeating_inference_or_revising_twice(self):
        original = sketch.rough_placement({'name': 'Wrong town', 'longitude': -7.0, 'latitude': 40.0,
                                           'uncertainty': 15000.0}, WIDTH, HEIGHT)
        row = {'page_id': 'page', 'width': WIDTH, 'height': HEIGHT, 'calibration': {'sketchFit': original}}
        writes = []
        class Result:
            def fetchall(self): return [row]
        class Db:
            def execute(self, sql, params):
                if sql.startswith('UPDATE'):
                    writes.append(params)
                    row['calibration'] = params[0].obj
                return Result()
        with patch.object(sketch, 'sibling_positions', return_value={}), patch.object(sketch, 'page_coordinate_anchor', return_value=self.anchor()):
            sketch.refit_from_siblings(Db(), {'id': 'version'})
            sketch.refit_from_siblings(Db(), {'id': 'version'})
        self.assertEqual(len(writes), 1)
        self.assertEqual(row['calibration']['beforePrintedCoordinates'], original)
        self.assertLess(sketch._distance(sketch.locator(row['calibration']['sketchFit'])(.5, .5), ORIGIN), .001)


class AlwaysSomewhere(unittest.TestCase):
    place = {'name': 'Test Town', 'longitude': ORIGIN[0], 'latitude': ORIGIN[1], 'uncertainty': 2500.0}
    fallback = {'name': 'Fallback', 'longitude': -7.0, 'latitude': 38.0, 'uncertainty': 9000.0}

    def conclude(self, features, locality=place):
        return sketch.conclude({'landmarks': []}, features, locality, self.fallback, WIDTH, HEIGHT)

    def test_only_a_locality_keeps_the_arrangement_and_states_its_uncertainty(self):
        found = self.conclude([])
        self.assertEqual((found['level'], found['uncertainty']), ('rough', 2500.0))
        left, right = sketch.locator(found)(.2, .5), sketch.locator(found)(.8, .5)
        self.assertLess(left[0], right[0])
        self.assertLess(abs(sketch.locator(found)(.5, .5)[1] - ORIGIN[1]), .001)

    def test_one_landmark_anchors_on_that_landmark(self):
        one = feature('Test Building', 'point', BUILDING)
        found = self.conclude([one])
        lon, lat = sketch.locator(found)(.7, .75)
        self.assertAlmostEqual(lon, one['lines'][0][0][0], places=6)
        self.assertAlmostEqual(lat, one['lines'][0][0][1], places=6)
        self.assertEqual(found['level'], 'rough')

    def test_no_locality_uses_the_fallback(self):
        self.assertEqual(self.conclude([], locality=None)['matched'], ['Fallback'])

    def test_nothing_is_ever_placed_in_a_default_country(self):
        with patch.object(sketch, 'locate_locality', return_value=None):
            self.assertIsNone(sketch.fallback_place({}, 'file.pdf', None))
        self.assertIsNone(sketch.conclude({'landmarks': []}, [], None, None, WIDTH, HEIGHT))
        located, reason = positions.fit({'unplacedReason': 'the_map_knows_none_of_the_places_given', 'isMap': True, 'controls': []}, WIDTH, HEIGHT)
        self.assertIsNone(located)
        self.assertEqual(reason, 'the_map_knows_none_of_the_places_given')

    def test_the_most_specific_place_the_map_knows_wins_anywhere_in_the_world(self):
        known = {'Far Country': {'name': 'Far Country', 'longitude': 120.0, 'latitude': -30.0, 'uncertainty': 900000.0}}
        with patch.object(sketch, 'locate_locality', side_effect=lambda text: known.get(text)):
            self.assertEqual(sketch.first_place(['Unknown Village', 'Far Country'])['longitude'], 120.0)

    def test_a_country_sized_place_widens_the_search_for_its_landmarks(self):
        place = {'name': 'Far Country', 'longitude': 120.0, 'latitude': -30.0, 'uncertainty': 900000.0}
        with patch.object(sketch, 'search', return_value=[]) as lookup:
            sketch.resolve({'name': 'Test Road', 'kind': 'road'}, place)
        west, _, east, _ = lookup.call_args.kwargs['around']
        self.assertGreater(east - west, 10)

    def test_other_parts_of_a_guide_place_a_source_that_names_nowhere_known(self):
        found = sketch.fallback_place({'a': [10.0, 40.0], 'b': [12.0, 42.0]}, 'file.pdf', None)
        self.assertEqual((found['longitude'], found['latitude']), (11.0, 41.0))

    def test_a_stored_fit_becomes_a_map_position_with_its_uncertainty(self):
        found = self.conclude([])
        located, reason = positions.fit({'sketchFit': found, 'isMap': False}, WIDTH, HEIGHT)
        self.assertIsNone(reason)
        self.assertEqual(located['uncertainty'], 2500.0)
        self.assertIn('Test Town', located['method'])
        value = positions.observation('', '', None, *located['locate'](.5, .5), located['uncertainty'], located['method'])
        self.assertEqual(value['positionalUncertainty']['horizontalMetres'], 2500.0)
        self.assertIn('approximate_position_from_sketch', value['normalization']['warnings'])


class WhatTheAgentMayDo(unittest.TestCase):
    def test_the_agent_cannot_return_coordinates(self):
        reading = {'isMap': True, 'places': ['Somewhere'], 'notes': '', 'landmarks': [
            {'name': 'A', 'kind': 'point', 'points': [{'x': .1, 'y': .1}], 'longitude': -8.0}]}
        with self.assertRaises(jsonschema.ValidationError):
            jsonschema.validate(reading, sketch.SCHEMA)
        reading['landmarks'][0]['points'] = [{'x': 41.0, 'y': -8.0}]
        del reading['landmarks'][0]['longitude']
        with self.assertRaises(jsonschema.ValidationError):
            jsonschema.validate(reading, sketch.SCHEMA)

    def test_the_prompt_forbids_stating_coordinates(self):
        self.assertIn('Never state coordinates', sketch.PROMPT)

    def test_the_agent_must_always_give_somewhere(self):
        with self.assertRaises(jsonschema.ValidationError):
            jsonschema.validate({'isMap': False, 'places': [], 'notes': '', 'landmarks': []}, sketch.SCHEMA)

    def test_no_source_specific_place_is_built_in(self):
        import inspect
        text = inspect.getsource(sketch)
        for word in ('Penha', 'Penoita', 'Guimar', 'Gigante', 'Tapada', 'Portugal'):
            self.assertNotIn(word, text)

    def test_a_sibling_part_can_anchor_a_named_sector(self):
        siblings = {'test sector': [-8.1, 40.0]}
        read = {'landmarks': [{'name': 'TEST Sector', 'kind': 'sector', 'points': [{'x': .5, 'y': .5}]}]}
        with patch.object(sketch, 'resolve', side_effect=AssertionError('no lookup is needed')):
            features = sketch._features(read, None, siblings)
        self.assertEqual(features[0]['lines'], [[[-8.1, 40.0]]])


class UnplacedSubjects(unittest.TestCase):
    def run_on(self, rows, known):
        class Result:
            def fetchall(self_inner): return rows
        class Db:
            def execute(self_inner, *a, **k): return Result()
        return positions.unplaced_subjects(Db(), 'v', known)

    def test_boulders_get_their_own_position_and_climbs_follow_them(self):
        rows = [{'key': 'area', 'kind': 'area', 'parent_key': None}, {'key': 'boulder', 'kind': 'boulder', 'parent_key': 'area'},
                {'key': 'climb', 'kind': 'problem', 'parent_key': 'boulder'}]
        found = {row['key']: parent for row, parent in self.run_on(rows, {'area': (-8.0, 40.0, 900.0)})}
        self.assertEqual(found, {'boulder': (-8.0, 40.0, 900.0)})

    def test_a_climb_with_no_parent_still_gets_a_position(self):
        rows = [{'key': 'climb', 'kind': 'problem', 'parent_key': None}]
        self.assertEqual([row['key'] for row, _ in self.run_on(rows, {})], ['climb'])


class OnePositionPerSubject(unittest.TestCase):
    def test_a_subject_drawn_twice_is_stored_once_at_the_middle(self):
        located = {'uncertainty': 100.0, 'method': 'test'}
        marks = [({'id': 'b', 'subject_key': 'boulder'}, 1.0, 2.0, located, {'page_id': 'p', 'work_id': 'w'}),
                 ({'id': 'a', 'subject_key': 'boulder'}, 3.0, 4.0, located, {'page_id': 'p', 'work_id': 'w'})]
        stored = []
        class Result:
            def fetchone(self): return None
            def fetchall(self): return []
        class Db:
            def execute(self, *a, **k): return Result()
        with patch.object(positions, 'located_sectors', return_value=[]), patch.object(positions, 'located_markers', return_value=marks), \
             patch.object(positions, '_approved', return_value=True), patch.object(positions, 'open_placement_work', return_value=True), \
             patch.object(positions, '_store', side_effect=lambda db, version, key, value, *rest: stored.append((key, value['normalized']['geometry']['coordinates']))):
            positions.derive(Db(), {'id': 'v', 'source_id': 's'})
        self.assertEqual(stored, [('boulder', [2.0, 3.0])])

    def test_a_mark_the_sketch_cannot_vouch_for_is_not_stored(self):
        # A sketch hanging on nothing closer than a town says nothing about where a boulder is: no point is delivered
        # for it. Nor for one hanging on a village: a pin more than PLACEABLE_METRES off reads as a position
        # (user 2026-11-10, Boulder S at ±3 km), so only the sector gets its whereabouts.
        town = {'uncertainty': positions.WHEREABOUTS_METRES + 1, 'method': 'test', 'level': 'rough'}
        village = {'uncertainty': positions.PLACEABLE_METRES + 1, 'method': 'test', 'level': 'rough'}
        fine = {'uncertainty': positions.PLACEABLE_METRES, 'method': 'test'}
        marks = [({'id': 'a', 'subject_key': 'far'}, 1.0, 2.0, town, {'page_id': 'p', 'work_id': 'w'}),
                 ({'id': 'c', 'subject_key': 'rough'}, 5.0, 6.0, village, {'page_id': 'p', 'work_id': 'w'}),
                 ({'id': 'b', 'subject_key': 'near'}, 3.0, 4.0, fine, {'page_id': 'p', 'work_id': 'w'})]
        stored = []
        class Result:
            def fetchone(self): return None
            def fetchall(self): return []
        class Db:
            def execute(self, *a, **k): return Result()
        with patch.object(positions, 'located_sectors', return_value=[]), patch.object(positions, 'located_markers', return_value=marks), \
             patch.object(positions, '_approved', return_value=True), patch.object(positions, 'open_placement_work', return_value=True), \
             patch.object(positions, '_sector_of', return_value=None), \
             patch.object(positions, '_store', side_effect=lambda db, version, key, value, *rest: stored.append((key, value['normalized']['geometry']['coordinates'], value['positionalUncertainty']['horizontalMetres']))):
            positions.derive(Db(), {'id': 'v', 'source_id': 's'})
        self.assertEqual(sorted(stored), [('near', [3.0, 4.0], positions.PLACEABLE_METRES)])

    def test_a_sector_the_sketch_cannot_place_gets_its_whereabouts_instead(self):
        # Anchored on a village: too rough for a boulder point, but it says which place the sector is in.
        rough = {'uncertainty': 1800.0, 'method': 'the place named Vila', 'level': 'rough', 'anchorPage': {'x': .5, 'y': .5},
                 'locate': lambda x, y: (-8.0 + (x - .5) * .01, 40.0 + (.5 - y) * .01)}
        marks = [({'id': 'a', 'subject_key': 'rock-1'}, -8.004, 40.003, rough, {'page_id': 'p', 'work_id': 'w'}),
                 ({'id': 'b', 'subject_key': 'rock-2'}, -7.996, 40.001, rough, {'page_id': 'p', 'work_id': 'w'})]
        stored = []
        class Result:
            def fetchone(self): return None
            def fetchall(self): return []
        class Db:
            def execute(self, *a, **k): return Result()
        with patch.object(positions, 'located_sectors', return_value=[]), patch.object(positions, 'located_markers', return_value=marks), \
             patch.object(positions, '_approved', return_value=True), patch.object(positions, 'open_placement_work', return_value=True), \
             patch.object(positions, '_sector_of', return_value='the-sector'), patch.object(positions, '_placed_descendant', return_value=False), \
             patch.object(positions, '_store', side_effect=lambda db, version, key, value, *rest: stored.append((key, value))):
            positions.derive(Db(), {'id': 'v', 'source_id': 's'})
        # The boulders get no point, and the sector gets its whereabouts: the anchor, and how far off it may be.
        self.assertEqual([key for key, _ in stored], ['the-sector'])
        value = dict(stored)['the-sector']
        self.assertEqual(value['role'], 'area_reference')
        self.assertIn(positions.WHEREABOUTS, value['normalization']['warnings'])
        self.assertEqual(value['normalized']['geometry']['coordinates'], [-8.0, 40.0])  # the sketch's anchor, not a boulder
        self.assertEqual(value['positionalUncertainty']['horizontalMetres'], 1800.0)
        # Once a boulder of the sector is placed properly, no whereabouts are made, and the rough ones still get no point.
        stored.clear()
        with patch.object(positions, 'located_sectors', return_value=[]), patch.object(positions, 'located_markers', return_value=marks), \
             patch.object(positions, '_approved', return_value=True), patch.object(positions, 'open_placement_work', return_value=True), \
             patch.object(positions, '_sector_of', return_value='the-sector'), patch.object(positions, '_placed_descendant', return_value=True), \
             patch.object(positions, '_store', side_effect=lambda db, version, key, value, *rest: stored.append((key, value))):
            positions.derive(Db(), {'id': 'v', 'source_id': 's'})
        self.assertEqual([key for key, _ in stored], [])
        stored.clear()
        # And an anchor rougher than the whereabouts bound says nothing worth drawing.
        town = {**rough, 'uncertainty': 24819.0}
        far = [({'id': 'a', 'subject_key': 'rock-1'}, -8.0, 40.0, town, {'page_id': 'p', 'work_id': 'w'})]
        with patch.object(positions, 'located_sectors', return_value=[]), patch.object(positions, 'located_markers', return_value=far), \
             patch.object(positions, '_approved', return_value=True), patch.object(positions, 'open_placement_work', return_value=True), \
             patch.object(positions, '_sector_of', return_value='the-sector'), patch.object(positions, '_placed_descendant', return_value=False), \
             patch.object(positions, '_store', side_effect=lambda db, version, key, value, *rest: stored.append((key, value))):
            positions.derive(Db(), {'id': 'v', 'source_id': 's'})
        self.assertEqual(stored, [])

    def test_the_guides_own_area_name_anchors_tighter_than_the_town_a_page_names(self):
        covilha = {'name': 'Covilhã', 'longitude': -7.5, 'latitude': 40.28, 'uncertainty': 24819.0}
        urso = {'name': 'Pedra do Urso', 'longitude': -7.58, 'latitude': 40.31, 'uncertainty': 1000.0}
        with patch.object(sketch, 'first_place', side_effect=lambda texts: urso if 'Pedra do Urso' in texts else covilha):
            self.assertEqual(sketch.tightest_place(['Covilhã'], 'Pedra do Urso', 'pdurso-sng-tiled.pdf'), urso)
            self.assertEqual(sketch.tightest_place(['Covilhã'], None, 'x.pdf'), covilha)

    def test_reanchoring_hangs_a_town_anchored_page_on_the_guides_narrower_area(self):
        from psycopg.types.json import Jsonb
        from rockingest_engine import place_positions as positions
        old = {'uncertainty': 24819.0, 'level': 'rough', 'method': 'Covilhã', 'transform': {}, 'anchorPage': {'x': .5, 'y': .5}, 'scaleError': .5, 'residual': 0, 'matched': []}
        writes = []
        class Result:
            def __init__(self, row): self.row = row
            def fetchone(self): return self.row
            def fetchall(self): return []
        class Db:
            def execute(self, query, params=None):
                if 'FROM source_map_calibrations c JOIN pages p' in query: return Result({'calibration': {'isMap': True, 'controls': [], 'sketchFit': old, 'north': None}, 'width': 800, 'height': 1200})
                if query.startswith('UPDATE source_map_calibrations'): writes.append(params); return Result(None)
                return Result(None)
        anchor = {'name': 'Pedra do Urso', 'longitude': -7.58, 'latitude': 40.31, 'uncertainty': 1000.0}
        with patch.object(sketch, 'page_prints', return_value={'scaleBar': None, 'scaleBarMetres': None, 'north': None}):
            receipt = sketch.reanchor_commit(Db(), {'id': 'u', 'input': {'pageIds': ['p1'], 'areaName': 'Pedra do Urso', 'displayName': 'pdurso.pdf'}}, {'anchor': anchor})
        self.assertEqual(receipt['pagesMoved'], 1)
        calibration = writes[0][0].obj
        self.assertEqual(calibration['sketchFit']['level'], 'rough')
        self.assertEqual(calibration['sketchFit']['uncertainty'], 1000.0)
        self.assertEqual(calibration['localityPlace'], anchor)
        self.assertEqual(calibration['beforeReanchor'], old)
        self.assertLessEqual(calibration['sketchFit']['uncertainty'], positions.WHEREABOUTS_METRES)
        # An anchor no narrower than the whereabouts bound moves nothing.
        writes.clear()
        receipt = sketch.reanchor_commit(Db(), {'id': 'u', 'input': {'pageIds': ['p1'], 'areaName': 'x', 'displayName': 'y'}}, {'anchor': {**anchor, 'uncertainty': 9000.0}})
        self.assertEqual((receipt['pagesMoved'], writes), (0, []))

    def test_a_sector_marked_on_two_pages_uses_the_more_exact_page_and_keeps_it(self):
        rough, exact = {'uncertainty': 1000.0, 'method': 'rough'}, {'uncertainty': 80.0, 'method': 'exact'}
        marks = [({'id': 'a', 'subject_key': 'sector'}, 1.0, 1.0, rough, {'page_id': 'p1', 'work_id': 'w'}),
                 ({'id': 'b', 'subject_key': 'sector'}, 5.0, 5.0, exact, {'page_id': 'p2', 'work_id': 'w'})]
        first = list(positions.best_marks(marks))
        self.assertEqual(first[0][2:5], (5.0, 5.0, exact))
        self.assertEqual(first, list(positions.best_marks(reversed(marks))))

    def test_placing_twice_writes_nothing_new(self):
        stored = {}
        class Result:
            def __init__(self, rows=()): self.rows = list(rows)
            def fetchone(self): return self.rows[0] if self.rows else None
            def fetchall(self): return self.rows
        class Db:
            def execute(self, sql, *a):
                return Result([{'key': 'child'}] if 'parent_key=%s' in sql and 'boulder' in sql else [])
        located = {'uncertainty': 80.0, 'method': 'exact'}
        marks = [({'id': 'a', 'subject_key': 'sector'}, 1.0, 1.0, located, {'page_id': 'p1', 'work_id': 'w'}),
                 ({'id': 'b', 'subject_key': 'sector'}, 5.0, 5.0, located, {'page_id': 'p2', 'work_id': 'w'})]
        def store(db, version, key, value, *rest):
            stored.setdefault(key, []).append(value['normalized']['geometry']['coordinates'])
        with patch.object(positions, 'located_sectors', side_effect=lambda *_: list(marks)), patch.object(positions, 'located_markers', return_value=[]), \
             patch.object(positions, '_approved', return_value=True), patch.object(positions, 'open_placement_work', return_value=True), \
             patch.object(positions, '_store', side_effect=store):
            positions.derive(Db(), {'id': 'v', 'source_id': 's'})
            positions.derive(Db(), {'id': 'v', 'source_id': 's'})
        self.assertNotIn('child', stored)
        self.assertEqual(len(stored['sector']), 2)
        self.assertEqual(stored['sector'][0], stored['sector'][1])


class SharedNamesAndRoughPlaces(unittest.TestCase):
    def row(self, name, longitude, latitude):
        return {'subject_name': name, 'geometry': {'coordinates': [longitude, latitude]}, 'own': False}

    def test_a_name_used_for_places_far_apart_locates_nothing(self):
        rows = [self.row('Rock Field', -9.0, 38.0), self.row('Rock Field', -9.1, 38.0), self.row('Only One', -9.2, 38.0), self.row('Only One', -9.2001, 38.0)]
        self.assertEqual(sketch.shared_names(rows), {'rock field'})
        self.assertIsNone(sketch.guide_anchor(rows, ['Rock Field']))
        self.assertEqual(sketch.guide_anchor(rows, ['Rock Field', 'Only One'])['name'], 'Only One')

    def test_a_rough_boulder_is_not_moved_to_other_boulders(self):
        moved = positions.rough_among_exact([('a', -9.0, 38.0, 10.0), ('b', -9.0002, 38.0, 10.0), ('far', -9.3, 38.0, 3000.0), ('fair', -9.01, 38.0, 500.0)])
        self.assertEqual(moved, {})
        self.assertEqual(moved, positions.rough_among_exact([('a', -9.0, 38.0, 10.0), ('b', -9.0002, 38.0, 10.0), ('far', -9.3, 38.0, 3000.0)]))

    def test_with_nothing_exact_rough_boulders_stay(self):
        self.assertEqual(positions.rough_among_exact([('a', -9.0, 38.0, 3000.0), ('b', -9.3, 38.0, 1000.0)]), {})


class OnePositionPerPass(unittest.TestCase):
    def test_a_subject_placed_two_ways_is_stored_once(self):
        stored = []
        class Result:
            def __init__(self, rows=()): self.rows = list(rows)
            def fetchone(self): return self.rows[0] if self.rows else None
            def fetchall(self): return self.rows
        class Db:
            def execute(self, sql, *a):
                return Result([{'key': 'child'}] if 'parent_key=%s' in sql and 'boulder' in sql else [])
        located = {'uncertainty': 80.0, 'method': 'exact'}
        row = {'page_id': 'p1', 'work_id': 'w'}
        sector = [({'id': 'a', 'subject_key': 'sector'}, 1.0, 1.0, located, row)]
        marker = [({'id': 'b', 'subject_key': 'child'}, 5.0, 5.0, located, row)]
        with patch.object(positions, 'located_sectors', side_effect=lambda *_: list(sector)), patch.object(positions, 'located_markers', side_effect=lambda *_: list(marker)), \
             patch.object(positions, '_approved', return_value=True), patch.object(positions, 'open_placement_work', return_value=True), \
             patch.object(positions, '_store', side_effect=lambda db, version, key, value, *rest: stored.append((key, value['normalized']['geometry']['coordinates']))):
            positions.derive(Db(), {'id': 'v', 'source_id': 's'})
        self.assertEqual([item for item in stored if item[0] == 'child'], [('child', [5.0, 5.0])])


class FilledPositionsStayPut(unittest.TestCase):
    def fill(self, anchor, existing):
        stored = []
        class Result:
            def __init__(self, row): self.row = row
            def fetchone(self): return self.row
        class Db:
            def execute(self, sql, *a):
                return Result(existing if 'NOT superseded AND NOT removed\'\'\'' in sql or sql.lstrip().startswith('SELECT value') else {'unit_id': 'u', 'page_id': 'p', 'citation': {}, 'evidence_sha256': 'e', 'subject_name': 'x'})
        with patch.object(positions, 'known_positions', return_value={}), patch.object(positions, 'unplaced_subjects', return_value=[({'key': 'k', 'kind': 'place', 'parent_key': None}, None)]), \
             patch.object(positions, 'source_anchor', return_value=(*anchor, 2000.0, 'the source')), patch.object(positions, 'stable_id', return_value='id'), \
             patch.object(positions, '_store', side_effect=lambda *a, **k: stored.append(a[3]) or 'id'):
            positions.fill_unplaced(Db(), {'id': 'v', 'source_id': 's'}, {})
        return stored

    def test_noise_in_the_anchor_writes_nothing(self):
        existing = {'value': {'normalized': {'geometry': {'coordinates': [-8.5, 40.0]}}}}
        self.assertEqual(self.fill((-8.5001, 40.0001), existing), [])

    def test_an_anchor_cannot_establish_an_unknown_subject_position(self):
        existing = {'value': {'normalized': {'geometry': {'coordinates': [-8.5, 40.0]}}}}
        self.assertEqual(self.fill((-8.3, 40.2), existing), [])

    def test_an_unknown_position_is_not_filled_in(self):
        self.assertEqual(self.fill((-8.5, 40.0), None), [])


class TooRoughToPin(unittest.TestCase):
    """A position stated before the rule changed is withdrawn as unplaced, with the way to place it (2026-11-10)."""

    def test_a_point_rougher_than_placeable_is_withdrawn_and_a_whereabouts_hint_is_kept(self):
        class Db:
            def execute(self, *a, **k):
                class R:
                    def fetchone(self): return None
                return R()
        rough = {'positionalUncertainty': {'horizontalMetres': 3001.8}, 'normalization': {'warnings': ['approximate_position_from_sketch']}}
        self.assertEqual(positions.withdrawal_note(Db(), 'boulder-s', 'boulder', rough), positions.TOO_ROUGH)
        self.assertIn('placed in Rockdev with a stated precision', positions.TOO_ROUGH)
        fine = {'positionalUncertainty': {'horizontalMetres': positions.PLACEABLE_METRES}, 'normalization': {'warnings': []}}
        self.assertIsNone(positions.withdrawal_note(Db(), 'b', 'boulder', fine))
        hint = {'positionalUncertainty': {'horizontalMetres': 3001.8}, 'normalization': {'warnings': [positions.WHEREABOUTS]}}
        self.assertIsNone(positions.withdrawal_note(Db(), 'sector', 'sector', hint))
