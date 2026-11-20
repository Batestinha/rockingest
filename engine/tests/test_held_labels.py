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

    def test_nothing_held_changes_nothing_and_an_existing_label_is_not_read_again(self):
        candidate = {'subjectId': 's', 'errors': ['unfinished_subject:x']}
        with patch.object(assembly, 'held_roots', return_value=[]):
            assembly.label_held_roots(object(), 'v', candidate)
        self.assertEqual(candidate['errors'], ['unfinished_subject:x'])
        labelled = {'subjectId': 's', 'errors': ['source_review_held:r']}
        with patch.object(assembly, 'held_roots', side_effect=AssertionError('read again')):
            assembly.label_held_roots(object(), 'v', labelled)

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
          CREATE TEMP TABLE climb_requirements(id uuid PRIMARY KEY,version_id uuid,kind text,input jsonb,receipt jsonb);
          CREATE TEMP TABLE interpretation_units(id uuid PRIMARY KEY,version_id uuid,state text,settled_reason text);
        ''')
        self.version, self.subject, self.work = str(uuid4()), str(uuid4()), str(uuid4())
        self.db.execute('INSERT INTO climb_work VALUES(%s,%s,%s,3,4)', (self.work, self.version, self.subject))

    def root(self, state='complete', reason=HELD_PREFIX + 'interpretation_review_loop'):
        identifier = str(uuid4())
        self.db.execute('INSERT INTO interpretation_units VALUES(%s,%s,%s,%s)', (identifier, self.version, state, reason))
        return identifier

    def require(self, root, generation=4, receipt=None, kind='native'):
        from psycopg.types.json import Jsonb
        requirement = str(uuid4())
        self.db.execute('INSERT INTO climb_requirements VALUES(%s,%s,%s,%s,%s)',
                        (requirement, self.version, kind, Jsonb({'rootId': root}), Jsonb(receipt) if receipt else None))
        self.db.execute('INSERT INTO climb_dependencies(work_id,generation,requirement_id) VALUES(%s,%s,%s)', (self.work, generation, requirement))

    def test_the_held_root_its_open_requirement_names_is_said(self):
        held = self.root()
        self.require(held)
        self.assertEqual(assembly.held_roots(self.db, self.version, self.subject), [held])
        candidate = {'subjectId': self.subject, 'errors': ['unfinished_subject:' + self.subject]}
        assembly.label_held_roots(self.db, self.version, candidate)
        self.assertIn('source_review_held:' + held, candidate['errors'])

    def test_a_root_still_working_a_met_requirement_or_an_older_generation_is_not(self):
        self.require(self.root(state='running', reason=None))
        self.require(self.root(), receipt={'verified': True})
        self.require(self.root(), generation=2)
        self.assertEqual(assembly.held_roots(self.db, self.version, self.subject), [])


if __name__ == '__main__':
    unittest.main()
