"""Exercise the Python job helpers with actual PostgreSQL parameter inference."""
from contextlib import nullcontext
import os
import unittest
from unittest.mock import patch
from urllib.parse import urlparse
from uuid import uuid4

from climbing_ingest_worker.codex_jobs import (
    claim_job, finish_review_model_call, next_job_id, review_input_sha256, start_review_model_call,
)
from climbing_ingest_worker.review_response import ReviewResponseError


@unittest.skipUnless(os.environ.get("AI_EXTRACTION_REVIEW_TEST_DATABASE_URL"),
                     "requires the isolated review test database")
class NativeReviewJobDatabaseTests(unittest.TestCase):
    def setUp(self):
        import psycopg
        from psycopg.types.json import Jsonb
        self.url = os.environ['AI_EXTRACTION_REVIEW_TEST_DATABASE_URL']
        self.assertEqual(urlparse(self.url).path, '/rockingest_ai_review_test')
        self.assertEqual(os.environ.get('TOPO_QA_DISPOSABLE'), '1')
        self.account = str(uuid4())
        with psycopg.connect(self.url) as conn:
            self.original_routing = conn.execute('SELECT routing FROM processing_settings WHERE singleton').fetchone()[0]
            conn.execute("""INSERT INTO agent_connections(id,name,provider,access_type,endpoint,capabilities)
                VALUES(%s,'Isolated review queue provider','compatible','api','http://rockingest-local-model:8000/v1',%s)""",
                [self.account, Jsonb({'verifiedConfigurations':[{'model':'fixture-review','reasoningSettings':{},
                    'vision':True,'nativeContract':'2026-10-06.1','verifiedAt':'2026-10-08T00:00:00Z'}]})])
            selection = {'provider':'compatible','accessType':'api','endpoint':'http://rockingest-local-model:8000/v1',
                'model':'fixture-review','reasoningSettings':{},'accountPreferences':[self.account]}
            conn.execute('UPDATE processing_settings SET routing=%s WHERE singleton',
                [Jsonb({'version':3,'preferredAccountId':None,'tasks':{'runtime_review':{'primary':selection,'fallbacks':[]}}})])

    def tearDown(self):
        import psycopg
        from psycopg.types.json import Jsonb
        with psycopg.connect(self.url) as conn:
            conn.execute('UPDATE processing_settings SET routing=%s WHERE singleton', [Jsonb(self.original_routing)])
            conn.execute('DELETE FROM agent_connections WHERE id=%s', [self.account])

    def test_unit_receipts_use_runtime_permissions_survive_reclaims_and_reject_changed_evidence(self):
        import psycopg
        from psycopg.types.json import Jsonb
        from climbing_ingest_worker import review_units
        from types import SimpleNamespace
        document, run, page, job_id = [str(uuid4()) for _ in range(4)]
        parsed = urlparse(self.url)
        runtime_url = parsed._replace(netloc='climbing_runtime@'+parsed.netloc.split('@')[-1]).geturl()
        try:
            with psycopg.connect(self.url) as conn:
                conn.execute("""INSERT INTO source_documents(id,original_filename,media_type,sha256,storage_path)
                    VALUES(%s,'Isolated unit receipt source','application/pdf',%s,'/isolated/units.pdf')""",[document,uuid4().hex*2])
                conn.execute("INSERT INTO ingestion_runs(id,source_document_id,status) VALUES(%s,%s,'completed')",[run,document])
                conn.execute("INSERT INTO source_cycles(id,source_document_id) VALUES(%s,%s) ON CONFLICT DO NOTHING",[run,document])
                conn.execute("INSERT INTO source_pages(id,source_document_id,ingestion_run_id,page_number,text_content) VALUES(%s,%s,%s,1,'Original source text')",[page,document,run])
                conn.execute("INSERT INTO codex_jobs(id,workload,resource_type,resource_id) VALUES(%s,'runtime_review','source_page',%s)",[job_id,page])
            job = claim_job(runtime_url,'runtime_review',source_document_id=document)
            digest = review_input_sha256(runtime_url,page,job_id=job.id)
            unit = {'id':'1'*64,'total':2}
            manifest = '2'*64
            review_units.select_unit(runtime_url,job.id,unit,manifest,0)
            for _ in range(2):
                start_review_model_call(runtime_url,job.id)
                finish_review_model_call(runtime_url,job.id)
            review_units.save_receipt(runtime_url,job,input_sha256=digest,manifest=manifest,
                unit_id=unit['id'],record={'sourcePageId':page,'result':{'test':'native immutable receipt'}},context_sha256='3'*64)
            review_units.yield_job(runtime_url,job,completed=1,total=2)
            self.assertEqual(len(review_units.load_receipts(runtime_url,page,digest,manifest)),1)
            with psycopg.connect(self.url) as conn:
                self.assertFalse(conn.execute('SELECT rockingest_page_review_complete(%s)',[page]).fetchone()[0])
                self.assertEqual(conn.execute("SELECT count(*) FROM runtime_review_completion_receipts WHERE source_page_id=%s",[page]).fetchone()[0],0)
            with self.assertRaises(psycopg.Error), psycopg.connect(runtime_url) as conn:
                conn.execute('DELETE FROM runtime_review_unit_receipts WHERE source_page_id=%s',[page])
            resumed = claim_job(runtime_url,'runtime_review',source_document_id=document)
            self.assertEqual(resumed.id,job.id)
            review_units.select_unit(runtime_url,job.id,{'id':'4'*64,'total':2},manifest,1)
            with psycopg.connect(self.url) as conn:
                payload=conn.execute('SELECT input_json FROM codex_jobs WHERE id=%s',[job.id]).fetchone()[0]
                self.assertEqual(payload['reviewModelCalls'],0,'new unit has its own bounded call budget')
                conn.execute("""INSERT INTO candidate_entities(ingestion_run_id,source_document_id,source_page_id,
                    entity_type,display_name,raw_payload) VALUES(%s,%s,%s,'area','Newly extracted source fact','{}')""",[run,document,page])
            self.assertNotEqual(review_input_sha256(runtime_url,page),digest)
            with self.assertRaisesRegex(ReviewResponseError,'changed'):
                review_units.save_receipt(runtime_url,job,input_sha256=digest,manifest=manifest,
                    unit_id='4'*64,record={'sourcePageId':page},context_sha256='5'*64)
            self.assertEqual(review_units.load_receipts(runtime_url,page,review_input_sha256(runtime_url,page),manifest),{})
        finally:
            with psycopg.connect(self.url) as conn:
                conn.execute("UPDATE source_cycles SET state='ended',ended_at=now() WHERE id=%s",[run])

    def test_large_older_source_cannot_starve_later_pages_or_reset_fairness_on_interruption(self):
        import psycopg
        runs, sources = [], []
        try:
            with psycopg.connect(self.url) as conn:
                for size, age, state in [(27,120,'active'),(2,60,'active'),(1,180,'suspended'),(1,-60,'active')]:
                    document, run = str(uuid4()), str(uuid4())
                    runs.append(run)
                    conn.execute("""INSERT INTO source_documents(id,original_filename,media_type,sha256,storage_path)
                        VALUES(%s,'Isolated review fairness source','application/pdf',%s,'/isolated/fairness.pdf')""",
                        [document, uuid4().hex * 2])
                    conn.execute("INSERT INTO ingestion_runs(id,source_document_id,status) VALUES(%s,%s,'completed')", [run,document])
                    conn.execute("""INSERT INTO source_cycles(id,source_document_id,state) VALUES(%s,%s,%s)
                        ON CONFLICT(id) DO UPDATE SET state=excluded.state""", [run,document,state])
                    ids = []
                    for number in range(1,size+1):
                        page, job = str(uuid4()), str(uuid4())
                        conn.execute("""INSERT INTO source_pages(id,source_document_id,ingestion_run_id,page_number)
                            VALUES(%s,%s,%s,%s)""", [page,document,run,number])
                        conn.execute("""INSERT INTO codex_jobs(id,workload,resource_type,resource_id,available_at)
                            VALUES(%s,'runtime_review','source_page',%s,
                              now()-(%s * interval '1 minute')+(%s * interval '1 second'))""", [job,page,age,number])
                        ids.append(job)
                    sources.append(ids)
            large, small, paused, delayed = sources
            for expected in [large[0],small[0],large[1],small[1]]:
                self.assertEqual(next_job_id(self.url,'runtime_review'),expected)
                self.assertEqual(claim_job(self.url,'runtime_review').id,expected)
            with psycopg.connect(self.url) as conn:
                conn.execute("UPDATE codex_jobs SET state='queued',started_at=NULL WHERE id=%s", [small[1]])
            self.assertEqual(next_job_id(self.url,'runtime_review'),large[2],
                'Clearing an interrupted claim cannot erase the source dispatch receipt')
            self.assertEqual(claim_job(self.url,'runtime_review').id,large[2])
            with psycopg.connect(self.url) as conn:
                self.assertEqual(conn.execute('SELECT sum(attempt_count) FROM codex_jobs WHERE id=ANY(%s)',
                    [paused+delayed]).fetchone()[0],0)
                conn.execute('UPDATE agent_connections SET enabled=false WHERE id=%s', [self.account])
            self.assertIsNone(next_job_id(self.url,'runtime_review'))
            self.assertIsNone(claim_job(self.url,'runtime_review'))
        finally:
            # Claims use real independent transactions. Retire their disposable
            # cycles, retaining the immutable start receipts until the DB is removed.
            with psycopg.connect(self.url) as conn:
                conn.execute("UPDATE source_cycles SET state='ended',ended_at=now() WHERE id=ANY(%s)", [runs])

    def test_recreated_retry_keeps_its_page_age_and_alternates_with_fresh_pages(self):
        import psycopg
        from psycopg.types.json import Jsonb
        document,run,failed,retry,next_retry=[str(uuid4()) for _ in range(5)]
        pages=[str(uuid4()) for _ in range(3)]
        fresh=[str(uuid4()) for _ in range(2)]
        try:
            with psycopg.connect(self.url) as conn:
                conn.execute("INSERT INTO source_documents(id,original_filename,media_type,sha256,storage_path) VALUES(%s,'Isolated retry fairness','application/pdf',%s,'/isolated/retry.pdf')",[document,uuid4().hex*2])
                conn.execute("INSERT INTO ingestion_runs(id,source_document_id,status) VALUES(%s,%s,'completed')",[run,document])
                conn.execute("INSERT INTO source_cycles(id,source_document_id) VALUES(%s,%s) ON CONFLICT DO NOTHING",[run,document])
                for number,page in enumerate(pages,1):
                    conn.execute("INSERT INTO source_pages(id,source_document_id,ingestion_run_id,page_number) VALUES(%s,%s,%s,%s)",[page,document,run,number])
                conn.execute("""INSERT INTO codex_jobs(id,workload,resource_type,resource_id,state,created_at,finished_at)
                    VALUES(%s,'runtime_review','source_page',%s,'failed',now()-interval '1 hour',now())""",[failed,pages[0]])
                for index,job in enumerate(fresh):
                    conn.execute("""INSERT INTO codex_jobs(id,workload,resource_type,resource_id,created_at)
                        VALUES(%s,'runtime_review','source_page',%s,now()-interval '10 minutes')""",[job,pages[index+1]])
                conn.execute("""INSERT INTO codex_jobs(id,workload,resource_type,resource_id,input_json)
                    VALUES(%s,'runtime_review','source_page',%s,%s)""",[retry,pages[0],Jsonb({'retryOfJobId':failed})])
            self.assertEqual(claim_job(self.url,'runtime_review',source_document_id=document).id,retry)
            with psycopg.connect(self.url) as conn:
                conn.execute("UPDATE codex_jobs SET state='failed',finished_at=now() WHERE id=%s",[retry])
                conn.execute("""INSERT INTO codex_jobs(id,workload,resource_type,resource_id,input_json)
                    VALUES(%s,'runtime_review','source_page',%s,%s)""",[next_retry,pages[0],Jsonb({'retryOfJobId':retry})])
            first_fresh=claim_job(self.url,'runtime_review',source_document_id=document).id
            self.assertIn(first_fresh,fresh,'repeated recovery cannot starve new pages')
            self.assertEqual(claim_job(self.url,'runtime_review',source_document_id=document).id,next_retry,
                'fresh arrivals cannot push the interrupted page to the end repeatedly')
            self.assertEqual(claim_job(self.url,'runtime_review',source_document_id=document).id,
                             next(job for job in fresh if job!=first_fresh))
        finally:
            with psycopg.connect(self.url) as conn:
                conn.execute("UPDATE source_cycles SET state='ended',ended_at=now() WHERE id=%s",[run])

    def test_source_selection_preserves_other_sources_and_never_falls_back(self):
        import psycopg
        from psycopg.rows import dict_row

        url = os.environ["AI_EXTRACTION_REVIEW_TEST_DATABASE_URL"]
        self.assertEqual(urlparse(url).path, "/rockingest_ai_review_test")
        self.assertEqual(os.environ.get("TOPO_QA_DISPOSABLE"), "1")
        fixtures = [[str(uuid4()) for _ in range(4)] for _ in range(2)]
        with psycopg.connect(url, row_factory=dict_row) as connection:
            try:
                for ordinal, (document, run, page, job) in enumerate(fixtures):
                    connection.execute("""INSERT INTO source_documents(id,original_filename,media_type,sha256,storage_path)
                        VALUES(%s,'Synthetic scoped source.pdf','application/pdf',%s,'/isolated/scoped.pdf')""",
                        [document, uuid4().hex * 2])
                    connection.execute("INSERT INTO ingestion_runs(id,source_document_id,status) VALUES(%s,%s,'completed')", [run, document])
                    connection.execute("""INSERT INTO source_cycles(id,source_document_id) VALUES(%s,%s)
                        ON CONFLICT(id) DO NOTHING""", [run, document])
                    connection.execute("""INSERT INTO source_pages(id,source_document_id,ingestion_run_id,page_number,text_content)
                        VALUES(%s,%s,%s,1,'Synthetic source')""", [page, document, run])
                    connection.execute("""INSERT INTO codex_jobs(id,workload,resource_type,resource_id,state,available_at)
                        VALUES(%s,'runtime_review','source_page',%s,'queued',now()-(%s * interval '1 minute'))""",
                        [job, page, 2 - ordinal])
                selected = fixtures[1]
                with patch("psycopg.connect", return_value=nullcontext(connection)):
                    self.assertEqual(next_job_id(url, "runtime_review", source_document_id=selected[0]), selected[3])
                    job = claim_job(url, "runtime_review", source_document_id=selected[0])
                    self.assertEqual(job.id, selected[3])
                    self.assertIsNone(next_job_id(url, "runtime_review", source_document_id=selected[0]))
                    self.assertIsNone(claim_job(url, "runtime_review", source_document_id=selected[0]))
                    self.assertEqual(next_job_id(url, "runtime_review"), fixtures[0][3])
                other = connection.execute("SELECT state,attempt_count FROM codex_jobs WHERE id=%s", [fixtures[0][3]]).fetchone()
                self.assertEqual(other["state"], "queued")
                self.assertEqual(other["attempt_count"], 0)
            finally:
                connection.rollback()

    def test_snapshot_binding_and_model_budget_use_native_parameters(self):
        import psycopg

        url = os.environ["AI_EXTRACTION_REVIEW_TEST_DATABASE_URL"]
        self.assertEqual(urlparse(url).path, "/rockingest_ai_review_test")
        self.assertEqual(os.environ.get("TOPO_QA_DISPOSABLE"), "1")
        document, run, page, job = [str(uuid4()) for _ in range(4)]
        with psycopg.connect(url) as connection:
            try:
                connection.execute("""INSERT INTO source_documents(id,original_filename,media_type,sha256,storage_path)
                    VALUES(%s,'Synthetic job binding.pdf','application/pdf',%s,'/isolated/source.pdf')""",
                    [document, "a" * 64])
                connection.execute("INSERT INTO ingestion_runs(id,source_document_id,status) VALUES(%s,%s,'completed')", [run, document])
                connection.execute("""INSERT INTO source_pages(id,source_document_id,ingestion_run_id,page_number,text_content)
                    VALUES(%s,%s,%s,1,'1 unnamed 6a')""", [page, document, run])
                connection.execute("""INSERT INTO codex_jobs(id,workload,resource_type,resource_id,state,input_json,started_at)
                    VALUES(%s,'runtime_review','source_page',%s,'running','{}',now())""", [job, page])
                # Keep helper connections inside this rollback-only transaction;
                # execute every statement through the real psycopg connection.
                with patch("psycopg.connect", return_value=nullcontext(connection)):
                    digest = review_input_sha256(url, page, job_id=job)
                    self.assertEqual(review_input_sha256(url, page), digest)
                    self.assertRegex(digest, r"^[a-f0-9]{64}$")
                    for _ in range(6):
                        start_review_model_call(url, job)
                        finish_review_model_call(url, job)
                    with self.assertRaises(ReviewResponseError):
                        start_review_model_call(url, job)
                payload = connection.execute("SELECT input_json FROM codex_jobs WHERE id=%s", [job]).fetchone()[0]
                self.assertEqual(payload["reviewInputSha256"], digest)
                self.assertEqual(payload["reviewModelCalls"], 6)
                self.assertNotIn("reviewModelCallInFlight", payload)
            finally:
                connection.rollback()
