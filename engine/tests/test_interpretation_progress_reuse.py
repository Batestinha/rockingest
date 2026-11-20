"""The interpretation progress a page polls is reused only while nothing it counts has changed (2026-11-20)."""
import unittest
from unittest.mock import patch

from rockingest_engine import interpretation_views as views


class ProgressReuseTests(unittest.TestCase):
    def setUp(self):
        views._progress_cache.clear()
        self.readings = 0

    def reading(self, db, version_id, *, schema_version=2):
        self.readings += 1
        return {'units': {'complete': self.readings}}

    def poll(self, marker, clock):
        with patch.object(views, 'progress_marker', return_value=marker), patch.object(views, '_progress', side_effect=self.reading), \
                patch('time.monotonic', return_value=clock):
            return views.progress(None, 'v', schema_version=3, reuse=True)

    def test_polls_reuse_one_reading_while_nothing_it_counts_changed(self):
        first = self.poll('m1', 100.0)
        self.assertEqual(self.poll('m1', 130.0), first)
        self.assertEqual(self.readings, 1, 'an active guide still hits between its own interpretation writes')

    def test_an_engine_write_it_counts_gives_a_fresh_reading_at_once(self):
        self.poll('m1', 100.0)
        self.assertEqual(self.poll('m2', 101.0)['units']['complete'], 2)
        self.assertEqual(self.readings, 2)

    def test_a_reading_is_never_older_than_the_reuse_window(self):
        self.poll('m1', 100.0)
        self.poll('m1', 100.0 + views.PROGRESS_REUSE_SECONDS)
        self.assertEqual(self.readings, 2)

    def test_reuse_returns_a_copy_and_without_reuse_always_reads(self):
        self.poll('m1', 100.0)['units']['complete'] = 99
        self.assertEqual(self.poll('m1', 101.0)['units']['complete'], 1)
        with patch.object(views, '_progress', side_effect=self.reading):
            views.progress(None, 'v', schema_version=3)
        self.assertEqual(self.readings, 2)

    def test_the_marker_covers_what_the_reading_counts(self):
        for table in ('interpretation_units', 'units', 'agent_attempts', 'interpretation_findings', 'topo_features'):
            self.assertIn(table, views.PROGRESS_MARKER_SQL)
        self.assertNotIn('preparation_token', views.PROGRESS_MARKER_SQL)


if __name__ == '__main__':
    unittest.main()
