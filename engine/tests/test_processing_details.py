"""Exercise the overview used by the browser with real parser work records."""
from datetime import datetime, timedelta, timezone
import unittest
from unittest.mock import patch

from rockingest_engine import processing, views
from rockingest_engine.db import add_unit, connect, uid
from test_engine import PersistenceTests as Fixtures


class ProcessingDetailsTests(unittest.TestCase):
    setUpClass = classmethod(lambda cls: Fixtures.setUpClass.__func__(cls))
    tearDownClass = classmethod(lambda cls: Fixtures.tearDownClass.__func__(cls))
    setUp = Fixtures.setUp
    source = Fixtures.source

    def test_overview_and_history_include_current_and_previous_parser_attempts(self):
        for kind in ('parser_observe', 'parser_verify_observation', 'parser_repair'):
            with self.subTest(kind=kind):
                source = self.source()
                now = datetime.now(timezone.utc)
                with connect() as db:
                    version = db.execute('SELECT id FROM versions WHERE source_id=%s AND current', (source['id'],)).fetchone()['id']
                    work = add_unit(db, version, kind, uid(), {})
                    db.execute('UPDATE units SET attempt=1 WHERE id=%s', (work,))
                    db.execute('''INSERT INTO agent_attempts(id,unit_id,attempt,task,connection_id,provider,model,
                        settings_revision,reasoning_settings,prompt_sha256,state,created_at,finished_at)
                        VALUES(%s,%s,0,'parser_repair',%s,'test','test',1,'{}',%s,'failed',%s,%s)''',
                               (uid(), work, uid(), 'a'*64, now-timedelta(seconds=50), now-timedelta(seconds=20)))
                    for attempt, start, end in ((0, now-timedelta(seconds=50), now-timedelta(seconds=20)),
                                                (1, now-timedelta(seconds=10), None)):
                        db.execute('''INSERT INTO execution_spans(id,unit_id,version_id,attempt,stage,started_at,
                            heartbeat_at,finished_at,outcome) VALUES(%s,%s,%s,%s,'parser_improvement',%s,%s,%s,%s)''',
                                   (uid(), work, version, attempt, start, end or now, end, 'failed' if end else 'running'))
                    with patch.object(processing, 'datetime', wraps=datetime) as clock:
                        clock.now.return_value = now
                        overview = views.overview(db, review_page_progress=True, processing_details=True, interpretation='v3')
                        item = next(item for item in overview['items'] if item['sourceId'] == str(source['id']))
                        details = item['progress']['details']
                        self.assertEqual(overview['host']['state'], 'busy')
                        self.assertEqual(details['current'], [{'stage': 'parser_improvement', 'pageId': None,
                            'pageNumber': None, 'attempt': 2, 'elapsedSeconds': 10}])
                        self.assertEqual(details['totalTiming']['activeSeconds'], 40)
                        self.assertIsNone(details['reviewTiming']['activeSeconds'])
                        self.assertEqual(details['verificationAttempts'], 0)
                        self.assertEqual(details['correctionAttempts'], 0)
                        self.assertEqual(details['fullyProcessedPages'], 0)
                        # Parser jobs are not document pages and cannot advance page completion.
                        self.assertEqual({s['key'] for s in details['stages']},
                                         {'conversion', 'capture', 'extraction', 'verification'})
                        history = processing.history(db, str(source['id']))
                        entry = next(row for row in history['items'] if row['stage'] == 'parser_improvement')
                        self.assertEqual(entry['outcome'], 'failed')
                        self.assertEqual(entry['activeSeconds'], 30)
                        self.assertEqual(entry['attempt'], 1)

    def test_sources_without_parser_work_keep_their_existing_progress(self):
        source = self.source()
        with connect() as db:
            overview = views.overview(db, processing_details=True, interpretation='v3')
            item = next(item for item in overview['items'] if item['sourceId'] == str(source['id']))
            details = item['progress']['details']
            self.assertEqual(details['current'], [])
            self.assertEqual(details['fullyProcessedPages'], 0)
            self.assertIsNone(details['totalTiming']['activeSeconds'])
