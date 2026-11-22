"""A unit closed as replaced leaves its requirements to its replacement, and their climbs are judged again (19b).

2026-11-22: Vivendas (2) and Pedra Amarela (1) inventory-recheck requirements listed only units an identity handoff had
closed; nothing was open, nothing woke their climbs, and the requirements carry no rootId for the replacement's completion
to reach them.
"""
import inspect
import os
import unittest
from urllib.parse import urlsplit
from uuid import uuid4

from rockingest_engine import climb_requirements, interpretation


class TheHandoffRelinks(unittest.TestCase):
    def test_refresh_pending_handoffs_relinks_right_after_closing_the_old_unit(self):
        source = inspect.getsource(interpretation.refresh_pending_handoffs)
        closed = source.index("'replacedByIdentityHandoff':str(replacement)")
        self.assertGreater(source.index("relink_replaced(db,unit['version_id'],unit['id'],replacement)"), closed)


@unittest.skipUnless(os.environ.get('ENGINE_DATABASE_URL'), 'isolated PostgreSQL required')
class OnADatabase(unittest.TestCase):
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
          CREATE TEMP TABLE climb_work(id uuid PRIMARY KEY,state text,generation bigint DEFAULT 5,queued_generation bigint DEFAULT 5,
            completed_generation bigint DEFAULT 5,updated_at timestamptz);
          CREATE TEMP TABLE climb_requirements(id uuid PRIMARY KEY,version_id uuid,work_ids uuid[]);
          CREATE TEMP TABLE climb_dependencies(work_id uuid,generation bigint,requirement_id uuid,blocking boolean DEFAULT true);
        ''')
        self.version, self.old, self.new = str(uuid4()), str(uuid4()), str(uuid4())

    def climb(self, state='blocked'):
        identifier = str(uuid4())
        self.db.execute('INSERT INTO climb_work(id,state) VALUES(%s,%s)', (identifier, state))
        return identifier

    def requirement(self, climbs, *, version=None, units=None):
        identifier = str(uuid4())
        self.db.execute('INSERT INTO climb_requirements VALUES(%s,%s,%s::uuid[])', (identifier, version or self.version, units or [self.old]))
        for climb in climbs:
            self.db.execute('INSERT INTO climb_dependencies(work_id,generation,requirement_id) VALUES(%s,5,%s)', (climb, identifier))
        return identifier

    def generation(self, climb):
        return self.db.execute('SELECT generation FROM climb_work WHERE id=%s', (climb,)).fetchone()['generation']

    def test_the_requirement_lists_the_replacement_and_its_current_climb_is_judged_again(self):
        live, superseded, elsewhere = self.climb(), self.climb('superseded'), self.climb()
        requirement = self.requirement([live, superseded])
        other_version = self.requirement([elsewhere], version=str(uuid4()))
        self.assertEqual(climb_requirements.relink_replaced(self.db, self.version, self.old, self.new), [requirement])
        units = self.db.execute('SELECT work_ids FROM climb_requirements WHERE id=%s', (requirement,)).fetchone()['work_ids']
        self.assertEqual(sorted(map(str, units)), sorted([self.old, self.new]))
        self.assertEqual(self.generation(live), 6)
        self.assertEqual(self.generation(superseded), 5, 'a superseded climb is not judged again')
        self.assertEqual(self.generation(elsewhere), 5, "another version's requirement is untouched")
        untouched = self.db.execute('SELECT work_ids FROM climb_requirements WHERE id=%s', (other_version,)).fetchone()['work_ids']
        self.assertEqual(list(map(str, untouched)), [self.old])

    def test_it_relinks_once(self):
        live = self.climb()
        self.requirement([live])
        climb_requirements.relink_replaced(self.db, self.version, self.old, self.new)
        self.assertEqual(climb_requirements.relink_replaced(self.db, self.version, self.old, self.new), [])
        self.assertEqual(self.generation(live), 6, 'woken once')


if __name__ == '__main__':
    unittest.main()
