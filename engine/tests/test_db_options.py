"""A caller's PGOPTIONS reaches engine sessions, so a read-only preview is read-only."""
import os
import unittest
from unittest.mock import patch

from rockingest_engine import db


class SessionOptionsTests(unittest.TestCase):
    def setUp(self):
        if not os.environ.get('ENGINE_DATABASE_URL'):
            raise unittest.SkipTest('Requires the isolated producer database')

    def test_a_read_only_pgoptions_makes_engine_sessions_read_only(self):
        # 2026-11-19: the explicit options parameter made libpq ignore PGOPTIONS entirely.
        with patch.dict(os.environ, {'PGOPTIONS': '-c default_transaction_read_only=on'}):
            conn = db._open(5000)
        try:
            self.assertEqual(conn.execute('SHOW default_transaction_read_only').fetchone()['default_transaction_read_only'], 'on')
            self.assertEqual(conn.execute('SHOW statement_timeout').fetchone()['statement_timeout'], '5s')
        finally:
            conn.close()

    def test_without_pgoptions_sessions_stay_writable(self):
        with patch.dict(os.environ, {}):
            os.environ.pop('PGOPTIONS', None)
            conn = db._open(5000)
        try:
            self.assertEqual(conn.execute('SHOW default_transaction_read_only').fetchone()['default_transaction_read_only'], 'off')
        finally:
            conn.close()
