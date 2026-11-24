"""Piece clocks stay one row each, apart from the parent that produced them."""
import unittest

from rockingest_engine.progress import inventory_marks, owner_outcome_marks, rock_marks, sector_marks


class ProgressMarkTests(unittest.TestCase):
    def test_a_sector_names_each_line_and_each_reading(self):
        rows = inventory_marks('v', 's', {
            'climbs': [{'id': 'c1'}, {'id': 'c2'}],
            'readings': [
                {'subjectId': 'a', 'disposition': 'SAME_CLIMB'},
                {'subjectId': 'b', 'disposition': 'NOT_A_CLIMB'},
                {'subjectId': 'c', 'disposition': 'OTHER'},
            ]})
        self.assertEqual(rows, [
            ('sector_adopted', 'v:s'),
            ('line_found', 'v:s:c1'),
            ('line_found', 'v:s:c2'),
            ('line_same_climb', 'v:s:a'),
            ('line_not_a_climb', 'v:s:b'),
        ])

    def test_a_rock_mark_is_one_placed_climb(self):
        self.assertEqual(rock_marks('v', 's', {'assignments': [
            {'climbId': 'c1', 'rockId': 'r1'}, {'climbId': 'c2', 'rockId': None}]}),
            [('rock_placed', 'v:s:c1')])

    def test_an_outline_marks_only_its_sectors(self):
        self.assertEqual(sector_marks('v', {'s': {'kind': 'SECTOR'}, 'a': {'kind': 'AREA'}}),
                         [('sector_named', 'v:s')])

    def test_a_new_complete_climb_has_both_clocks_and_a_revision_is_its_own_update(self):
        rows = owner_outcome_marks(
            [{'id': 'old', 'complete': False}], {'rec': 1},
            [{'id': 'old', 'complete': True}, {'id': 'new', 'complete': True}],
            {'rec': 2, 'fresh': 1})
        self.assertEqual(rows, [
            ('climb_completed', 'old'),
            ('first_delivery', 'new'),
            ('climb_completed', 'new'),
            ('climb_update', 'rec:2'),
        ])

    def test_a_missing_ledger_is_not_a_burst_and_an_empty_one_counts_what_arrives(self):
        self.assertEqual(owner_outcome_marks(None, None, [{'id': 'old', 'complete': True}], {'rec': 4}), [])
        self.assertEqual(owner_outcome_marks([], {}, [{'id': 'new', 'complete': False}], {}),
                         [('first_delivery', 'new')])


if __name__ == '__main__':
    unittest.main()
