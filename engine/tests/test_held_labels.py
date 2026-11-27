"""A climb already blocked by assembly still says a held reading holds it (2026-11-20: 452 climbs, 0 said it)."""
import inspect
import os
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4

from rockingest_engine import climb_assembly as assembly
from rockingest_engine.interpretation_budget import HELD_PREFIX


class TheLabelBesideOtherErrors(unittest.TestCase):
    def test_a_held_root_is_said_beside_the_assemblers_errors(self):
        candidate = {'subjectId': 's', 'errors': ['unfinished_subject:x', 'unfinished_media:x']}
        with patch.object(assembly, 'held_roots', return_value=['root-1']):
            assembly.label_held_roots(object(), 'v', candidate)
        self.assertEqual(candidate['errors'], ['source_review_held:root-1', 'unfinished_media:x', 'unfinished_subject:x'])

    def test_nothing_held_changes_nothing_and_another_held_reading_is_reported_once(self):
        candidate = {'subjectId': 's', 'errors': ['unfinished_subject:x']}
        with patch.object(assembly, 'held_roots', return_value=[]):
            assembly.label_held_roots(object(), 'v', candidate)
        self.assertEqual(candidate['errors'], ['unfinished_subject:x'])
        labelled = {'subjectId': 's', 'errors': ['source_review_held:r']}
        with patch.object(assembly, 'held_roots', return_value=['r', 's']):
            assembly.label_held_roots(object(), 'v', labelled)
        self.assertEqual(labelled['errors'], ['source_review_held:r', 'source_review_held:s'])

    def test_persist_labels_when_assembly_already_blocked_and_reads_holds_otherwise(self):
        source = inspect.getsource(assembly.persist_candidate)
        start = source.index("if not candidate['errors']:")
        branch = source[start:source.index('climb_location_not_established')]
        self.assertIn('processing_holds(', branch)
        self.assertIn("else:\n        label_held_roots(db, version['id'], candidate)", branch)


@unittest.skipUnless(os.environ.get('ENGINE_DATABASE_URL'), 'isolated PostgreSQL required')
class OnlyAHeldRootOpen(unittest.TestCase):
    """e7's case: a climb whose only open requirement is a held root shows source_review_held:<root>."""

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
          CREATE TEMP TABLE climb_work(id uuid PRIMARY KEY,version_id uuid,subject_id uuid,completed_generation integer,queued_generation integer);
          CREATE TEMP TABLE climb_dependencies(work_id uuid,generation integer,requirement_id uuid,blocking boolean DEFAULT true);
          CREATE TEMP TABLE climb_requirements(id uuid PRIMARY KEY,version_id uuid,kind text,input jsonb,receipt jsonb,state text);
          CREATE TEMP TABLE interpretation_units(id uuid PRIMARY KEY,version_id uuid,state text,settled_reason text);
        ''')
        self.version, self.subject, self.work = str(uuid4()), str(uuid4()), str(uuid4())
        self.db.execute('INSERT INTO climb_work VALUES(%s,%s,%s,3,4)', (self.work, self.version, self.subject))

    def root(self, state='complete', reason=HELD_PREFIX + 'interpretation_review_loop'):
        identifier = str(uuid4())
        self.db.execute('INSERT INTO interpretation_units VALUES(%s,%s,%s,%s)', (identifier, self.version, state, reason))
        return identifier

    def require(self, root, generation=4, receipt=None, kind='native', state='pending', blocking=True):
        from psycopg.types.json import Jsonb
        requirement = str(uuid4())
        self.db.execute('INSERT INTO climb_requirements VALUES(%s,%s,%s,%s,%s,%s)',
                        (requirement, self.version, kind, Jsonb({'rootId': root}), Jsonb(receipt) if receipt is not None else None, state))
        self.db.execute('INSERT INTO climb_dependencies(work_id,generation,requirement_id,blocking) VALUES(%s,%s,%s,%s)',
                        (self.work, generation, requirement, blocking))
        return requirement

    def test_the_held_root_its_open_requirement_names_is_said(self):
        held = self.root()
        self.require(held)
        self.assertEqual(assembly.held_roots(self.db, self.version, self.subject), [held])
        candidate = {'subjectId': self.subject, 'errors': ['unfinished_subject:' + self.subject]}
        assembly.label_held_roots(self.db, self.version, candidate)
        self.assertIn('source_review_held:' + held, candidate['errors'])

    def test_a_root_still_working_a_met_requirement_or_an_older_generation_is_not(self):
        self.require(self.root(state='running', reason=None))
        self.require(self.root(), state='verified', receipt={'verified': True})
        self.require(self.root(), generation=2)
        self.assertEqual(assembly.held_roots(self.db, self.version, self.subject), [])

    def test_a_revoked_receipt_exposes_only_the_current_blocking_hold(self):
        held = self.root()
        proof = {'workId': str(uuid4())}
        requirement = self.require(held, receipt=proof, state='blocked')
        self.require(self.root(), receipt=proof, state='blocked', generation=3)
        self.require(self.root(), receipt=proof, state='blocked', blocking=False)
        self.require(self.root(), receipt=proof, state='absent')
        self.assertEqual(assembly.held_roots(self.db, self.version, self.subject), [held],
                         'a retained receipt must expose its current revoked hold')
        self.db.execute("UPDATE climb_requirements SET state='verified' WHERE id=%s", (requirement,))
        self.assertEqual(assembly.held_roots(self.db, self.version, self.subject), [])
        self.assertEqual(self.db.execute('SELECT receipt FROM climb_requirements WHERE id=%s', (requirement,)).fetchone()['receipt'], proof)

    def test_old_idle_judgements_are_revisited_once_within_the_rollout(self):
        from rockingest_engine import climb_refresh

        self.db.execute('''
            CREATE TEMP TABLE sources(id uuid PRIMARY KEY,retired_at timestamptz,scope text,reading_policy text,
                climb_workflow text,climb_rollout_subjects uuid[]);
            CREATE TEMP TABLE versions(id uuid PRIMARY KEY,source_id uuid,current boolean);
            CREATE TEMP TABLE climb_source_rebuilds(source_id uuid,released_at timestamptz);
            CREATE TEMP TABLE climb_work_events(version_id uuid,event_key text,PRIMARY KEY(version_id,event_key));
            ALTER TABLE climb_work ADD COLUMN state text DEFAULT 'blocked', ADD COLUMN blocker jsonb DEFAULT '[]',
                ADD COLUMN generation integer DEFAULT 3, ADD COLUMN updated_at timestamptz, ADD COLUMN assembly_id uuid;
            ALTER TABLE climb_requirements ADD COLUMN reason text;
        ''')
        source = str(uuid4())
        self.db.execute("INSERT INTO sources VALUES(%s,NULL,'source',NULL,'requirements-v1',%s)",
                        (source, [self.subject]))
        self.db.execute('INSERT INTO versions VALUES(%s,%s,true)', (self.version, source))
        self.db.execute('UPDATE climb_work SET assembly_id=%s,queued_generation=3', (str(uuid4()),))
        held = self.root()
        requirement = self.require(held, generation=3, receipt={'workId': str(uuid4())}, state='blocked')
        self.db.execute("UPDATE climb_requirements SET reason='native_proof_revoked' WHERE id=%s", (requirement,))
        other = str(uuid4())
        self.db.execute('''INSERT INTO climb_work(id,version_id,subject_id,completed_generation,queued_generation,assembly_id)
            VALUES(%s,%s,%s,3,3,%s)''', (other,self.version,str(uuid4()),str(uuid4())))
        self.db.execute('INSERT INTO climb_dependencies VALUES(%s,3,%s,true)', (other,requirement))
        self.db.execute('INSERT INTO climb_source_rebuilds VALUES(%s,NULL)', (source,))
        climb_refresh.rejudge_revoked_holds(self.db)
        self.assertEqual(self.db.execute('SELECT count(*) n FROM climb_work_events').fetchone()['n'], 0)
        self.db.execute('UPDATE climb_source_rebuilds SET released_at=now()')

        with patch.object(climb_refresh, 'HOLDS_PER_TICK', 1):
            climb_refresh.rejudge_revoked_holds(self.db)
            self.assertEqual(self.db.execute('SELECT generation FROM climb_work WHERE id=%s',
                                             (self.work,)).fetchone()['generation'], 4)
            # Its ordinary judgement may have another reason to block even after this one-time wake.
            self.db.execute('UPDATE climb_work SET completed_generation=4,queued_generation=4 WHERE id=%s', (self.work,))
            self.db.execute('INSERT INTO climb_dependencies VALUES(%s,4,%s,true)', (self.work,requirement))
            climb_refresh.rejudge_revoked_holds(self.db)
            climb_refresh.rejudge_revoked_holds(self.db)
        rows = self.db.execute('SELECT id,generation FROM climb_work').fetchall()
        self.assertEqual({str(r['id']): r['generation'] for r in rows}, {self.work: 4, other: 3})
        self.assertEqual(self.db.execute('SELECT count(*) n FROM climb_work_events').fetchone()['n'], 2)


if __name__ == '__main__':
    unittest.main()
