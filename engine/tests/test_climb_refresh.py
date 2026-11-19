import os
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from rockingest_engine import climb_refresh


@unittest.skipUnless(os.environ.get('ENGINE_DATABASE_URL'), 'isolated PostgreSQL required')
class ContentRefreshTests(unittest.TestCase):
    """User 2026-11-19: "make relevant new code releases automatically retire obsolete records". A release that changes
    delivered content re-requests, once per source version, the live climbs it can change."""
    def setUp(self):
        url = urlsplit(os.environ['ENGINE_DATABASE_URL'])
        self.assertIn(url.hostname, ('localhost', '127.0.0.1', 'database-test'))
        self.assertEqual(url.path, '/rockingest_test')
        self.db = psycopg.connect(os.environ['ENGINE_DATABASE_URL'], row_factory=dict_row)
        self.addCleanup(self.db.close)
        self.db.execute("SET statement_timeout='5s'")
        self.db.execute('''CREATE TEMP TABLE versions(id uuid PRIMARY KEY,source_id uuid,current boolean);
            CREATE TEMP TABLE climb_outbox(id uuid PRIMARY KEY,source_id uuid,climb_id text,state text,
                created_at timestamptz,payload jsonb);
            CREATE TEMP TABLE climb_work_events(version_id uuid,event_key text,created_at timestamptz DEFAULT now(),
                PRIMARY KEY(version_id,event_key));
            CREATE TEMP TABLE climb_work(version_id uuid,subject_id uuid,blocker jsonb)''')
        self.requested, self.held = [], []
        def request(db, version_id, climb_id=None, subjects=None):
            if subjects:
                self.held.append((str(version_id), sorted(subjects)))
            else:
                self.requested.append((str(version_id), climb_id))
        patcher = patch('rockingest_engine.climb_assembly.request', side_effect=request)
        patcher.start()
        self.addCleanup(patcher.stop)

    def version(self, current=True):
        version = {'id': str(uuid4()), 'source_id': str(uuid4())}
        self.db.execute('INSERT INTO versions VALUES(%s,%s,%s)', (version['id'], version['source_id'], current))
        return version

    def deliver(self, version, climb, operation='UPSERT', parking=True, state='delivered', minutes=0):
        records = [{'id': str(uuid4()), 'fields': {'kind': 'BOULDER', 'spatial': {'point': {'type': 'Point', 'coordinates': [0, 0]}}}}]
        if parking:
            records.append({'id': str(uuid4()), 'fields': {'kind': 'PARKING', 'spatial': {'point': {'type': 'Point', 'coordinates': [0, 0]}}}})
        records.append({'id': str(uuid4()), 'fields': {'kind': 'PARKING', 'spatial': {'point': None}}})
        self.db.execute("INSERT INTO climb_outbox VALUES(%s,%s,%s,%s,now()+make_interval(mins=>%s),%s)",
                        (str(uuid4()), version['source_id'], climb, state, minutes,
                         Jsonb({'operation': operation, 'records': records if operation == 'UPSERT' else []})))

    def tick(self):
        climb_refresh.maintain(self.db)

    def test_live_climbs_with_a_placed_parking_are_re_requested_once(self):
        cabo = self.version()
        self.deliver(cabo, 'with-parking')
        self.deliver(cabo, 'no-placed-parking', parking=False)
        self.deliver(cabo, 'withdrawn', minutes=-5)
        self.deliver(cabo, 'withdrawn', operation='WITHDRAW')
        self.deliver(cabo, 'superseded-by-pending', minutes=-5)
        self.deliver(cabo, 'superseded-by-pending', parking=False, state='pending')
        self.tick()
        self.assertEqual(self.requested, [(cabo['id'], 'superseded-by-pending'), (cabo['id'], 'with-parking')])
        self.tick()
        self.assertEqual(len(self.requested), 2, 'a version is refreshed once per generation')
        done = {r['event_key'] for r in self.db.execute('SELECT event_key FROM climb_work_events WHERE version_id=%s', (cabo['id'],))}
        self.assertEqual(done, {'content-generation:'+g for g, _, _ in climb_refresh.GENERATIONS})

    def test_versions_without_deliveries_finish_at_once_and_old_versions_are_ignored(self):
        empty, old = self.version(), self.version(current=False)
        self.deliver(old, 'old')
        self.tick()
        self.assertEqual(self.requested, [])
        # One mark per generation: a version with nothing delivered and nothing held is done for each at once.
        self.assertEqual(self.db.execute('SELECT count(*) n FROM climb_work_events WHERE version_id=%s', (empty['id'],)).fetchone()['n'],
                         len(climb_refresh.GENERATIONS))
        self.assertEqual(self.db.execute('SELECT count(*) n FROM climb_work_events WHERE version_id=%s', (old['id'],)).fetchone()['n'], 0)

    def test_climbs_held_by_a_changed_rule_are_judged_anew_once(self):
        # Train 3a's location attribution changed the rule behind these holds, but nothing woke them (21:41Z: 236 held).
        guide = self.version()
        held = [str(uuid4()), str(uuid4())]
        rows = [(held[0], ['original_location_signal']), (held[1], ['sector_access_incomplete', 'original_location_signal:p1']),
                (str(uuid4()), ['original_location_signal_parked']), (str(uuid4()), ['guide_outline_pending']), (str(uuid4()), None)]
        for subject, blocker in rows:
            self.db.execute('INSERT INTO climb_work VALUES(%s,%s,%s)', (guide['id'], subject, Jsonb(blocker) if blocker else None))
        quiet = self.version()
        self.db.execute('INSERT INTO climb_work VALUES(%s,%s,%s)', (quiet['id'], str(uuid4()), Jsonb(['guide_outline_pending'])))
        self.tick()
        self.assertEqual(self.held, [(guide['id'], sorted(held))])
        self.tick()
        self.assertEqual(len(self.held), 1, 'judged anew once per generation')
        done = {r['event_key'] for r in self.db.execute('SELECT event_key FROM climb_work_events WHERE version_id=%s', (quiet['id'],))}
        self.assertIn('content-generation:location-attribution-v1', done)

    def test_a_tick_is_bounded(self):
        versions = [self.version() for _ in range(climb_refresh.VERSIONS_PER_TICK + 1)]
        for version in versions:
            self.deliver(version, 'c-'+version['id'])
        self.tick()
        self.assertEqual(len(self.requested), climb_refresh.VERSIONS_PER_TICK)
        self.tick()
        self.assertEqual(sorted(v for v, _ in self.requested), sorted(v['id'] for v in versions))


if __name__ == '__main__':
    unittest.main()
