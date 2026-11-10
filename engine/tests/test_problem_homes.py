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


class CrossPageTests(unittest.TestCase):
    """A numbered table facing a sketch map (Penoita pp.24-25): the problem's own label on the map page places it."""
    context = {'pageId': 'list', 'mapPageId': 'map', 'container': 'sector-bosque', 'problems': {
        'P1': {'key': 'climb-24', 'name': 'Abre as portas meu amor', 'label': '24', 'filedUnder': 'sector'},
        'P2': {'key': 'climb-2', 'name': 'Tá a chamar', 'label': '2', 'filedUnder': 'sector'}},
        'boulders': {'B1': {'key': 'rock-long', 'name': 'Unnamed boulder', 'label': '', 'region': [0.19, 0.61, 0.10, 0.04], 'kind': 'marker',
                            'regions': [[0.19, 0.61, 0.10, 0.04]]},
                     'B2': {'key': 'rock-tall', 'name': 'Unnamed boulder', 'label': '', 'region': [0.25, 0.36, 0.04, 0.08], 'kind': 'marker',
                            'regions': [[0.25, 0.36, 0.04, 0.08]]}}}

    def check(self, *answers):
        return problem_homes.checked_homes(self.context, {'homes': [dict(zip(('problem', 'boulder', 'evidence'), a)) for a in answers]})

    def test_the_labels_own_arrow_pointing_at_a_boulder_places_it(self):
        found, rejected = self.check(('P1', 'B1', '24: the arrow labelled 24 points at the boulder in box B1'))
        self.assertEqual(found, {'climb-24': ('rock-long', '24: the arrow labelled 24 points at the boulder in box B1')})
        self.assertEqual(rejected, [])

    def test_a_label_printed_on_the_outline_places_it(self):
        found, _ = self.check(('P2', 'B2', '2 printed on the outline of the boulder in box B2'))
        self.assertEqual(set(found), {'climb-2'})

    def test_an_answer_that_does_not_quote_the_problems_own_label_is_rejected(self):
        # "12" contains "2" but is another problem's number; "1-4" is a range, not the label.
        found, rejected = self.check(('P2', 'B1', 'the arrow labelled 12 points at the boulder in box B1'),
                                     ('P1', 'B2', 'numbers 1-4 printed on the outline of B2'))
        self.assertEqual(found, {})
        self.assertEqual([r['reason'] for r in rejected], ['label_not_cited', 'label_not_cited'])

    def test_a_label_found_near_a_boulder_is_only_nearness(self):
        found, rejected = self.check(('P1', 'B1', '24 is printed next to the boulder in box B1'))
        self.assertEqual(found, {})
        self.assertEqual(rejected[0]['reason'], 'near_only')

    def test_a_cited_label_without_a_printed_link_is_unlocated(self):
        found, rejected = self.check(('P1', 'B1', '24 appears on the map above B1'))
        self.assertEqual([r['reason'] for r in rejected], ['unlocated'])

    def test_points_only_links_on_a_map_page_reading(self):
        # On the problem's own page, a pointing arrow with no box check is not enough: contact is still required there.
        same = {k: v for k, v in self.context.items() if k != 'mapPageId'}
        found, rejected = problem_homes.checked_homes(same, {'homes': [{'problem': 'P1', 'boulder': 'B1', 'evidence': 'the arrow labelled 24 points at B1'}]})
        self.assertEqual(found, {})
        self.assertEqual(rejected[0]['reason'], 'unlocated')
