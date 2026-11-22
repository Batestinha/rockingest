"""The guide's own arrangement is never held as a legacy projection (19j; ingestion quality, 2026-11-22: Peninha's area
2996e7f9, arranged 2026-11-21 13:21 and approved 13:50, stayed not ready and held its three sectors out of every positions
pass while the run was active, 52 climbs on sector_access_incomplete; sectubaraog's four sectors the same since 11-04)."""
import os
import unittest
from urllib.parse import urlsplit
from uuid import uuid4

from rockingest_engine import interpretation, source_guides
from rockingest_engine import knowledge as k


@unittest.skipUnless(os.environ.get('ENGINE_DATABASE_URL'), 'isolated PostgreSQL required')
class TheArrangementIsNoLegacyProjection(unittest.TestCase):
    def setUp(self):
        import psycopg
        from psycopg.rows import dict_row
        url = urlsplit(os.environ['ENGINE_DATABASE_URL'])
        self.assertIn(url.hostname, ('localhost', '127.0.0.1', 'database-test'))
        self.db = psycopg.connect(os.environ['ENGINE_DATABASE_URL'], row_factory=dict_row)
        self.addCleanup(self.db.close)
        self.db.execute('''CREATE TEMP TABLE facts(id uuid PRIMARY KEY,version_id uuid,recipe text,ready boolean,superseded boolean DEFAULT false,
                removed boolean DEFAULT false,inherited_decision_id uuid,fact_sha256 text);
            CREATE TEMP TABLE decisions(id uuid PRIMARY KEY,fact_id uuid,decision text,request_id uuid);
            CREATE TEMP TABLE decision_requests(id uuid PRIMARY KEY,state text,input jsonb);''')
        self.version = str(uuid4())

    def fact(self, recipe, ready=True, approved=False, removed=False):
        identifier = str(uuid4())
        self.db.execute('INSERT INTO facts(id,version_id,recipe,ready,removed,fact_sha256) VALUES(%s,%s,%s,%s,%s,%s)',
                        (identifier, self.version, recipe, ready, removed, identifier))
        if approved:
            self.db.execute("INSERT INTO decisions VALUES(%s,%s,'approved',NULL)", (str(uuid4()), identifier))
        return identifier

    def ready(self, identifier):
        return self.db.execute('SELECT ready FROM facts WHERE id=%s', (identifier,)).fetchone()['ready']

    def test_an_unapproved_arrangement_is_never_held_and_a_legacy_projection_still_is(self):
        arrangement = self.fact(source_guides.RECIPE)
        legacy = self.fact('source-understanding-v2')
        current = self.fact(k.RECIPE)
        approved_legacy = self.fact('source-understanding-v2', approved=True)
        interpretation.hold_legacy_projections(self.db, self.version)
        self.assertTrue(self.ready(arrangement), 'the arrangement is not a legacy projection')
        self.assertFalse(self.ready(legacy), 'an unapproved legacy projection is held as before')
        self.assertTrue(self.ready(current))
        self.assertTrue(self.ready(approved_legacy))

    def test_an_approved_arrangement_the_hold_caught_is_ready_again(self):
        # Peninha 021bb45d: held before its approval, approved later, and never ready again.
        caught = self.fact(source_guides.RECIPE, ready=False, approved=True)
        unapproved = self.fact(source_guides.RECIPE, ready=False)
        retired = self.fact(source_guides.RECIPE, ready=False, approved=True, removed=True)
        interpretation.hold_legacy_projections(self.db, self.version)
        self.assertTrue(self.ready(caught))
        self.assertFalse(self.ready(unapproved), 'only an approved one: an unapproved arrangement waits for its delivery')
        self.assertFalse(self.ready(retired), 'a removed fact stays as it is')


if __name__ == '__main__':
    unittest.main()
