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
        self.db.execute('''CREATE TEMP TABLE units(id uuid PRIMARY KEY,error_code text,completed_at timestamptz,
              retry_at timestamptz,workflow_id text,attempt integer DEFAULT 1);
            CREATE TEMP TABLE climb_requirements(id uuid PRIMARY KEY,kind text,state text,work_ids uuid[]);
            CREATE TEMP TABLE climb_dependencies(work_id uuid,requirement_id uuid,generation integer,blocking boolean);''')
        # An isolated database without DBOS: the minimal workflow table, in this never-committed transaction.
        if not self.db.execute("SELECT to_regclass('dbos.workflow_status') t").fetchone()['t']:
            self.db.execute('''CREATE SCHEMA dbos; CREATE TABLE dbos.workflow_status(workflow_uuid text PRIMARY KEY,status text)''')
        self.work = str(uuid4())

    def requirement(self, kind, code, state='pending', work=None):
        unit, requirement = str(uuid4()), str(uuid4())
        self.db.execute('INSERT INTO units(id,error_code) VALUES(%s,%s)', (unit, code))
        self.db.execute('INSERT INTO climb_requirements VALUES(%s,%s,%s,%s::uuid[])', (requirement, kind, state, [unit]))
        self.db.execute('INSERT INTO climb_dependencies VALUES(%s,%s,3,true)', (work or self.work, requirement))
        return unit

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


    def test_a_timeout_retried_within_its_bound_waits_and_any_other_fails(self):
        retried = self.requirement('inventory', 'agent_timeout')
        queued = self.requirement('photograph', 'agent_timeout')
        self.requirement('line', 'worker_restarting')
        self.db.execute("UPDATE units SET retry_at=now()+interval '5 minutes' WHERE id=%s", (retried,))
        key = f'unit:{queued}:2'
        self.db.execute("INSERT INTO dbos.workflow_status(workflow_uuid,status) VALUES(%s,'ENQUEUED')", (key,))
        self.db.execute('UPDATE units SET workflow_id=%s,attempt=2 WHERE id=%s', (key, queued))
        candidate = {'_workId': self.work, '_generation': 3, 'records': [{}], 'errors': []}
        processing.reflect_failed_work(self.db, candidate)
        self.assertEqual(candidate['errors'], [], 'a retried or queued timeout and a worker wait are waits')
        looping = self.requirement('omission', 'agent_timeout')
        self.db.execute("UPDATE units SET retry_at=now(),attempt=%s WHERE id=%s", (processing.RETRY_WAIT_ATTEMPTS + 1, looping))
        other = self.requirement('name', 'website_bot_challenge')
        self.db.execute("UPDATE units SET retry_at=now() WHERE id=%s", (other,))
        self.requirement('location', 'agent_timeout')
        processing.reflect_failed_work(self.db, candidate)
        self.assertEqual(candidate['errors'], ['required_work_failed:location', 'required_work_failed:name',
                                               'required_work_failed:omission'],
                         'past its bound, another code, or nothing retrying it: failed')


@unittest.skipUnless(os.environ.get('ENGINE_DATABASE_URL'), 'isolated PostgreSQL required')
class StaleFailureLabelsAreJudgedAgain(WaitingIsNotFailing):
    def setUp(self):
        super().setUp()
        self.db.execute('''CREATE TEMP TABLE versions(id uuid PRIMARY KEY,current boolean);
            CREATE TEMP TABLE audit(id bigserial,actor_id uuid,action text,resource_id uuid,details jsonb,created_at timestamptz DEFAULT now());
            CREATE TEMP TABLE climb_work(id uuid PRIMARY KEY,version_id uuid,state text,blocker jsonb,generation integer,
              completed_generation integer,queued_generation integer,updated_at timestamptz);''')
        self.version = str(uuid4())
        self.db.execute('INSERT INTO versions VALUES(%s,true)', (self.version,))
        processing._recovered_checked['at'] = None

    def climb(self, code, generation=3, blocker='["required_work_failed:climb-inventory"]'):
        work = str(uuid4())
        self.db.execute("INSERT INTO climb_work VALUES(%s,%s,'blocked',%s::jsonb,%s,3,%s,now())",
                        (work, self.version, blocker, generation, generation))
        self.requirement('climb-inventory', code, work=work)
        return work

    def test_a_climb_whose_work_now_only_waits_is_judged_again_once(self):
        stale = self.climb('inference_account_wait')
        failing = self.climb('processing_error')
        woken = self.climb('inference_account_wait', generation=4)
        quiet = self.climb('inference_account_wait', blocker='["unfinished_media"]')
        self.assertEqual(processing.maintain_recovered(self.db, clock=lambda: 0), 1)
        self.assertEqual(processing.maintain_recovered(self.db, clock=lambda: 1), 0, 'paced')
        generations = {r['id']: r['generation'] for r in self.db.execute('SELECT id::text,generation FROM climb_work').fetchall()}
        self.assertEqual((generations[stale], generations[failing], generations[woken], generations[quiet]), (4, 3, 4, 3))
        audit = self.db.execute('SELECT details FROM audit WHERE action=%s', (processing.RECOVERED,)).fetchone()['details']
        self.assertEqual(audit['climbs'], [stale])

if __name__ == '__main__':
    unittest.main()
