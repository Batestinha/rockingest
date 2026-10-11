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
from climbing_ingest_worker.capture_formats import PreparationError

@unittest.skipUnless(queue.URL, 'requires isolated stale queue database')
class InterruptedPreparationTest(unittest.TestCase):
    setUp=queue.CaptureQueueTest.setUp
    tearDown=queue.CaptureQueueTest.tearDown
    capture=queue.CaptureQueueTest.capture

    def interrupted_claim(self):
        _, row, _ = self.capture();job=row['id']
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
        _, old, _=self.capture();older=old['id']
        with self.db.connect() as conn:
            conn.execute("UPDATE capture_preparation_jobs SET last_dispatched_at=now()-interval '10 minutes' WHERE id=%s",[older])
        job,child=self.interrupted_claim()
        self.assertEqual(next_preparation(self.db),str(older),'A living preparation owner remains excluded')
        os.kill(child.pid,signal.SIGTERM);child.join(5)
        self.assertEqual(child.exitcode,0,'The real interrupt handler must finish graceful cleanup')
        with self.db.connect() as conn:
            row=conn.execute('SELECT state,lease_token,lease_expires_at FROM capture_preparation_jobs WHERE id=%s',[job]).fetchone()
        self.assertEqual(row,{'state':'queued','lease_token':None,'lease_expires_at':None})
        self.assertEqual(next_preparation(self.db),str(older),'A recovered source must rotate with other sources')
        with self.db.connect() as conn:
            task=conn.execute('SELECT t.state,t.reason FROM workflow_tasks t JOIN capture_preparation_jobs j ON j.workflow_task_id=t.id WHERE j.id=%s',[job]).fetchone()
            self.assertEqual(task,{'state':'ready','reason':'worker_interrupted'})

    def test_normal_checkpoint_yield_consumes_recovery_precedence(self):
        _, old, _=self.capture();older=old['id']
        capture,row,received=self.capture();job=row['id']
        root=self.root
        def yielded(command,*,scratch,progress):
            (scratch/'result.json').write_text(json.dumps({'yielded':True}))
        with patch('climbing_ingest_worker.capture_preparation.run_offline',side_effect=yielded):
            self.assertEqual(process_preparation(self.db,str(job),root,quantum_seconds=120),'progressed')
        self.assertEqual(next_preparation(self.db),str(older),'Ordinary successful yields retain source fairness')

    def test_shared_deadline_keeps_the_last_fsynced_page_and_releases_the_claim(self):
        capture,row,_=self.capture();job=str(row['id']);clock=[100.0]
        def expired(command,*,scratch,progress,timeout):
            self.assertEqual(timeout,50)
            (scratch/'progress.ndjson').write_text(json.dumps({'phase':'cleaning_existing_ocr',
                'data':{'completedPages':1,'totalPages':3,'regionSet':{'regions':[]}}})+'\n')
            clock[0]=150.0
            raise PreparationError('preparation_timeout')
        with patch('climbing_ingest_worker.capture_preparation.time.monotonic',side_effect=lambda:clock[0]), \
                patch('climbing_ingest_worker.capture_preparation.run_offline',side_effect=expired):
            self.assertEqual(process_preparation(self.db,job,self.root,quantum_seconds=40,
                hard_deadline=150.0),'progressed')
        with self.db.connect() as conn:
            state=conn.execute('''SELECT j.state,j.lease_token,j.error_code,t.state AS task_state,t.reason,t.progress_units
                FROM capture_preparation_jobs j JOIN workflow_tasks t ON t.id=j.workflow_task_id WHERE j.id=%s''',[job]).fetchone()
            self.assertEqual(state,{'state':'queued','lease_token':None,'error_code':None,
                'task_state':'ready','reason':'quantum_complete','progress_units':1})
            saved=conn.execute("SELECT evidence FROM processing_checkpoints WHERE resource_id=%s AND phase='cleaning_existing_ocr'",
                [capture['id']]).fetchone()['evidence']
            self.assertEqual(saved['completedPages'],1)
            self.assertEqual(saved['regionSet'],{'regions':[]})
        self.assertEqual(next_preparation(self.db),job)

    def test_exhausted_deadline_does_not_start_a_child_or_manufacture_progress(self):
        _,row,_=self.capture();job=str(row['id'])
        with patch('climbing_ingest_worker.capture_preparation.time.monotonic',return_value=150.0), \
                patch('climbing_ingest_worker.capture_preparation.run_offline') as child:
            self.assertEqual(process_preparation(self.db,job,self.root,quantum_seconds=40,
                hard_deadline=150.0),'deferred')
        child.assert_not_called()
        with self.db.connect() as conn:
            state=conn.execute('''SELECT t.state,t.reason,t.progress_units FROM workflow_tasks t
                JOIN capture_preparation_jobs j ON j.workflow_task_id=t.id WHERE j.id=%s''',[job]).fetchone()
        self.assertEqual(state,{'state':'ready','reason':'quantum_complete','progress_units':0})

    def test_tool_timeout_before_the_allocation_deadline_remains_a_defect(self):
        _,row,_=self.capture();job=str(row['id'])
        with patch('climbing_ingest_worker.capture_preparation.time.monotonic',return_value=100.0), \
                patch('climbing_ingest_worker.capture_preparation.run_offline',side_effect=PreparationError('preparation_timeout')):
            with self.assertRaises(PreparationError):
                process_preparation(self.db,job,self.root,quantum_seconds=120,hard_deadline=1000.0)
        with self.db.connect() as conn:
            state=conn.execute('''SELECT t.state,t.reason FROM workflow_tasks t
                JOIN capture_preparation_jobs j ON j.workflow_task_id=t.id WHERE j.id=%s''',[job]).fetchone()
        self.assertEqual(state,{'state':'defective','reason':'preparation_timeout'})

if __name__=='__main__':unittest.main(verbosity=2)

