"""Verified rough whereabouts retain their qualifications through automatic publication."""
import unittest

from test_auto_publish import WhatReachesTheCatalogue as Fixture


WHERE = {'type': 'source_alternatives', 'value': 'The rock with problem 11 at the coastal beach',
         'alternatives': [], 'explanation': 'The guide establishes the beach, but not the exact position of this rock.'}


class VerifiedWhereaboutsTests(unittest.TestCase):
    setUpClass = classmethod(lambda cls: Fixture.setUpClass.__func__(cls))
    tearDownClass = classmethod(lambda cls: Fixture.tearDownClass.__func__(cls))
    setUp = Fixture.setUp
    source = Fixture.source
    ready_fact = Fixture.ready_fact
    released = Fixture.released

    def test_verified_rough_whereabouts_can_be_published_with_their_qualification(self):
        self.assertEqual(self.released(('rock', 'boulder', 'location_description', WHERE, True),
                                       native=True), {('rock', 'location_description')})

    def test_qualified_whereabouts_still_need_current_independent_acceptance(self):
        for options in ({}, {'native': True, 'fresh': False}, {'native': True, 'accepted': False},
                        {'native': True, 'retired': True}):
            with self.subTest(options=options):
                self.assertEqual(self.released(('rock', 'boulder', 'location_description', WHERE, True),
                                               **options), set())

    def test_conflicting_or_unexplained_whereabouts_remain_in_review(self):
        for value in ({**WHERE, 'alternatives': [{'value': 'Another beach', 'evidence': ['original']}]},
                      {**WHERE, 'explanation': ''}, {**WHERE, 'value': '  '},
                      {**WHERE, 'value': {'coordinates': [1, 2]}}):
            with self.subTest(value=value):
                self.assertEqual(self.released(('rock', 'boulder', 'location_description', value, True),
                                               native=True), set())

    def test_whereabouts_exception_never_selects_a_grade_name_or_coordinate(self):
        for field in ('grade', 'name', 'latitude'):
            with self.subTest(field=field):
                self.assertEqual(self.released(('rock', 'boulder', field, WHERE, True), native=True), set())
