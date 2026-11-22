"""facts(subject_key) over all facts: the index place_positions._approved needs (19b, 2026-11-22)."""
import inspect
import unittest
from pathlib import Path

from rockingest_engine import db

MIGRATION = Path(db.__file__).with_name('migration_067.sql').read_text()


class TheIndex(unittest.TestCase):
    def test_it_covers_every_fact_and_is_a_no_op_where_it_was_built_live(self):
        self.assertIn('CREATE INDEX IF NOT EXISTS facts_subject ON facts (subject_key);', MIGRATION)
        self.assertNotIn('WHERE', MIGRATION.split('CREATE INDEX', 1)[1].split(';', 1)[0])
        self.assertIn('SELECT 67 WHERE NOT EXISTS', MIGRATION)

    def test_migrate_applies_it_after_066_and_records_67(self):
        source = inspect.getsource(db.migrate)
        self.assertGreaterEqual(db.SCHEMA_VERSION, 67)
        self.assertLess(source.index('migration_066.sql'), source.index('migration_067.sql'))
        self.assertIn('installed < 66', source)

    def test_subject_only_reads_remain_that_no_partial_index_serves(self):
        from rockingest_engine import source_map_figures
        self.assertIn('EXISTS(SELECT 1 FROM facts f WHERE f.subject_key=e.key) AS has_facts', inspect.getsource(source_map_figures))


if __name__ == '__main__':
    unittest.main()
