"""Qualify native URL retry and checkpoint retention in an isolated database."""
import os
import unittest
import uuid
from contextlib import contextmanager
from urllib.parse import urlsplit
from unittest.mock import patch

import psycopg
from psycopg.rows import dict_row

from climbing_web_capture.db import WebCaptureDatabase


@unittest.skipUnless(os.getenv('WEB_CAPTURE_TEST_DATABASE_URL'), 'requires isolated PostgreSQL')
class CaptureRecoveryTests(unittest.TestCase):
    def test_failed_capture_resumes_the_same_pinned_checkpoint_after_cooldown(self):
        url = os.environ['WEB_CAPTURE_TEST_DATABASE_URL']
        self.assertEqual(urlsplit(url).path, '/rockingest_unattended_final')
        self.assertEqual(os.environ.get('TOPO_QA_DISPOSABLE'), '1')
        database = WebCaptureDatabase(url)
        source, check = str(uuid.uuid4()), str(uuid.uuid4())
        with psycopg.connect(url, row_factory=dict_row) as admin:
            @contextmanager
            def borrowed_connection():
                yield admin
            # Every worker transaction is a native savepoint within one outer
            # fixture transaction. Immutable provenance rolls back as a whole.
            borrowed = patch.object(database, 'connect', side_effect=borrowed_connection)
            borrowed.start()
            try:
                admin.execute("""INSERT INTO web_sources(id,display_name,start_url,normalized_url,check_interval_minutes)
                  VALUES(%s,'Isolated retry fixture',%s,%s,43200)""", [source, f'https://retry.example.invalid/{source}', f'https://retry.example.invalid/{source}'])
                admin.execute("""INSERT INTO web_source_checks(id,web_source_id,trigger_kind,settings_snapshot_json)
                  VALUES(%s,%s,'initial','{"startUrl":"https://retry.example.invalid/pinned","crawlConfig":{"maxPages":5}}')""", [check, source])
                job = database.claim_next_check('foreground')
                self.assertEqual(job.check_id, check)
                checkpoint = {'pages': [], 'remaining': ['https://retry.example.invalid/remaining']}
                database.save_checkpoint(job, checkpoint)
                database.fail_check(job, RuntimeError('Isolated temporary capture outage'))
                self.assertTrue(admin.execute("""SELECT next_check_at<=now()+interval '24 hours'
                  AS bounded FROM web_sources WHERE id=%s""", [source]).fetchone()['bounded'])
                database.enqueue_due_checks()
                self.assertIsNone(database.next_runnable_check_id('foreground'), 'Cooldown prevents a busy retry loop')
                admin.execute("UPDATE web_source_checks SET completed_at=now()-interval '25 hours' WHERE id=%s", [check])
                admin.execute("UPDATE web_sources SET monitoring_status='paused' WHERE id=%s", [source])
                database.enqueue_due_checks()
                self.assertEqual(admin.execute('SELECT status FROM web_source_checks WHERE id=%s', [check]).fetchone()['status'], 'failed')
                admin.execute("""UPDATE web_sources SET monitoring_status='active', crawl_config_json='{"maxPages":1}',
                  next_check_at=now()+interval '30 days' WHERE id=%s""", [source])
                database.enqueue_due_checks()
                retry = database.claim_next_check('foreground')
                self.assertEqual(retry.check_id, check)
                self.assertEqual(retry.start_url, 'https://retry.example.invalid/pinned')
                self.assertEqual(retry.crawl_config, {'maxPages': 5})
                self.assertEqual(retry.attempt_count, 1)
                self.assertEqual(database.load_checkpoint(retry), checkpoint)
                # An expired final lease receives the same bounded cooldown.
                admin.execute("""UPDATE web_source_checks SET attempt_count=3, lease_expires_at=now()-interval '1 hour'
                  WHERE id=%s""", [check])
                self.assertIsNone(database.claim_next_check('foreground'))
                self.assertEqual(admin.execute('SELECT status FROM web_source_checks WHERE id=%s', [check]).fetchone()['status'], 'failed')
                self.assertTrue(admin.execute("""SELECT next_check_at<=now()+interval '24 hours'
                  AS bounded FROM web_sources WHERE id=%s""", [source]).fetchone()['bounded'])
            finally:
                borrowed.stop()
                admin.rollback()
