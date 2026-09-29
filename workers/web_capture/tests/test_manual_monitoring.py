from __future__ import annotations

import os
import unittest
import uuid
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import psycopg
from psycopg.rows import dict_row

from climbing_web_capture.db import WebCaptureDatabase


@unittest.skipUnless(os.getenv("WEB_CAPTURE_TEST_DATABASE_URL"), "requires an isolated fixture database")
class ManualMonitoringTests(unittest.TestCase):
    def test_manual_capture_can_claim_and_heartbeat_while_automatic_capture_is_off(self) -> None:
        url = os.environ["WEB_CAPTURE_TEST_DATABASE_URL"]
        schema = "manual_capture_" + uuid.uuid4().hex
        with psycopg.connect(url, autocommit=True, row_factory=dict_row) as admin:
            admin.execute('CREATE EXTENSION IF NOT EXISTS "uuid-ossp"; CREATE EXTENSION IF NOT EXISTS pg_trgm')
            admin.execute(f"CREATE SCHEMA {schema}")
            try:
                admin.execute(f"SET search_path TO {schema}, public")
                admin.execute("CREATE TABLE source_documents(id uuid PRIMARY KEY, sha256 text, storage_path text);"
                    "CREATE TABLE reviewers(id uuid PRIMARY KEY); CREATE TABLE source_pages(id uuid PRIMARY KEY)")
                root = Path(__file__).resolve().parents[3]
                for name in ["018_monitored_web_sources.sql", "020_web_capture_observation_leases.sql"]:
                    admin.execute((root / "db/migrations" / name).read_text())
                admin.execute("CREATE FUNCTION rockingest_automation_allowed() RETURNS boolean LANGUAGE sql AS 'SELECT true'")
                for label, status, trigger in [("manual", "paused", "manual"), ("scheduled", "paused", "scheduled"), ("archived", "archived", "manual")]:
                    source = admin.execute("INSERT INTO web_sources(display_name,start_url,normalized_url,monitoring_status)"
                        " VALUES(%s,%s,%s,%s) RETURNING id", [label, f"https://example.test/{label}", f"https://example.test/{label}", status]).fetchone()
                    admin.execute("INSERT INTO web_source_checks(web_source_id,trigger_kind) VALUES(%s,%s)", [source["id"], trigger])
                parsed = urlsplit(url)
                query = dict(parse_qsl(parsed.query)); query["options"] = f"-csearch_path={schema},public"
                isolated_url = urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(query), parsed.fragment))
                database = WebCaptureDatabase(isolated_url)
                self.assertIsNone(database.next_runnable_check_id("background"))
                self.assertIsNotNone(database.next_runnable_check_id("foreground"))
                job = database.claim_next_check("foreground")
                self.assertIsNotNone(job)
                self.assertEqual(job.trigger_kind, "manual")
                self.assertTrue(database.heartbeat_check(job))
                row = admin.execute("SELECT status,lease_expires_at,heartbeat_at FROM web_source_checks WHERE id=%s", [job.check_id]).fetchone()
                self.assertEqual(row["status"], "processing")
                self.assertIsNotNone(row["lease_expires_at"]); self.assertIsNotNone(row["heartbeat_at"])
                self.assertIsNone(admin.execute("SELECT next_check_at FROM web_sources WHERE id=%s", [job.source_id]).fetchone()["next_check_at"])
                admin.execute("CREATE OR REPLACE FUNCTION rockingest_automation_allowed() RETURNS boolean LANGUAGE sql AS 'SELECT false'")
                self.assertFalse(database.heartbeat_check(job), "manual capture still obeys global suspension")
            finally:
                admin.execute("SET search_path TO public")
                admin.execute(f"DROP SCHEMA {schema} CASCADE")


if __name__ == "__main__":
    unittest.main()
