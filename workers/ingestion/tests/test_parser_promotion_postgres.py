"""A stale host-verified candidate becomes fresh native work, once only."""
import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch
from uuid import uuid4

import psycopg

import test_capture_workflow_postgres as captures


@unittest.skipUnless(captures.URL, 'requires isolated migrated workflow database')
class ParserPromotionRecoveryTest(unittest.TestCase):
    setUp=captures.CaptureWorkflowTest.setUp
    tearDown=captures.CaptureWorkflowTest.tearDown

    def test_stale_promotion_is_preserved_and_resynthesis_is_idempotent(self):
        spec=importlib.util.spec_from_file_location('isolated_promoter',
            Path(__file__).resolve().parents[3]/'ops/direct-release/promote-parser.py')
        promoter=importlib.util.module_from_spec(spec);spec.loader.exec_module(promoter)
        cluster=str(uuid4());run_id=str(uuid4())
        with self.db.connect() as conn:
            conn.execute("""INSERT INTO parser_gap_clusters(id,component,gap_key,summary,parser_version,fixture_readiness)
                VALUES(%s,'candidates',%s,'Isolated stale candidate','fixture-v1','ready')""",[cluster,cluster])
            conn.execute("""INSERT INTO auto_patch_runs(id,cluster_id,branch_name,status,commit_sha,promotion_bundle_sha256)
                VALUES(%s,%s,'auto/parser-gap/isolated','promotion_queued',%s,%s)""",[run_id,cluster,'a'*40,'b'*64])
        def sql(statement):
            with psycopg.connect(captures.URL,autocommit=True) as conn:
                conn.execute(statement)
            return ''
        with patch.object(promoter,'sql',side_effect=sql):
            promoter.requeue_promotion(run_id)
            promoter.requeue_promotion(run_id)
        with self.db.connect() as conn:
            prior=conn.execute('SELECT status,commit_sha,promotion_bundle_sha256 FROM auto_patch_runs WHERE id=%s',[run_id]).fetchone()
            self.assertEqual(prior,{'status':'cancelled','commit_sha':'a'*40,'promotion_bundle_sha256':'b'*64})
            successors=conn.execute('SELECT id,status,local_eligibility_json FROM auto_patch_runs WHERE cluster_id=%s AND id<>%s',[cluster,run_id]).fetchall()
            self.assertEqual(len(successors),1)
            self.assertEqual(successors[0]['status'],'queued')
            self.assertEqual(successors[0]['local_eligibility_json']['supersedesStaleRunId'],run_id)
            jobs=conn.execute("""SELECT j.input_json,j.state,t.kind FROM codex_jobs j
                JOIN workflow_tasks t ON t.id=j.workflow_task_id
                WHERE j.workload='parser_patch' AND j.resource_id=%s""",[cluster]).fetchall()
            self.assertEqual(len(jobs),1)
            self.assertEqual(jobs[0]['kind'],'codex.parser_patch')
            self.assertEqual(jobs[0]['input_json']['autoPatchRunId'],str(successors[0]['id']))

    def test_independent_verifier_rejection_retains_bound_feedback_for_one_new_native_attempt(self):
        from types import SimpleNamespace
        from climbing_ingest_worker.auto_patch import previous_patch_failure
        spec=importlib.util.spec_from_file_location('isolated_promoter',
            Path(__file__).resolve().parents[3]/'ops/direct-release/promote-parser.py')
        promoter=importlib.util.module_from_spec(spec);spec.loader.exec_module(promoter)
        cluster,run_id=str(uuid4()),str(uuid4())
        with self.db.connect() as conn:
            conn.execute("""INSERT INTO parser_gap_clusters(id,component,gap_key,summary,parser_version,fixture_readiness)
                VALUES(%s,'candidates',%s,'Isolated verifier rejection','fixture-v1','ready')""",[cluster,cluster])
            conn.execute("""INSERT INTO auto_patch_runs(id,cluster_id,branch_name,status,base_sha,commit_sha,
                promotion_bundle_sha256,fixture_evidence_digest)
                VALUES(%s,%s,'auto/parser-gap/isolated','promotion_verifying',%s,%s,%s,%s)""",
                [run_id,cluster,'a'*40,'b'*40,'c'*64,'d'*64])
        def sql(statement):
            with psycopg.connect(captures.URL,autocommit=True) as conn:conn.execute(statement)
            return ''
        failure=promoter.VerificationFailure("Independent route assertion failed: expected '6a+', received '6b'")
        with patch.object(promoter,'sql',side_effect=sql):
            promoter.requeue_promotion(run_id,verification_failure=failure)
            promoter.requeue_promotion(run_id,verification_failure=failure)
        with self.db.connect() as conn:
            prior=conn.execute('SELECT status,commit_sha,promotion_bundle_sha256 FROM auto_patch_runs WHERE id=%s',[run_id]).fetchone()
            self.assertEqual(prior,{'status':'failed','commit_sha':'b'*40,'promotion_bundle_sha256':'c'*64})
            successors=conn.execute('SELECT id,status,local_eligibility_json FROM auto_patch_runs WHERE cluster_id=%s AND id<>%s',[cluster,run_id]).fetchall()
            self.assertEqual(len(successors),1)
            replacement=str(successors[0]['id'])
            self.assertEqual(successors[0]['status'],'queued')
            self.assertEqual(successors[0]['local_eligibility_json']['supersedesRejectedRunId'],run_id)
            job=conn.execute("""SELECT j.input_json,t.kind FROM codex_jobs j JOIN workflow_tasks t ON t.id=j.workflow_task_id
                WHERE j.resource_id=%s AND j.workload='parser_patch'""",[cluster]).fetchall()
            self.assertEqual(len(job),1)
            self.assertEqual(job[0]['kind'],'codex.parser_patch')
            self.assertEqual(job[0]['input_json']['autoPatchRunId'],replacement)
            self.assertEqual(conn.execute('SELECT count(*) AS n FROM processing_checkpoints WHERE resource_id=%s',[replacement]).fetchone()['n'],1)
        config=SimpleNamespace(database_url=captures.URL.replace('climbing@','climbing_runtime@'))
        self.assertIn(failure.feedback,previous_patch_failure(config,replacement,'a'*40,'d'*64))
        self.assertIsNone(previous_patch_failure(config,replacement,'e'*40,'d'*64))
        self.assertIsNone(previous_patch_failure(config,replacement,'a'*40,'e'*64))
