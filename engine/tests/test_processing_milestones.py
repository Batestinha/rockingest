"""A recheck must not erase a completed page or complete a different page."""
import unittest
from unittest.mock import Mock
from uuid import UUID

from rockingest_engine.processing import processed_page_count


class ProcessingMilestoneTests(unittest.TestCase):
    def test_reopened_pages_retain_completion_without_counting_new_pages(self):
        version = UUID(int=10)
        original, new = UUID(int=1), UUID(int=2)
        db = Mock()
        # Repeated completed checks still establish only one completed page.
        db.execute.return_value.fetchall.return_value = [{'page_id': original}, {'page_id': original}]
        stages = [{'id': original, 'checked': False, 'pending': 3},
                  {'id': new, 'checked': False, 'pending': 1}]
        self.assertEqual(processed_page_count(db, version, stages), 1)
        self.assertEqual(db.execute.call_args.args[1], (version, [str(original), str(new)]))

    def test_current_completion_counts_before_history_is_recorded(self):
        db = Mock()
        db.execute.return_value.fetchall.return_value = []
        stages = [{'id': UUID(int=1), 'checked': True, 'pending': 0},
                  {'id': UUID(int=2), 'checked': True, 'pending': 1}]
        self.assertEqual(processed_page_count(db, UUID(int=10), stages), 1)
        # A new version with no completion evidence starts at zero.
        self.assertEqual(processed_page_count(db, UUID(int=11), [dict(p, checked=False) for p in stages]), 0)

    def test_removed_pages_and_empty_versions_do_not_contribute(self):
        db = Mock()
        db.execute.return_value.fetchall.return_value = [{'page_id': UUID(int=2)}]
        self.assertEqual(processed_page_count(db, UUID(int=10),
                         [{'id': UUID(int=1), 'checked': False, 'pending': 1}]), 0)
        db.reset_mock()
        self.assertEqual(processed_page_count(db, UUID(int=10), []), 0)
        db.execute.assert_not_called()
