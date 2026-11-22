"""A dry outline read (19j; ingestion quality / sidecar-e7, 2026-11-22): the READ with the current rules over a version's
current inputs, for the rock-label parity before any re-adoption. Normal prompt and provider path; its commit keeps the
receipt and one audit only, and nothing that plans, holds or requires outline work ever sees it."""
import inspect
import os
import unittest
from unittest import mock
from urllib.parse import urlsplit
from uuid import uuid4

from psycopg.types.json import Jsonb

from rockingest_engine import guide_outline as outline
from rockingest_engine.fact_revisions import wire_digest


class ACommitKeepsTheReceiptOnly(unittest.TestCase):
    def test_a_dry_read_is_stored_and_audited_and_nothing_else(self):
        calls, audits = [], []

        class Db:
            def execute(self, sql, params=None):
                calls.append(sql.split()[0] + ' ' + sql.split()[1])
                return type('R', (), {'fetchone': lambda s: {'id': 'v'}, 'fetchall': lambda s: []})()
        unit = {'id': 'u', 'version_id': 'v', 'kind': outline.READ,
                'input': {outline.DRY: True, 'rulesSha256': 'r', 'inputSha256': 'i', 'round': 0}}
        with mock.patch.object(outline, 'audit', lambda db, actor, action, resource, details: audits.append(action)), \
                mock.patch('rockingest_engine.climb_assembly.request', side_effect=AssertionError('no climb is woken')):
            outline.commit(Db(), unit, {'nodes': [{'id': 'a'}], 'legacy': [], 'summary': ''})
        self.assertEqual(calls, ['SELECT *', 'UPDATE units'])
        self.assertEqual(audits, [outline.DRY_AUDIT])

    def test_every_query_that_plans_holds_or_requires_outline_work_leaves_dry_units_out(self):
        for function in (outline.requirement, outline.held, outline.maintain_held, outline.retry, outline.ensure):
            self.assertIn('NOT_DRY', inspect.getsource(function), function.__name__)


@unittest.skipUnless(os.environ.get('ENGINE_DATABASE_URL'), 'isolated PostgreSQL required')
class OnRealSql(unittest.TestCase):
    def setUp(self):
        import psycopg
        from psycopg.rows import dict_row
        url = urlsplit(os.environ['ENGINE_DATABASE_URL'])
        self.assertIn(url.hostname, ('localhost', '127.0.0.1', 'database-test'))
        self.db = psycopg.connect(os.environ['ENGINE_DATABASE_URL'], row_factory=dict_row)
        self.addCleanup(self.db.close)
        self.db.execute('''CREATE TEMP TABLE units(id uuid PRIMARY KEY,version_id uuid,kind text,input_key text,input jsonb,
                receipt jsonb,ordinal bigserial,completed_at timestamptz);
            CREATE TEMP TABLE versions(id uuid PRIMARY KEY,current boolean);
            CREATE TEMP TABLE guide_outlines(version_id uuid,policy text,outline jsonb);
            CREATE TEMP TABLE audit(id bigserial,actor_id uuid,action text,resource_id uuid,details jsonb,created_at timestamptz DEFAULT now());
            CREATE TEMP TABLE climb_requirements(id uuid PRIMARY KEY,version_id uuid,resource_key text,kind text,input_sha256 text,
                input jsonb,work_ids uuid[],state text DEFAULT 'pending',receipt jsonb,reason text,updated_at timestamptz);''')
        self.a, self.b = str(uuid4()), str(uuid4())
        for version in (self.a, self.b):
            self.db.execute('INSERT INTO versions VALUES(%s,true)', (version,))
        self.inputs = mock.patch.object(outline, 'inputs', lambda db, version: {'guide': str(version['id']), 'legacyPlaces': []})
        self.inputs.start()
        self.addCleanup(self.inputs.stop)

    def plan(self, apply=False, plan_hash=None):
        return outline.plan_dry(self.db, [self.a, self.b], 'ingestion quality', 'req', apply=apply, plan_hash=plan_hash)

    def test_one_dry_read_at_a_time_and_only_with_the_previews_plan_hash(self):
        preview = self.plan()
        self.assertEqual((preview['next'], preview['planned']), (self.a, None))
        with self.assertRaises(ValueError):
            self.plan(apply=True, plan_hash='other')
        first = self.plan(apply=True, plan_hash=preview['planHash'])
        self.assertTrue(first['planned'])
        self.assertEqual(self.plan()['waiting'], self.a, 'nothing else is planned while one is open')
        self.db.execute('UPDATE units SET receipt=%s WHERE id=%s', (Jsonb({'nodes': []}), first['planned']))
        after = self.plan()
        self.assertEqual((after['next'], after['done']), (self.b, [self.a]))
        dry = self.db.execute('SELECT input FROM units WHERE id=%s', (first['planned'],)).fetchone()['input']
        self.assertEqual((dry[outline.DRY], dry['rulesSha256']), (True, wire_digest(outline.RULES)))

    def test_the_outline_requirement_and_the_first_read_never_see_a_dry_unit(self):
        version = {'id': self.a}
        dry = outline.plan_dry(self.db, [self.a], 'q', 'r', apply=True, plan_hash=outline.plan_dry(self.db, [self.a], 'q', 'r')['planHash'])['planned']
        real = outline.add_unit(self.db, self.a, outline.READ, 'sha:0', {'round': 0})
        requirement = outline.requirement(self.db, version)
        self.assertEqual([str(w) for w in requirement['work_ids']], [str(real)])
        self.assertNotIn(dry, [str(w) for w in requirement['work_ids']])
        # ensure() still plans the first real read of a version that only has a dry one.
        self.db.execute('DELETE FROM units WHERE id=%s', (real,))
        with mock.patch.object(outline, 'adopted', lambda db, v: None), mock.patch.object(outline, 'requirement',
                                                                                         lambda db, v: {'receipt': None}):
            outline.ensure(self.db, version)
        reads = self.db.execute("SELECT input_key FROM units WHERE version_id=%s AND kind=%s ORDER BY ordinal", (self.a, outline.READ)).fetchall()
        self.assertEqual(len(reads), 2)
        self.assertTrue(reads[1]['input_key'].endswith(':0') and not reads[1]['input_key'].startswith('dry:'))

    def test_the_diff_compares_places_by_kind_name_and_parent(self):
        nodes = [{'id': 'r', 'kind': 'REGION', 'name': 'Pedra Amarela', 'parentId': None},
                 {'id': 's', 'kind': 'SECTOR', 'name': 'Boulder Caos', 'parentId': 'r'}]
        self.db.execute('INSERT INTO guide_outlines VALUES(%s,%s,%s)', (self.a, outline.POLICY, Jsonb({'nodes': nodes})))
        planned = outline.plan_dry(self.db, [self.a], 'q', 'r', apply=True, plan_hash=outline.plan_dry(self.db, [self.a], 'q', 'r')['planHash'])['planned']
        fixed = [nodes[0], {'id': 's2', 'kind': 'SECTOR', 'name': 'Pedra Amarela', 'parentId': 'r'}]
        self.db.execute('UPDATE units SET receipt=%s WHERE id=%s', (Jsonb({'nodes': fixed}), planned))
        with mock.patch.object(outline, 'adopted', lambda db, v: self.db.execute('SELECT * FROM guide_outlines WHERE version_id=%s', (v,)).fetchone()):
            diff = outline.dry_diff(self.db, self.a)
        self.assertFalse(diff['identical'])
        self.assertEqual(diff['removed'], [('SECTOR', 'Boulder Caos', 'Pedra Amarela')])
        self.assertEqual(diff['added'], [('SECTOR', 'Pedra Amarela', 'Pedra Amarela')])


if __name__ == '__main__':
    unittest.main()
