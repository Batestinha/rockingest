"""Superseded capture attempts cannot re-enter selection or claim."""
import os
from pathlib import Path
import unittest
from unittest.mock import patch
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row
from climbing_ingest_worker.capture_preparation import next_preparation, process_preparation
from climbing_ingest_worker.capture_cleanup import (PDF_SYNTAX_REPAIR_VERSION,
    PDF_TEXT_LAYER_VALIDATION_VERSION)
from climbing_ingest_worker.cleanup_ocr_plugin import TEXT_LAYER_ASSEMBLY_VERSION

URL = os.environ.get('STALE_QUEUE_TEST_DATABASE_URL')


@unittest.skipUnless(URL, 'requires isolated stale queue database')
class CaptureQueueTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        assert URL == 'postgresql://postgres@127.0.0.1/stale_queue_test'
        cls.schema = 'capture_queue_' + uuid4().hex
        with psycopg.connect(URL, autocommit=True) as conn:
            conn.execute('CREATE SCHEMA ' + cls.schema)
        class Database:
            def connect(self):
                return psycopg.connect(URL, options='-csearch_path=' + cls.schema, row_factory=dict_row)
        cls.db = Database()
        with cls.db.connect() as conn:
            conn.execute("""
                CREATE TABLE source_captures(id uuid PRIMARY KEY,state text,updated_at timestamptz,
                    received_path text DEFAULT '/unused');
                CREATE TABLE capture_preparation_jobs(id uuid PRIMARY KEY,capture_id uuid,attempt int,state text,
                    created_at timestamptz DEFAULT now(),completed_at timestamptz DEFAULT now()-interval '2 days',
                    lease_expires_at timestamptz,lease_token uuid,error_code text,
                    last_dispatched_at timestamptz,
                    checkpoint jsonb NOT NULL DEFAULT '{}');
                CREATE FUNCTION rockingest_automation_allowed() RETURNS boolean LANGUAGE sql AS $$ SELECT true $$;
            """)
            conn.execute((Path(__file__).resolve().parents[3]/'db/migrations/075_preparation_claim_ownership.sql').read_text())

    @classmethod
    def tearDownClass(cls):
        with psycopg.connect(URL, autocommit=True) as conn:
            conn.execute('DROP SCHEMA ' + cls.schema + ' CASCADE')

    def setUp(self):
        with self.db.connect() as conn:
            conn.execute('TRUNCATE source_captures,capture_preparation_jobs')

    def capture(self, state='failed', job_state='failed'):
        capture, job = uuid4(), uuid4()
        with self.db.connect() as conn:
            conn.execute('INSERT INTO source_captures(id,state) VALUES(%s,%s)', [capture,state])
            conn.execute('INSERT INTO capture_preparation_jobs(id,capture_id,attempt,state) VALUES(%s,%s,1,%s)', [job,capture,job_state])
        return capture, job

    def test_current_failed_attempt_remains_recoverable(self):
        _, job = self.capture()
        self.assertEqual(next_preparation(self.db), str(job))

    def test_lost_preparation_executor_releases_its_session_owner(self):
        _, job = self.capture(state='queued', job_state='queued')
        # Lose the process immediately after its real PostgreSQL claim commits.
        # No graceful cleanup runs; the scheduler must eventually rediscover it.
        with patch('climbing_ingest_worker.capture_preparation.Path', side_effect=SystemExit(137)):
            with self.assertRaises(SystemExit):
                process_preparation(self.db, str(job), Path('/unused'), quantum_seconds=120)
        with self.db.connect() as conn:
            row=conn.execute("""SELECT state,extract(epoch FROM lease_expires_at-now()) AS seconds
                FROM capture_preparation_jobs WHERE id=%s""",[job]).fetchone()
        self.assertEqual(row['state'],'running')
        self.assertEqual(next_preparation(self.db),str(job),'the process-owned guard was released despite the future timestamp')
        self.assertLessEqual(row['seconds'],300,'a dead bounded executor must become runnable within five minutes')
        with self.db.connect() as conn:
            conn.execute("UPDATE capture_preparation_jobs SET lease_expires_at=now()-interval '1 second' WHERE id=%s",[job])
        self.assertEqual(next_preparation(self.db),str(job))

    def test_new_repair_version_retries_recent_invalid_pdf_only_once(self):
        _, job = self.capture()
        with self.db.connect() as conn:
            conn.execute("UPDATE capture_preparation_jobs SET completed_at=now(),error_code='pdf_invalid' WHERE id=%s", [job])
        self.assertEqual(next_preparation(self.db), str(job))
        with self.db.connect() as conn:
            conn.execute("UPDATE capture_preparation_jobs SET checkpoint=jsonb_build_object('syntaxRepairVersion',%s::text) WHERE id=%s",
                [PDF_SYNTAX_REPAIR_VERSION,job])
        self.assertIsNone(next_preparation(self.db))
        process_preparation(self.db, str(job), Path('/unused'))
        with self.db.connect() as conn:
            self.assertIsNone(conn.execute('SELECT lease_token FROM capture_preparation_jobs WHERE id=%s',[job]).fetchone()['lease_token'])
            conn.execute("UPDATE capture_preparation_jobs SET checkpoint='{}',error_code='pdf_visual_mismatch' WHERE id=%s", [job])
        self.assertIsNone(next_preparation(self.db))
        with self.db.connect() as conn:
            conn.execute("UPDATE capture_preparation_jobs SET completed_at=now()-interval '2 days' WHERE id=%s", [job])
        self.assertEqual(next_preparation(self.db), str(job))

    def test_new_text_validation_retries_recent_layer_failure_only_once(self):
        _, job = self.capture()
        for code in ['pdf_unsupported_text_layer', 'pdf_adopted_text_missing']:
            with self.subTest(code=code):
                with self.db.connect() as conn:
                    conn.execute("""UPDATE capture_preparation_jobs SET completed_at=now(),error_code=%s,
                        checkpoint=jsonb_build_object('textLayerValidationVersion',%s::text,
                          'textLayerAssemblyVersion','previous-assembly') WHERE id=%s""",
                        [code, PDF_TEXT_LAYER_VALIDATION_VERSION, job])
                self.assertEqual(next_preparation(self.db), str(job))
                with self.db.connect() as conn:
                    conn.execute("""UPDATE capture_preparation_jobs SET checkpoint=jsonb_build_object(
                        'textLayerValidationVersion',%s::text,'textLayerAssemblyVersion',%s::text) WHERE id=%s""",
                        [PDF_TEXT_LAYER_VALIDATION_VERSION,TEXT_LAYER_ASSEMBLY_VERSION,job])
                self.assertIsNone(next_preparation(self.db))
                process_preparation(self.db, str(job), Path('/unused'))
                with self.db.connect() as conn:
                    self.assertIsNone(conn.execute('SELECT lease_token FROM capture_preparation_jobs WHERE id=%s',[job]).fetchone()['lease_token'])

    def test_terminal_capture_is_neither_selected_nor_claimed(self):
        for state in ['promoted','expanded','cancelled']:
            with self.subTest(state=state):
                _, job = self.capture(state)
                self.assertIsNone(next_preparation(self.db))
                process_preparation(self.db, str(job), Path('/unused'))
                with self.db.connect() as conn:
                    self.assertEqual(conn.execute('SELECT state FROM capture_preparation_jobs WHERE id=%s',[job]).fetchone()['state'], 'failed')

    def test_newer_attempt_keeps_old_failure_as_history(self):
        capture, old = self.capture()
        newer = uuid4()
        with self.db.connect() as conn:
            conn.execute("INSERT INTO capture_preparation_jobs(id,capture_id,attempt,state) VALUES(%s,%s,2,'succeeded')", [newer,capture])
        self.assertIsNone(next_preparation(self.db))
        process_preparation(self.db, str(old), Path('/unused'))
        with self.db.connect() as conn:
            self.assertEqual([r['state'] for r in conn.execute('SELECT state FROM capture_preparation_jobs ORDER BY attempt')], ['failed','succeeded'])

    def test_capture_that_finishes_after_selection_is_not_claimed(self):
        capture, job = self.capture()
        self.assertEqual(next_preparation(self.db), str(job))
        with self.db.connect() as conn:
            conn.execute("UPDATE source_captures SET state='promoted' WHERE id=%s", [capture])
        process_preparation(self.db, str(job), Path('/unused'))
        with self.db.connect() as conn:
            self.assertIsNone(conn.execute('SELECT lease_token FROM capture_preparation_jobs WHERE id=%s',[job]).fetchone()['lease_token'])


if __name__ == '__main__':
    unittest.main()
