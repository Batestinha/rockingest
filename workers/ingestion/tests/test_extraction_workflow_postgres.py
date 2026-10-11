"""Real extraction transactions, early page presentation, and crash boundaries.

Parser algorithms have their own corpus tests. Here page bytes are rendered
from the immutable PDF, then delivered through the production database adapter.
"""
from pathlib import Path
import unittest
from unittest.mock import patch
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row

import test_capture_workflow_postgres as capture_tests
from climbing_ingest_worker.db import Database
from climbing_ingest_worker.capture_preparation import process_preparation
from climbing_ingest_worker.page_presentation import next_presentation, process_presentation, VERSION
from climbing_ingest_worker.workflow import Claim, transition
from climbing_ingest_worker.work_receipts import WorkReceipts
from climbing_ingest_worker.resumable_sha256 import ResumableSha256

URL = capture_tests.URL


@unittest.skipUnless(URL, 'requires isolated migrated workflow database')
class ExtractionWorkflowTest(unittest.TestCase):
    setUp = capture_tests.CaptureWorkflowTest.setUp
    tearDown = capture_tests.CaptureWorkflowTest.tearDown
    capture = capture_tests.CaptureWorkflowTest.capture

    def extracting(self):
        capture, prepared, _ = self.capture(pages=2)
        process_preparation(self.db, str(prepared['id']), self.root, quantum_seconds=120)
        runtime = Database(URL.replace('climbing@','climbing_runtime@'))
        self.addCleanup(runtime._release_workflow_claim)
        job = runtime.claim_next_job('foreground',300,'file')
        self.assertIsNotNone(job)
        with self.db.connect() as conn:
            expected=conn.execute('SELECT source_document_id FROM source_captures WHERE id=%s',[capture['id']]).fetchone()['source_document_id']
        self.assertEqual(job.source_document_id,str(expected))
        return runtime, job

    def save_page(self, runtime, job, number):
        import pypdfium2 as pdfium
        page_id=str(uuid4())
        path=self.root/(page_id+'.png')
        with pdfium.PdfDocument(job.storage_path) as pdf:
            page=pdf[number-1]
            bitmap=page.render(scale=2)
            image=bitmap.to_pil()
            image.save(path)
            width,height=image.size
            bitmap.close();page.close()
        path.chmod(0o400)
        with runtime.connect() as conn:
            conn.execute("""INSERT INTO source_pages(id,source_document_id,ingestion_run_id,page_number,
                image_storage_path,text_content,width,height) VALUES(%s,%s,%s,%s,%s,'1 Sao Joao 6a+',%s,%s)""",
                [page_id,job.source_document_id,job.run_id,number,str(path),width,height])
        runtime.checkpoint_job(job,next_page_number=number+1,page_count=2)
        return page_id

    def test_page_presentation_runs_before_extraction_finishes_and_finalization_checks_every_page(self):
        runtime,job=self.extracting()
        self.save_page(runtime,job,1)
        present=next_presentation(self.db)
        self.assertIsNotNone(present)
        self.assertEqual(process_presentation(self.db,present,storage_dir=self.root),'completed')
        with self.db.connect() as conn:
            self.assertEqual(conn.execute('SELECT status FROM ingestion_runs WHERE id=%s',[job.run_id]).fetchone()['status'],'processing')
        with self.assertRaisesRegex(RuntimeError,'every expected page'):
            runtime.complete_job(job)
        self.save_page(runtime,job,2)
        runtime.complete_job(job)
        with self.db.connect() as conn:
            extraction=conn.execute('SELECT t.* FROM ingestion_runs r JOIN workflow_tasks t ON t.id=r.workflow_task_id WHERE r.id=%s',[job.run_id]).fetchone()
            successors=conn.execute("SELECT workload FROM codex_jobs WHERE resource_type='ingestion_run' AND resource_id=%s ORDER BY workload",[job.run_id]).fetchall()
        self.assertEqual(extraction['state'],'completed')
        self.assertEqual([s['workload'] for s in successors],['candidate_review','targeted_repair'])

    def test_stale_extractor_cannot_write_artifacts_after_takeover(self):
        runtime,job=self.extracting()
        task=runtime._workflow_claim.task
        with psycopg.connect(URL) as conn:
            conn.execute("UPDATE workflow_tasks SET lease_expires_at=now()-interval '1 second' WHERE id=%s",[task['id']])
        with self.db.connect() as conn:
            transition(conn,'reconcile')
        replacement=Database(URL.replace('climbing@','climbing_runtime@'))
        self.addCleanup(replacement._release_workflow_claim)
        self.assertEqual(replacement.claim_next_job('foreground',300,'file').run_id,job.run_id)
        with self.assertRaisesRegex(psycopg.Error,'claim lost'):
            runtime.write_extraction_artifact(job=job,source_page_id=None,artifact_type='stale-output',
                extractor_name='fixture',extractor_version='1',payload={'mustNotCommit':True})
        with self.db.connect() as conn:
            self.assertEqual(conn.execute("SELECT count(*) AS n FROM extraction_artifacts WHERE ingestion_run_id=%s AND artifact_type='stale-output'",[job.run_id]).fetchone()['n'],0)

    def test_hash_offsets_survive_yield_and_publish_atomic_idempotent_progress(self):
        runtime,job=self.extracting()
        task_id=runtime._workflow_claim.id
        receipts=WorkReceipts(runtime,job)
        key={'fileIdentity':{'inode':123},'sourceSha256':job.source_sha256}
        digest=ResumableSha256()
        digest.update(b'a'*64)
        first=digest.state()
        receipts.write('source_hash_progress',key,first,progress_key='bytes:64')
        receipts.write('source_hash_progress',key,first,progress_key='bytes:64')
        runtime.yield_job(job)
        resumed=runtime.claim_next_job('foreground',300,'file')
        self.assertEqual(resumed.run_id,job.run_id)
        receipts=WorkReceipts(runtime,resumed)
        self.assertEqual(receipts.read('source_hash_progress',key),first)
        digest=ResumableSha256(first)
        digest.update(b'b'*64)
        with patch.object(runtime._workflow_claim,'checkpoint',side_effect=RuntimeError('injected receipt failure')):
            with self.assertRaisesRegex(RuntimeError,'injected receipt failure'):
                receipts.write('source_hash_progress',key,digest.state(),progress_key='bytes:128')
        self.assertEqual(receipts.read('source_hash_progress',key),first)
        receipts.write('source_hash_progress',key,digest.state(),progress_key='bytes:128')
        with self.db.connect() as conn:
            row=conn.execute('SELECT progress_units,last_progress_at FROM workflow_tasks WHERE id=%s',[task_id]).fetchone()
        self.assertEqual(row['progress_units'],2)
        self.assertIsNotNone(row['last_progress_at'])
        self.assertEqual(receipts.read('source_hash_progress',key),digest.state())

    def test_presentation_crash_before_completion_rolls_back_artifact_and_recovers(self):
        runtime,job=self.extracting()
        page=self.save_page(runtime,job,1)
        present=next_presentation(self.db)
        with patch.object(Claim,'finish',side_effect=SystemExit(137)):
            with self.assertRaises(SystemExit):
                process_presentation(self.db,present,storage_dir=self.root)
        with self.db.connect() as conn:
            self.assertEqual(conn.execute('SELECT count(*) AS n FROM extraction_artifacts WHERE source_page_id=%s AND artifact_type=%s',[page,VERSION]).fetchone()['n'],0)
        self.assertEqual(next_presentation(self.db),present)
        self.assertEqual(process_presentation(self.db,present,storage_dir=self.root),'completed')
        with self.db.connect() as conn:
            self.assertEqual(conn.execute('SELECT count(*) AS n FROM extraction_artifacts WHERE source_page_id=%s AND artifact_type=%s',[page,VERSION]).fetchone()['n'],1)


if __name__ == '__main__':
    unittest.main()
