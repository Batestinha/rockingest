"""Real review claims, fairness and immutable receipts; only extraction is a fixture."""
import os
import unittest
from urllib.parse import urlparse
from uuid import uuid4
import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from climbing_ingest_worker import codex_jobs as jobs, review_units, workflow
from climbing_ingest_worker.review_response import ReviewResponseError

@unittest.skipUnless(os.environ.get('AI_EXTRACTION_REVIEW_TEST_DATABASE_URL'),'isolated review database required')
class NativeReviewJobDatabaseTests(unittest.TestCase):
    def setUp(self):
        self.url=os.environ['AI_EXTRACTION_REVIEW_TEST_DATABASE_URL']
        self.assertEqual(urlparse(self.url).path,'/rockingest_ai_review_test')
        self.assertEqual(os.environ.get('TOPO_QA_DISPOSABLE'),'1')
        parsed=urlparse(self.url)
        self.runtime=parsed._replace(netloc='climbing_runtime@'+parsed.netloc.split('@')[-1]).geturl()
        self.db=workflow.Database(self.runtime)
        self.admin=self.enterContext(psycopg.connect(self.url,row_factory=dict_row,autocommit=True))
        self.runs=[];self.held=[];self.account=str(uuid4())
        self.routing=self.admin.execute('SELECT routing FROM processing_settings WHERE singleton').fetchone()['routing']
        self.admin.execute("""INSERT INTO agent_connections(id,name,provider,access_type,endpoint,capabilities)
            VALUES(%s,'Isolated review queue provider','compatible','api','http://rockingest-local-model:8000/v1',%s)""",
            [self.account,Jsonb({'verifiedConfigurations':[{'model':'fixture-review','reasoningSettings':{},
                'vision':True,'nativeContract':'2026-10-06.1'}]})])
        selection={'provider':'compatible','accessType':'api','endpoint':'http://rockingest-local-model:8000/v1',
            'model':'fixture-review','reasoningSettings':{},'accountPreferences':[self.account]}
        self.admin.execute('UPDATE processing_settings SET routing=%s WHERE singleton',
            [Jsonb({'version':3,'preferredAccountId':None,'tasks':{'runtime_review':{'primary':selection,'fallbacks':[]}}})])

    def tearDown(self):
        for job in reversed(self.held):jobs.release_job(job)
        for run in self.runs:workflow.transition(self.admin,'supersede',runId=run,reason='isolated_fixture_finished')
        self.admin.execute('UPDATE processing_settings SET routing=%s WHERE singleton',[Jsonb(self.routing)])
        self.admin.execute('DELETE FROM agent_connections WHERE id=%s',[self.account])

    def source(self,count=1,suspended=False):
        doc,run=map(str,(uuid4(),uuid4()));pages=[];ids=[]
        self.admin.execute("INSERT INTO source_documents(id,original_filename,media_type,sha256,storage_path) VALUES(%s,'Isolated review fixture.pdf','application/pdf',%s,'/isolated/review.pdf')",[doc,uuid4().hex*2])
        ingestion=self.admin.execute("INSERT INTO ingestion_runs(id,source_document_id,status,page_count) VALUES(%s,%s,'queued',%s) RETURNING *",[run,doc,count]).fetchone()
        workflow_id=str(ingestion['workflow_run_id']);self.runs.append(workflow_id)
        with workflow.claim(self.db,'rockingest-ingestion','foreground',task_id=str(ingestion['workflow_task_id'])) as upstream:
            self.assertIsNotNone(upstream)
            with self.db.connect() as conn:
                for number in range(1,count+1):
                    page,job=map(str,(uuid4(),uuid4()));pages.append(page);ids.append(job)
                    conn.execute("INSERT INTO source_pages(id,source_document_id,ingestion_run_id,page_number,text_content) VALUES(%s,%s,%s,%s,'Original source evidence')",[page,doc,run,number])
                    upstream.checkpoint(conn,'page:'+str(number),{'fixture':'extracted page','sourcePageId':page})
                    conn.execute("INSERT INTO codex_jobs(id,workload,resource_type,resource_id) VALUES(%s,'runtime_review','source_page',%s)",[job,page])
                upstream.finish(conn,{'fixture':'source extraction complete'})
                conn.execute("UPDATE ingestion_runs SET status='completed' WHERE id=%s",[run])
        if suspended:workflow.transition(self.admin,'suspend',runId=workflow_id,reason='fixture_source_pause')
        return doc,run,pages,ids

    def claim(self,doc=None):
        job=jobs.claim_job(self.runtime,'runtime_review',source_document_id=doc)
        self.assertIsNotNone(job);self.held.append(job);return job

    def wait(self,job):
        jobs.rate_limit_job(self.runtime,job,RuntimeError('429 retry-after: 60'))
        jobs.release_job(job)

    def test_unit_receipts_use_runtime_permissions_survive_reclaims_and_reject_changed_evidence(self):
        doc,run,pages,_=self.source();page=pages[0];job=self.claim(doc)
        digest=jobs.review_input_sha256(self.runtime,page,job_id=job.id)
        unit={'id':'1'*64,'total':2};manifest='2'*64
        review_units.select_unit(self.runtime,job.id,unit,manifest,0)
        for _ in range(2):
            jobs.start_review_model_call(self.runtime,job.id);jobs.finish_review_model_call(self.runtime,job.id)
        review_units.save_receipt(self.runtime,job,input_sha256=digest,manifest=manifest,unit_id=unit['id'],
            record={'sourcePageId':page,'result':{'test':'native immutable receipt'}},context_sha256='3'*64)
        review_units.yield_job(self.runtime,job,completed=1,total=2);jobs.release_job(job)
        self.assertEqual(len(review_units.load_receipts(self.runtime,page,digest,manifest)),1)
        self.assertFalse(self.admin.execute('SELECT rockingest_page_review_complete(%s) AS ready',[page]).fetchone()['ready'])
        with self.assertRaises(psycopg.Error),psycopg.connect(self.runtime) as conn:
            conn.execute('DELETE FROM runtime_review_unit_receipts WHERE source_page_id=%s',[page])
        resumed=self.claim(doc);self.assertEqual(resumed.id,job.id)
        review_units.select_unit(self.runtime,resumed.id,{'id':'4'*64,'total':2},manifest,1)
        payload=self.admin.execute('SELECT input_json FROM codex_jobs WHERE id=%s',[job.id]).fetchone()['input_json']
        self.assertEqual(payload['reviewModelCalls'],0)
        self.admin.execute("INSERT INTO candidate_entities(ingestion_run_id,source_document_id,source_page_id,entity_type,display_name,raw_payload) VALUES(%s,%s,%s,'area','Newly extracted fact','{}')",[run,doc,page])
        self.assertNotEqual(jobs.review_input_sha256(self.runtime,page),digest)
        with self.assertRaisesRegex(ReviewResponseError,'changed'):
            review_units.save_receipt(self.runtime,resumed,input_sha256=digest,manifest=manifest,
                unit_id='4'*64,record={'sourcePageId':page},context_sha256='5'*64)
        self.assertEqual(review_units.load_receipts(self.runtime,page,jobs.review_input_sha256(self.runtime,page),manifest),{})

    def test_large_source_cannot_starve_later_sources_and_paused_or_delayed_work_does_not_run(self):
        large=self.source(27);small=self.source(2);paused=self.source(suspended=True);delayed=self.source()
        self.wait(self.claim(delayed[0]))
        for expected in [large[3][0],small[3][0],large[3][1],small[3][1]]:
            self.assertEqual(jobs.next_job_id(self.runtime,'runtime_review'),expected)
            job=self.claim();self.assertEqual(job.id,expected);self.wait(job)
        self.assertEqual(self.admin.execute('SELECT sum(attempt_count) AS n FROM codex_jobs WHERE id=ANY(%s::uuid[])',[paused[3]]).fetchone()['n'],0)
        self.admin.execute('UPDATE agent_connections SET enabled=false WHERE id=%s',[self.account])
        self.assertIsNone(jobs.next_job_id(self.runtime,'runtime_review'))
        self.assertIsNone(jobs.claim_job(self.runtime,'runtime_review'))

    def test_same_task_recovery_preserves_receipts_and_does_not_starve_fresh_pages(self):
        doc,_,_,ids=self.source(3)
        first=self.claim(doc);self.assertEqual(first.id,ids[0]);jobs.release_job(first)
        # Loss of the owner session models a process crash; no replacement job.
        fresh=self.claim(doc);self.assertEqual(fresh.id,ids[1]);self.wait(fresh)
        second=self.claim(doc);self.assertEqual(second.id,ids[2]);self.wait(second)
        retry=self.claim(doc);self.assertEqual(retry.id,first.id);self.assertEqual(retry.attempt_count,2)
        attempts=self.admin.execute("SELECT interruption_class FROM workflow_events WHERE task_id=%s AND reason='executor_lost'",[retry.workflow_claim.id]).fetchall()
        self.assertEqual([r['interruption_class'] for r in attempts],['defective'])
        self.assertEqual(self.admin.execute('SELECT count(*) AS n FROM codex_jobs WHERE resource_id=%s',[first.resource_id]).fetchone()['n'],1)

    def test_source_selection_preserves_other_sources_and_never_falls_back(self):
        other=self.source();selected=self.source()
        job=self.claim(selected[0]);self.assertEqual(job.id,selected[3][0])
        self.assertIsNone(jobs.next_job_id(self.runtime,'runtime_review',source_document_id=selected[0]))
        self.assertIsNone(jobs.claim_job(self.runtime,'runtime_review',source_document_id=selected[0]))
        self.assertEqual(jobs.next_job_id(self.runtime,'runtime_review'),other[3][0])
        self.assertEqual(self.admin.execute('SELECT state,attempt_count FROM codex_jobs WHERE id=%s',[other[3][0]]).fetchone(),{'state':'queued','attempt_count':0})

    def test_snapshot_binding_and_model_budget_use_native_parameters(self):
        doc,_,pages,_=self.source();job=self.claim(doc)
        digest=jobs.review_input_sha256(self.runtime,pages[0],job_id=job.id)
        self.assertEqual(jobs.review_input_sha256(self.runtime,pages[0]),digest);self.assertRegex(digest,r'^[a-f0-9]{64}$')
        for _ in range(6):
            jobs.start_review_model_call(self.runtime,job.id);jobs.finish_review_model_call(self.runtime,job.id)
        with self.assertRaises(ReviewResponseError):jobs.start_review_model_call(self.runtime,job.id)
        payload=self.admin.execute('SELECT input_json FROM codex_jobs WHERE id=%s',[job.id]).fetchone()['input_json']
        self.assertEqual(payload['reviewInputSha256'],digest);self.assertEqual(payload['reviewModelCalls'],6)
        self.assertNotIn('reviewModelCallInFlight',payload)
