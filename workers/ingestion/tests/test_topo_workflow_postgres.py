"""Topo's real output transactions with an external provider fixture.

The upstream page checkpoint is supplied by the fixture; model calls are
replaced at the provider boundary, retaining the native controller receipt.
"""
from contextlib import nullcontext
import hashlib
import json
import os
import subprocess
import sys
import unittest
from unittest.mock import patch
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from climbing_ingest_worker import topo_record_jobs as jobs, workflow, codex_jobs
from test_capture_workflow_postgres import URL
from topo_provider_fixture import provider_result


@unittest.skipUnless(URL,'requires isolated migrated workflow database')
class TopoWorkflowTest(unittest.TestCase):
    provider_result=provider_result

    def setUp(self):
        self.runtime=URL.replace('climbing@','climbing_runtime@')
        self.db=workflow.Database(self.runtime)
        self.conn=self.enterContext(psycopg.connect(self.runtime,row_factory=dict_row,autocommit=True))
        self.provider_fixture_connection=self.enterContext(psycopg.connect(URL,autocommit=True))
        self.job_id,doc,run,page=(uuid4() for _ in range(4))
        self.page={'id':str(page),'pageNumber':1,'imageSha256':'b'*64,'units':[],'imageRegions':[]}
        digest=hashlib.sha256(str(doc).encode()).hexdigest()
        self.conn.execute("""INSERT INTO source_documents(id,original_filename,media_type,sha256,storage_path,status)
            VALUES(%s,'Isolated climbing workflow fixture.pdf','application/pdf',%s,'/qa/fixture.pdf','processed')""",[doc,digest])
        ingestion=self.conn.execute("""INSERT INTO ingestion_runs(id,source_document_id,status,page_count)
            VALUES(%s,%s,'queued',1) RETURNING *""",[run,doc]).fetchone()
        self.run_id=ingestion['workflow_run_id']
        self.conn.execute("INSERT INTO source_pages(id,source_document_id,ingestion_run_id,page_number) VALUES(%s,%s,%s,1)",[page,doc,run])
        with workflow.claim(self.db,'rockingest-ingestion','foreground',task_id=str(ingestion['workflow_task_id'])) as upstream:
            self.assertIsNotNone(upstream)
            with self.conn.transaction():
                upstream.checkpoint(self.conn,'page:1',{'fixture':'upstream page receipt','sourcePageId':str(page)})
                upstream.finish(self.conn,{'fixture':'upstream extraction receipt','sourceDocumentId':str(doc)})
                self.conn.execute("UPDATE ingestion_runs SET status='completed' WHERE id=%s",[run])
        self.task=self.conn.execute("""INSERT INTO topo_record_jobs(id,source_document_id,ingestion_run_id,
            source_sha256,source_evidence_sha256,run_sha256,inventory_sha256,input_json,total_pages)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s,1) RETURNING *""",
            [self.job_id,doc,run,digest,'c'*64,'d'*64,'e'*64,Jsonb({'pages':[self.page]})]).fetchone()

    def tearDown(self):
        workflow.transition(self.conn,'supersede',runId=str(self.run_id),reason='isolated_fixture_finished')

    def output(self,task):
        return json.dumps({'observations':[],'imageRegions':[]} if task=='topo_extraction'
            else {'rows':[],'headings':[],'notes':[],'imageRegions':[]})

    def process(self):
        with patch.object(jobs,'heavy_job_lease',return_value=nullcontext(True)),self.provider_result(self.output):
            return jobs._run_once(self.runtime)

    def test_page_pass_receipt_survives_restart_and_releases_only_finalizer(self):
        self.assertEqual(self.process()[1],'progressed')
        first=self.conn.execute('SELECT id,output_sha256 FROM topo_model_passes WHERE job_id=%s',[self.job_id]).fetchone()
        self.assertEqual(self.process()[1],'completed')
        self.assertEqual(self.conn.execute('SELECT count(*) AS n FROM topo_model_passes WHERE job_id=%s',[self.job_id]).fetchone()['n'],2)
        self.assertEqual(self.conn.execute('SELECT output_sha256 FROM topo_model_passes WHERE id=%s',[first['id']]).fetchone()['output_sha256'],first['output_sha256'])
        progress=self.conn.execute('SELECT state,remaining_tasks FROM workflow_progress WHERE run_id=%s',[self.run_id]).fetchone()
        self.assertEqual(progress,{'state':'active','remaining_tasks':2},'topo and source final audits are still required')
        self.assertIsNotNone(workflow.peek(self.db,'rockingest-candidate-review','background',kind='topo.finalize'))

    def test_completion_crash_retains_pass_checkpoint_and_reuses_it(self):
        self.process()
        with patch.object(workflow.Claim,'finish',side_effect=SystemExit(137)):
            with self.assertRaises(SystemExit):self.process()
        self.assertEqual(self.conn.execute('SELECT count(*) AS n FROM topo_model_passes WHERE job_id=%s',[self.job_id]).fetchone()['n'],2)
        with patch.object(jobs,'_run_codex_exec_locked',side_effect=AssertionError('Durable pass repeated')),patch.object(jobs,'heavy_job_lease',return_value=nullcontext(True)):
            self.assertEqual(jobs._run_once(self.runtime)[1],'completed')

    def test_malformed_output_remains_a_classified_same_task_retry(self):
        with patch.object(jobs,'heavy_job_lease',return_value=nullcontext(True)),self.provider_result('{bad-json'):
            self.assertEqual(jobs._run_once(self.runtime)[1],'failed')
        state=self.conn.execute('SELECT state,reason,interruption_class FROM workflow_tasks WHERE id=%s',[self.task['workflow_task_id']]).fetchone()
        self.assertEqual(state,{'state':'defective','reason':'malformed_topo_pass','interruption_class':'defective'})
        self.assertEqual(self.conn.execute('SELECT count(*) AS n FROM topo_model_passes WHERE job_id=%s',[self.job_id]).fetchone()['n'],0)
        self.assertEqual(self.conn.execute('SELECT count(*) AS n FROM topo_record_jobs WHERE ingestion_run_id=%s',[self.task['ingestion_run_id']]).fetchone()['n'],1)

    def test_provider_neutral_controller_receipt_is_preserved(self):
        with patch.object(jobs,'heavy_job_lease',return_value=nullcontext(True)),self.provider_result(self.output,model='fixture/vision-1',provider='compatible'):
            self.assertEqual(jobs._run_once(self.runtime)[1],'progressed')
        row=self.conn.execute("""SELECT p.model,c.provider,call.job_id FROM topo_model_passes p
            JOIN agent_calls call ON call.id=p.agent_call_id JOIN agent_connections c ON c.id=call.connection_id
            JOIN agent_attempt_receipts receipt ON receipt.call_id=call.id AND receipt.output_sha256=p.agent_output_sha256
            WHERE p.job_id=%s""",[self.job_id]).fetchone()
        self.assertEqual(row,{'model':'fixture/vision-1','provider':'compatible','job_id':self.job_id})

    def test_rate_limit_keeps_a_bounded_retry_on_the_same_task(self):
        from climbing_ingest_worker.agent_runtime import AgentError
        with patch.object(jobs,'heavy_job_lease',return_value=nullcontext(True)),patch.object(jobs,'_page_pass',
                side_effect=AgentError('subscription_rate_limited',retryable=True,retry_after_seconds=75)):
            self.assertEqual(jobs._run_once(self.runtime)[1],'deferred')
        row=self.conn.execute("""SELECT state,reason,interruption_class,extract(epoch FROM available_at-now()) AS delay
            FROM workflow_tasks WHERE id=%s""",[self.task['workflow_task_id']]).fetchone()
        self.assertEqual((row['state'],row['reason'],row['interruption_class']),('retrying','subscription_rate_limited','working'))
        self.assertGreater(row['delay'],70);self.assertLessEqual(row['delay'],75)
        with patch.object(jobs,'_page_pass',side_effect=AssertionError('Retried before deadline')):
            self.assertFalse(jobs._run_once(self.runtime)[0])

    def test_old_attempt_limit_does_not_abandon_unfinished_evidence(self):
        self.conn.execute('UPDATE topo_record_jobs SET attempt_count=4 WHERE id=%s',[self.job_id])
        self.assertEqual(self.process()[1],'progressed')
        self.assertEqual(self.conn.execute('SELECT attempt_count FROM topo_record_jobs WHERE id=%s',[self.job_id]).fetchone()['attempt_count'],5)

    def test_one_native_allocation_shares_fast_passes_and_rotates_sources(self):
        other=TopoWorkflowTest(methodName='test_page_pass_receipt_survives_restart_and_releases_only_finalizer')
        other.setUp();self.addCleanup(other.doCleanups);self.addCleanup(other.tearDown)
        with patch.object(jobs,'heavy_job_lease',return_value=nullcontext(True)),self.provider_result(self.output),patch.dict(os.environ,{'TOPOMARE_WORK_QUANTUM_SECONDS':'780'}):
            jobs.run_quantum(self.runtime)
        rows=self.conn.execute('SELECT job_id FROM topo_model_passes WHERE job_id=ANY(%s) ORDER BY created_at,id',[[self.job_id,other.job_id]]).fetchall()
        self.assertEqual([row['job_id'] for row in rows],[self.job_id,other.job_id,self.job_id,other.job_id])

    def test_staging_consumes_the_original_provider_deadline(self):
        clock=[1000.0]
        def stage(*_):clock[0]+=80;return 'page.png',None,[]
        with workflow.claim(self.db,'rockingest-topo-records','background',task_id=str(self.task['workflow_task_id'])) as owned:
            with self.provider_result(self.output),patch.object(jobs,'_staged_page',side_effect=stage),patch.object(jobs.time,'monotonic',side_effect=lambda:clock[0]),patch.dict(os.environ,{'TOPOMARE_WORK_QUANTUM_SECONDS':'780'}):
                jobs._page_pass(self.conn,self.task,self.page,'extraction',owned=owned,deadline=1100.0)
            self.assertEqual(self.provider_timeouts,[20])

    def test_expired_staging_budget_defers_without_a_provider_call(self):
        with patch.object(jobs,'heavy_job_lease',return_value=nullcontext(True)),self.provider_result(self.output),patch.object(jobs.time,'monotonic',return_value=1100.0):
            self.assertEqual(jobs._run_once(self.runtime,deadline=1090.0),(True,'deferred','work_quantum_complete',None))
        self.assertEqual(self.provider_timeouts,[])
        self.assertEqual(self.conn.execute('SELECT count(*) AS n FROM topo_model_passes WHERE job_id=%s',[self.job_id]).fetchone()['n'],0)

    def test_stale_owner_cannot_append_a_model_pass(self):
        with workflow.claim(self.db,'rockingest-topo-records','background',task_id=str(self.task['workflow_task_id'])) as owned:
            with psycopg.connect(URL) as admin:
                admin.execute("UPDATE workflow_tasks SET lease_expires_at=now()-interval '1 second' WHERE id=%s",[owned.id])
            with self.provider_result(self.output),self.assertRaisesRegex(jobs.TopoPassStageError,'claim lost'):
                jobs._page_pass(self.conn,self.task,self.page,'extraction',owned=owned)
        self.assertEqual(self.conn.execute('SELECT count(*) AS n FROM topo_model_passes WHERE job_id=%s',[self.job_id]).fetchone()['n'],0)

    def matching(self):
        # The delegated child retains the production page-readiness gate. Use
        # the native review importer and receipt, never replace that gate.
        from climbing_ingest_worker.codex_review import import_reviews
        from climbing_ingest_worker.parser_version import DETERMINISTIC_PARSER_VERSION
        page_id=self.page['id'];run=str(self.task['ingestion_run_id']);doc=str(self.task['source_document_id'])
        self.conn.execute("""INSERT INTO codex_jobs(workload,resource_type,resource_id,input_json)
            VALUES('runtime_review','source_page',%s,%s)""",[page_id,Jsonb({'ingestionRunId':run,'sourceDocumentId':doc})])
        review=codex_jobs.claim_job(self.runtime,'runtime_review',source_document_id=doc)
        self.assertIsNotNone(review)
        try:
            source_hash=codex_jobs.review_input_sha256(self.runtime,page_id,job_id=review.id)
            record={'ingestionRunId':run,'sourceDocumentId':doc,'sourcePageId':page_id,'deterministicCandidateCount':0,
                'result':{'summary':{'overallAssessment':'Isolated reviewed evidence fixture'},'findings':[],
                    'deterministicFeedback':[],'warnings':[],'passRecommendation':'pass_with_manual_review',
                    'checklist':{'checkedEveryCandidate':True},'candidateAudit':{'deterministicCandidateCount':0,
                        'reviewedCandidateCount':0,'acceptedCandidateCount':0,'suspectCandidateCount':0,'rejectedCandidateCount':0}}}
            with workflow.output_transaction(self.runtime,review.workflow_claim):
                ids=import_reviews(self.runtime,{'reviews':[record]},review_only=True)
                codex_jobs.succeed_job(self.runtime,review,review_receipt={'reviewId':ids[0],'inputSha256':source_hash,
                    'contextSha256':'a'*64,'parserVersion':DETERMINISTIC_PARSER_VERSION})
        finally:codex_jobs.release_job(review)
        self.conn.execute("""INSERT INTO codex_jobs(workload,resource_type,resource_id,input_json)
            VALUES('targeted_repair','ingestion_run',%s,'{"task":"match_topo_labels"}')""",[self.task['ingestion_run_id']])
        job=codex_jobs.claim_job(self.runtime,'targeted_repair')
        self.assertIsNotNone(job);self.addCleanup(codex_jobs.release_job,job)
        return job

    def matching_child(self,job):
        return subprocess.run([sys.executable,'-m','climbing_ingest_worker.topo_matching',
            '--ingestion-run-id',str(self.task['ingestion_run_id'])],
            input=json.dumps({'taskId':job.workflow_claim.id,'token':job.workflow_claim.token}),text=True,
            capture_output=True,timeout=30,env={**os.environ,'DATABASE_URL':self.runtime,
                'TOPOMARE_WORK_JOB':'rockingest-candidate-review'})

    def test_delegated_matching_child_commits_under_the_parent_session_claim(self):
        job=self.matching();result=self.matching_child(job)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertFalse(json.loads(result.stdout)['more'])
        row=self.conn.execute('SELECT state FROM workflow_tasks WHERE id=%s',[job.workflow_claim.id]).fetchone()
        self.assertEqual(row['state'],'completed')
        self.assertEqual(self.conn.execute('SELECT state FROM codex_jobs WHERE id=%s',[job.id]).fetchone()['state'],'succeeded')

    def test_expired_parent_cannot_delegate_a_new_output_transaction(self):
        job=self.matching()
        with psycopg.connect(URL) as admin:
            admin.execute("UPDATE workflow_tasks SET lease_expires_at=now()-interval '1 second' WHERE id=%s",[job.workflow_claim.id])
        result=self.matching_child(job)
        self.assertNotEqual(result.returncode,0)
        self.assertIn('claim lost',result.stderr)
        self.assertEqual(self.conn.execute('SELECT count(*) AS n FROM workflow_results WHERE task_id=%s',[job.workflow_claim.id]).fetchone()['n'],0)


if __name__=='__main__':unittest.main()
