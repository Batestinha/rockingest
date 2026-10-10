"""Native SIGTERM cleanup must retain recovery precedence through a queued state."""
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import signal
import tempfile
import unittest
from unittest.mock import patch
import test_capture_queue_postgres as queue
from climbing_ingest_worker.capture_preparation import next_preparation, process_preparation

@unittest.skipUnless(queue.URL, 'requires isolated stale queue database')
class InterruptedPreparationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        queue.CaptureQueueTest.setUpClass.__func__(cls)
        with cls.db.connect() as conn:
            conn.execute("""ALTER TABLE source_captures ADD COLUMN input_sha256 text, ADD COLUMN media_type text;
                ALTER TABLE capture_preparation_jobs ADD COLUMN phase text;
                CREATE TABLE processing_checkpoints(resource_type text,resource_id uuid,phase text,state text,
                    evidence jsonb,created_at timestamptz DEFAULT now());""")
    @classmethod
    def tearDownClass(cls):
        queue.CaptureQueueTest.tearDownClass.__func__(cls)
    setUp = queue.CaptureQueueTest.setUp
    capture = queue.CaptureQueueTest.capture

    def interrupted_claim(self):
        _, job = self.capture(state='queued',job_state='queued')
        context=multiprocessing.get_context('fork')
        reader,writer=context.Pipe(duplex=False)
        def claim():
            reader.close()
            def interrupted(signum,frame):raise KeyboardInterrupt
            signal.signal(signal.SIGTERM,interrupted)
            class Source:
                def is_symlink(self):
                    writer.send('claim_committed')
                    while True:signal.pause()
            try:
                with patch('climbing_ingest_worker.capture_preparation.Path',return_value=Source()):
                    process_preparation(self.db,str(job),Path('/unused'),quantum_seconds=120)
            except KeyboardInterrupt:
                pass
        child=context.Process(target=claim);child.start();writer.close()
        self.addCleanup(reader.close)
        def cleanup():
            if child.is_alive():child.kill()
            child.join(5)
            self.assertFalse(child.is_alive())
        self.addCleanup(cleanup)
        self.assertTrue(reader.poll(10));self.assertEqual(reader.recv(),'claim_committed')
        return job,child

    def test_graceful_executor_cleanup_preserves_the_interrupted_sources_next_turn(self):
        _, older=self.capture(state='preparing',job_state='queued')
        with self.db.connect() as conn:
            conn.execute("UPDATE capture_preparation_jobs SET last_dispatched_at=now()-interval '10 minutes' WHERE id=%s",[older])
        job,child=self.interrupted_claim()
        self.assertEqual(next_preparation(self.db),str(older),'A living preparation owner remains excluded')
        os.kill(child.pid,signal.SIGTERM);child.join(5)
        self.assertEqual(child.exitcode,0,'The real interrupt handler must finish graceful cleanup')
        with self.db.connect() as conn:
            row=conn.execute('SELECT state,lease_token,lease_expires_at FROM capture_preparation_jobs WHERE id=%s',[job]).fetchone()
        self.assertEqual(row,{'state':'queued','lease_token':None,'lease_expires_at':None})
        self.assertEqual(next_preparation(self.db),str(job),
            'Executor cleanup must not send the interrupted source behind a fresh round of other captures')

    def test_normal_checkpoint_yield_consumes_recovery_precedence(self):
        _, older=self.capture(state='preparing',job_state='queued')
        capture,job=self.capture(state='queued',job_state='queued')
        temporary=tempfile.TemporaryDirectory();self.addCleanup(temporary.cleanup)
        root=Path(temporary.name);received=root/'captures'/str(capture)/'received'
        received.parent.mkdir(parents=True);received.write_bytes(b'bounded queue test input')
        with self.db.connect() as conn:
            conn.execute("UPDATE capture_preparation_jobs SET last_dispatched_at=now()-interval '10 minutes' WHERE id=%s",[older])
            conn.execute("UPDATE capture_preparation_jobs SET checkpoint=checkpoint||'{\"resumeAfterInterruption\":true}'::jsonb WHERE id=%s",[job])
            conn.execute('UPDATE source_captures SET received_path=%s,input_sha256=%s,media_type=%s WHERE id=%s',
                [str(received),hashlib.sha256(received.read_bytes()).hexdigest(),'application/pdf',capture])
        def yielded(command,*,scratch,progress):
            (scratch/'result.json').write_text(json.dumps({'yielded':True}))
        with patch('climbing_ingest_worker.capture_preparation.run_offline',side_effect=yielded):
            self.assertEqual(process_preparation(self.db,str(job),root,quantum_seconds=120),'progressed')
        self.assertEqual(next_preparation(self.db),str(older),'Ordinary successful yields retain source fairness')

if __name__=='__main__':unittest.main(verbosity=2)

