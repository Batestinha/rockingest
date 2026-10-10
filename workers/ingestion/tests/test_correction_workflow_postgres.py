"""Correction verification never creates human approvals; output is claim-fenced."""
from contextlib import nullcontext
import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

import test_capture_workflow_postgres as captures
import test_extraction_workflow_postgres as extraction
from climbing_ingest_worker import workflow, fact_corrections

URL=captures.URL

@unittest.skipUnless(URL,'requires isolated migrated database')
class CorrectionWorkflowTest(unittest.TestCase):
    setUp=captures.CaptureWorkflowTest.setUp
    tearDown=captures.CaptureWorkflowTest.tearDown
    capture=captures.CaptureWorkflowTest.capture
    extracting=extraction.ExtractionWorkflowTest.extracting
    save_page=extraction.ExtractionWorkflowTest.save_page

    def correction(self):
        runtime,ingestion=self.extracting();page=self.save_page(runtime,ingestion,1);runtime.yield_job(ingestion)
        self.runtime=runtime.database_url
        with self.db.connect() as conn:
            image=Path(conn.execute('SELECT image_storage_path FROM source_pages WHERE id=%s',[page]).fetchone()['image_storage_path'])
        decision=str(uuid4());self.call_id=str(uuid4())
        source={'sourceSha256':ingestion.source_sha256,'imageStoragePath':str(image),
            'imageSha256':hashlib.sha256(image.read_bytes()).hexdigest(),'subjectName':'Isolated route fixture',
            'field':'grade','value':'6a+','citation':{'pageId':page,'evidenceSha256':'a'*64,
                'sourceText':'1 Sao Joao 6a+','locator':{'pageNumber':1}}}
        # Synthetic human correction is input only in this disposable database.
        with psycopg.connect(URL,row_factory=dict_row) as admin:
            admin.execute("""INSERT INTO fact_decisions(id,source_document_id,ingestion_run_id,subject_key,field_name,
                fact_sha256,evidence_sha256,decision,value_json,reviewer_user_id,request_id)
                VALUES(%s,%s,%s,'isolated-fixture','grade',%s,%s,'corrected','"6a+"',%s,%s)""",
                [decision,ingestion.source_document_id,ingestion.run_id,'b'*64,'a'*64,uuid4(),uuid4()])
            job=admin.execute('INSERT INTO fact_correction_jobs(decision_id,input_json) VALUES(%s,%s) RETURNING *',[decision,Jsonb(source)]).fetchone()
            account=admin.execute("SELECT id FROM agent_connections WHERE name='Isolated workflow provider fixture'").fetchone()['id']
            admin.execute("""INSERT INTO agent_calls(id,connection_id,model,task,job_id,settings_revision,state,input_sha256,finished_at,lease_expires_at)
                VALUES(%s,%s,'fixture-topo','fact_correction',%s,1,'succeeded',%s,now(),now()+interval '15 minutes')""",
                [self.call_id,account,job['id'],'c'*64])
            self.output=json.dumps({'supported':False,'rationale':'The fixture correction needs human review'})
            admin.execute('INSERT INTO agent_attempt_receipts(call_id,output_sha256) VALUES(%s,%s)',[self.call_id,hashlib.sha256(self.output.encode()).hexdigest()])
        self.job=job;return job

    def process(self,provider=None):
        with patch.object(fact_corrections,'heavy_job_lease',return_value=nullcontext(True)),\
             patch.object(fact_corrections,'prepare_codex_workspace'),patch.object(fact_corrections,'codex_child_process_config'),\
             patch.object(fact_corrections,'execute_agent',side_effect=provider or (lambda *_:SimpleNamespace(text=self.output,call_id=self.call_id))),\
             patch.dict(os.environ,{'STORAGE_DIR':str(self.root)}):
            return fact_corrections.run_once(self.runtime)

    def test_verified_disagreement_completes_automation_and_preserves_the_human_decision(self):
        job=self.correction();self.assertTrue(self.process())
        with self.db.connect() as conn:
            self.assertEqual(conn.execute('SELECT state FROM workflow_tasks WHERE id=%s',[job['workflow_task_id']]).fetchone()['state'],'completed')
            self.assertFalse(conn.execute('SELECT supported FROM fact_correction_verifications WHERE decision_id=%s',[job['decision_id']]).fetchone()['supported'])
            self.assertEqual(conn.execute('SELECT decision FROM fact_decisions WHERE id=%s',[job['decision_id']]).fetchone()['decision'],'corrected')

    def test_crash_before_receipt_rolls_back_verification_and_recovers(self):
        job=self.correction()
        with patch.object(workflow.Claim,'finish',side_effect=SystemExit(137)):
            with self.assertRaises(SystemExit):self.process()
        with self.db.connect() as conn:
            self.assertEqual(conn.execute('SELECT count(*) AS n FROM fact_correction_verifications WHERE decision_id=%s',[job['decision_id']]).fetchone()['n'],0)
        self.assertTrue(self.process())
        with self.db.connect() as conn:
            self.assertEqual(conn.execute('SELECT count(*) AS n FROM fact_correction_verifications WHERE decision_id=%s',[job['decision_id']]).fetchone()['n'],1)

    def test_stale_verifier_cannot_publish_after_lease_expiry(self):
        job=self.correction()
        def expired(*_):
            with psycopg.connect(URL) as admin:
                admin.execute("UPDATE workflow_tasks SET lease_expires_at=now()-interval '1 second' WHERE id=%s",[job['workflow_task_id']])
            return SimpleNamespace(text=self.output,call_id=self.call_id)
        with self.assertRaisesRegex(psycopg.Error,'claim lost'):self.process(expired)
        with self.db.connect() as conn:
            self.assertEqual(conn.execute('SELECT count(*) AS n FROM fact_correction_verifications WHERE decision_id=%s',[job['decision_id']]).fetchone()['n'],0)

if __name__=='__main__':unittest.main()
