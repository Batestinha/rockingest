"""Website capture against migrated PostgreSQL and the actual runtime roles."""
import os
from pathlib import Path
import tempfile
import unittest
from uuid import uuid4
from unittest.mock import patch

import httpx
import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from climbing_ingest_worker.workflow import transition
from climbing_web_capture.capture import WebCaptureEngine, CaptureYield
from climbing_web_capture.config import WebCaptureConfig
from climbing_web_capture.db import WebCaptureDatabase
from climbing_web_capture.storage import ContentAddressedStore

URL=os.environ.get('WORKFLOW_CAPTURE_TEST_DATABASE_URL')


@unittest.skipUnless(URL,'requires isolated migrated workflow database')
class WebsiteWorkflowTest(unittest.TestCase):
    def setUp(self):
        assert URL=='postgresql://climbing@127.0.0.1/rockingest_workflow_test'
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.db=WebCaptureDatabase(URL.replace('climbing@','climbing_runtime@'),storage_dir=self.root)
        self.owned_runs=[]
        self.unavailable=False
        self.requests=[]
        def website(request):
            self.requests.append(request.url.path)
            path=request.url.path
            if path=='/robots.txt':
                return httpx.Response(200,content=b'User-agent: *\nAllow: /\n')
            if path=='/page/2' and self.unavailable:
                return httpx.Response(503,content=b'unavailable')
            pages={'/':b'<html><head><link rel="next" href="/page/2"></head><body><main><h1>Sector Cabo</h1><p>1. Route Fenda 6a</p></main></body></html>',
                '/page/2':b'<main><h1>Sector Baia</h1><p>2. Via Norte 5c</p></main>'}
            return httpx.Response(200,headers={'Content-Type':'text/html'},content=pages[path]) if path in pages else httpx.Response(404)
        self.client=self.enterContext(httpx.Client(transport=httpx.MockTransport(website),follow_redirects=False))
        self.engine=WebCaptureEngine(config=WebCaptureConfig(database_url=self.db.database_url,storage_dir=self.root),
            store=ContentAddressedStore(self.root),client_factory=lambda _policy:self.client,
            resolver=lambda _host,_port:['93.184.216.34'],sleeper=lambda _seconds:None,monotonic=lambda:0.0,
            checkpoint_load=self.db.load_checkpoint,checkpoint_save=self.db.save_checkpoint)

    def tearDown(self):
        self.db.release_workflow_claim()
        with self.db.connect() as conn:
            for run in self.owned_runs:
                if conn.execute('SELECT state FROM workflow_runs WHERE id=%s',[run]).fetchone()['state'] in ('active','suspended'):
                    transition(conn,'supersede',runId=str(run),reason='isolated_fixture_finished')

    def intake(self):
        with psycopg.connect(URL.replace('climbing@','climbing_api@'),row_factory=dict_row) as conn:
            source=conn.execute('''INSERT INTO web_sources(display_name,start_url,normalized_url,crawl_config_json)
                VALUES('Isolated climbing guide',%s,%s,%s) RETURNING id''',
                ['https://guide.example/','https://guide.example/'+str(uuid4()),Jsonb({'discoveryMode':'single','captureAssets':False})]).fetchone()['id']
            check=conn.execute("INSERT INTO web_source_checks(web_source_id,trigger_kind,settings_snapshot_json) VALUES(%s,'initial',%s) RETURNING *",
                [source,Jsonb({'freshProcessingRun':True})]).fetchone()
        self.owned_runs.append(check['workflow_run_id'])
        job=self.db.claim_next_check('foreground')
        self.assertEqual(job.check_id,str(check['id']))
        self.assertTrue(job.fresh_processing_run)
        return job,check

    def test_retry_frontier_progress_and_atomic_successor_registration(self):
        job,check=self.intake()
        self.unavailable=True
        with self.assertRaises(CaptureYield) as stopped:
            self.engine.capture(job,[])
        self.db.defer_continuation(job,reason=str(stopped.exception),retry_seconds=60,classification='working')
        with self.db.connect() as conn:
            task=conn.execute('SELECT * FROM workflow_tasks WHERE id=%s',[check['workflow_task_id']]).fetchone()
            self.assertEqual(task['state'],'retrying')
            self.assertEqual(task['progress_units'],1)
            self.assertIsNone(conn.execute('SELECT discovery_closed_at FROM workflow_runs WHERE id=%s',[check['workflow_run_id']]).fetchone()['discovery_closed_at'])
        with psycopg.connect(URL) as conn:
            conn.execute("UPDATE workflow_tasks SET available_at=now() WHERE id=%s",[check['workflow_task_id']])
        self.unavailable=False;self.requests.clear()
        job=self.db.claim_next_check('foreground')
        result=self.engine.capture(job,[])
        self.assertNotIn('/',self.requests)
        persisted=self.db.finalize_changed(job,result,None)
        self.db.release_workflow_claim()
        with self.db.connect() as conn:
            tasks=conn.execute('SELECT kind,state FROM workflow_tasks WHERE run_id=%s ORDER BY kind',[check['workflow_run_id']]).fetchall()
            self.assertEqual(tasks,[{'kind':'capture.web','state':'completed'},{'kind':'source.extract','state':'ready'},{'kind':'source.finalize','state':'ready'}])
            self.assertIsNotNone(conn.execute('SELECT workflow_task_id FROM ingestion_runs WHERE id=%s',[persisted['ingestionRunId']]).fetchone()['workflow_task_id'])
            self.assertEqual(conn.execute('SELECT state FROM workflow_runs WHERE id=%s',[check['workflow_run_id']]).fetchone()['state'],'active')

    def test_snapshot_and_successor_roll_back_if_completion_fails(self):
        job,check=self.intake()
        result=self.engine.capture(job,[])
        original_finish=self.db._workflow_claim.finish
        with patch.object(self.db._workflow_claim,'finish',side_effect=RuntimeError('injected commit failure')):
            with self.assertRaisesRegex(RuntimeError,'injected commit failure'):
                self.db.finalize_changed(job,result,None)
        with self.db.connect() as conn:
            self.assertEqual(conn.execute('SELECT count(*) AS n FROM web_snapshots WHERE web_source_check_id=%s',[job.check_id]).fetchone()['n'],0)
            self.assertEqual(conn.execute("SELECT count(*) AS n FROM workflow_tasks WHERE run_id=%s AND kind='source.extract'",[check['workflow_run_id']]).fetchone()['n'],0)
        self.db.finalize_changed(job,result,None)

    def test_expired_owner_cannot_publish_snapshot_or_close_discovery(self):
        job,check=self.intake()
        result=self.engine.capture(job,[])
        with psycopg.connect(URL) as conn:
            conn.execute("UPDATE workflow_tasks SET lease_expires_at=now()-interval '1 second' WHERE id=%s",[check['workflow_task_id']])
        with self.assertRaisesRegex(psycopg.Error,'claim lost'):
            self.db.finalize_changed(job,result,None)
        self.db.release_workflow_claim()
        with self.db.connect() as conn:
            transition(conn,'reconcile')
            self.assertEqual(conn.execute('SELECT count(*) AS n FROM web_snapshots WHERE web_source_check_id=%s',[job.check_id]).fetchone()['n'],0)
            self.assertIsNone(conn.execute('SELECT discovery_closed_at FROM workflow_runs WHERE id=%s',[check['workflow_run_id']]).fetchone()['discovery_closed_at'])
        replacement=self.db.claim_next_check('foreground')
        self.assertNotEqual(replacement.lease_token,job.lease_token)
        self.db.finalize_changed(replacement,result,None)


if __name__=='__main__': unittest.main()
