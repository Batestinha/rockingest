import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from climbing_ingest_worker.auto_patch import reconcile_fixture_readiness, fixture_expectation

URL=os.environ.get('AGENT_RUNTIME_TEST_DATABASE_URL')


class FixtureReadinessTest(unittest.TestCase):
    def test_legacy_baia_feedback_prose_cannot_become_an_expected_fact(self):
        row={'human_status':'useful','finding_type':'missing_candidate','entity_type':'sport_route',
             'source_page_id':str(uuid4()),'suggested_value_json':None,
             'current_value_json':{'problem':'Visible route rows have no candidates'},
             'evidence_text':'Route 1 6a','text_content':'Route 1 6a'}
        self.assertIsNone(fixture_expectation(row,'parser-v1'))
        row['suggested_value_json']={'expectedFact':{'entityType':'sport_route','displayName':'Route 1',
            'sourcePageId':row['source_page_id'],'sourceText':'Route 1 6a','extractionVersion':'parser-v1'}}
        self.assertIsNotNone(fixture_expectation(row,'parser-v1'))
        self.assertIsNone(fixture_expectation(row,'parser-v2'))
        row['suggested_value_json']['expectedFact']['sourceText']='Invented Route 1'
        self.assertIsNone(fixture_expectation(row,'parser-v1'))


@unittest.skipUnless(URL,'isolated parser database is not configured')
class ParserReadinessPostgresTest(unittest.TestCase):
    def setUp(self):
        from urllib.parse import urlsplit
        self.assertIn(urlsplit(URL).hostname,{'rockingest-heavy-lane-test-db','rockingest-heavy-lane-role-db'})
        self.cluster,self.document,self.run,self.page,self.evidence=[str(uuid4()) for _ in range(5)]
        self.config=SimpleNamespace(database_url=os.environ.get('AGENT_RUNTIME_TEST_EXECUTION_DATABASE_URL') or URL)
        with psycopg.connect(URL) as conn:
            conn.execute("INSERT INTO source_documents(id,original_filename,media_type,sha256,storage_path) VALUES(%s,'Baia test.pdf','application/pdf',%s,'/isolated/test-only.pdf')",[self.document,uuid4().hex*2])
            conn.execute("INSERT INTO ingestion_runs(id,source_document_id) VALUES(%s,%s)",[self.run,self.document])
            conn.execute("INSERT INTO source_pages(id,source_document_id,ingestion_run_id,page_number,text_content) VALUES(%s,%s,%s,1,'Route 1 6a')",[self.page,self.document,self.run])
            conn.execute("""INSERT INTO parser_gap_clusters(id,status,component,gap_key,summary,parser_version,accepted_count,source_document_count,eligibility_json)
                VALUES(%s,'eligible','route_parser',%s,'Missing rows','parser-v1',1,1,'{"eligible":true}')""",[self.cluster,self.cluster])
            conn.execute("""INSERT INTO parser_gap_evidence(id,cluster_id,source_kind,source_id,source_document_id,source_page_id,
                parser_version,component,gap_key,human_status,severity,finding_type,entity_type,current_value_json)
                VALUES(%s,%s,'deterministic_feedback',%s,%s,%s,'parser-v1','route_parser',%s,'useful','medium',
                'missing_candidate','sport_route','{"problem":"Missing source-visible route rows"}')""",
                [self.evidence,self.cluster,str(uuid4()),self.document,self.page,self.cluster])

    def test_unusable_evidence_blocks_once_then_changed_source_expectation_unblocks(self):
        reconcile_fixture_readiness(self.config)
        with psycopg.connect(URL,row_factory=dict_row) as conn:
            first=conn.execute('SELECT * FROM parser_gap_clusters WHERE id=%s',[self.cluster]).fetchone()
            self.assertEqual(first['fixture_readiness'],'blocked')
            self.assertFalse(first['eligibility_json']['eligible'])
            self.assertEqual(first['fixture_evidence_digest'],first['fixture_review_digest'])
            reviews=conn.execute("SELECT count(*) count FROM codex_jobs WHERE input_json->>'parserGapId'=%s",[self.cluster]).fetchone()['count']
            conn.execute('UPDATE parser_gap_evidence SET updated_at=now() WHERE id=%s',[self.evidence])
        reconcile_fixture_readiness(self.config)
        with psycopg.connect(URL,row_factory=dict_row) as conn:
            self.assertEqual(conn.execute('SELECT fixture_readiness FROM parser_gap_clusters WHERE id=%s',[self.cluster]).fetchone()['fixture_readiness'],'blocked')
            self.assertEqual(conn.execute("SELECT count(*) count FROM codex_jobs WHERE input_json->>'parserGapId'=%s",[self.cluster]).fetchone()['count'],reviews)
            value={'expectedFact':{'entityType':'sport_route','displayName':'Route 1','sourcePageId':self.page,
                'sourceText':'Route 1 6a','extractionVersion':'parser-v1'}}
            conn.execute('UPDATE parser_gap_evidence SET suggested_value_json=%s WHERE id=%s',[Jsonb(value),self.evidence])
        reconcile_fixture_readiness(self.config)
        with psycopg.connect(URL,row_factory=dict_row) as conn:
            updated=conn.execute('SELECT * FROM parser_gap_clusters WHERE id=%s',[self.cluster]).fetchone()
            self.assertEqual(updated['fixture_readiness'],'ready')
            self.assertTrue(updated['eligibility_json']['eligible'])
            self.assertNotEqual(first['fixture_evidence_digest'],updated['fixture_evidence_digest'])

    def test_migration_supersedes_duplicate_queued_intents_and_enforces_one_live_run(self):
        migration=(Path(__file__).resolve().parents[3]/'db/migrations/067_parser_fixture_readiness.sql').read_text()
        reconciliation=migration[migration.index('WITH ranked AS'):migration.index('CREATE FUNCTION')]
        with psycopg.connect(URL,row_factory=dict_row) as conn:
            with conn.transaction(force_rollback=True):
                conn.execute('DROP INDEX one_live_auto_patch_per_cluster')
                keeper=str(uuid4())
                conn.execute("INSERT INTO auto_patch_runs(id,cluster_id,branch_name,created_at) VALUES(%s,%s,'isolated-test',now()-interval '1 day')",[keeper,self.cluster])
                duplicate=str(uuid4())
                conn.execute("INSERT INTO auto_patch_runs(id,cluster_id,branch_name) VALUES(%s,%s,'isolated-test')",[duplicate,self.cluster])
                conn.execute(reconciliation)
                rows=conn.execute('SELECT id,status,superseded_by FROM auto_patch_runs WHERE cluster_id=%s ORDER BY created_at',[self.cluster]).fetchall()
                self.assertEqual([r['status'] for r in rows],['queued','cancelled'])
                self.assertEqual(str(rows[1]['superseded_by']),keeper)
                self.assertEqual(conn.execute("SELECT count(*) count FROM codex_runtime_events WHERE details_json->>'autoPatchRunId'=%s",[duplicate]).fetchone()['count'],1)
                with self.assertRaises(psycopg.errors.UniqueViolation),conn.transaction():
                    conn.execute("INSERT INTO auto_patch_runs(cluster_id,branch_name) VALUES(%s,'isolated-test')",[self.cluster])
