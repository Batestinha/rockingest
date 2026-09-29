"""Native runtime grants and durable receipts in a disposable migrated database."""
from __future__ import annotations

import os
import unittest
import uuid

from climbing_ingest_worker.db import Database, IngestionJob


@unittest.skipUnless(os.environ.get('SOURCE_VERIFICATION_TEST_ADMIN_URL'),'isolated PostgreSQL fixture required')
class SourceVerificationPostgresTest(unittest.TestCase):
    def test_runtime_receipt_survives_reconnect_and_rejects_wrong_or_suspended_source(self):
        import psycopg
        from dataclasses import replace
        from psycopg.rows import dict_row

        with psycopg.connect(os.environ['SOURCE_VERIFICATION_TEST_ADMIN_URL'],autocommit=True,row_factory=dict_row) as admin:
            document=str(uuid.uuid4())
            digest='a'*64
            path='/tmp/disposable-verified-source.web-snapshot.zip'
            admin.execute("""INSERT INTO source_documents(id,original_filename,media_type,sha256,storage_path)
                VALUES(%s,'fixture.zip','application/zip',%s,%s)""",[document,digest,path])
            run=str(admin.execute("""INSERT INTO ingestion_runs(source_document_id,status)
                VALUES(%s,'processing') RETURNING id""",[document]).fetchone()['id'])
            job=IngestionJob(run,document,path,'application/zip','fixture.zip',digest)
            evidence={'schemaVersion':'rockingest.ingestion-source-verification.v1',
                'ingestionRunId':run,'sourceDocumentId':document,'sourceSha256':digest,
                'storagePath':path,'fileIdentity':{'device':1,'inode':2,'size':100,'mtimeNs':3,
                'ctimeNs':4,'mode':0o100400,'uid':62005,'gid':62005}}
            db=Database(os.environ['SOURCE_VERIFICATION_TEST_RUNTIME_URL'])
            self.assertIsNone(db.read_source_verification(job))
            db.write_source_verification(job,evidence)
            reopened=Database(os.environ['SOURCE_VERIFICATION_TEST_RUNTIME_URL'])
            self.assertEqual(reopened.read_source_verification(job),evidence)
            with self.assertRaisesRegex(RuntimeError,'active source binding'):
                reopened.write_source_verification(replace(job,storage_path=path+'.different'),evidence)
            with self.assertRaisesRegex(RuntimeError,'active source binding'):
                reopened.write_source_verification(replace(job,source_sha256='b'*64),evidence)
            admin.execute("UPDATE source_automation_controls SET state='suspended' WHERE singleton")
            with self.assertRaisesRegex(RuntimeError,'active source binding'):
                reopened.write_source_verification(job,evidence)
            self.assertEqual(admin.execute("SELECT count(*) AS n FROM processing_checkpoints WHERE resource_id=%s",[run]).fetchone()['n'],1)
            with self.assertRaisesRegex(psycopg.errors.RaiseException,'immutable'):
                admin.execute("UPDATE processing_checkpoints SET state='changed' WHERE resource_id=%s",[run])


if __name__=='__main__':
    unittest.main()
