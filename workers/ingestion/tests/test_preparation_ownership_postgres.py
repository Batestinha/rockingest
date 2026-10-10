"""Exercise a real committed claim and SIGKILL in an isolated PostgreSQL server."""
import multiprocessing
import os
from pathlib import Path
import signal
import time
import unittest
from unittest.mock import patch

import test_capture_queue_postgres as capture_queue
from climbing_ingest_worker.capture_preparation import next_preparation, process_preparation, require_lease
from climbing_ingest_worker.capture_formats import PreparationError


@unittest.skipUnless(capture_queue.URL, 'requires isolated stale queue database')
class PreparationOwnershipTest(unittest.TestCase):
    setUp=capture_queue.CaptureQueueTest.setUp
    tearDown=capture_queue.CaptureQueueTest.tearDown
    capture=capture_queue.CaptureQueueTest.capture

    def start_claim(self, job=None):
        if job is None:
            _, row, _ = self.capture();job=row['id']
        context = multiprocessing.get_context('fork')
        reader, writer = context.Pipe(duplex=False)

        def claim():
            reader.close()
            def after_commit(_):
                writer.send('claim_committed')
                while True:
                    signal.pause()
            with patch('climbing_ingest_worker.capture_preparation.Path', side_effect=after_commit):
                process_preparation(self.db, str(job), Path('/unused'), quantum_seconds=120)

        child = context.Process(target=claim)
        child.start()
        writer.close()
        self.addCleanup(reader.close)
        def cleanup():
            if child.is_alive():
                child.kill()
            child.join(5)
            self.assertFalse(child.is_alive())
        self.addCleanup(cleanup)
        self.assertTrue(reader.poll(10), 'Worker must commit a real claim before the fault')
        self.assertEqual(reader.recv(), 'claim_committed')
        return job, child

    def test_dead_executor_is_recoverable_without_waiting_out_its_future_lease(self):
        job, child = self.start_claim()
        self.assertIsNone(next_preparation(self.db), 'Do not steal from the live worker')
        os.kill(child.pid, signal.SIGKILL)
        child.join(5)
        self.assertEqual(child.exitcode, -signal.SIGKILL)
        # Connection close detection is asynchronous; no lease timestamps are changed.
        until = time.monotonic() + 3
        selected = next_preparation(self.db)
        while selected is None and time.monotonic() < until:
            time.sleep(.05)
            selected = next_preparation(self.db)
        with self.db.connect() as conn:
            row = conn.execute('SELECT extract(epoch FROM lease_expires_at-now()) AS seconds FROM capture_preparation_jobs WHERE id=%s', [job]).fetchone()
        self.assertGreater(row['seconds'], 240, 'The proof must precede the old lease timeout')
        self.assertEqual(selected, str(job), 'A confirmed dead owner becomes eligible before the lease deadline')

    def test_a_living_owner_remains_exclusive(self):
        job, child = self.start_claim()
        self.assertTrue(child.is_alive())
        self.assertIsNone(next_preparation(self.db))
        with patch('climbing_ingest_worker.capture_preparation.Path', side_effect=AssertionError('second claimant reached preparation')):
            process_preparation(self.db, str(job), Path('/unused'), quantum_seconds=120)
        self.assertTrue(child.is_alive())

    def test_native_lease_projection_cannot_hide_an_eligible_workflow(self):
        _,row,_=self.capture();job=row['id']
        with self.db.connect() as conn:
            conn.execute("UPDATE capture_preparation_jobs SET state='running',lease_expires_at=now()+interval '5 minutes' WHERE id=%s",[job])
        self.assertEqual(next_preparation(self.db),str(job))

    def test_expired_live_owner_is_fenced_and_a_replacement_can_recover(self):
        import psycopg
        job,child=self.start_claim()
        with psycopg.connect(capture_queue.URL) as admin:
            admin.execute("UPDATE workflow_tasks SET lease_expires_at=now()-interval '1 second' WHERE id=(SELECT workflow_task_id FROM capture_preparation_jobs WHERE id=%s)",[job])
        self.assertEqual(next_preparation(self.db),str(job))
        with self.db.connect() as conn:
            token=conn.execute('SELECT lease_token FROM capture_preparation_jobs WHERE id=%s',[job]).fetchone()['lease_token']
            with self.assertRaisesRegex(psycopg.Error,'claim lost'):require_lease(conn,str(job),str(token))
        self.assertTrue(child.is_alive())

    def test_replacement_token_fences_the_abandoned_owner(self):
        job, previous = self.start_claim()
        with self.db.connect() as conn:
            old = conn.execute('SELECT lease_token FROM capture_preparation_jobs WHERE id=%s', [job]).fetchone()['lease_token']
        previous.kill()
        previous.join(5)
        until = time.monotonic() + 3
        selected = next_preparation(self.db)
        while selected is None and time.monotonic() < until:
            time.sleep(.05)
            selected = next_preparation(self.db)
        self.assertEqual(selected,str(job))
        _, replacement = self.start_claim(job)
        with self.db.connect() as conn:
            token = conn.execute('SELECT lease_token FROM capture_preparation_jobs WHERE id=%s', [job]).fetchone()['lease_token']
            self.assertNotEqual(token, old)
            with self.assertRaisesRegex(Exception,'claim lost'):
                require_lease(conn, str(job), str(old))
        with self.db.connect() as conn:require_lease(conn,str(job),str(token))
        self.assertTrue(replacement.is_alive())

if __name__ == '__main__':
    unittest.main(verbosity=2)
