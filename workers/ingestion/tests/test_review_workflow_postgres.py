"""Real review claims, dependency release and atomic validated output imports.

The records are explicit isolated fixtures. Provider behavior is covered by the
separate native provider qualification case; these tests inject no human approval.
"""
import unittest
from unittest.mock import patch

import psycopg

import test_capture_workflow_postgres as captures
import test_extraction_workflow_postgres as extraction
from climbing_ingest_worker import workflow, codex_jobs, review_units
from climbing_ingest_worker.db import Database
from climbing_ingest_worker.codex_review import import_reviews
from climbing_ingest_worker.review_recovery import recovery_prompt
from climbing_ingest_worker.parser_version import DETERMINISTIC_PARSER_VERSION

URL=captures.URL


@unittest.skipUnless(URL,'requires isolated migrated workflow database')
class ReviewWorkflowTest(unittest.TestCase):
    setUp=captures.CaptureWorkflowTest.setUp
    tearDown=captures.CaptureWorkflowTest.tearDown
    capture=captures.CaptureWorkflowTest.capture
    extracting=extraction.ExtractionWorkflowTest.extracting
    save_page=extraction.ExtractionWorkflowTest.save_page

    def reviewing(self):
        runtime,job=self.extracting()
        page=self.save_page(runtime,job,1)
        runtime.yield_job(job)
        url=URL.replace('climbing@','climbing_runtime@')
        review=codex_jobs.claim_job(url,'runtime_review',source_document_id=job.source_document_id)
        self.assertIsNotNone(review)
        self.addCleanup(codex_jobs.release_job,review)
        return url,runtime,job,page,review

    def test_provider_limit_retries_same_task_without_creating_new_queue_rows(self):
        url,runtime,job,page,review=self.reviewing()
        codex_jobs.rate_limit_job(url,review,RuntimeError('429 retry-after: 60'))
        self.assertIsNone(codex_jobs.next_job_id(url,'runtime_review',source_document_id=job.source_document_id))
        with self.db.connect() as conn:
            state=conn.execute('SELECT * FROM workflow_tasks WHERE id=%s',[review.workflow_claim.id]).fetchone()
            self.assertEqual((state['state'],state['interruption_class']),('retrying','working'))
            self.assertEqual(conn.execute('SELECT count(*) AS n FROM codex_jobs WHERE resource_id=%s',[page]).fetchone()['n'],1)
        with psycopg.connect(URL) as conn:
            conn.execute('UPDATE workflow_tasks SET available_at=now() WHERE id=%s',[review.workflow_claim.id])
        retry=codex_jobs.claim_job(url,'runtime_review',source_document_id=job.source_document_id)
        self.addCleanup(codex_jobs.release_job,retry)
        self.assertEqual(retry.id,review.id)
        self.assertEqual(retry.workflow_claim.task['attempt'],2)
        codex_jobs.defer_job_for_auth(url,retry,RuntimeError('authentication unavailable'))
        with self.db.connect() as conn:
            state=conn.execute('SELECT state,interruption_class FROM workflow_tasks WHERE id=%s',[retry.workflow_claim.id]).fetchone()
            self.assertEqual(state,{'state':'external','interruption_class':'external'})

    def test_expired_review_owner_cannot_write_through_another_database_adapter(self):
        url,runtime,job,page,review=self.reviewing()
        with psycopg.connect(URL) as conn:
            conn.execute("UPDATE workflow_tasks SET lease_expires_at=now()-interval '1 second' WHERE id=%s",[review.workflow_claim.id])
        with self.assertRaisesRegex(psycopg.Error,'claim lost'):
            Database(url).write_extraction_artifact(job=job,source_page_id=page,artifact_type='stale-review-output',
                extractor_name='isolated',extractor_version='1',payload={'mustNotCommit':True})
        codex_jobs.release_job(review)
        with self.db.connect() as conn:
            self.assertEqual(conn.execute("SELECT count(*) AS n FROM extraction_artifacts WHERE source_page_id=%s AND artifact_type='stale-review-output'",[page]).fetchone()['n'],0)

    def test_processing_failure_keeps_a_valid_retry_projection_and_saved_work(self):
        url,runtime,job,page,review=self.reviewing()
        with self.db.connect() as conn:
            review.workflow_claim.checkpoint(conn,'isolated-saved-unit',{'retained':True})
        codex_jobs.fail_job(url,review,RuntimeError('isolated processing fault'))
        codex_jobs.release_job(review)
        with self.db.connect() as conn:
            native=conn.execute('SELECT state,finished_at FROM codex_jobs WHERE id=%s',[review.id]).fetchone()
            self.assertEqual(native,{'state':'queued','finished_at':None})
            task=conn.execute('SELECT state,interruption_class FROM workflow_tasks WHERE id=%s',[review.workflow_claim.id]).fetchone()
            self.assertEqual(task,{'state':'defective','interruption_class':'defective'})
            self.assertEqual(conn.execute("SELECT count(*) AS n FROM workflow_results WHERE task_id=%s AND result_key='isolated-saved-unit'",[review.workflow_claim.id]).fetchone()['n'],1)
            workflow.transition(conn,'retry',taskId=review.workflow_claim.id)
        resumed=codex_jobs.claim_job(url,'runtime_review',source_document_id=job.source_document_id)
        self.assertIsNotNone(resumed);self.addCleanup(codex_jobs.release_job,resumed)
        self.assertEqual(resumed.id,review.id);self.assertEqual(resumed.attempt_count,2)

    def test_bounded_call_budget_does_not_permanently_exhaust_the_durable_job(self):
        url,runtime,job,page,review=self.reviewing()
        with self.db.connect() as conn:
            conn.execute("UPDATE codex_jobs SET input_json=input_json||'{\"reviewModelCalls\":6}' WHERE id=%s",[review.id])
        codex_jobs.rate_limit_job(url,review,RuntimeError('429 retry-after: 60'))
        with psycopg.connect(URL) as conn:
            conn.execute('UPDATE workflow_tasks SET available_at=now() WHERE id=%s',[review.workflow_claim.id])
        resumed=codex_jobs.claim_job(url,'runtime_review',source_document_id=job.source_document_id)
        self.assertIsNotNone(resumed);self.addCleanup(codex_jobs.release_job,resumed)
        self.assertEqual(resumed.id,review.id)
        self.assertEqual(resumed.input_payload['reviewModelCalls'],0)
        self.assertEqual(resumed.input_payload['reviewBudgetAllocation'],2)

    def test_source_bound_validator_feedback_survives_a_native_retry(self):
        url,runtime,job,page,review=self.reviewing()
        diagnostic={'stage':'validate_review','exceptionType':'ReviewResponseError',
            'inputSha256':'a'*64,'unitManifest':'b'*64,'unitId':'c'*64,
            'rule':'candidate_coverage','detail':'Inspect every candidate exactly once'}
        codex_jobs.fail_job(url,review,RuntimeError('isolated validation failure'),details={'diagnostic':diagnostic})
        with psycopg.connect(URL) as conn:
            conn.execute('UPDATE workflow_tasks SET available_at=now() WHERE id=%s',[review.workflow_claim.id])
        resumed=codex_jobs.claim_job(url,'runtime_review',source_document_id=job.source_document_id)
        self.assertIsNotNone(resumed);self.addCleanup(codex_jobs.release_job,resumed)
        self.assertEqual(resumed.id,review.id)
        context=resumed.input_payload['reviewRecovery']
        self.assertIn(diagnostic['detail'],recovery_prompt(context,input_sha256='a'*64,
            unit_manifest='b'*64,unit_id='c'*64))
        self.assertEqual(recovery_prompt(context,input_sha256='d'*64,
            unit_manifest='b'*64,unit_id='c'*64),'')

    def test_parser_feedback_is_bound_to_the_same_base_and_source_evidence(self):
        from types import SimpleNamespace
        from uuid import uuid4
        from climbing_ingest_worker.auto_patch import patch_checkpoint, previous_patch_failure
        config=SimpleNamespace(database_url=URL)
        run_id=str(uuid4())
        patch_checkpoint(config,run_id,'patched_verification','failed',{
            'baseSha':'a'*40,'fixtureDigest':'b'*64,'feedback':'Prior public assertion failed'})
        self.assertIn('Prior public assertion failed',previous_patch_failure(config,run_id,'a'*40,'b'*64))
        self.assertIsNone(previous_patch_failure(config,run_id,'c'*40,'b'*64))
        self.assertIsNone(previous_patch_failure(config,run_id,'a'*40,'c'*64))
        self.assertIsNone(previous_patch_failure(config,str(uuid4()),'a'*40,'b'*64))

    def test_review_import_receipt_and_successors_share_one_commit(self):
        url,runtime,job,page,review=self.reviewing()
        source_hash=codex_jobs.review_input_sha256(url,page,job_id=review.id)
        record={'ingestionRunId':job.run_id,'sourceDocumentId':job.source_document_id,'sourcePageId':page,
            'deterministicCandidateCount':0,'result':{'summary':{'overallAssessment':'Isolated reviewed evidence fixture'},
            'findings':[],'deterministicFeedback':[],'warnings':[],'passRecommendation':'pass_with_manual_review',
            'checklist':{'checkedEveryCandidate':True},'candidateAudit':{'deterministicCandidateCount':0,
                'reviewedCandidateCount':0,'acceptedCandidateCount':0,'suspectCandidateCount':0,'rejectedCandidateCount':0}}}
        def complete():
            with workflow.output_transaction(url,review.workflow_claim):
                ids=import_reviews(url,{'reviews':[record]},review_only=True)
                codex_jobs.succeed_job(url,review,review_receipt={'reviewId':ids[0],'inputSha256':source_hash,
                    'contextSha256':'a'*64,'parserVersion':DETERMINISTIC_PARSER_VERSION})
        with patch.object(review.workflow_claim,'finish',side_effect=RuntimeError('injected finish failure')):
            with self.assertRaisesRegex(RuntimeError,'injected finish failure'): complete()
        with self.db.connect() as conn:
            self.assertEqual(conn.execute('SELECT count(*) AS n FROM llm_runtime_reviews WHERE source_page_id=%s',[page]).fetchone()['n'],0)
            self.assertEqual(conn.execute('SELECT count(*) AS n FROM runtime_review_completion_receipts WHERE source_page_id=%s',[page]).fetchone()['n'],0)
            self.assertEqual(conn.execute('SELECT state FROM codex_jobs WHERE id=%s',[review.id]).fetchone()['state'],'running')
        complete()
        with self.db.connect() as conn:
            self.assertEqual(conn.execute('SELECT state FROM workflow_tasks WHERE id=%s',[review.workflow_claim.id]).fetchone()['state'],'completed')
            self.assertTrue(conn.execute('SELECT rockingest_page_review_complete(%s) AS complete',[page]).fetchone()['complete'])


if __name__=='__main__': unittest.main()
