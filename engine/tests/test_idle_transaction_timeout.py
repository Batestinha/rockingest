"""The engine role's idle-in-transaction safety net (migration_068, 19c, 2026-11-22)."""
import inspect
import os
import unittest
from pathlib import Path
from urllib.parse import urlsplit

from rockingest_engine import db

SQL = Path(db.__file__).with_name('migration_068.sql').read_text()


class TheMigration(unittest.TestCase):
    def test_it_sets_only_a_non_superusers_own_default_of_ten_minutes(self):
        self.assertIn("IF NOT (SELECT rolsuper FROM pg_roles WHERE rolname = current_user) THEN", SQL)
        self.assertIn("EXECUTE format('ALTER ROLE %I SET idle_in_transaction_session_timeout = %L', current_user, '10min');", SQL)
        self.assertIn('SELECT 68 WHERE NOT EXISTS', SQL)

    def test_migrate_applies_it_after_067(self):
        source = inspect.getsource(db.migrate)
        self.assertGreaterEqual(db.SCHEMA_VERSION, 68)
        self.assertLess(source.index('migration_067.sql'), source.index('migration_068.sql'))
        self.assertIn('installed < 67', source)


@unittest.skipUnless(os.environ.get('ENGINE_DATABASE_URL'), 'isolated PostgreSQL required')
class OnADatabase(unittest.TestCase):
    def test_a_non_superuser_gets_the_default_and_a_superuser_does_not(self):
        import psycopg
        from psycopg.rows import dict_row
        url = os.environ['ENGINE_DATABASE_URL']
        self.assertIn(urlsplit(url).hostname, ('localhost', '127.0.0.1', 'database-test'))
        with psycopg.connect(url, row_factory=dict_row, autocommit=True) as admin:
            admin.execute("DROP ROLE IF EXISTS idle_probe")
            admin.execute("CREATE ROLE idle_probe LOGIN PASSWORD 'p'")
            admin.execute("GRANT ALL ON SCHEMA public TO idle_probe")
            admin.execute("CREATE TABLE IF NOT EXISTS engine_schema(version integer PRIMARY KEY)")
            admin.execute("GRANT ALL ON engine_schema TO idle_probe")
            admin.execute(SQL)  # as a superuser: no role default set
            superuser = admin.execute("SELECT rolconfig FROM pg_roles WHERE rolname=current_user").fetchone()['rolconfig']
            self.assertFalse(any('idle_in_transaction' in c for c in (superuser or [])))
            parts = urlsplit(url)
            probe_url = parts._replace(netloc=f'idle_probe:p@{parts.hostname}').geturl()
            with psycopg.connect(probe_url, autocommit=True) as probe:
                probe.execute(SQL)
            config = admin.execute("SELECT rolconfig FROM pg_roles WHERE rolname='idle_probe'").fetchone()['rolconfig']
            self.assertIn('idle_in_transaction_session_timeout=10min', config)
            admin.execute("DROP OWNED BY idle_probe"); admin.execute("DROP ROLE idle_probe")


if __name__ == '__main__':
    unittest.main()
