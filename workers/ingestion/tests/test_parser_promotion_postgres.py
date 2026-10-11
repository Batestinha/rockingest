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
            promoter.requeue_stale_promotion(run_id)
            promoter.requeue_stale_promotion(run_id)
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
