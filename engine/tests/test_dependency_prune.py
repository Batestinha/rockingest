"""climb_dependencies keeps only rows a reader can reach (19b, 2026-11-22): a completion prunes below itself, a bump does
not, and a dependency event wakes only current listers, never a superseded or withdrawn climb.

1.56M rows on 2026-11-22, 88% below their work's completed_generation (never read; pruned by hand, 1,377,813 rows).
"""
import inspect
import os
import unittest
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from rockingest_engine import climb_work, db as engine_db

MIGRATION = Path(engine_db.__file__).with_name('migration_067.sql').read_text()
TRIGGER = MIGRATION[MIGRATION.index('CREATE OR REPLACE FUNCTION climb_dependencies_prune_completed'):MIGRATION.index('INSERT INTO engine_schema')]


class TheShape(unittest.TestCase):
    def test_only_an_advancing_completion_prunes_and_only_below_it(self):
        self.assertIn('AFTER UPDATE OF completed_generation ON climb_work', TRIGGER)
        self.assertIn('WHEN (NEW.completed_generation > OLD.completed_generation)', TRIGGER)
        self.assertIn('DELETE FROM climb_dependencies WHERE work_id=NEW.id AND generation<NEW.completed_generation;', TRIGGER)
        self.assertIn('DROP TRIGGER IF EXISTS climb_work_prune_completed ON climb_work;', TRIGGER)

    def test_changed_never_wakes_a_superseded_or_withdrawn_climb(self):
        self.assertIn("AND w.state NOT IN ('superseded','withdrawn')", inspect.getsource(climb_work.changed))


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
          CREATE TEMP TABLE versions(id uuid PRIMARY KEY,current boolean);
          CREATE TEMP TABLE climb_work(id uuid PRIMARY KEY,version_id uuid,subject_id uuid,climb_id text,state text,
            generation bigint DEFAULT 0,queued_generation bigint DEFAULT 0,completed_generation bigint DEFAULT 0,
            updated_at timestamptz);
          CREATE TEMP TABLE climb_requirements(id uuid PRIMARY KEY,kind text,input jsonb DEFAULT '{}',work_ids uuid[]);
          CREATE TEMP TABLE climb_dependencies(work_id uuid,generation bigint,requirement_id uuid,blocking boolean DEFAULT true,
            PRIMARY KEY(work_id,generation,requirement_id));
          CREATE TEMP TABLE units(id uuid PRIMARY KEY,input jsonb,receipt jsonb,kind text);
          CREATE TEMP TABLE climb_work_events(version_id uuid,event_key text,PRIMARY KEY(version_id,event_key));
        ''')
        self.db.execute(TRIGGER)
        self.version = str(uuid4())
        self.db.execute('INSERT INTO versions VALUES(%s,true)', (self.version,))

    def work(self, state='blocked', completed=0):
        identifier = str(uuid4())
        self.db.execute('INSERT INTO climb_work(id,version_id,subject_id,state,generation,queued_generation,completed_generation) '
                        'VALUES(%s,%s,%s,%s,%s,%s,%s)', (identifier, self.version, str(uuid4()), state, completed, completed, completed))
        return identifier

    def edge(self, work, generation, unit):
        requirement = str(uuid4())
        self.db.execute("INSERT INTO climb_requirements(id,kind,work_ids) VALUES(%s,'native',%s::uuid[])", (requirement, [unit]))
        self.db.execute('INSERT INTO climb_dependencies(work_id,generation,requirement_id) VALUES(%s,%s,%s)', (work, generation, requirement))

    def generations(self, work):
        return sorted({r['generation'] for r in self.db.execute('SELECT generation FROM climb_dependencies WHERE work_id=%s', (work,))})

    def test_a_bump_keeps_the_previous_generation_readable(self):
        work, unit = self.work(completed=3), str(uuid4())
        self.edge(work, 3, unit)
        self.db.execute('UPDATE climb_work SET generation=generation+1,queued_generation=4 WHERE id=%s', (work,))
        self.assertEqual(self.generations(work), [3])

    def test_a_completion_prunes_below_itself_and_keeps_its_own_edges(self):
        work, unit = self.work(completed=3), str(uuid4())
        for generation in (1, 2, 3, 4):
            self.edge(work, generation, unit)
        self.db.execute('UPDATE climb_work SET completed_generation=greatest(completed_generation,4) WHERE id=%s', (work,))
        self.assertEqual(self.generations(work), [4])
        self.db.execute('UPDATE climb_work SET completed_generation=greatest(completed_generation,2) WHERE id=%s', (work,))
        self.assertEqual(self.generations(work), [4], 'completed_generation never goes back, so nothing more is pruned')

    def test_after_a_prune_a_unit_wakes_only_its_current_listers(self):
        unit = str(uuid4())
        self.db.execute("INSERT INTO units VALUES(%s,'{}','{\"done\":true}','climb_assess')", (unit,))
        old_lister, current_lister, superseded = self.work(completed=1), self.work(completed=1), self.work('superseded', completed=1)
        other = str(uuid4())
        self.edge(old_lister, 1, unit)
        self.edge(old_lister, 2, other)
        self.edge(current_lister, 2, unit)
        self.edge(superseded, 2, unit)
        self.db.execute('UPDATE climb_work SET generation=2,queued_generation=2,completed_generation=2 WHERE id IN (%s,%s,%s)',
                        (old_lister, current_lister, superseded))
        self.assertEqual(self.generations(old_lister), [2])
        climb_work.changed(self.db, self.version, unit_id=unit)
        woken = {r['id'] for r in self.db.execute('SELECT id::text id FROM climb_work WHERE generation>completed_generation')}
        self.assertEqual(woken, {current_lister})


if __name__ == '__main__':
    unittest.main()
