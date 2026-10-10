"""Manual capture and user cancellation share native workflow eligibility."""
import unittest
import psycopg
from psycopg.rows import dict_row
from capture_database_fixture import CaptureFixture,URL

@unittest.skipUnless(URL,'requires isolated migrated PostgreSQL')
class ManualMonitoringTests(CaptureFixture,unittest.TestCase):
    def test_manual_capture_can_claim_and_heartbeat_while_automatic_capture_is_off(self):
        source,manual=self.intake(status='paused',trigger='manual')
        self.intake(status='paused',trigger='scheduled')
        self.intake(status='archived',trigger='manual')
        self.assertIsNone(self.database.next_runnable_check_id('background'))
        self.assertEqual(self.database.next_runnable_check_id('foreground'),str(manual['id']))
        job=self.database.claim_next_check('foreground')
        self.assertEqual(job.trigger_kind,'manual');self.assertTrue(self.database.heartbeat_check(job))
        with psycopg.connect(URL,row_factory=dict_row) as conn:
            row=conn.execute('SELECT status,lease_expires_at,heartbeat_at FROM web_source_checks WHERE id=%s',[manual['id']]).fetchone()
            self.assertEqual(row['status'],'processing');self.assertIsNotNone(row['lease_expires_at']);self.assertIsNotNone(row['heartbeat_at'])
            self.assertIsNone(conn.execute('SELECT next_check_at FROM web_sources WHERE id=%s',[source]).fetchone()['next_check_at'])
            conn.execute("UPDATE source_automation_controls SET state='suspended' WHERE singleton")
        with self.assertRaisesRegex(psycopg.Error,'claim lost'):self.database.heartbeat_check(job)

    def test_cancelled_check_fences_its_owner_and_cannot_leave_hidden_queued_work(self):
        _,check=self.intake();job=self.database.claim_next_check('foreground')
        with psycopg.connect(URL.replace('climbing@','climbing_api@'),row_factory=dict_row) as conn:
            conn.execute("""UPDATE web_source_checks SET status='cancelled',completed_at=now(),
                lease_token=NULL,lease_expires_at=NULL,heartbeat_at=NULL WHERE id=%s""",[check['id']])
            self.assertEqual(conn.execute('SELECT state FROM workflow_runs WHERE id=%s',[check['workflow_run_id']]).fetchone()['state'],'superseded')
        with self.assertRaisesRegex(psycopg.Error,'claim lost'):self.database.heartbeat_check(job)
        self.database.release_workflow_claim()
        self.assertIsNone(self.database.next_runnable_check_id('foreground'))

if __name__=='__main__':unittest.main()
