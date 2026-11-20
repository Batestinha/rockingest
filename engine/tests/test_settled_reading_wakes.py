"""A sector's settled reading judges its access-held climbs again, once, so their approach question can be asked."""
import inspect
import os
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4

from psycopg.types.json import Jsonb

from rockingest_engine import sector_access


@unittest.skipUnless(os.environ.get('ENGINE_DATABASE_URL'), 'isolated PostgreSQL required')
class OnceAfterTheReadingSettles(unittest.TestCase):
    def setUp(self):
        import psycopg
        from psycopg.rows import dict_row
        url = urlsplit(os.environ['ENGINE_DATABASE_URL'])
        self.assertIn(url.hostname, ('localhost', '127.0.0.1', 'database-test'))
        self.assertEqual(url.path, '/rockingest_test')
        self.db = psycopg.connect(os.environ['ENGINE_DATABASE_URL'], row_factory=dict_row)
        self.addCleanup(self.db.close)
        self.db.execute("SET statement_timeout='5s'")
        self.db.execute('''CREATE TEMP TABLE climb_work(id uuid PRIMARY KEY,version_id uuid,subject_id uuid,state text,blocker jsonb,
              generation integer,updated_at timestamptz);
            CREATE TEMP TABLE audit(id bigserial,actor_id uuid,action text,resource_id uuid,details jsonb,created_at timestamptz DEFAULT now());''')
        self.version, self.members = {'id': str(uuid4())}, [str(uuid4()), str(uuid4())]

    def climb(self, subject, state='blocked', blocker=('sector_access_incomplete:approach,parking_connection:sector-1',), version=None):
        identifier = str(uuid4())
        self.db.execute('INSERT INTO climb_work VALUES(%s,%s,%s,%s,%s,1,now())',
                        (identifier, version or self.version['id'], subject, state, Jsonb(list(blocker))))
        return identifier

    def generation(self, identifier):
        return self.db.execute('SELECT generation FROM climb_work WHERE id=%s', (identifier,)).fetchone()['generation']

    def wake(self, resource):
        with patch('rockingest_engine.climb_omission_evidence.sector_members', return_value={*self.members, 'not-a-uuid'}), \
                patch('rockingest_engine.db.audit', side_effect=lambda db, actor, action, res, details: db.execute(
                    'INSERT INTO audit(action,resource_id,details) VALUES(%s,%s,%s)', (action, res, Jsonb(details)))):
            return sector_access.wake_held(self.db, self.version, {}, 'node', resource, {'reading': resource})

    def test_only_this_sector_s_access_held_climbs_wake_and_only_once(self):
        held = [self.climb(m) for m in self.members]
        other_hold = self.climb(self.members[0], blocker=('unfinished_media:x',))
        imported = self.climb(self.members[1], state='imported', blocker=())
        elsewhere = self.climb(str(uuid4()))
        other_version = self.climb(self.members[0], version=str(uuid4()))
        reading = str(uuid4())
        self.assertEqual(self.wake(reading), 2)
        self.assertEqual([self.generation(c) for c in held], [2, 2])
        self.assertEqual([self.generation(c) for c in (other_hold, imported, elsewhere, other_version)], [1, 1, 1, 1])
        self.assertIsNone(self.wake(reading), 'once per settled reading')
        self.assertEqual([self.generation(c) for c in held], [2, 2])
        self.assertEqual(self.wake(str(uuid4())), 2, 'a new reading of the sector wakes them again')


class WiredWhereReadingsSettle(unittest.TestCase):
    def test_apply_wakes_a_paced_few_sectors_and_a_newly_unstated_sector_wakes_too(self):
        apply = inspect.getsource(sector_access.apply)
        self.assertIn('if woke >= MOST_WOKEN_PER_PASS:', apply)
        self.assertIn('elif wake_held(', apply)
        self.assertLess(apply.index('unit, confirmed = settled'), apply.index('wake_held('))
        due = inspect.getsource(sector_access.due)
        self.assertIn('if not_stated(db, version, key, place, context, blocked) and blocked:', due)


if __name__ == '__main__':
    unittest.main()
