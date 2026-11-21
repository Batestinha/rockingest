"""A unit dispatched again after a wait keeps its place in its tier (Obélix e68e454b, 2026-11-21: 18 h behind later work)."""
import inspect
import os
import unittest
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit
from uuid import uuid4

from rockingest_engine import db as engine_db, inference_lanes as lanes

T0 = datetime(2026, 11, 20, 15, 3, tzinfo=timezone.utc)


def ms(at):
    return int(at.timestamp() * 1000)


class BothDispatchLanesKeepThePlace(unittest.TestCase):
    def test_the_extract_and_media_lanes_keep_a_waited_units_place_right_after_enqueueing_it(self):
        for function in (engine_db._dispatch_units, engine_db._dispatch_media):
            with self.subTest(lane=function.__name__):
                source = inspect.getsource(function)
                after = source[source.index("enqueue(db"):]
                self.assertIn('keep_queue_place(db', after[:400])
                self.assertIn("if row['attempt']:", after[:400], 'a first dispatch has no earlier span to keep')


@unittest.skipUnless(os.environ.get('ENGINE_DATABASE_URL'), 'isolated PostgreSQL required')
class AWaitedTierNineUnitGoesFirst(unittest.TestCase):
    def setUp(self):
        import psycopg
        from psycopg.rows import dict_row
        url = urlsplit(os.environ['ENGINE_DATABASE_URL'])
        self.assertIn(url.hostname, ('localhost', '127.0.0.1', 'database-test'))
        self.assertEqual(url.path, '/rockingest_test')
        self.db = psycopg.connect(os.environ['ENGINE_DATABASE_URL'], row_factory=dict_row)
        self.addCleanup(self.db.close)
        self.db.execute("SET statement_timeout='5s'")
        self.db.execute('CREATE TEMP TABLE execution_spans(unit_id uuid,attempt integer,started_at timestamptz,outcome text)')
        # An isolated database without DBOS: the minimal workflow table, in this never-committed transaction.
        if not self.db.execute("SELECT to_regclass('dbos.workflow_status') t").fetchone()['t']:
            self.db.execute('''CREATE SCHEMA dbos; CREATE TABLE dbos.workflow_status(workflow_uuid text PRIMARY KEY,status text,
                queue_name text,priority integer,created_at bigint)''')
        self.queue = 'inference-test-' + str(uuid4())[:8]

    def unit(self, spans, enqueued, priority=9, attempt=None):
        unit = str(uuid4())
        for number, (at, outcome) in enumerate(spans):
            self.db.execute('INSERT INTO execution_spans VALUES(%s,%s,%s,%s)', (unit, number, at, outcome))
        workflow = f'unit:{unit}:{len(spans) if attempt is None else attempt}'
        self.db.execute('''INSERT INTO dbos.workflow_status(workflow_uuid,status,queue_name,priority,created_at)
            VALUES(%s,'ENQUEUED',%s,%s,%s)''', (workflow, self.queue, priority, ms(enqueued)))
        return unit, workflow

    def first(self):
        """DBOS's own dequeue order for an unpartitioned queue (start_queued_workflows): priority, then created_at."""
        return self.db.execute('''SELECT workflow_uuid FROM dbos.workflow_status WHERE queue_name=%s AND status='ENQUEUED'
            ORDER BY priority,created_at,workflow_uuid LIMIT 1''', (self.queue,)).fetchone()['workflow_uuid']

    def test_a_tier_nine_unit_back_from_a_wait_is_dequeued_before_later_tier_nine_work(self):
        waited, waited_workflow = self.unit([(T0, 'waiting'), (T0 + timedelta(minutes=8), 'waiting')], T0 + timedelta(hours=15))
        _later, later_workflow = self.unit([], T0 + timedelta(hours=2))
        self.assertEqual(self.first(), later_workflow, 'before: the re-dispatched unit sits behind work enqueued after it waited')
        self.assertEqual(lanes.keep_queue_place(self.db, waited, waited_workflow), ms(T0))
        self.assertEqual(self.first(), waited_workflow)

    def test_only_after_a_wait_only_earlier_and_never_across_tiers(self):
        done, done_workflow = self.unit([(T0, 'completed')], T0 + timedelta(hours=1))
        self.assertIsNone(lanes.keep_queue_place(self.db, done, done_workflow), 'its last span was no wait')
        failed, failed_workflow = self.unit([(T0, 'waiting'), (T0 + timedelta(minutes=5), 'failed')], T0 + timedelta(hours=1))
        self.assertIsNone(lanes.keep_queue_place(self.db, failed, failed_workflow), 'a failure retries on its own backoff')
        early, early_workflow = self.unit([(T0 + timedelta(hours=3), 'waiting')], T0 + timedelta(hours=2))
        self.assertIsNone(lanes.keep_queue_place(self.db, early, early_workflow), 'never later than it was')
        fresh, fresh_workflow = self.unit([], T0, attempt=0)
        self.assertIsNone(lanes.keep_queue_place(self.db, fresh, fresh_workflow), 'no span: nothing to keep')
        urgent, urgent_workflow = self.unit([], T0 + timedelta(hours=16), priority=5)
        waited, waited_workflow = self.unit([(T0, 'waiting')], T0 + timedelta(hours=15))
        lanes.keep_queue_place(self.db, waited, waited_workflow)
        self.assertEqual(self.first(), urgent_workflow, 'its place within tier 9, never ahead of a higher tier')
        started, started_workflow = self.unit([(T0, 'waiting')], T0 + timedelta(hours=15))
        self.db.execute("UPDATE dbos.workflow_status SET status='PENDING' WHERE workflow_uuid=%s", (started_workflow,))
        self.assertIsNone(lanes.keep_queue_place(self.db, started, started_workflow), 'a started workflow is left alone')


if __name__ == '__main__':
    unittest.main()
