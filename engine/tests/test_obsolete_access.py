"""Approach-classification units rules 6 left behind are closed as obsolete, once, and never while a climb still needs one."""
import os
import unittest
from urllib.parse import urlsplit
from uuid import uuid4

from rockingest_engine import climb_preparation as preparation


@unittest.skipUnless(os.environ.get('ENGINE_DATABASE_URL'), 'isolated PostgreSQL required')
class ObsoleteClassificationUnits(unittest.TestCase):
    def setUp(self):
        import psycopg
        from psycopg.rows import dict_row
        url = urlsplit(os.environ['ENGINE_DATABASE_URL'])
        self.assertIn(url.hostname, ('localhost', '127.0.0.1', 'database-test'))
        self.assertEqual(url.path, '/rockingest_test')
        self.db = psycopg.connect(os.environ['ENGINE_DATABASE_URL'], row_factory=dict_row)
        self.addCleanup(self.db.close)
        self.db.execute("SET statement_timeout='5s'")
        self.db.execute('''
          CREATE TEMP TABLE versions(id uuid PRIMARY KEY,current boolean);
          CREATE TEMP TABLE units(id uuid PRIMARY KEY,version_id uuid,kind text,receipt jsonb,workflow_id text,
            completed_at timestamptz,error_code text,retry_at timestamptz);
          CREATE TEMP TABLE climb_work(id uuid PRIMARY KEY,completed_generation integer,queued_generation integer);
          CREATE TEMP TABLE climb_requirements(id uuid PRIMARY KEY,work_ids uuid[]);
          CREATE TEMP TABLE climb_dependencies(work_id uuid,requirement_id uuid,generation integer);
          CREATE TEMP TABLE audit(id bigserial,actor_id uuid,action text,resource_id uuid,details jsonb,
            created_at timestamptz DEFAULT now());
        ''')
        self.version = str(uuid4())
        self.db.execute('INSERT INTO versions VALUES(%s,true)', (self.version,))
        preparation._retire_checked['at'] = None

    def unit(self, kind='climb_access_assess', receipt=None, workflow=None):
        from psycopg.types.json import Jsonb
        identifier = str(uuid4())
        self.db.execute('INSERT INTO units(id,version_id,kind,receipt,workflow_id) VALUES(%s,%s,%s,%s,%s)',
                        (identifier, self.version, kind, Jsonb(receipt) if receipt else None, workflow))
        return identifier

    def require(self, unit, generation=3):
        work, requirement = str(uuid4()), str(uuid4())
        self.db.execute('INSERT INTO climb_work VALUES(%s,%s,%s)', (work, generation, generation))
        self.db.execute('INSERT INTO climb_requirements VALUES(%s,%s::uuid[])', (requirement, [unit]))
        self.db.execute('INSERT INTO climb_dependencies VALUES(%s,%s,%s)', (work, requirement, generation))
        return work

    def receipt(self, unit):
        return self.db.execute('SELECT receipt FROM units WHERE id=%s', (unit,)).fetchone()['receipt']

    def test_only_unrequired_unadmitted_units_are_counted_then_closed_once(self):
        unrequired, verify = self.unit(), self.unit('climb_access_verify')
        needed = self.unit()
        self.require(needed)
        self.unit(receipt={'verified': True})
        self.unit(workflow='running-workflow')
        self.unit('climb_outline_read')
        self.assertEqual(preparation.obsolete_access(self.db), {self.version: {'climb_access_assess': 1, 'climb_access_verify': 1}})
        self.assertIsNone(self.receipt(unrequired), 'A count writes nothing')
        preparation.obsolete_access(self.db, apply=True)
        self.assertEqual(self.receipt(unrequired)['obsolete'], 'rules6')
        self.assertEqual(self.receipt(verify)['obsolete'], 'rules6')
        self.assertIsNone(self.receipt(needed), 'A climb still listing it keeps it')
        audits = self.db.execute('SELECT action,details FROM audit').fetchall()
        self.assertEqual([(a['action'], a['details']['units']) for a in audits],
                         [(preparation.RETIRED, {'climb_access_assess': 1, 'climb_access_verify': 1})])
        self.assertEqual(preparation.obsolete_access(self.db, apply=True), {}, 'Idempotent')

    def test_the_pass_is_done_only_once_no_classification_unit_is_open(self):
        needed = self.unit()
        work = self.require(needed)
        self.unit()
        clock = iter([0, 601, 1202])
        preparation.maintain_obsolete_access(self.db, clock=lambda: next(clock))
        done = lambda: self.db.execute('SELECT 1 FROM audit WHERE action=%s', (preparation.RETIRED_DONE,)).fetchone()
        self.assertFalse(done(), 'One climb still lists a unit: not done')
        # The climb is judged again under rules 6: its new generation lists no classification.
        self.db.execute('UPDATE climb_work SET completed_generation=4,queued_generation=4 WHERE id=%s', (work,))
        preparation.maintain_obsolete_access(self.db, clock=lambda: next(clock))
        self.assertEqual(self.receipt(needed)['obsolete'], 'rules6')
        self.assertTrue(done())
        self.assertEqual(preparation.maintain_obsolete_access(self.db, clock=lambda: next(clock)), {})


if __name__ == '__main__':
    unittest.main()
