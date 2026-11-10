"""A problem filed under a sector is read again from its page: which boulder is it on?"""
import unittest

from rockingest_engine import problem_homes


class HomesTests(unittest.TestCase):
    context = {'pageId': 'p', 'problems': {'P1': {'key': 'climb-1', 'name': 'Mineiro', 'label': '1', 'filedUnder': 'sector'},
                                            'P2': {'key': 'climb-2', 'name': 'Revolver', 'label': '2', 'filedUnder': 'sector'}},
               'boulders': {'B1': {'key': 'rock-a', 'name': 'Boulder A', 'label': 'A'}, 'B2': {'key': 'rock-b', 'name': 'Boulder B', 'label': 'B'}}}

    def test_only_answers_naming_a_shown_problem_and_boulder_with_evidence_count(self):
        reading = {'homes': [{'problem': 'P1', 'boulder': 'B2', 'evidence': 'Heading "Boulder B" over problems 1-4'},
                             {'problem': 'P2', 'boulder': None, 'evidence': ''},
                             {'problem': 'P9', 'boulder': 'B1', 'evidence': 'made up'},
                             {'problem': 'P2', 'boulder': 'B7', 'evidence': 'a boulder this page does not show'}]}
        self.assertEqual(problem_homes.homes(self.context, reading), {'climb-1': ('rock-b', 'Heading "Boulder B" over problems 1-4')})

    def test_an_answer_without_printed_evidence_places_nothing(self):
        reading = {'homes': [{'problem': 'P1', 'boulder': 'B1', 'evidence': '   '}]}
        self.assertEqual(problem_homes.homes(self.context, reading), {})

    def test_the_prompt_shows_references_not_keys(self):
        shown = problem_homes._shown(self.context)
        self.assertEqual(set(shown['problems']), {'P1', 'P2'})
        self.assertNotIn('climb-1', str(shown))
        self.assertEqual(shown['boulders']['B1'], {'name': 'Boulder A', 'label': 'A'})


class PrintedLinkTests(unittest.TestCase):
    """Problems placed by a printed mark on a sketch map or topo, checked against the boxes the engine read."""
    # A sketch-map page like Penoita p.33: unnamed boulder markers, problem numbers printed on or beside them, and two
    # topos that each number their problems from 1, so "Problem 9" appears twice.
    context = {'pageId': 'p', 'problems': {
        'P1': {'key': 'climb-9a', 'name': 'Problem 9', 'label': '9', 'filedUnder': 'sector', 'region': [0.30, 0.30, 0.02, 0.01], 'kind': 'text'},
        'P2': {'key': 'climb-9b', 'name': 'Problem 9', 'label': '9', 'filedUnder': 'sector', 'region': [0.80, 0.70, 0.02, 0.01], 'kind': 'text'},
        'P3': {'key': 'climb-13', 'name': 'Problem 13', 'label': '13', 'filedUnder': 'sector', 'region': [0.82, 0.48, 0.01, 0.02], 'kind': 'text'},
        # As read on Penoita p.33: printed 0.03 of the page above the marker, beside it rather than on it.
        'P4': {'key': 'climb-13x', 'name': 'Problem 13', 'label': '13', 'filedUnder': 'sector', 'region': [0.82, 0.45, 0.01, 0.02], 'kind': 'text'}},
        'boulders': {
        'B1': {'key': 'rock-1', 'name': 'Unnamed boulder', 'label': None, 'region': [0.31, 0.29, 0.05, 0.03], 'kind': 'marker'},
        'B2': {'key': 'rock-2', 'name': 'Unnamed boulder', 'label': None, 'region': [0.78, 0.50, 0.04, 0.04], 'kind': 'marker'},
        'B3': {'key': 'rock-3', 'name': 'Unnamed boulder', 'label': None, 'region': [0.75, 0.66, 0.10, 0.08], 'kind': 'topo'}}}

    def test_references_carry_their_kind_and_box_but_not_keys(self):
        shown = problem_homes._shown(self.context)
        self.assertEqual(shown['boulders']['B2'], {'name': 'Unnamed boulder', 'label': None, 'shown as': 'marker', 'box': 'x 0.78-0.82, y 0.50-0.54'})
        self.assertEqual(shown['problems']['P1']['box'], 'x 0.30-0.32, y 0.30-0.31')
        self.assertNotIn('rock-', str(shown))
        self.assertIn('DASHED CYAN', problem_homes.PROMPT)

    def test_a_number_printed_on_a_marker_places_the_problem(self):
        reading = {'homes': [{'problem': 'P1', 'boulder': 'B1', 'evidence': '9 is printed on the outline of the boulder in box B1'}]}
        found, rejected = problem_homes.checked_homes(self.context, reading)
        self.assertEqual(found, {'climb-9a': ('rock-1', '9 is printed on the outline of the boulder in box B1')})
        self.assertEqual(rejected, [])

    def test_a_mark_touching_a_marker_within_the_gap_counts(self):
        reading = {'homes': [{'problem': 'P3', 'boulder': 'B2', 'evidence': '13 printed touching the boulder outline in B2'}]}
        self.assertEqual(problem_homes.homes(self.context, reading), {'climb-13': ('rock-2', '13 printed touching the boulder outline in B2')})

    def test_a_number_printed_beside_a_marker_but_not_touching_it_is_rejected(self):
        reading = {'homes': [{'problem': 'P4', 'boulder': 'B2', 'evidence': '13 printed by the boulder marker in B2'}]}
        found, rejected = problem_homes.checked_homes(self.context, reading)
        self.assertEqual(found, {})
        self.assertEqual([r['reason'] for r in rejected], ['contradiction'])

    def test_nearness_without_a_printed_link_is_rejected(self):
        reading = {'homes': [{'problem': 'P3', 'boulder': 'B2', 'evidence': 'the closest boulder to number 13'}]}
        found, rejected = problem_homes.checked_homes(self.context, reading)
        self.assertEqual(found, {})
        self.assertEqual([r['reason'] for r in rejected], ['near_only'])

    def test_an_answer_the_boxes_contradict_is_rejected_whatever_it_says(self):
        # The second "Problem 9" sits on the topo B3 at the far side of the page: B1 cannot hold it.
        reading = {'homes': [{'problem': 'P2', 'boulder': 'B1', 'evidence': '9 printed on the outline of B1'}]}
        found, rejected = problem_homes.checked_homes(self.context, reading)
        self.assertEqual(found, {})
        self.assertEqual(rejected[0]['reason'], 'contradiction')
        self.assertEqual(rejected[0]['problemRegion'], [0.80, 0.70, 0.02, 0.01])

    def test_repeated_numbers_stay_unplaced_unless_the_printed_mark_disambiguates(self):
        reading = {'homes': [{'problem': 'P1', 'boulder': None, 'evidence': 'two topos number a problem 9'},
                             {'problem': 'P2', 'boulder': 'B3', 'evidence': 'line 9 drawn on the topo photo in box B3'}]}
        found, rejected = problem_homes.checked_homes(self.context, reading)
        self.assertEqual(found, {'climb-9b': ('rock-3', 'line 9 drawn on the topo photo in box B3')})
        self.assertEqual(rejected, [])

    def test_printed_beside_is_still_only_nearness(self):
        # "printed" names the mark, not a link: next to a marker is not on it, even when the boxes touch.
        reading = {'homes': [{'problem': 'P3', 'boulder': 'B2', 'evidence': '13 printed next to the boulder in B2'}]}
        found, rejected = problem_homes.checked_homes(self.context, reading)
        self.assertEqual(found, {})
        self.assertEqual([r['reason'] for r in rejected], ['near_only'])

    def test_a_problem_without_a_box_needs_stated_contact_with_a_boxed_boulder(self):
        context = {'pageId': 'p', 'problems': {'P1': {'key': 'climb-x', 'name': 'Problem 4', 'label': '4', 'filedUnder': 'sector'}},
                   'boulders': {'B1': {'key': 'rock-1', 'name': 'Unnamed boulder', 'label': None, 'region': [0.3, 0.3, 0.05, 0.03], 'kind': 'marker'}}}
        heading = {'homes': [{'problem': 'P1', 'boulder': 'B1', 'evidence': 'listed under the sector heading'}]}
        self.assertEqual([r['reason'] for r in problem_homes.checked_homes(context, heading)[1]], ['unlocated'])
        contact = {'homes': [{'problem': 'P1', 'boulder': 'B1', 'evidence': '4 is printed on the outline of the boulder in B1'}]}
        self.assertEqual(problem_homes.homes(context, contact), {'climb-x': ('rock-1', '4 is printed on the outline of the boulder in B1')})

    def test_within_a_distance_of_a_boulder_is_proximity_not_contact(self):
        context = {'pageId': 'p', 'problems': {'P1': {'key': 'climb-x', 'name': 'Problem 4', 'label': '4', 'filedUnder': 'sector'}},
                   'boulders': {'B1': {'key': 'rock-1', 'name': 'Unnamed boulder', 'label': None, 'region': [0.3, 0.3, 0.05, 0.03], 'kind': 'marker'}}}
        near = {'homes': [{'problem': 'P1', 'boulder': 'B1', 'evidence': '4 is printed within 2 mm of the boulder in B1'}]}
        self.assertEqual([r['reason'] for r in problem_homes.checked_homes(context, near)[1]], ['near_only'])
        inside = {'homes': [{'problem': 'P1', 'boulder': 'B1', 'evidence': '4 is printed within the outline in B1'}]}
        self.assertEqual(problem_homes.homes(context, inside), {'climb-x': ('rock-1', '4 is printed within the outline in B1')})

    def test_a_boulder_shown_twice_on_the_page_is_checked_against_every_box(self):
        context = {'pageId': 'p', 'problems': {'P1': {'key': 'climb-y', 'name': 'Problem 2', 'label': '2', 'filedUnder': 'sector', 'region': [0.70, 0.70, 0.02, 0.01], 'kind': 'text'}},
                   'boulders': {'B1': {'key': 'rock-1', 'name': 'Unnamed boulder', 'label': None, 'region': [0.10, 0.10, 0.05, 0.03], 'kind': 'marker',
                                       'regions': [[0.10, 0.10, 0.05, 0.03], [0.65, 0.65, 0.10, 0.08]]}}}
        reading = {'homes': [{'problem': 'P1', 'boulder': 'B1', 'evidence': 'line 2 drawn on the topo photo of B1'}]}
        self.assertEqual(problem_homes.homes(context, reading), {'climb-y': ('rock-1', 'line 2 drawn on the topo photo of B1')})

    def test_regionless_references_keep_the_printed_heading_rule(self):
        context = HomesTests.context
        reading = {'homes': [{'problem': 'P1', 'boulder': 'B2', 'evidence': 'Heading "Boulder B" over problems 1-4'}]}
        self.assertEqual(problem_homes.checked_homes(context, reading), ({'climb-1': ('rock-b', 'Heading "Boulder B" over problems 1-4')}, []))


class LabelledPageTests(unittest.TestCase):
    def test_reference_boxes_are_drawn_dashed_cyan_and_cached_per_version(self):
        import io
        import os
        import tempfile
        from unittest import mock
        from PIL import Image
        from rockingest_engine import blobs, place_positions
        with tempfile.TemporaryDirectory() as root, mock.patch.dict(os.environ, {'ENGINE_EVIDENCE_DIR': root}):
            page = io.BytesIO();Image.new('RGB', (200, 200), 'white').save(page, 'PNG');blob = blobs.put(page.getvalue())
            refs = {'B1': [0.25, 0.25, 0.5, 0.5]}
            drawn = place_positions.labelled(blob, refs, 'problem-homes-v2')
            with Image.open(blobs.path(drawn)) as image:
                pixels = image.convert('RGB').load()
                edge = [pixels[x, 49] for x in range(48, 152)]
            self.assertIn(place_positions.REFERENCE_COLOUR, edge)
            self.assertIn((255, 255, 255), edge, 'the box outline is dashed')
            self.assertEqual(place_positions.labelled(blob, refs, 'problem-homes-v2'), drawn)
            self.assertNotEqual(place_positions.labelled(blob, {'B1': [0.1, 0.1, 0.2, 0.2]}, 'problem-homes-v2'), drawn)
            self.assertEqual(place_positions.labelled(blob, {}, 'problem-homes-v2'), place_positions.gridded(blob))


class MapPageHomes(unittest.TestCase):
    """A sector's sketch map points each numbered problem at its boulder (Penoita Kings of Fighter, p30/p31)."""

    def context(self):
        return {'pageId': 'p30', 'mode': 'map',
                'problems': {'P1': {'key': 'prob-5', 'name': 'Desc. CS', 'label': '5', 'filedUnder': 'sector'}},
                'boulders': {'B1': {'key': 'b-low', 'name': 'Unnamed boulder', 'label': '', 'read': 'Setas 4 e 5 dirigidas a este bloco',
                                    'region': [.6, .7, .05, .05], 'kind': 'marker', 'regions': [[.6, .7, .05, .05]]}}}

    def test_a_numbered_arrow_pointing_at_a_boulder_places_the_problem(self):
        found, rejected = problem_homes.checked_homes(self.context(), {'homes': [
            {'problem': 'P1', 'boulder': 'B1', 'evidence': 'the arrow numbered 5 points at B1'}]})
        self.assertEqual((found, rejected), ({'prob-5': ('b-low', 'the arrow numbered 5 points at B1')}, []))

    def test_nearness_on_a_map_is_still_not_a_printed_link(self):
        found, rejected = problem_homes.checked_homes(self.context(), {'homes': [
            {'problem': 'P1', 'boulder': 'B1', 'evidence': '5 is printed near B1'}]})
        self.assertEqual(found, {})
        self.assertEqual(rejected[0]['reason'], 'near_only')

    def test_the_map_reading_shows_what_the_marker_said(self):
        shown = problem_homes._shown(self.context())
        self.assertIn('Setas 4 e 5', shown['boulders']['B1']['our earlier reading of its marker'])
        self.assertNotIn('box', shown['problems']['P1'])

    def test_the_answer_must_quote_the_problems_own_label(self):
        ctx = self.context(); ctx['problems']['P1']['label'] = '12'
        for evidence, ok in [('the arrow numbered 12 points at B1', True), ('the arrow numbered 2 points at B1', False),
                             ('arrows 10-12 point at B1', False), ('arrow 112 points at B1', False)]:
            found, rejected = problem_homes.checked_homes(ctx, {'homes': [{'problem': 'P1', 'boulder': 'B1', 'evidence': evidence}]})
            self.assertEqual(bool(found), ok, evidence)
            if not ok:
                self.assertEqual(rejected[0]['reason'], 'label_not_cited')


class ZoomAgreement(unittest.TestCase):
    """A map-page answer is applied only when the page reading and the zoomed reading name the same boulder."""

    def test_the_crop_covers_the_boulders_and_maps_boxes_into_it(self):
        context = {'boulders': {'B1': {'region': [.6, .5, .05, .05]}, 'B2': {'region': [.8, .7, .05, .05]}}}
        crop = problem_homes.zoom_crop(context)
        self.assertEqual(crop, [0.56, 0.46, 0.33, 0.33])
        x, y, w, h = problem_homes.in_crop([.6, .5, .05, .05], crop)
        self.assertAlmostEqual(x, .04 / .33, places=3); self.assertAlmostEqual(w, .05 / .33, places=3)

    def test_a_crop_too_large_to_look_twice_as_close_is_tiled(self):
        small = {'boulders': {'B1': {'region': [.6, .5, .05, .05]}, 'B2': {'region': [.7, .6, .05, .05]}}}
        (tile, scale), = problem_homes.zoom_tiles(small, 1224, 1584)
        self.assertGreaterEqual(scale, problem_homes.ZOOM_MINIMUM_SCALE)
        wide = {'boulders': {'B1': {'region': [.05, .1, .05, .05]}, 'B2': {'region': [.9, .85, .05, .05]}}}
        tiles = problem_homes.zoom_tiles(wide, 1224, 1584)
        self.assertGreater(len(tiles), 1)
        self.assertTrue(all(scale >= problem_homes.ZOOM_MINIMUM_SCALE for _, scale in tiles))
        x0 = min(t[0] for t, _ in tiles); x1 = max(t[0] + t[2] for t, _ in tiles)
        self.assertLessEqual(x0, .01 + .04); self.assertGreaterEqual(x1, .95)
