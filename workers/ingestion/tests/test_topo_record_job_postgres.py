"""Operational fault checks against a disposable native topo schema; no model credentials."""
from __future__ import annotations

from contextlib import nullcontext
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlparse
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from climbing_ingest_worker import topo_record_jobs as jobs

DATABASE_URL = os.environ.get("TOPO_QA_JOB_TEST_DATABASE_URL")
if DATABASE_URL and (os.environ.get("TOPO_QA_DISPOSABLE") != "1" or
                     urlparse(DATABASE_URL).path != "/rockingest_topo_job_test"):
    raise RuntimeError("The dedicated disposable topo job database is required")


@unittest.skipUnless(DATABASE_URL, "TOPO_QA_JOB_TEST_DATABASE_URL is unset")
class TopoJobPostgresFaultTests(unittest.TestCase):
    def setUp(self) -> None:
        self.conn = psycopg.connect(DATABASE_URL, autocommit=True, row_factory=dict_row)
        self.job_id, document_id, run_id, page_id = (uuid4() for _ in range(4))
        self.original_routing = self.conn.execute('SELECT routing FROM processing_settings WHERE singleton').fetchone()['routing']
        self.account_id = uuid4()
        self.conn.execute("""INSERT INTO agent_connections(id,name,provider,access_type,endpoint,capabilities)
          VALUES(%s,'Disposable topo fault provider','compatible','api','http://rockingest-local-model:8000/v1',%s)""",
          [self.account_id, Jsonb({'verifiedConfigurations':[{'model':'fixture-topo','reasoningSettings':{},
            'vision':True,'nativeContract':'2026-10-06.1','verifiedAt':'2026-10-08T00:00:00Z'}]})])
        selection={'provider':'compatible','accessType':'api','endpoint':'http://rockingest-local-model:8000/v1',
          'model':'fixture-topo','reasoningSettings':{},'accountPreferences':[str(self.account_id)]}
        from climbing_ingest_worker.task_routing import TASK_ROLES
        self.conn.execute('UPDATE processing_settings SET routing=%s WHERE singleton',
          [Jsonb({'version':3,'preferredAccountId':None,'tasks':{task:{'primary':selection,'fallbacks':[]} for task in TASK_ROLES}})])
        source_sha256 = hashlib.sha256(str(document_id).encode()).hexdigest()
        self.page = {"id": str(page_id), "pageNumber": 1, "imageSha256": "b" * 64,
                     "units": [], "imageRegions": []}
        with self.conn.transaction():
            self.conn.execute("""INSERT INTO source_documents
                (id, original_filename, media_type, sha256, storage_path, status)
                VALUES (%s,'Synthetic fault fixture.pdf','application/pdf',%s,
                        '/qa/synthetic-fault-fixture.pdf','processed')""", [document_id, source_sha256])
            self.conn.execute("""INSERT INTO ingestion_runs(id,source_document_id,status,page_count)
                VALUES (%s,%s,'completed',1)""", [run_id, document_id])
            self.conn.execute("""INSERT INTO source_pages(id,source_document_id,ingestion_run_id,page_number)
                VALUES (%s,%s,%s,1)""", [page_id, document_id, run_id])
            self.conn.execute("""INSERT INTO topo_record_jobs(id,source_document_id,ingestion_run_id,
                source_sha256,source_evidence_sha256,run_sha256,inventory_sha256,input_json,total_pages)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,1)""",
                [self.job_id, document_id, run_id, source_sha256, "c" * 64, "d" * 64, "e" * 64,
                 Jsonb({"pages": [self.page]})])

    def tearDown(self) -> None:
        # Retain fixture observations; only the operational queue is retired.
        self.conn.execute("""UPDATE topo_record_jobs SET state='failed',
            lease_expires_at=NULL,error_code='qa_fixture_complete',next_retry_at=now()+interval '100 years'
            WHERE id=%s""", [self.job_id])
        self.conn.execute('UPDATE processing_settings SET routing=%s WHERE singleton',[Jsonb(self.original_routing)])
        self.conn.execute('DELETE FROM agent_connections WHERE id=%s',[self.account_id])
        self.conn.close()

    def state(self) -> dict:
        return self.conn.execute("SELECT * FROM topo_record_jobs WHERE id=%s", [self.job_id]).fetchone()

    def pass_count(self) -> int:
        return self.conn.execute("SELECT count(*) AS count FROM topo_model_passes WHERE job_id=%s",
                                 [self.job_id]).fetchone()["count"]

    def provider_result(self, text: str, *, model: str = "gpt-5.6-sol", provider: str = "openai"):
        # Replace only the external provider. The native controller receipt and
        # its database binding remain part of the operational fault test.
        call_id, connection_id = uuid4(), uuid4()
        metadata = {"callId": str(call_id), "model": model, "provider": provider}
        def completed_provider(prompt: str, **options):
            with self.conn.transaction():
                self.conn.execute("""INSERT INTO agent_connections(id,name,provider,access_type)
                    VALUES(%s,'Disposable provider fault fixture',%s,'api')""", [connection_id, provider])
                self.conn.execute("""INSERT INTO agent_calls(id,connection_id,model,task,job_id,settings_revision,
                    state,input_sha256,finished_at,lease_expires_at)
                    VALUES(%s,%s,%s,%s,%s,1,'succeeded',%s,now(),now()+interval '15 minutes')""",
                    [call_id, connection_id, model, options['task'], options['run_id'],
                     hashlib.sha256(prompt.encode()).hexdigest()])
                self.conn.execute("INSERT INTO agent_attempt_receipts(call_id,output_sha256) VALUES(%s,%s)",
                                  [call_id, hashlib.sha256(text.encode()).hexdigest()])
            return text
        class ExternalProviderFixture:
            def __enter__(inner):
                inner.temporary = tempfile.TemporaryDirectory()
                inner.patches = [
                    patch.object(jobs, "disposable_codex_directory", return_value=nullcontext(Path(inner.temporary.name))),
                    patch.object(jobs, "_staged_page", return_value=("page.png", None, [])),
                    patch.object(jobs, "codex_child_process_config", return_value=None),
                    patch.object(jobs, "prepare_codex_workspace"),
                    patch.object(jobs, "_run_codex_exec_locked", side_effect=completed_provider),
                    patch("climbing_ingest_worker.agent_runtime.last_attempt_metadata", return_value=metadata),
                ]
                for item in inner.patches:
                    item.start()
            def __exit__(inner, *_args):
                for item in reversed(inner.patches):
                    item.stop()
                inner.temporary.cleanup()
        return ExternalProviderFixture()

    def test_non_openai_model_preserves_its_controller_receipt(self) -> None:
        claimed = jobs._claim(self.conn)
        with self.provider_result(json.dumps({"observations": [], "imageRegions": []}),
                                  model="fixture/vision-1", provider="compatible"):
            jobs._page_pass(self.conn, claimed, self.page, "extraction")
        retained = self.conn.execute("""SELECT pass.model,connection.provider,call.job_id,receipt.output_sha256
            FROM topo_model_passes pass JOIN agent_calls call ON call.id=pass.agent_call_id
            JOIN agent_connections connection ON connection.id=call.connection_id
            JOIN agent_attempt_receipts receipt ON receipt.call_id=call.id
            WHERE pass.job_id=%s""", [self.job_id]).fetchone()
        self.assertEqual(retained['model'], 'fixture/vision-1')
        self.assertEqual(retained['provider'], 'compatible')
        self.assertEqual(retained['job_id'], self.job_id)

    def test_expired_lease_resumes_without_rewriting_a_retained_pass(self) -> None:
        claimed = jobs._claim(self.conn)
        self.assertEqual(claimed["id"], self.job_id)
        self.assertEqual(self.state()["attempt_count"], 1)
        self.assertIsNone(jobs._claim(self.conn))
        with self.provider_result(json.dumps({"observations": [], "imageRegions": []})):
            jobs._page_pass(self.conn, claimed, self.page, "extraction")
        original = self.conn.execute("SELECT id,output_sha256 FROM topo_model_passes WHERE job_id=%s",
                                     [self.job_id]).fetchone()
        self.conn.execute("UPDATE topo_record_jobs SET lease_expires_at=now()-interval '1 second' WHERE id=%s",
                          [self.job_id])
        resumed = jobs._claim(self.conn)
        self.assertEqual(resumed["id"], self.job_id)
        self.assertEqual(self.state()["attempt_count"], 2)
        with patch.object(jobs, "_run_codex_exec_locked", side_effect=AssertionError("Retained pass reran")):
            jobs._page_pass(self.conn, resumed, self.page, "extraction")
        self.assertEqual(self.pass_count(), 1)
        self.assertEqual(self.conn.execute("SELECT id,output_sha256 FROM topo_model_passes WHERE job_id=%s",
                                           [self.job_id]).fetchone(), original)

    def test_malformed_model_output_defers_without_appending_a_pass(self) -> None:
        with patch.object(jobs, "heavy_job_lease", return_value=nullcontext(True)), self.provider_result("{bad-json"):
            self.assertTrue(jobs.run_once(DATABASE_URL))
        self.assertEqual(self.pass_count(), 0)
        self.assertEqual(self.state()["state"], "queued")
        self.assertEqual(self.state()["error_code"], "malformed_topo_pass")
        self.assertEqual(self.state()["attempt_count"], 1)

    def test_rate_limit_preserves_the_job_and_bounded_retry_after(self) -> None:
        with patch.object(jobs, "heavy_job_lease", return_value=nullcontext(True)), \
             patch.object(jobs, "_page_pass", side_effect=RuntimeError("429 rate_limit_exceeded retry-after: 75")):
            self.assertTrue(jobs.run_once(DATABASE_URL))
        state = self.state()
        self.assertEqual(state["state"], "queued")
        self.assertEqual(state["error_code"], "subscription_rate_limited")
        self.assertEqual(self.pass_count(), 0)
        delay = self.conn.execute("SELECT extract(epoch FROM next_retry_at-now()) AS delay FROM topo_record_jobs WHERE id=%s",
                                  [self.job_id]).fetchone()["delay"]
        self.assertGreater(delay, 70)
        self.assertLessEqual(delay, 75)
        with patch.object(jobs, "_page_pass", side_effect=AssertionError("Retried before deadline")):
            self.assertFalse(jobs.run_once(DATABASE_URL))

    def test_attempt_limit_fails_closed_before_calling_the_model(self) -> None:
        self.conn.execute("UPDATE topo_record_jobs SET attempt_count=4 WHERE id=%s", [self.job_id])
        with patch.object(jobs, "heavy_job_lease", return_value=nullcontext(True)), \
             patch.object(jobs, "_page_pass", side_effect=AssertionError("Attempt limit bypassed")):
            self.assertFalse(jobs.run_once(DATABASE_URL))
        self.assertEqual(self.state()["state"], "failed")
        self.assertEqual(self.state()["error_code"], "attempt_limit")
        self.assertEqual(self.pass_count(), 0)


if __name__ == "__main__":
    unittest.main()
