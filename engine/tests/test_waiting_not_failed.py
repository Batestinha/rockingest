"""Work that waits its turn is not a failure (ingestion speed, 2026-11-20)."""
import os
import unittest
from urllib.parse import urlsplit
from uuid import uuid4

from rockingest_engine import climb_processing as processing


@unittest.skipUnless(os.environ.get('ENGINE_DATABASE_URL'), 'isolated PostgreSQL required')
class WaitingIsNotFailing(unittest.TestCase):
    def setUp(self):
        import psycopg
        from psycopg.rows import dict_row
        url = urlsplit(os.environ['ENGINE_DATABASE_URL'])
        self.assertIn(url.hostname, ('localhost', '127.0.0.1', 'database-test'))
        self.assertEqual(url.path, '/rockingest_test')
        self.db = psycopg.connect(os.environ['ENGINE_DATABASE_URL'], row_factory=dict_row)
        self.addCleanup(self.db.close)
        self.db.execute('''CREATE TEMP TABLE units(id uuid PRIMARY KEY,error_code text,completed_at timestamptz);
            CREATE TEMP TABLE climb_requirements(id uuid PRIMARY KEY,kind text,state text,work_ids uuid[]);
            CREATE TEMP TABLE climb_dependencies(work_id uuid,requirement_id uuid,generation integer,blocking boolean);''')
        self.work = str(uuid4())

    def requirement(self, kind, code, state='pending'):
        unit, requirement = str(uuid4()), str(uuid4())
        self.db.execute('INSERT INTO units VALUES(%s,%s,NULL)', (unit, code))
        self.db.execute('INSERT INTO climb_requirements VALUES(%s,%s,%s,%s::uuid[])', (requirement, kind, state, [unit]))
        self.db.execute('INSERT INTO climb_dependencies VALUES(%s,%s,3,true)', (self.work, requirement))

    def test_capacity_and_recovery_waits_are_pending_and_a_real_error_fails(self):
        for kind, code in (('location', 'inference_account_wait'), ('line', 'worker_recovery'), ('name', 'host_capacity_paused'),
                           ('photograph', 'agent_account_busy')):
            self.requirement(kind, code)
        candidate = {'_workId': self.work, '_generation': 3, 'records': [{}], 'errors': []}
        processing.reflect_failed_work(self.db, candidate)
        self.assertEqual(candidate['errors'], [], 'waiting, not failed')
        self.requirement('omission', 'processing_error')
        processing.reflect_failed_work(self.db, candidate)
        self.assertEqual(candidate['errors'], ['required_work_failed:omission'])

    def test_an_operators_hold_waits_and_is_not_a_failure(self):
        # sidecar-e7, 2026-11-22: the 11-21 REGION map hold made 137 climbs say required_work_failed:omission:guidebook_map.
        self.requirement('omission:guidebook_map', 'operator_held:container_region_20261121')
        candidate = {'_workId': self.work, '_generation': 3, 'records': [{}], 'errors': []}
        processing.reflect_failed_work(self.db, candidate)
        self.assertEqual(candidate['errors'], [], 'held, not failed')
        self.requirement('omission:line', 'operator_heldX')
        processing.reflect_failed_work(self.db, candidate)
        self.assertEqual(candidate['errors'], ['required_work_failed:omission:line'], 'only the prefix with its colon is a hold')


class TheWaitPrefixesAreOneList(unittest.TestCase):
    def test_every_prefix_is_passed_to_the_query(self):
        import inspect
        source = inspect.getsource(processing.reflect_failed_work)
        self.assertIn('unnest(%s::text[]) p WHERE starts_with(u.error_code,p)', source)
        self.assertIn('list(WAIT_PREFIXES)', source)
        self.assertIn('operator_held:', processing.WAIT_PREFIXES)


if __name__ == '__main__':
    unittest.main()
