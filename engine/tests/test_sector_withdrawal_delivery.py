"""The whole-guide access statements a sector reading withdraws are delivered with its own facts (Cabo, 2026-11-20)."""
import os
import unittest
from urllib.parse import urlsplit
from uuid import uuid4

from rockingest_engine import access_reading, sector_access as access


@unittest.skipUnless(os.environ.get('ENGINE_DATABASE_URL'), 'isolated PostgreSQL required')
class WithdrawnWholeGuideAccessIsDelivered(unittest.TestCase):
    def setUp(self):
        import psycopg
        from psycopg.rows import dict_row
        url = urlsplit(os.environ['ENGINE_DATABASE_URL'])
        self.assertIn(url.hostname, ('localhost', '127.0.0.1', 'database-test'))
        self.db = psycopg.connect(os.environ['ENGINE_DATABASE_URL'], row_factory=dict_row)
        self.addCleanup(self.db.close)
        self.db.execute('''CREATE TEMP TABLE facts(id uuid PRIMARY KEY,version_id uuid,recipe text,ready boolean,superseded boolean,
            removed boolean,verification_note text,delivery_revision_id uuid,fact_sha256 text);
            CREATE TEMP TABLE decisions(fact_id uuid,fact_sha256 text);''')
        self.version = str(uuid4())

    def fact(self, recipe, *, removed=False, note=None, decided=False):
        identifier = str(uuid4())
        self.db.execute('INSERT INTO facts VALUES(%s,%s,%s,true,false,%s,%s,%s,%s)',
                        (identifier, self.version, recipe, removed, note, str(uuid4()), 'sha-' + identifier))
        if decided:
            self.db.execute('INSERT INTO decisions VALUES(%s,%s)', (identifier, 'sha-' + identifier))
        return identifier

    def test_its_own_facts_and_the_whole_guide_statements_it_withdrew(self):
        own = self.fact(access.RECIPE)
        withdrawn = self.fact(access_reading.RECIPE, removed=True, note=access.GONE)
        self.fact(access_reading.RECIPE, removed=True, note=access_reading.GONE)  # the guide reading's own: its own delivery
        self.fact(access_reading.RECIPE)  # a live whole-guide statement: never delivered by the sector reading
        self.fact(access_reading.RECIPE, removed=True, note=access.GONE, decided=True)  # already decided
        found = {str(r['id']) for r in access.delivery_pending(self.db, {'id': self.version})}
        self.assertEqual(found, {own, withdrawn})


if __name__ == '__main__':
    unittest.main()
