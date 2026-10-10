"""Capture adapter against the complete migrated schema and real API/runtime roles."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row

from climbing_ingest_worker.capture_cleanup import RECIPE
from climbing_ingest_worker.capture_preparation import next_preparation, process_preparation, publish
from climbing_ingest_worker.evidence import file_sha256
from climbing_ingest_worker.workflow import transition

URL = os.environ.get('WORKFLOW_CAPTURE_TEST_DATABASE_URL')


@unittest.skipUnless(URL, 'requires isolated migrated workflow database')
class CaptureWorkflowTest(unittest.TestCase):
    def setUp(self):
        assert URL == 'postgresql://climbing@127.0.0.1/rockingest_workflow_test'
        class Database:
            def connect(self):
                return psycopg.connect(URL.replace('climbing@', 'climbing_runtime@'), row_factory=dict_row)
        self.db = Database()
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.owned_runs = []

    def tearDown(self):
        with self.db.connect() as conn:
            for run in self.owned_runs:
                state=conn.execute('SELECT state FROM workflow_runs WHERE id=%s',[run]).fetchone()['state']
                if state in ('active','suspended'):
                    transition(conn,'supersede',runId=str(run),reason='isolated_fixture_finished')

    def capture(self, pages=1):
        import pikepdf
        identity = str(uuid4())
        source = self.root/('input-'+identity+'.pdf')
        with pikepdf.Pdf.new() as pdf:
            for _ in range(pages):
                page = pdf.add_blank_page(page_size=(400, 500))
                page.Resources = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=pdf.make_indirect(
                    pikepdf.Dictionary(Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1, BaseFont=pikepdf.Name.Helvetica))))
                page.Contents = pdf.make_stream(b'BT /F1 14 Tf 25 450 Td (1 Sao Joao 6a+) Tj ET\n20 40 120 100 re S\n')
            pdf.docinfo['/Title'] = 'Isolated climbing evidence fixture ' + identity
            pdf.save(source)
        target = self.root/'captures'/identity/'received'
        digest = file_sha256(source)
        publish(source, target, digest)
        with psycopg.connect(URL.replace('climbing@', 'climbing_api@'), row_factory=dict_row) as conn:
            capture = conn.execute("""INSERT INTO source_captures(id,filename,media_type,input_sha256,size_bytes,received_path)
              VALUES(%s,'climbing.pdf','application/pdf',%s,%s,%s) RETURNING *""",
              [identity, digest, target.stat().st_size, str(target)]).fetchone()
            job = conn.execute("""INSERT INTO capture_preparation_jobs(capture_id,attempt,recipe_version)
              VALUES(%s,1,%s) RETURNING *""", [identity, RECIPE]).fetchone()
        self.owned_runs.append(capture['workflow_run_id'])
        return capture, job, target

    def test_real_promotion_atomically_registers_extraction_and_retains_original(self):
        capture, job, original = self.capture()
        self.assertEqual(process_preparation(self.db, str(job['id']), self.root, quantum_seconds=120), 'completed')
        with self.db.connect() as conn:
            preparation = conn.execute('SELECT * FROM workflow_tasks WHERE id=%s', [job['workflow_task_id']]).fetchone()
            extraction = conn.execute("SELECT * FROM workflow_tasks WHERE run_id=%s AND kind='source.extract'", [capture['workflow_run_id']]).fetchone()
            progress = conn.execute('SELECT * FROM workflow_progress WHERE run_id=%s', [capture['workflow_run_id']]).fetchone()
            receipt = conn.execute('SELECT * FROM source_cleanup_receipts WHERE job_id=%s', [job['id']]).fetchone()
        self.assertEqual(preparation['state'], 'completed')
        self.assertEqual(extraction['state'], 'ready')
        self.assertEqual(progress['remaining_tasks'], 2)
        self.assertEqual(progress['state'], 'active')
        self.assertEqual(receipt['input_sha256'], file_sha256(original))
        self.assertTrue(original.is_file())

    def test_old_owner_cannot_promote_after_file_publication_and_takeover(self):
        capture, job, original = self.capture()
        real_publish = publish
        def lose_owner(source, target, digest):
            real_publish(source, target, digest)
            # Expire the still-live owner at exactly the fsync/DB boundary.
            with psycopg.connect(URL) as admin:
                admin.execute("UPDATE workflow_tasks SET lease_expires_at=now()-interval '1 second' WHERE id=%s", [job['workflow_task_id']])
            with self.db.connect() as conn:
                transition(conn, 'reconcile')
        with patch('climbing_ingest_worker.capture_preparation.publish', side_effect=lose_owner):
            with self.assertRaisesRegex(psycopg.Error, 'claim lost'):
                process_preparation(self.db, str(job['id']), self.root, quantum_seconds=120)
        with self.db.connect() as conn:
            self.assertEqual(conn.execute('SELECT count(*) AS n FROM source_cleanup_receipts WHERE job_id=%s', [job['id']]).fetchone()['n'], 0)
            self.assertIsNone(conn.execute('SELECT source_document_id FROM source_captures WHERE id=%s', [capture['id']]).fetchone()['source_document_id'])
        self.assertEqual(process_preparation(self.db, str(job['id']), self.root, quantum_seconds=120), 'completed')
        self.assertTrue(original.is_file())
        with self.db.connect() as conn:
            self.assertEqual(conn.execute('SELECT count(*) AS n FROM source_cleanup_receipts WHERE job_id=%s', [job['id']]).fetchone()['n'], 1)
            task = conn.execute('SELECT state,attempt FROM workflow_tasks WHERE id=%s', [job['workflow_task_id']]).fetchone()
        self.assertEqual(task, {'state': 'completed', 'attempt': 2})

    def test_preparation_failure_is_visible_and_has_automatic_retry(self):
        from climbing_ingest_worker.capture_formats import PreparationError
        capture, job, original = self.capture()
        with patch('climbing_ingest_worker.capture_preparation.run_offline', side_effect=PreparationError('preparation_tool_failed')):
            with self.assertRaises(PreparationError):
                process_preparation(self.db, str(job['id']), self.root, quantum_seconds=120)
        with self.db.connect() as conn:
            task = conn.execute('SELECT * FROM workflow_tasks WHERE id=%s', [job['workflow_task_id']]).fetchone()
            incidents = conn.execute("SELECT * FROM workflow_events WHERE task_id=%s AND event='deferred'", [job['workflow_task_id']]).fetchall()
        self.assertEqual(task['state'], 'defective')
        self.assertEqual(task['reason'], 'preparation_tool_failed')
        self.assertEqual(incidents[0]['interruption_class'], 'defective')
        self.assertIsNotNone(task['available_at'])
        self.assertNotEqual(next_preparation(self.db), str(job['id']))
        self.assertTrue(original.is_file())


if __name__ == '__main__':
    unittest.main()
