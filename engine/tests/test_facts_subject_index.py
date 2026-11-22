"""facts(subject_key) over all facts: the index place_positions._approved needs (19b, 2026-11-22)."""
import inspect
import unittest
from pathlib import Path

from rockingest_engine import db, place_positions

MIGRATION = Path(db.__file__).with_name('migration_067.sql').read_text()


class TheIndex(unittest.TestCase):
    def test_it_covers_every_fact_and_is_a_no_op_where_it_was_built_live(self):
        self.assertIn('CREATE INDEX IF NOT EXISTS facts_subject ON facts (subject_key);', MIGRATION)
        self.assertNotIn('WHERE', MIGRATION.split('CREATE INDEX', 1)[1].split(';', 1)[0])
        self.assertIn('SELECT 67 WHERE NOT EXISTS', MIGRATION)

    def test_migrate_applies_it_after_066_and_records_67(self):
        source = inspect.getsource(db.migrate)
        self.assertEqual(db.SCHEMA_VERSION, 67)
        self.assertLess(source.index('migration_066.sql'), source.index('migration_067.sql'))
        self.assertIn('installed < 66', source)

    def test_the_approved_probe_needs_it_it_reads_superseded_facts_too(self):
        source = inspect.getsource(place_positions._approved)
        self.assertIn('f.subject_key=%s', source)
        self.assertNotIn('superseded', source)


if __name__ == '__main__':
    unittest.main()
