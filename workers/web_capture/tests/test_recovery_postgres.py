"""Capture retries retain one task, pinned settings and checkpoints past old attempt caps."""
import unittest
import psycopg
from psycopg.rows import dict_row
from capture_database_fixture import CaptureFixture,URL

@unittest.skipUnless(URL,'requires isolated migrated PostgreSQL')
class CaptureRecoveryTests(CaptureFixture,unittest.TestCase):
    def test_failed_capture_resumes_the_same_pinned_checkpoint_after_cooldown(self):
        source,check=self.intake(settings={'startUrl':'https://capture.example.invalid/pinned','crawlConfig':{'maxPages':5}})
        job=self.database.claim_next_check('foreground')
        checkpoint={'pages':[],'queue':['https://capture.example.invalid/remaining']}
        self.database.save_checkpoint(job,checkpoint)
        for attempt in range(1,5):
            self.assertEqual(job.attempt_count,attempt)
            self.database.fail_check(job,RuntimeError('Isolated temporary capture outage'))
            self.database.release_workflow_claim()
            self.assertIsNone(self.database.next_runnable_check_id('foreground'),'Retry delay prevents a busy loop')
            with psycopg.connect(URL,row_factory=dict_row) as conn:
                conn.execute("UPDATE workflow_tasks SET available_at=now() WHERE id=%s",[check['workflow_task_id']])
                conn.execute("UPDATE web_sources SET monitoring_status='paused' WHERE id=%s",[source])
            self.assertIsNone(self.database.next_runnable_check_id('foreground'))
            with psycopg.connect(URL) as conn:
                conn.execute("""UPDATE web_sources SET monitoring_status='active',crawl_config_json='{"maxPages":1}',
                  next_check_at=now()+interval '30 days' WHERE id=%s""",[source])
            job=self.database.claim_next_check('foreground')
            self.assertEqual(job.check_id,str(check['id']))
            self.assertEqual(job.start_url,'https://capture.example.invalid/pinned')
            self.assertEqual(job.crawl_config,{'maxPages':5});self.assertEqual(self.database.load_checkpoint(job),checkpoint)
        self.assertEqual(job.attempt_count,5)
        with psycopg.connect(URL,row_factory=dict_row) as conn:
            self.assertEqual(conn.execute('SELECT count(*) AS n FROM web_source_checks WHERE web_source_id=%s',[source]).fetchone()['n'],1)
            self.assertEqual(conn.execute('SELECT count(*) AS n FROM workflow_attempts WHERE task_id=%s',[check['workflow_task_id']]).fetchone()['n'],5)
