"""Capture recovery uses the fully migrated schema, immutable attempts and real roles."""
from pathlib import Path
import unittest
from unittest.mock import patch
import psycopg
import test_capture_workflow_postgres as fixture
from climbing_ingest_worker import workflow
from climbing_ingest_worker.capture_preparation import next_preparation,process_preparation
from climbing_ingest_worker.capture_formats import PreparationError
from climbing_ingest_worker.capture_cleanup import PDF_SYNTAX_REPAIR_VERSION,PDF_TEXT_LAYER_VALIDATION_VERSION
from climbing_ingest_worker.cleanup_ocr_plugin import TEXT_LAYER_ASSEMBLY_VERSION
URL=fixture.URL

@unittest.skipUnless(URL,'requires isolated migrated workflow database')
class CaptureQueueTest(unittest.TestCase):
    setUp=fixture.CaptureWorkflowTest.setUp
    tearDown=fixture.CaptureWorkflowTest.tearDown
    capture=fixture.CaptureWorkflowTest.capture

    def test_current_failed_attempt_remains_recoverable_without_a_new_queue_row(self):
        capture,job,_=self.capture()
        for code in ['pdf_invalid','pdf_unsupported_text_layer','pdf_adopted_text_missing','pdf_visual_mismatch']:
            with self.subTest(code=code):
                with psycopg.connect(URL) as admin:
                    admin.execute('UPDATE workflow_tasks SET available_at=now() WHERE id=%s',[job['workflow_task_id']])
                self.assertEqual(next_preparation(self.db),str(job['id']))
                with patch('climbing_ingest_worker.capture_preparation.run_offline',side_effect=PreparationError(code)):
                    with self.assertRaises(PreparationError):process_preparation(self.db,str(job['id']),self.root,quantum_seconds=120)
                self.assertIsNone(next_preparation(self.db),'the configured retry delay must apply')
                with self.db.connect() as conn:
                    native=conn.execute('SELECT checkpoint FROM capture_preparation_jobs WHERE id=%s',[job['id']]).fetchone()['checkpoint']
                    task=conn.execute('SELECT state,reason,interruption_class FROM workflow_tasks WHERE id=%s',[job['workflow_task_id']]).fetchone()
                    self.assertEqual(task,{'state':'defective','reason':code,'interruption_class':'defective'})
                    self.assertEqual(native['syntaxRepairVersion'],PDF_SYNTAX_REPAIR_VERSION)
                    self.assertEqual(native['textLayerValidationVersion'],PDF_TEXT_LAYER_VALIDATION_VERSION)
                    self.assertEqual(native['textLayerAssemblyVersion'],TEXT_LAYER_ASSEMBLY_VERSION)
        with psycopg.connect(URL) as admin:
            admin.execute('UPDATE workflow_tasks SET available_at=now() WHERE id=%s',[job['workflow_task_id']])
        self.assertEqual(next_preparation(self.db),str(job['id']))
        self.assertEqual(process_preparation(self.db,str(job['id']),self.root,quantum_seconds=120),'completed')
        with self.db.connect() as conn:
            self.assertEqual(conn.execute('SELECT count(*) AS n FROM capture_preparation_jobs WHERE capture_id=%s',[capture['id']]).fetchone()['n'],1)
            self.assertEqual(conn.execute('SELECT count(*) AS n FROM workflow_attempts WHERE task_id=%s',[job['workflow_task_id']]).fetchone()['n'],5)

    def test_lost_preparation_executor_releases_its_session_owner(self):
        _,job,_=self.capture()
        with patch('climbing_ingest_worker.capture_preparation.Path',side_effect=SystemExit(137)):
            with self.assertRaises(SystemExit):process_preparation(self.db,str(job['id']),self.root,quantum_seconds=120)
        with self.db.connect() as conn:
            row=conn.execute("SELECT state,extract(epoch FROM lease_expires_at-now()) AS seconds FROM capture_preparation_jobs WHERE id=%s",[job['id']]).fetchone()
        self.assertEqual(row['state'],'running');self.assertGreater(row['seconds'],240)
        self.assertEqual(next_preparation(self.db),str(job['id']))

    def test_completed_capture_cannot_reenter_selection_or_claim(self):
        _,job,_=self.capture()
        self.assertEqual(process_preparation(self.db,str(job['id']),self.root,quantum_seconds=120),'completed')
        self.assertIsNone(next_preparation(self.db))
        with patch('climbing_ingest_worker.capture_preparation.run_offline',side_effect=AssertionError('completed preparation repeated')):
            self.assertIsNone(process_preparation(self.db,str(job['id']),self.root))

    def test_cancelled_workflow_preserves_the_native_record_without_selection(self):
        capture,job,_=self.capture()
        with self.db.connect() as conn:
            conn.execute("UPDATE source_captures SET state='cancelled' WHERE id=%s",[capture['id']])
            self.assertEqual(conn.execute('SELECT state FROM workflow_runs WHERE id=%s',[capture['workflow_run_id']]).fetchone()['state'],'superseded')
        self.assertIsNone(next_preparation(self.db))
        self.assertIsNone(process_preparation(self.db,str(job['id']),self.root))

    def test_a_second_domain_attempt_cannot_replace_immutable_workflow_history(self):
        capture,_,_=self.capture()
        with self.assertRaisesRegex(psycopg.Error,'preparation retries'),self.db.connect() as conn:
            conn.execute("INSERT INTO capture_preparation_jobs(capture_id,attempt,recipe_version) VALUES(%s,2,'capture-cleanup-v2')",[capture['id']])

    def test_capture_that_finishes_after_selection_is_not_claimed_again(self):
        _,job,_=self.capture();selected=next_preparation(self.db)
        process_preparation(self.db,str(job['id']),self.root,quantum_seconds=120)
        self.assertIsNone(process_preparation(self.db,selected,self.root,quantum_seconds=120))
        with self.db.connect() as conn:
            self.assertEqual(conn.execute('SELECT count(*) AS n FROM source_cleanup_receipts WHERE job_id=%s',[job['id']]).fetchone()['n'],1)

if __name__=='__main__':unittest.main()
