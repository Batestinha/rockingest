"""migration_058 can run again on a database that already has its objects (19b, 2026-11-22)."""
import re
import unittest
from pathlib import Path

from rockingest_engine import db

SQL = Path(db.__file__).with_name('migration_058.sql').read_text()


class Idempotent(unittest.TestCase):
    def test_every_create_and_added_column_is_guarded(self):
        self.assertEqual(re.findall(r'^CREATE (?:UNIQUE )?(?:TABLE|INDEX) (?!IF NOT EXISTS)\S+', SQL, re.M), [])
        self.assertEqual(re.findall(r' ADD COLUMN (?!IF NOT EXISTS)\S+', SQL), [])

    def test_the_constraint_swap_and_the_seed_rows_run_again(self):
        self.assertIn('DROP CONSTRAINT IF EXISTS model_routing_decisions_mode_check;', SQL)
        self.assertIn('VALUES(1,now()) ON CONFLICT (id) DO NOTHING;', SQL)
        self.assertIn('SELECT 58 WHERE NOT EXISTS(SELECT 1 FROM engine_schema WHERE version=58);', SQL)


if __name__ == '__main__':
    unittest.main()
