"""Fully migrated capture fixtures; workers use the real restricted runtime role."""
import os
from uuid import uuid4
import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from climbing_ingest_worker.workflow import transition
from climbing_web_capture.db import WebCaptureDatabase

URL=os.getenv('WORKFLOW_CAPTURE_TEST_DATABASE_URL') or os.getenv('WEB_CAPTURE_TEST_DATABASE_URL')

class CaptureFixture:
    def setUp(self):
        assert URL and URL.rsplit('/',1)[1] in {'rockingest_workflow_test','rockingest_unattended_final'}
        self.database=WebCaptureDatabase(URL.replace('climbing@','climbing_runtime@'))
        self.runs=[];self.sources=[]

    def intake(self,*,status='active',trigger='initial',settings=None):
        identity=str(uuid4());address='https://capture.example.invalid/'+identity
        with psycopg.connect(URL.replace('climbing@','climbing_api@'),row_factory=dict_row) as conn:
            source=conn.execute("""INSERT INTO web_sources(display_name,start_url,normalized_url,monitoring_status,check_interval_minutes)
              VALUES('Isolated native capture fixture',%s,%s,%s,43200) RETURNING id""",[address,address,status]).fetchone()['id']
            check=conn.execute("""INSERT INTO web_source_checks(web_source_id,trigger_kind,settings_snapshot_json)
              VALUES(%s,%s,%s) RETURNING *""",[source,trigger,Jsonb(settings or {})]).fetchone()
        self.sources.append(source);self.runs.append(check['workflow_run_id'])
        return source,check

    def tearDown(self):
        self.database.release_workflow_claim()
        with psycopg.connect(URL,row_factory=dict_row) as conn:
            conn.execute("UPDATE source_automation_controls SET state='active' WHERE singleton")
            for run in self.runs:
                if conn.execute('SELECT state FROM workflow_runs WHERE id=%s',[run]).fetchone()['state'] in ('active','suspended'):
                    transition(conn,'supersede',runId=str(run),reason='isolated_capture_fixture_finished')
            conn.execute("UPDATE web_sources SET monitoring_status='archived',next_check_at=NULL WHERE id=ANY(%s)",[self.sources])
