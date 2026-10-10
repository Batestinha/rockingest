"""Migrated, actual-role upstream page fixture for auxiliary worker contracts."""
import hashlib
import os
import unittest
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from climbing_ingest_worker import workflow

URL=os.getenv('WORKFLOW_CAPTURE_TEST_DATABASE_URL') or os.getenv('VISUAL_LOCATION_TEST_DATABASE_URL')

class SourceWorkflowFixture(unittest.TestCase):
    def setUp(self):
        assert URL and URL.rsplit('/',1)[1] in {'rockingest_workflow_test','rockingest_activity_test'}
        self.runtime=URL.replace('climbing@','climbing_runtime@')
        self.db=workflow.Database(self.runtime)
        self.connect=self.db.connect
        self.page,self.document,self.ingestion=(str(uuid4()) for _ in range(3))
        self.web={'normalizedHtml':{'sha256':'a'*64},'visualEvidence':{'renderer':'captured-html-print-v1','sha256':'b'*64}}
        with self.connect() as conn:
            conn.execute("""INSERT INTO source_documents(id,original_filename,media_type,sha256,storage_path,status)
                VALUES(%s,'Climbing evidence fixture','application/pdf',%s,'/qa/fixture.pdf','processed')""",
                [self.document,hashlib.sha256(self.document.encode()).hexdigest()])
            row=conn.execute("""INSERT INTO ingestion_runs(id,source_document_id,page_count)
                VALUES(%s,%s,1) RETURNING workflow_run_id,workflow_task_id""",[self.ingestion,self.document]).fetchone()
            self.run_id=str(row['workflow_run_id']);self.extract_id=str(row['workflow_task_id'])
            conn.execute('INSERT INTO source_pages(id,source_document_id,ingestion_run_id,page_number,artifact) VALUES(%s,%s,%s,1,%s)',
                [self.page,self.document,self.ingestion,Jsonb({'webSnapshot':self.web})])
            self.visual_task=str(conn.execute("SELECT id FROM workflow_tasks WHERE run_id=%s AND kind='page.visual_locations'",[self.run_id]).fetchone()['id'])
        with workflow.claim(self.db,'rockingest-ingestion','foreground',task_id=self.extract_id) as owned:
            self.assertIsNotNone(owned)
            with self.connect() as conn:
                owned.checkpoint(conn,'page:1',{'sourcePageId':self.page,'fixture':'upstream page boundary'})
                owned.finish(conn,{'fixture':'upstream extraction boundary'})
                conn.execute("UPDATE ingestion_runs SET status='completed' WHERE id=%s",[self.ingestion])

    def tearDown(self):
        with psycopg.connect(URL) as admin:
            admin.execute("UPDATE source_automation_controls SET state='active' WHERE singleton")
        with self.connect() as conn:
            workflow.transition(conn,'supersede',runId=self.run_id,reason='isolated_auxiliary_fixture_finished')
