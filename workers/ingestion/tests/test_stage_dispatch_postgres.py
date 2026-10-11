"""Real claims prove typed dispatch and round-robin source continuation."""
import os
import unittest
from uuid import uuid4
import psycopg
from climbing_ingest_worker.db import Database
from climbing_ingest_worker.work_receipts import WorkReceipts

URL=os.environ.get('STAGE_DISPATCH_TEST_DATABASE_URL')


@unittest.skipUnless(URL, 'requires the disposable stack database')
class StageDispatchTest(unittest.TestCase):
    def test_file_and_web_work_are_isolated_and_yielded_sources_rotate(self):
        self.assertEqual(os.environ.get('TOPO_QA_DISPOSABLE'),'1')
        self.assertIn('rockingest-heavy-lane-test-db/',URL)
        records=[]
        with psycopg.connect(URL) as conn:
            for number,kind in enumerate(['file_upload','file_upload','web_snapshot']):
                doc,run=uuid4(),uuid4()
                conn.execute("""INSERT INTO source_documents(id,source_kind,original_filename,media_type,storage_path,sha256)
                    VALUES(%s,%s,'Climbing fixture.pdf','application/pdf',%s,%s)""",
                    [doc,kind,f'/evidence/{doc}',uuid4().hex+uuid4().hex])
                conn.execute("""INSERT INTO ingestion_runs(id,source_document_id,status,service_class,created_at)
                    VALUES(%s,%s,'queued','foreground',now()+make_interval(secs=>%s))""",[run,doc,number])
                records.append((str(doc),str(run)))
        database=Database(URL)
        self.addCleanup(database._release_workflow_claim)
        first=database.claim_next_job('foreground',120,'file')
        self.assertEqual(first.run_id,records[0][1])
        WorkReceipts(database, first).write('rotation_probe', 'first', {'validated': True})
        database.yield_job(first)
        second=database.claim_next_job('foreground',120,'file')
        self.assertEqual(second.run_id,records[1][1],'the oldest source cannot reclaim every quantum')
        web_database=Database(URL)
        self.addCleanup(web_database._release_workflow_claim)
        web=web_database.claim_next_job('foreground',120,'web')
        self.assertEqual(web.run_id,records[2][1],'web extraction cannot consume file preparation or extraction')
        with psycopg.connect(URL) as conn:
            conn.execute("UPDATE source_cycles SET state='ended',ended_at=now() WHERE id=ANY(%s::uuid[])",[[run for _,run in records]])
            conn.execute("UPDATE ingestion_runs SET status='failed',lease_expires_at=NULL WHERE id=ANY(%s::uuid[])",[[run for _,run in records]])


if __name__=='__main__':unittest.main()
