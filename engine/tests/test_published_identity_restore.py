"""A supervised restore re-commits a root's current revision with its published identities kept (sidecar-e7, 2026-11-22:
Penoita MAR26's repair ignored two of three explicit bindings; the engine's continuity rule restores them without a model)."""
import copy
import json
import unittest

from psycopg.types.json import Jsonb

from rockingest_engine import blobs, published_identity_restore as restore
from rockingest_engine.db import canonical, connect, uid
from test_interpretation_v2 import InterpretationPersistenceTests as Helpers


class ARestoreKeepsThePublishedIdentity(unittest.TestCase):
    setUpClass = classmethod(lambda cls: Helpers.setUpClass.__func__(cls))
    tearDownClass = classmethod(lambda cls: Helpers.tearDownClass.__func__(cls))
    setUp = Helpers.setUp
    tearDown = Helpers.tearDown
    fixture = Helpers.fixture
    execute = Helpers.execute
    next_work = Helpers.next_work
    accepted = Helpers.accepted

    def published_then_renamed(self):
        identifier, work, _packet, graph = self.fixture()
        self.execute(work, graph)
        review = self.next_work(identifier)
        self.execute(str(review['id']), self.accepted(review))
        with connect() as db:
            published = db.execute("""SELECT DISTINCT f.subject_key FROM interpretation_publications p JOIN facts f ON f.id=p.fact_id
                WHERE p.interpretation_id=%s AND p.target='entity:3'""", (identifier,)).fetchall()
            self.assertEqual(len(published), 1, 'the climb was published under one subject')
            key = str(published[0]['subject_key'])
            row = db.execute('SELECT * FROM interpretation_units WHERE id=%s', (identifier,)).fetchone()
            # A revision stored before continuity existed: the climb renamed, keyless, so its path projects a new subject.
            renamed = copy.deepcopy(graph)
            climb = next(e for e in renamed['entities'] if e['id'] == '3')
            climb.update(name='Alicate', existingKey=None)
            revision = uid()
            db.execute('''INSERT INTO interpretation_revisions(id,interpretation_id,parent_id,work_id,graph_blob,validation)
                VALUES(%s,%s,%s,%s,%s,%s)''', (revision, identifier, row['revision_id'], str(review['id']), blobs.put(canonical(renamed)), Jsonb([])))
            db.execute('UPDATE interpretation_units SET revision_id=%s WHERE id=%s', (revision, identifier))
            db.execute("""UPDATE units SET error_code='operator_held:test',retry_at=now()+interval '1 day'
                WHERE input->>'interpretationId'=%s AND receipt IS NULL""", (identifier,))
        return identifier, key, revision

    def test_preview_writes_nothing_and_apply_needs_its_hash(self):
        identifier, key, revision = self.published_then_renamed()
        with connect() as db:
            plan = restore.preview(db, identifier)
            db.rollback()
        self.assertEqual([(k['entity'], k['key']) for k in plan['kept']], [('3', key)])
        self.assertEqual(plan['revision'], revision)
        self.assertEqual(plan['refusedBy'], [])
        with connect() as db:
            with self.assertRaisesRegex(ValueError, 'restore_plan_changed'):
                restore.apply(db, identifier, 'not-the-hash', 'sidecar-e7')
            db.rollback()
        with connect() as db:
            with self.assertRaisesRegex(ValueError, 'restore_requires_approver'):
                restore.apply(db, identifier, plan['planHash'], '')
            db.rollback()

    def test_apply_commits_an_engine_revision_with_the_published_key_and_plans_the_review(self):
        identifier, key, revision = self.published_then_renamed()
        with connect() as db:
            plan = restore.preview(db, identifier)
            result = restore.apply(db, identifier, plan['planHash'], 'sidecar-e7')
        with connect() as db:
            row = db.execute('SELECT * FROM interpretation_units WHERE id=%s', (identifier,)).fetchone()
            self.assertNotEqual(str(row['revision_id']), revision)
            stored = db.execute('SELECT * FROM interpretation_revisions WHERE id=%s', (row['revision_id'],)).fetchone()
            self.assertEqual(str(stored['parent_id']), revision, 'the restore is a child of the revision it restores')
            graph = json.loads(blobs.read(stored['graph_blob']))
            self.assertEqual(next(e for e in graph['entities'] if e['id'] == '3')['existingKey'], key)
            self.assertEqual(next(e for e in graph['entities'] if e['id'] == '3')['name'], 'Alicate', 'nothing else changed')
            repair = db.execute('SELECT * FROM units WHERE id=%s', (result['repairWorkId'],)).fetchone()
            self.assertTrue(repair['receipt']['deterministic'])
            self.assertFalse(db.execute('SELECT 1 FROM agent_attempts WHERE unit_id=%s', (repair['id'],)).fetchone(), 'no model call')
            held = db.execute("""SELECT count(*) n FROM units WHERE input->>'interpretationId'=%s AND receipt ? 'replacedByIdentityRestore'""",
                              (identifier,)).fetchone()['n']
            self.assertEqual(held, len(plan['replaces']))
            self.assertTrue(db.execute("""SELECT 1 FROM units WHERE input->>'interpretationId'=%s AND receipt IS NULL
                AND kind='review_interpretation'""", (identifier,)).fetchone(), 'the ordinary review follows')
            self.assertTrue(db.execute('SELECT 1 FROM audit WHERE resource_id=%s AND action=%s', (identifier, restore.ACTION)).fetchone())


if __name__ == '__main__':
    unittest.main()
