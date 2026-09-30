"""Exercise the Python job helpers with actual PostgreSQL parameter inference."""
from contextlib import nullcontext
import os
import unittest
from unittest.mock import patch
from urllib.parse import urlparse
from uuid import uuid4

from climbing_ingest_worker.codex_jobs import (
    finish_review_model_call, review_input_sha256, start_review_model_call,
)
from climbing_ingest_worker.review_response import ReviewResponseError


@unittest.skipUnless(os.environ.get("AI_EXTRACTION_REVIEW_TEST_DATABASE_URL"),
                     "requires the isolated review test database")
class NativeReviewJobDatabaseTests(unittest.TestCase):
    def test_snapshot_binding_and_model_budget_use_native_parameters(self):
        import psycopg

        url = os.environ["AI_EXTRACTION_REVIEW_TEST_DATABASE_URL"]
        self.assertEqual(urlparse(url).path, "/rockingest_ai_review_test")
        self.assertEqual(os.environ.get("TOPO_QA_DISPOSABLE"), "1")
        document, run, page, job = [str(uuid4()) for _ in range(4)]
        with psycopg.connect(url) as connection:
            try:
                connection.execute("""INSERT INTO source_documents(id,original_filename,media_type,sha256,storage_path)
                    VALUES(%s,'Synthetic job binding.pdf','application/pdf',%s,'/isolated/source.pdf')""",
                    [document, "a" * 64])
                connection.execute("INSERT INTO ingestion_runs(id,source_document_id,status) VALUES(%s,%s,'completed')", [run, document])
                connection.execute("""INSERT INTO source_pages(id,source_document_id,ingestion_run_id,page_number,text_content)
                    VALUES(%s,%s,%s,1,'1 unnamed 6a')""", [page, document, run])
                connection.execute("""INSERT INTO codex_jobs(id,workload,resource_type,resource_id,state,input_json,started_at)
                    VALUES(%s,'runtime_review','source_page',%s,'running','{}',now())""", [job, page])
                # Keep helper connections inside this rollback-only transaction;
                # execute every statement through the real psycopg connection.
                with patch("psycopg.connect", return_value=nullcontext(connection)):
                    digest = review_input_sha256(url, page, job_id=job)
                    self.assertEqual(review_input_sha256(url, page), digest)
                    self.assertRegex(digest, r"^[a-f0-9]{64}$")
                    for _ in range(6):
                        start_review_model_call(url, job)
                        finish_review_model_call(url, job)
                    with self.assertRaises(ReviewResponseError):
                        start_review_model_call(url, job)
                payload = connection.execute("SELECT input_json FROM codex_jobs WHERE id=%s", [job]).fetchone()[0]
                self.assertEqual(payload["reviewInputSha256"], digest)
                self.assertEqual(payload["reviewModelCalls"], 6)
                self.assertNotIn("reviewModelCallInFlight", payload)
            finally:
                connection.rollback()
