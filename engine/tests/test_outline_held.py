"""An outline whose reading spent its rounds unverified holds its climbs, and they say so (Blairwitch Woods, 2026-11-20)."""
import inspect
import os
import unittest
from urllib.parse import urlsplit
from uuid import uuid4

from rockingest_engine import climb_work, guide_outline as outline


@unittest.skipUnless(os.environ.get('ENGINE_DATABASE_URL'), 'isolated PostgreSQL required')
class HeldNotPending(unittest.TestCase):
    def setUp(self):
        import psycopg
        from psycopg.rows import dict_row
        url = urlsplit(os.environ['ENGINE_DATABASE_URL'])
        self.assertIn(url.hostname, ('localhost', '127.0.0.1', 'database-test'))
        self.assertEqual(url.path, '/rockingest_test')
        self.db = psycopg.connect(os.environ['ENGINE_DATABASE_URL'], row_factory=dict_row)
        self.addCleanup(self.db.close)
        self.db.execute('''CREATE TEMP TABLE climb_requirements(id uuid PRIMARY KEY,version_id uuid,kind text,state text,reason text,receipt jsonb);
            CREATE TEMP TABLE units(id uuid PRIMARY KEY,version_id uuid,kind text,receipt jsonb);
            CREATE TEMP TABLE climb_work(id uuid PRIMARY KEY,version_id uuid,state text,blocker jsonb,generation integer,
              completed_generation integer,updated_at timestamptz);''')
        self.version = str(uuid4())
        outline._held_checked['at'] = None

    def requirement(self, state='blocked', reason=outline.UNVERIFIED, version=None):
        self.db.execute('INSERT INTO climb_requirements VALUES(%s,%s,%s,%s,%s,NULL)',
                        (str(uuid4()), version or self.version, outline.REQUIREMENT, state, reason))

    def climb(self, blocker='["guide_outline_pending"]', state='waiting', generation=2, completed=2, version=None):
        identifier = str(uuid4())
        self.db.execute('INSERT INTO climb_work VALUES(%s,%s,%s,%s::jsonb,%s,%s,now())',
                        (identifier, version or self.version, state, blocker, generation, completed))
        return identifier

    def test_held_only_when_its_rounds_are_spent_and_none_is_open(self):
        self.assertIsNone(outline.held(self.db, self.version), 'never held')
        self.requirement()
        self.assertEqual(outline.held(self.db, self.version), f'{outline.UNVERIFIED}:{self.version}')
        self.db.execute('INSERT INTO units VALUES(%s,%s,%s,NULL)', (str(uuid4()), self.version, outline.READ))
        self.assertIsNone(outline.held(self.db, self.version), 'a round is open again: pending')

    def test_climbs_judged_before_the_hold_are_judged_again_once(self):
        self.requirement()
        stale = self.climb()
        queued = self.climb(generation=3, completed=2)
        other_version = str(uuid4())
        elsewhere = self.climb(version=other_version)
        self.requirement(state='pending', reason=None, version=other_version)
        self.assertEqual(outline.maintain_held(self.db, clock=lambda: 0), 1)
        self.assertEqual(outline.maintain_held(self.db, clock=lambda: 1), 0, 'paced')
        generations = {r['id']: r['generation'] for r in self.db.execute('SELECT id::text,generation FROM climb_work').fetchall()}
        self.assertEqual((generations[stale], generations[queued], generations[elsewhere]), (3, 3, 2))


class Wired(unittest.TestCase):
    def test_a_climb_of_a_held_outline_is_blocked_with_its_reason_and_maintenance_relabels(self):
        source = inspect.getsource(climb_work._complete)
        self.assertIn("outline_held = guide_outline.held(db, version['id'])", source)
        self.assertIn("Jsonb([outline_held or 'guide_outline_pending'])", source)
        self.assertIn("guarded(db, 'outline_held', maintain_held_outlines)", inspect.getsource(climb_work.maintain))


if __name__ == '__main__':
    unittest.main()
