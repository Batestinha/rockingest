"""Native QR result transactions; HTTP behavior has separate fetcher tests."""
import base64
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

import psycopg
from psycopg.types.json import Jsonb
from climbing_ingest_worker import workflow
from climbing_web_capture.qr_capture import QrCaptureWorker
from climbing_web_capture.storage import ContentAddressedStore
import workflow_fixture


@unittest.skipUnless(workflow_fixture.URL,'requires isolated migrated database')
class QrWorkflowTest(workflow_fixture.SourceWorkflowFixture):
    def setUp(self):
        super().setUp()
        self.root=Path(self.enterContext(TemporaryDirectory()))
        self.store=ContentAddressedStore(self.root)
        self.worker=QrCaptureWorker(self.db,SimpleNamespace(),self.store)
        artifact=str(uuid4());url='https://maps.app.goo.gl/fixture'
        digest=hashlib.sha256(url.encode()).hexdigest()
        item={'decoded':True,'rawPayloadBase64':base64.b64encode(url.encode()).decode(),'payloadSha256':digest,
            'location':{'status':'capture_required','semantics':'shortened_map_link','captureUrl':url}}
        request={'schemaVersion':'rockingest-qr-capture-request.v1','sourceArtifactId':artifact,'itemIndex':0,
            'sourceDocumentId':self.document,'sourcePageId':self.page,'ingestionRunId':self.ingestion,
            'requestedUrl':url,'payloadSha256':digest}
        with self.connect() as conn:
            conn.execute("""INSERT INTO extraction_artifacts(id,ingestion_run_id,source_page_id,artifact_type,extractor_name,extractor_version,payload)
                VALUES(%s,%s,%s,'qr_observations_v1','isolated-qr-fixture','1',%s)""",[artifact,self.ingestion,self.page,Jsonb({'items':[item]})])
            row=conn.execute("""INSERT INTO qr_capture_requests(qr_artifact_id,qr_item_index,ingestion_run_id,source_document_id,
                source_page_id,request_json) VALUES(%s,0,%s,%s,%s,%s) RETURNING id,workflow_task_id""",
                [artifact,self.ingestion,self.document,self.page,Jsonb(request)]).fetchone()
            self.request_id=str(row['id']);self.task_id=str(row['workflow_task_id'])

    def result(self,failure=None):
        manifest={'requestId':self.request_id,'redirectChain':['https://maps.app.goo.gl/fixture'],
            'finalUrl':None,'failure':failure}
        stored=self.store.put_manifest(manifest)
        return {'manifest':manifest,'manifestSha256':stored.sha256,'manifestStoragePath':str(stored.storage_path),
            'location':None,'failure':failure}

    def test_process_loss_recovers_the_same_request_and_preserves_its_attempt_sequence(self):
        with patch('climbing_web_capture.qr_capture.capture_link',side_effect=SystemExit(137)):
            with self.assertRaises(SystemExit):self.worker.process(self.task_id)
        with self.connect() as conn:
            self.assertEqual(conn.execute('SELECT state FROM qr_capture_requests WHERE id=%s',[self.request_id]).fetchone()['state'],'running')
        with patch('climbing_web_capture.qr_capture.capture_link',return_value=self.result()):
            self.assertEqual(self.worker.next_runnable(),self.task_id)
            self.assertTrue(self.worker.process(self.task_id))
            self.assertFalse(self.worker.process(self.task_id))
        with self.connect() as conn:
            self.assertEqual(conn.execute('SELECT state,attempt_count FROM qr_capture_requests WHERE id=%s',[self.request_id]).fetchone(),
                {'state':'succeeded','attempt_count':2})
            self.assertEqual(conn.execute('SELECT attempt_number FROM qr_capture_attempts WHERE request_id=%s',[self.request_id]).fetchone()['attempt_number'],2)
            self.assertEqual(conn.execute('SELECT state FROM workflow_tasks WHERE id=%s',[self.task_id]).fetchone()['state'],'completed')

    def test_transient_fetch_recovers_after_more_than_three_attempts_without_new_requests(self):
        for attempt in range(4):
            with patch('climbing_web_capture.qr_capture.capture_link',return_value=self.result({'code':'bounded_fetch_failed','retryable':True})):
                self.worker.next_runnable();self.assertTrue(self.worker.process(self.task_id))
            self.assertIsNone(self.worker.next_runnable())
            with psycopg.connect(workflow_fixture.URL) as admin:
                admin.execute('UPDATE workflow_tasks SET available_at=now() WHERE id=%s',[self.task_id])
        self.worker.next_runnable()
        with patch('climbing_web_capture.qr_capture.capture_link',return_value=self.result()):
            self.assertTrue(self.worker.process(self.task_id))
        with self.connect() as conn:
            self.assertEqual(conn.execute('SELECT attempt_count FROM qr_capture_requests WHERE id=%s',[self.request_id]).fetchone()['attempt_count'],5)
            self.assertEqual(conn.execute('SELECT count(*) AS n FROM qr_capture_attempts WHERE request_id=%s',[self.request_id]).fetchone()['n'],5)
            self.assertEqual(conn.execute('SELECT count(*) AS n FROM qr_capture_requests WHERE source_page_id=%s',[self.page]).fetchone()['n'],1)

    def test_expired_worker_cannot_append_capture_results(self):
        def expired(*_args,**_kwargs):
            with psycopg.connect(workflow_fixture.URL) as admin:
                admin.execute("UPDATE workflow_tasks SET lease_expires_at=now()-interval '1 second' WHERE id=%s",[self.task_id])
            return self.result()
        with patch('climbing_web_capture.qr_capture.capture_link',side_effect=expired):
            with self.assertRaisesRegex(psycopg.Error,'claim lost'):self.worker.process(self.task_id)
        with self.connect() as conn:
            self.assertEqual(conn.execute('SELECT count(*) AS n FROM qr_capture_attempts WHERE request_id=%s',[self.request_id]).fetchone()['n'],0)


if __name__=='__main__':unittest.main()
