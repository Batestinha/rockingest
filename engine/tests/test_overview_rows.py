import time
import unittest
from unittest.mock import patch

from dbos import DBOS

from rockingest_engine import intake, views
from rockingest_engine.db import APP, connect, database_url, migrate, uid

ACTOR = '00000000-0000-0000-0000-000000000001'
OPTIONS = dict(review_page_progress=True, processing_details=True, interpretation='v3', reviewed_pages=True, human_review=True, lifecycle=True,
               capture_details=True, climb_details=True)


def wait_for(condition, seconds=20):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.1)
    return condition()


class OverviewRowsTests(unittest.TestCase):
    """The sources page answers at once: rows it has now, the rest from the background builder."""

    @classmethod
    def setUpClass(cls):
        DBOS(config={'name': APP, 'system_database_url': database_url(), 'application_version': 'engine-v1',
                     'executor_id': 'tests', 'sys_db_pool_size': 4, 'max_executor_threads': 4})
        DBOS.listen_queues([])
        DBOS.launch()
        migrate()

    @classmethod
    def tearDownClass(cls):
        DBOS.destroy()

    def setUp(self):
        wait_for(lambda: not views._builder_lock.locked())
        views._rows.clear()
        with views._rows_lock:
            views._refreshing.clear()
            views._pending.clear()

    def source(self):
        with connect() as db:
            source = intake.accept(db, ACTOR, 'web:' + uid(), 'web', 'Overview test source', url='https://example.org/' + uid(), scope='website')
        return {**source, 'id': str(source['id'])}

    def overview(self):
        with connect() as db:
            return views.overview(db, **OPTIONS)

    def test_a_new_source_is_built_inline_and_then_reused(self):
        source = self.source()
        result = self.overview()
        ids = [item['sourceId'] for item in result['items']]
        self.assertIn(source['id'], ids)
        self.assertEqual(result['pollAfterMs'], 5000)
        with patch('rockingest_engine.views.source_row', side_effect=AssertionError('row rebuilt')):
            self.assertIn(source['id'], [item['sourceId'] for item in self.overview()['items']])

    def test_a_slow_row_is_left_out_and_built_in_the_background(self):
        source = self.source()
        real = views.source_row
        with patch('rockingest_engine.views.source_row', side_effect=RuntimeError('canceling statement due to statement timeout')):
            with patch('rockingest_engine.views._build_pending'):
                result = self.overview()
        self.assertNotIn(source['id'], [item['sourceId'] for item in result['items']])
        self.assertEqual(result['pollAfterMs'], views.MISSING_ROWS_POLL_MS)
        self.assertIn((source['id'], tuple(sorted(OPTIONS.items()))), views._refreshing)
        # The builder, on its own connection, fills the row in; the page then lists it.
        views._build_pending()
        self.assertTrue(wait_for(lambda: not views._refreshing))
        result = self.overview()
        self.assertIn(source['id'], [item['sourceId'] for item in result['items']])
        self.assertEqual(result['pollAfterMs'], 5000)
        self.assertIs(views.source_row, real)

    def test_a_builder_failure_releases_the_source_for_the_next_poll(self):
        source = self.source()
        key = tuple(sorted(OPTIONS.items()))
        with patch('rockingest_engine.views.source_row', side_effect=RuntimeError('statement timeout')):
            with self.assertLogs('rockingest_engine.views', 'WARNING'):
                views._queue_rows([source['id']], key)
                self.assertTrue(wait_for(lambda: not views._refreshing))
        self.assertNotIn((source['id'], key), views._rows)
        # Nothing claims the source any more, so the next poll builds it.
        self.assertIn(source['id'], [item['sourceId'] for item in self.overview()['items']])

    def test_inline_building_stops_at_the_budget(self):
        sources = [self.source() for _ in range(3)]
        real = views.source_row
        def slow(db, source, version, **options):
            time.sleep(0.3)
            return real(db, source, version, **options)
        with patch('rockingest_engine.views.source_row', side_effect=slow), patch('rockingest_engine.views.INLINE_BUILD_SECONDS', 0.2):
            with patch('rockingest_engine.views._build_pending'):
                result = self.overview()
        built = [item['sourceId'] for item in result['items']]
        self.assertEqual(len([s for s in sources if s['id'] in built]), 1)
        self.assertEqual(result['pollAfterMs'], views.MISSING_ROWS_POLL_MS)
        pending = [source_id for source_id, _ in views._pending]
        self.assertEqual(len([s for s in sources if s['id'] in pending]), 2)

    def test_the_watcher_queues_a_changed_source(self):
        source = self.source()
        key = tuple(sorted(OPTIONS.items()))
        self.assertIn(source['id'], [item['sourceId'] for item in self.overview()['items']])
        with connect() as db:
            self.assertEqual(views._watch_once(db), [])
            db.execute("UPDATE sources SET display_name='Renamed overview source' WHERE id=%s", (source['id'],))
        with patch('rockingest_engine.views._build_pending'):
            with connect() as db:
                self.assertEqual(views._watch_once(db), [source['id']])
        self.assertEqual([s for s, _ in views._pending], [source['id']])
        views._build_pending()
        self.assertTrue(wait_for(lambda: not views._refreshing))
        row = [item for item in self.overview()['items'] if item['sourceId'] == source['id']][0]
        self.assertEqual(row['displayName'], 'Renamed overview source')

    def test_retry_bookkeeping_alone_refreshes_a_row_only_when_due(self):
        source = self.source()
        self.assertIn(source['id'], [item['sourceId'] for item in self.overview()['items']])
        with connect() as db:
            version = db.execute('SELECT id FROM versions WHERE source_id=%s AND current', (source['id'],)).fetchone()['id']
            # What a provider wait writes: attempt, workflow and error bookkeeping on a unit.
            db.execute("""UPDATE units SET attempt=attempt+1,workflow_id='retry:test',error_code='inference_account_wait'
                WHERE id=(SELECT id FROM units WHERE version_id=%s ORDER BY id LIMIT 1)""", (version,))
        with patch('rockingest_engine.views._build_pending'):
            with connect() as db:
                self.assertEqual(views._watch_once(db), [], 'a retry alone waits for the churn interval')
            later = time.monotonic() + views.CHURN_REBUILD_SECONDS + 1
            with patch.object(views.time, 'monotonic', return_value=later):
                with connect() as db:
                    self.assertEqual(views._watch_once(db), [source['id']], 'and is shown once due')

    def test_warm_overview_queues_every_current_source(self):
        source = self.source()
        with patch('rockingest_engine.views._build_pending'), patch('rockingest_engine.views._watch_rows'):
            views.warm_overview()
        self.assertIn((source['id'], tuple(sorted(OPTIONS.items()))), views._refreshing)
        views._build_pending()
        self.assertTrue(wait_for(lambda: not views._refreshing))
        with patch('rockingest_engine.views.source_row', side_effect=AssertionError('row rebuilt')):
            self.assertIn(source['id'], [item['sourceId'] for item in self.overview()['items']])


if __name__ == '__main__':
    unittest.main()
