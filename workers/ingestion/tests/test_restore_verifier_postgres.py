"""Exercise the native recovery verifier against explicit disposable role fixtures."""
from __future__ import annotations

import os
from pathlib import Path
import unittest

import psycopg

URL = os.environ.get('RESTORE_VERIFIER_TEST_DATABASE_URL')
if URL and (os.environ.get('TOPO_QA_DISPOSABLE') != '1' or
            'rockingest-unattended-native-database-20261001' not in URL):
    raise RuntimeError('The explicitly isolated native database is required')


@unittest.skipUnless(URL, 'RESTORE_VERIFIER_TEST_DATABASE_URL is unset')
class RestoreVerifierPostgresTest(unittest.TestCase):
    def test_current_schema_and_protected_approval_authority(self):
        source = (Path(__file__).parents[3] / 'ops/backup/verify-restored.sql').read_text()
        validation = source[source.index('DO $verification$'):source.index('SELECT count(*) >= 26')]
        ledger = source[source.index('SELECT count(*) >= 26'):source.index('\\gset')]
        with psycopg.connect(URL) as conn:
            for role in ('climbing_runtime', 'climbing_api', 'climbing_backup'):
                conn.execute(f'ALTER ROLE {role} NOLOGIN')
            conn.execute(validation)
            self.assertTrue(conn.execute(ledger).fetchone()[0])
            cases = [
                ('GRANT INSERT ON fact_decisions TO climbing_runtime', 'human approval or assignment authority'),
                ('GRANT INSERT ON approved_delivery_outbox TO climbing_runtime', 'human approval or assignment authority'),
                ('GRANT UPDATE(assignments) ON processing_settings TO climbing_runtime', 'human approval or assignment authority'),
                ('ALTER TABLE fact_decisions DISABLE TRIGGER immutable_fact_decision', 'unattended processing trigger'),
                ('ALTER TABLE source_pages DISABLE TRIGGER source_pages_receipted_purge', 'immutable evidence trigger'),
                ('ALTER TABLE runtime_review_completion_receipts DISABLE TRIGGER validate_runtime_review_receipt', 'native review receipt boundary'),
                ('GRANT EXECUTE ON FUNCTION rockingest_review_recovery_burst_candidates() TO PUBLIC', 'unreviewed execution privileges'),
            ]
            for mutation, reason in cases:
                with self.subTest(mutation=mutation):
                    conn.execute('SAVEPOINT forbidden_drift')
                    conn.execute(mutation)
                    with self.assertRaisesRegex(psycopg.Error, reason):
                        conn.execute(validation)
                    conn.execute('ROLLBACK TO SAVEPOINT forbidden_drift')
            conn.rollback()


if __name__ == '__main__':
    unittest.main()
