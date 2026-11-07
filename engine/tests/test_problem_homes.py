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
