"""Exercise the overview used by the browser with real parser work records."""
from datetime import datetime, timedelta, timezone
import unittest
from unittest.mock import patch

from rockingest_engine import blobs, processing, views
from rockingest_engine.db import add_unit, connect, uid
from test_engine import PersistenceTests as Fixtures


class ProcessingDetailsTests(unittest.TestCase):
    setUpClass = classmethod(lambda cls: Fixtures.setUpClass.__func__(cls))
    tearDownClass = classmethod(lambda cls: Fixtures.tearDownClass.__func__(cls))
    def setUp(self):
        Fixtures.setUp(self)
        with connect() as db:
            db.execute('UPDATE settings SET paused=false WHERE id=1')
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

    def test_new_work_between_progress_reads_does_not_hide_the_source_row(self):
        source=self.source();now=datetime.now(timezone.utc)
        with connect() as db:
            version=db.execute('SELECT * FROM versions WHERE source_id=%s AND current',(source['id'],)).fetchone()
            source=db.execute('SELECT * FROM sources WHERE id=%s',(source['id'],)).fetchone()
            work=add_unit(db,version['id'],'repair_interpretation',uid(),{})
            db.execute('''INSERT INTO agent_attempts(id,unit_id,attempt,task,connection_id,provider,model,
                settings_revision,reasoning_settings,prompt_sha256,state,created_at)
                VALUES(%s,%s,0,'fact_correction',%s,'test','test',1,'{}',%s,'running',%s)''',
                (uid(),work,uid(),'a'*64,now-timedelta(seconds=10)))
            db.execute('''INSERT INTO execution_spans(id,unit_id,version_id,attempt,stage,started_at,
                heartbeat_at,outcome) VALUES(%s,%s,%s,0,'correction',%s,%s,'running')''',
                (uid(),work,version['id'],now-timedelta(seconds=10),now))
            class EarlierUnitsSnapshot:
                def execute(self,query,params=None):
                    result=db.execute(query,params)
                    if 'u.receipt IS NOT NULL AS done' not in query:return result
                    rows=[r for r in result.fetchall() if str(r['id'])!=str(work)]
                    class EarlierRows:
                        def fetchall(self):return rows
                    return EarlierRows()
            with patch.object(processing,'datetime',wraps=datetime) as clock:
                clock.now.return_value=now
                row=views.source_row(EarlierUnitsSnapshot(),source,version,processing_details=True)
            details=row['progress']['details']
            self.assertEqual(details['correctionAttempts'],1)
            self.assertEqual(details['current'],[{'stage':'correction','pageId':None,'pageNumber':None,
                                                'attempt':1,'elapsedSeconds':10}])
            self.assertEqual(details['reviewTiming']['activeSeconds'],10)

    def test_history_never_presents_an_unrecorded_start_as_a_measured_duration(self):
        """2026-11-20: a unit whose start was never recorded (no call, no retained workflow row) showed its completion as
        its start, a measured 0-second duration. Its start is now unrecorded and its place still follows its completion."""
        source = self.source()
        with connect() as db:
            version = db.execute('SELECT id FROM versions WHERE source_id=%s AND current', (source['id'],)).fetchone()['id']
            earlier, later, called = (add_unit(db, version, 'verify', uid(), {}) for _ in range(3))
            now = datetime.now(timezone.utc)
            for unit, finished in ((earlier, now - timedelta(minutes=30)), (later, now - timedelta(minutes=10)), (called, now - timedelta(minutes=20))):
                db.execute("UPDATE units SET receipt='{}',completed_at=%s WHERE id=%s", (finished, unit))
            attempt = uid()
            db.execute('''INSERT INTO agent_attempts(id,unit_id,attempt,task,connection_id,provider,model,
                settings_revision,reasoning_settings,prompt_sha256,state,created_at,finished_at)
                VALUES(%s,%s,0,'verify',%s,'test','test',1,'{}',%s,'succeeded',%s,%s)''',
                (attempt, called, uid(), 'a'*64, now - timedelta(minutes=25), now - timedelta(minutes=20)))
            items = processing.history(db, str(source['id']))['items']
            records = {row['id']: row for row in items}
            for unit in (earlier, later):
                self.assertIsNone(records[unit]['startedAt'])
                self.assertIsNone(records[unit]['elapsedSeconds'], 'no measured duration without a recorded start')
                self.assertIsNotNone(records[unit]['finishedAt'])
            self.assertEqual(records[attempt]['elapsedSeconds'], 300)
            self.assertEqual([row['id'] for row in items], [later, attempt, earlier], 'newest first, by start or else completion')

    def test_history_pages_count_and_order_every_entry_once(self):
        """2026-11-20: history is counted and paged on a keys-only read and only the page's entries are read in full.
        Pages must still partition the newest-first order exactly, calls and audited patches included, past the end too."""
        from rockingest_engine.db import audit
        source = self.source()
        with connect() as db:
            version = db.execute('SELECT id FROM versions WHERE source_id=%s AND current', (source['id'],)).fetchone()['id']
            now = datetime.now(timezone.utc)
            for index in range(30):
                unit = add_unit(db, version, 'verify', uid(), {})
                db.execute("UPDATE units SET receipt='{}',completed_at=%s WHERE id=%s", (now - timedelta(minutes=index), unit))
                if index % 3 == 0:  # a unit with two calls is two entries
                    for attempt in (0, 1):
                        db.execute('''INSERT INTO agent_attempts(id,unit_id,attempt,task,connection_id,provider,model,
                            settings_revision,reasoning_settings,prompt_sha256,state,created_at,finished_at)
                            VALUES(%s,%s,%s,'verify',%s,'test','test',1,'{}',%s,'succeeded',%s,%s)''',
                            (uid(), unit, attempt, uid(), 'a'*64, now - timedelta(minutes=index, seconds=50 - attempt), now - timedelta(minutes=index, seconds=40 - attempt)))
            audit(db, None, 'supervision.patch', version, {'summary': 'Fixture patch', 'commit': 'abc123'})
            pages = [processing.history(db, str(source['id']), offset=offset) for offset in (0, 25)]
            total = pages[0]['total']
            self.assertEqual(total, 30 + 10 + 1, 'one entry per call, per call-less unit, and per patch')
            seen = [row['id'] for page in pages for row in page['items']]
            self.assertEqual(len(seen), total); self.assertEqual(len(set(seen)), total)
            self.assertTrue(any(row['stage'] == 'patch' for row in pages[0]['items']), 'the newest entry, a patch, is on the first page')
            starts = [row['startedAt'] or row['finishedAt'] for page in pages for row in page['items']]
            self.assertEqual(starts, sorted(starts, reverse=True), 'newest first across pages')
            beyond = processing.history(db, str(source['id']), offset=total + 5)
            self.assertEqual((beyond['items'], beyond['total']), ([], total))
            self.assertEqual(processing.history(db, str(source['id']), category='patch')['total'], 1)

    def test_history_preserves_owned_referenced_and_container_page_locations(self):
        source = self.source()
        with connect() as db:
            version = db.execute('SELECT id FROM versions WHERE source_id=%s AND current', (source['id'],)).fetchone()['id']
            parent, child = uid(), uid()
            capture = add_unit(db, version, 'page', uid(), {})
            asset = add_unit(db, version, 'asset', uid(), {})
            sha = blobs.put(b'Synthetic history page')
            for page, unit, number, container in ((parent, capture, 7, None), (child, asset, 99, parent)):
                db.execute('''INSERT INTO pages(id,version_id,unit_id,number,title,text,blob,sha256,container_page_id)
                    VALUES(%s,%s,%s,%s,'Fixture','Synthetic history page',%s,%s,%s)''',
                           (page, version, unit, number, sha, sha, container))
            reference = add_unit(db, version, 'verify', uid(), {'pageId': child})
            # An explicit reference wins over a unit's owned page; a malformed
            # reference remains unlocated instead of acquiring a false page.
            override = add_unit(db, version, 'extract', uid(), {'pageId': parent})
            invalid = add_unit(db, version, 'verify', uid(), {'pageId': 'not-a-page'})
            db.execute('''INSERT INTO pages(id,version_id,unit_id,number,title,text,blob,sha256)
                VALUES(%s,%s,%s,88,'Fixture','Synthetic history page',%s,%s)''', (uid(), version, override, sha, sha))
            work = [capture, asset, reference, override, invalid]
            db.execute("UPDATE units SET receipt='{}',completed_at=now() WHERE id=ANY(%s::uuid[])", (work,))
            result = processing.history(db, str(source['id']))
            records = {row['id']: row for row in result['items']}
            self.assertEqual(result['total'], len(work))
            for identifier in (capture, asset, reference, override):
                self.assertEqual((records[identifier]['pageId'], records[identifier]['pageNumber']), (parent, 7))
            self.assertIsNone(records[invalid]['pageId'])
            self.assertIsNone(records[invalid]['pageNumber'])
