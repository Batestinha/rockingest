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
            CREATE TEMP TABLE units(id uuid PRIMARY KEY,version_id uuid,kind text,receipt jsonb,input_key text,input jsonb,
              ordinal bigserial);
            CREATE TEMP TABLE audit(id bigserial,actor_id uuid,action text,resource_id uuid,details jsonb,created_at timestamptz DEFAULT now());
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
        self.db.execute('INSERT INTO units(id,version_id,kind) VALUES(%s,%s,%s)', (str(uuid4()), self.version, outline.READ))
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


    def test_an_operator_retry_reads_a_held_outline_afresh_on_its_own_round_keys(self):
        from unittest.mock import patch
        self.requirement()
        self.db.execute("INSERT INTO units(id,version_id,kind,receipt,input_key,input) VALUES(%s,%s,%s,'{}',%s,%s)",
                        (str(uuid4()), self.version, outline.READ, 'old:11', '{"inputSha256": "old"}'))
        held = self.climb(blocker=f'["{outline.UNVERIFIED}:{self.version}"]', state='blocked')
        with patch.object(outline, 'inputs', return_value={'legacyPlaces': [], 'pages': 2}):
            unit = outline.retry(self.db, {'id': self.version}, 'e7', 'request-1')
            read = self.db.execute('SELECT input_key,input FROM units WHERE id=%s', (unit,)).fetchone()
            self.assertTrue(read['input_key'].endswith(':r1:0'), read['input_key'])
            self.assertEqual((read['input']['round'], read['input']['retry']), (0, 1))
            self.assertIsNone(outline.held(self.db, self.version), 'a round is open: pending again')
            self.assertEqual(self.db.execute('SELECT generation FROM climb_work WHERE id=%s', (held,)).fetchone()['generation'], 3)
            audit = self.db.execute('SELECT details FROM audit WHERE action=%s', (outline.RETRIED,)).fetchone()['details']
            self.assertEqual((audit['by'], audit['retry'], audit['inputChanged']), ('e7', 1, True))
            with self.assertRaises(ValueError):
                outline.retry(self.db, {'id': self.version}, 'e7', 'request-2')


class RetryRounds(unittest.TestCase):
    def commit(self, errors, retry=2):
        from unittest.mock import patch
        added = []

        class Db:
            def execute(self, sql, params=None):
                class R:
                    def fetchone(self):
                        return {'id': 'v', 'source_id': 's'}
                return R()
        read = {'id': 'u3', 'version_id': 'v', 'kind': outline.READ, 'input': {
            'policy': outline.POLICY, 'round': 3, 'outlineInput': {'legacyPlaces': []}, 'inputSha256': 'sha', 'retry': retry,
            'previous': {'nodes': [], 'legacy': [], 'summary': ''}, 'findings': []}}
        with patch.object(outline, 'add_unit', side_effect=lambda db, v, kind, key, data: added.append((kind, key, data))), \
                patch.object(outline, 'audit'), patch.object(outline, 'requirement'), \
                patch.object(outline, 'merge', return_value={'nodes': [], 'legacy': [], 'summary': ''}), \
                patch.object(outline, 'structural_errors', return_value=errors), \
                patch('rockingest_engine.climb_assembly.request'):
            outline.commit(Db(), read, {'changedNodes': [], 'removedNodeIds': [], 'changedLegacy': [], 'summary': '', 'provider': {}})
        return added

    def test_a_retry_s_rounds_never_meet_the_spent_ones(self):
        ((kind, key, data),) = self.commit(['node:x: a rule'])
        self.assertEqual((kind, key, data['retry']), (outline.READ, 'sha:r2:4', 2))
        ((kind, key, data),) = self.commit([])
        self.assertEqual((kind, data['retry']), (outline.VERIFY, 2), 'its review carries the retry to the next round')
        ((kind, key, data),) = self.commit(['node:x: a rule'], retry=None)
        self.assertEqual(key, 'sha:4', 'the first reading keeps its keys')
        self.assertNotIn('retry', data)


class Wired(unittest.TestCase):
    def test_a_climb_of_a_held_outline_is_blocked_with_its_reason_and_maintenance_relabels(self):
        source = inspect.getsource(climb_work._complete)
        self.assertIn("outline_held = guide_outline.held(db, version['id'])", source)
        self.assertIn("Jsonb([outline_held or 'guide_outline_pending'])", source)
        self.assertIn("guarded(db, 'outline_held', maintain_held_outlines)", inspect.getsource(climb_work.maintain))


if __name__ == '__main__':
    unittest.main()
