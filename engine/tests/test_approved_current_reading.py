"""place_positions._approved: an approval vouches for the subject's CURRENT reading only (19b, 2026-11-22).

A retired identity's approval (only on superseded or removed facts) no longer counts; an approval a re-read fact
inherited (inherited_decision_id) does. Live parity before the change: ~340 subjects lost approval, all retired
identities (0 person approvals, 0 current facts, 0 inheritance gaps; ingestion quality, sidecar-e7 approved)."""
import inspect
import os
import unittest
from urllib.parse import urlsplit
from uuid import uuid4

from rockingest_engine import place_positions as pp


class TheProbe(unittest.TestCase):
    def test_it_reads_current_facts_and_inherited_approvals(self):
        source = inspect.getsource(pp._approved)
        self.assertIn('NOT f.superseded AND NOT f.removed', source)
        self.assertIn("d.decision='approved' AND (d.fact_id=f.id OR d.id=f.inherited_decision_id)", source)
        self.assertNotIn('JOIN decisions d ON d.fact_id=f.id', source)


@unittest.skipUnless(os.environ.get('ENGINE_DATABASE_URL'), 'isolated PostgreSQL required')
class OnTheCurrentReading(unittest.TestCase):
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
          CREATE TEMP TABLE facts(id uuid PRIMARY KEY,version_id uuid,subject_key text,superseded boolean DEFAULT false,
            removed boolean DEFAULT false,inherited_decision_id uuid);
          CREATE TEMP TABLE decisions(id uuid PRIMARY KEY,fact_id uuid,decision text);
        ''')
        self.version = str(uuid4())

    def fact(self, subject, *, superseded=False, removed=False, inherited=None):
        identifier = str(uuid4())
        self.db.execute('INSERT INTO facts VALUES(%s,%s,%s,%s,%s,%s)',
                        (identifier, self.version, subject, superseded, removed, inherited))
        return identifier

    def decide(self, fact, decision='approved'):
        identifier = str(uuid4())
        self.db.execute('INSERT INTO decisions VALUES(%s,%s,%s)', (identifier, fact, decision))
        return identifier

    def test_a_retired_identitys_approval_no_longer_counts(self):
        self.decide(self.fact('s-retired', superseded=True))
        self.decide(self.fact('s-retired', removed=True))
        self.fact('s-retired')  # a current fact of the subject, never approved itself
        self.assertFalse(pp._approved(self.db, self.version, 's-retired'))
        self.decide(self.fact('s-gone', superseded=True))
        self.assertFalse(pp._approved(self.db, self.version, 's-gone'))

    def test_an_approval_inherited_by_a_current_fact_counts(self):
        decision = self.decide(self.fact('s-reread', superseded=True))
        self.fact('s-reread', inherited=decision)
        self.assertTrue(pp._approved(self.db, self.version, 's-reread'))

    def test_a_current_facts_own_approval_counts_and_a_rejection_does_not(self):
        self.decide(self.fact('s-own'))
        self.assertTrue(pp._approved(self.db, self.version, 's-own'))
        self.decide(self.fact('s-rejected'), 'rejected')
        self.assertFalse(pp._approved(self.db, self.version, 's-rejected'))
        self.assertFalse(pp._approved(self.db, str(uuid4()), 's-own'), 'another version')


if __name__ == '__main__':
    unittest.main()
