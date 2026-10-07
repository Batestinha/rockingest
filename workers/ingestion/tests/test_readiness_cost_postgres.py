"""Keep readiness policy identical while avoiding unnecessary evidence checks."""
import os
from pathlib import Path
import re
import unittest
from uuid import uuid4

import psycopg
from psycopg.types.json import Jsonb

URL = os.environ.get("READINESS_COST_TEST_DATABASE_URL")
ROOT = Path(__file__).resolve().parents[3]


def original_function(filename, name):
    sql = (ROOT / "db/migrations" / filename).read_text()
    return re.search(r"CREATE (?:OR REPLACE )?FUNCTION " + name + r"\(.*?\$\$;", sql, re.S).group()


@unittest.skipUnless(URL, "requires isolated readiness cost database")
class ReadinessCostTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        assert URL == "postgresql://postgres@127.0.0.1/readiness_cost_test"
        cls.conn = psycopg.connect(URL, autocommit=True)
        cls.conn.execute("""
          CREATE TABLE ingestion_runs(id uuid,status text,page_count integer,next_page_number integer,allowed boolean);
          CREATE TABLE source_pages(id uuid,ingestion_run_id uuid,source_document_id uuid,page_number integer,image_storage_path text,review_complete boolean);
          CREATE TABLE codex_jobs(id uuid,workload text,resource_type text,resource_id uuid,created_at timestamptz,state text,input_json jsonb,last_error_code text,finished_at timestamptz);
          CREATE TABLE extraction_artifacts(ingestion_run_id uuid,source_page_id uuid,artifact_type text,payload jsonb);
          CREATE TABLE ocr_adjudications(ingestion_run_id uuid,source_page_id uuid,region_id text,action text,sequence integer);
          CREATE TABLE runtime_review_completion_receipts(id uuid,source_page_id uuid,job_id uuid,input_sha256 text,result_sha256 text);
          ALTER TABLE runtime_review_completion_receipts ADD COLUMN review_id uuid;
          CREATE TABLE llm_runtime_reviews(id uuid,source_page_id uuid,ingestion_run_id uuid,created_at timestamptz,status text,summary_json jsonb);
          CREATE TABLE burst(page_id uuid,previous_job_id uuid,input_json jsonb,available_at timestamptz,error_code text);
          CREATE SEQUENCE review_checks;
          CREATE FUNCTION rockingest_review_input_sha256(page_id uuid) RETURNS text LANGUAGE plpgsql VOLATILE AS $$
            BEGIN PERFORM nextval('review_checks'); RETURN (SELECT CASE WHEN review_complete THEN 'current' ELSE 'changed' END FROM source_pages WHERE id=page_id); END $$;
          CREATE FUNCTION rockingest_cycle_allowed(run_id uuid) RETURNS boolean LANGUAGE sql STABLE AS $$
            SELECT allowed FROM ingestion_runs WHERE id=run_id $$;
          CREATE FUNCTION rockingest_automation_allowed() RETURNS boolean LANGUAGE sql STABLE AS $$ SELECT true $$;
          CREATE FUNCTION rockingest_review_recovery_burst_candidates() RETURNS SETOF burst LANGUAGE sql STABLE AS $$ SELECT * FROM burst $$;
        """)
        cls.conn.execute(original_function("054_unattended_agents_and_fact_decisions.sql", "rockingest_page_review_complete"))
        cls.conn.execute(original_function("053_ai_extraction_review_completion.sql", "rockingest_review_completion"))
        cls.conn.execute(original_function("053_ai_extraction_review_completion.sql", "rockingest_page_adjudications_complete"))
        cls.conn.execute("ALTER FUNCTION rockingest_page_adjudications_complete(uuid) RENAME TO prior_adjudications_complete")
        cls.conn.execute(original_function("054_unattended_agents_and_fact_decisions.sql", "rockingest_review_recovery_candidates"))
        cls.conn.execute("ALTER FUNCTION rockingest_review_recovery_candidates() RENAME TO prior_recovery_candidates")
        cls.conn.execute((ROOT / "db/migrations/070_bounded_review_readiness.sql").read_text())
        cls.conn.execute((ROOT / "db/migrations/071_review_receipt_readiness_gate.sql").read_text())

    @classmethod
    def tearDownClass(cls):
        cls.conn.close()

    def setUp(self):
        self.conn.execute("TRUNCATE ingestion_runs,source_pages,codex_jobs,extraction_artifacts,ocr_adjudications,runtime_review_completion_receipts,llm_runtime_reviews,burst")

    def run_pages(self, *, status="completed", expected=2, numbers=(1, 2), complete=True, allowed=True):
        run, document = uuid4(), uuid4()
        self.conn.execute("INSERT INTO ingestion_runs VALUES(%s,%s,%s,1000,%s)", [run,status,expected,allowed])
        pages = []
        for number in numbers:
            page = uuid4(); pages.append(page)
            self.conn.execute("INSERT INTO source_pages VALUES(%s,%s,%s,%s,'immutable-page',%s)", [page,run,document,number,complete])
            job,review = uuid4(),uuid4()
            self.conn.execute("INSERT INTO codex_jobs VALUES(%s,'runtime_review','source_page',%s,now(),'succeeded','{}',NULL,now())",[job,page])
            self.conn.execute("INSERT INTO llm_runtime_reviews VALUES(%s,%s,%s,now(),'reviewed','{}')",[review,page,run])
            self.conn.execute("INSERT INTO runtime_review_completion_receipts VALUES(%s,%s,%s,'current','result',%s)",[uuid4(),page,job,review])
        return run, pages

    def compare_completion(self, run, expected):
        prior, actual = self.conn.execute("SELECT prior_adjudications_complete(%s),rockingest_page_adjudications_complete(%s)", [run,run]).fetchone()
        self.assertEqual(prior, actual)
        self.assertEqual(actual, expected)

    def test_completion_conditions_and_latest_region_decision(self):
        for options, expected in [({},True), ({"status":"processing"},False),
            ({"expected":None},False), ({"expected":0,"numbers":()},False),
            ({"numbers":(1,)},False), ({"numbers":(2,3)},False),
            ({"complete":False},False)]:
            with self.subTest(options=options):
                run,_ = self.run_pages(**options)
                self.compare_completion(run, expected)
        self.compare_completion(uuid4(),False)
        run,pages = self.run_pages()
        self.conn.execute("INSERT INTO extraction_artifacts VALUES(%s,%s,'ocr_region_set_v2',%s)", [run,pages[0],Jsonb({"regions":[{"regionId":"r1"}]})])
        self.compare_completion(run,False)
        self.conn.execute("INSERT INTO ocr_adjudications VALUES(%s,%s,'r1','accept',1)", [run,pages[0]])
        self.compare_completion(run,True)
        self.conn.execute("INSERT INTO ocr_adjudications VALUES(%s,%s,'r1','retry_with_recipe',2)", [run,pages[0]])
        self.compare_completion(run,False)
        self.conn.execute("INSERT INTO ocr_adjudications VALUES(%s,%s,'r1','reject',3)", [run,pages[0]])
        self.compare_completion(run,True)

    def test_boolean_check_stops_at_first_incomplete_page(self):
        run,_ = self.run_pages(expected=100,numbers=range(1,101),complete=False)
        self.conn.execute("ALTER SEQUENCE review_checks RESTART WITH 1")
        self.assertFalse(self.conn.execute("SELECT rockingest_page_adjudications_complete(%s)",[run]).fetchone()[0])
        self.assertEqual(self.conn.execute("SELECT last_value FROM review_checks").fetchone()[0],1)
        self.conn.execute("ALTER SEQUENCE review_checks RESTART WITH 1")
        self.assertFalse(self.conn.execute("SELECT prior_adjudications_complete(%s)",[run]).fetchone()[0])
        self.assertEqual(self.conn.execute("SELECT last_value FROM review_checks").fetchone()[0],100)

    def test_daily_recovery_keeps_identical_rows_and_burst_deduplication(self):
        for state,age,complete,allowed in [("failed",48,False,True),("failed",1,False,True),
            ("failed",48,True,True),("queued",48,False,True),("succeeded",48,False,True),
            ("failed",48,False,False)]:
            run,pages = self.run_pages(complete=complete,allowed=allowed)
            for page in pages:
                self.conn.execute("INSERT INTO codex_jobs VALUES(%s,'runtime_review','source_page',%s,now(),%s,%s,'agent_invalid_json',now()-%s*interval '1 hour')", [uuid4(),page,state,Jsonb({"reviewModelCallInFlight":True,"preserved":"value"}),age])
        first = self.conn.execute("SELECT id FROM source_pages LIMIT 1").fetchone()[0]
        self.conn.execute("INSERT INTO burst VALUES(%s,%s,'{}',now(),'burst-retry')",[first,uuid4()])
        with self.conn.transaction():
            before = self.conn.execute("SELECT * FROM prior_recovery_candidates() ORDER BY page_id").fetchall()
            after = self.conn.execute("SELECT * FROM rockingest_review_recovery_candidates() ORDER BY page_id").fetchall()
        self.assertEqual(after,before)
        self.assertEqual(len(after),4)
        self.assertEqual(sum(row[4]=='burst-retry' for row in after),1)

    def test_daily_branch_skips_evidence_checks_for_queued_jobs(self):
        _,pages = self.run_pages(expected=30,numbers=range(1,31),complete=False)
        for page in pages:
            self.conn.execute("INSERT INTO codex_jobs VALUES(%s,'runtime_review','source_page',%s,now(),'queued','{}',NULL,now()-interval '2 days')", [uuid4(),page])
        self.conn.execute("ALTER SEQUENCE review_checks RESTART WITH 1")
        self.assertEqual(self.conn.execute("SELECT * FROM rockingest_review_recovery_candidates()").fetchall(),[])
        self.assertFalse(self.conn.execute("SELECT is_called FROM review_checks").fetchone()[0])

    def test_missing_or_superseded_receipts_block_before_hashing(self):
        for mutation in ("DELETE FROM runtime_review_completion_receipts",
                         "UPDATE codex_jobs SET state='queued'",
                         """UPDATE llm_runtime_reviews SET summary_json='{"importState":"incomplete"}'"""):
            with self.subTest(mutation=mutation):
                self.setUp()
                run,_ = self.run_pages(expected=30,numbers=range(1,31))
                self.conn.execute(mutation)
                self.compare_completion(run,False)
                self.conn.execute("ALTER SEQUENCE review_checks RESTART WITH 1")
                self.assertFalse(self.conn.execute("SELECT rockingest_page_adjudications_complete(%s)",[run]).fetchone()[0])
                self.assertFalse(self.conn.execute("SELECT is_called FROM review_checks").fetchone()[0])


if __name__ == "__main__":
    unittest.main()
