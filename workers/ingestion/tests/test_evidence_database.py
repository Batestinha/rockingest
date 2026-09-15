"""Cross-migration integration in the explicitly isolated disposable PostgreSQL lane."""
import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from PIL import Image

from climbing_ingest_worker.db import Database, IngestionJob
from climbing_ingest_worker.evidence_computation import process_computation
from climbing_ingest_worker.ocr_adjudication import persist_page_adjudication
from climbing_ingest_worker.ocr_regions import extract_region_set
from climbing_ingest_worker.source_asset_storage import persist_source_asset, store_lossless_crop


@unittest.skipUnless(os.environ.get("ROCKINGEST_DATABASE_TESTS") == "1", "explicit isolated PostgreSQL integration")
class EvidenceDatabaseTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import psycopg
        from psycopg import sql
        cls.admin = "postgresql://climbing@rockingest-74h-postgres:5432/postgres"
        cls.database_name = "extraction74_" + uuid4().hex[:12]
        with psycopg.connect(cls.admin, autocommit=True) as conn:
            conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(cls.database_name)))
        cls.database_url = cls.admin.rsplit("/", 1)[0] + "/" + cls.database_name
        cls.db = Database(cls.database_url)
        migrations = sorted(Path("db/migrations").glob("0*.sql"))
        migrations = [path for path in migrations if int(path.name[:3]) <= 30]
        migrations += [Path("/contract-migrations/031.sql"), Path("db/migrations/032_ocr_topo_evidence.sql"), Path("/contract-migrations/033.sql")]
        with cls.db.connect() as conn:
            for migration in migrations:
                conn.execute(migration.read_text(encoding="utf-8"), prepare=False)
                conn.commit()

    @classmethod
    def tearDownClass(cls):
        import psycopg
        from psycopg import sql
        with psycopg.connect(cls.admin, autocommit=True) as conn:
            conn.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(cls.database_name)))

    def source(self, directory, *, text="1 Pedra Bonita 6a", role="text"):
        from psycopg.types.json import Jsonb
        path = Path(directory) / "source.png"
        image = Image.new("RGB", (300, 180), "white")
        image.save(path)
        def recipe(_image, recipe_id):
            return {"hypothesisId": recipe_id, "recipe": recipe_id, "text": text, "confidence": 80, "words": [], "rejectionReason": None}
        regions = extract_region_set(image, {"regions": [{"role": role, "boundingBox": {"x": 0, "y": 0, "width": 1, "height": 1}}]}, manifest={"fixture": True}, recipe_runner=recipe)
        document, run, page = str(uuid4()), str(uuid4()), str(uuid4())
        job = IngestionJob(run, document, str(path), "image/png", "source.png", hashlib.sha256(document.encode()).hexdigest())
        with self.db.connect() as conn:
            conn.execute("INSERT INTO source_documents (id,original_filename,media_type,sha256,storage_path) VALUES (%s,%s,%s,%s,%s)", [document,job.original_filename,job.media_type,job.source_sha256,job.storage_path])
            conn.execute("INSERT INTO ingestion_runs (id,source_document_id,status) VALUES (%s,%s,'completed')", [run,document])
            conn.execute("""INSERT INTO source_pages (id,source_document_id,ingestion_run_id,page_number,width,height,image_storage_path,text_content,artifact)
                VALUES (%s,%s,%s,1,300,180,%s,%s,%s)""", [page,document,run,str(path),text,Jsonb({"ocrRegionSet": regions,"tables": []})])
        self.db.write_extraction_artifact(job=job, source_page_id=page, artifact_type="ocr_region_set_v2", extractor_name="fixture", extractor_version="test", payload=regions)
        return job, page, regions["regions"][0]

    def review(self, job, page):
        return self.db.write_runtime_review(job=job, source_page_id=page,
            result={"provider": "codex-local", "promptVersion": "fixture", "summary": {}, "warnings": [], "findings": [], "deterministicFeedback": [], "passRecommendation": "pass_with_manual_review"},
            deterministic_candidate_count=0, deterministic_parser_version="worker-heuristic-v13")

    def action(self, region, action="retain", **extra):
        return {"action": action, "regionId": region["regionId"], "cropSha256": region["cropSha256"], "reason": "Fixture observed source", **extra}

    def complete(self, run):
        with self.db.connect() as conn:
            return conn.execute("SELECT rockingest_page_adjudications_complete(%s) AS complete", [run]).fetchone()["complete"]

    def test_adjudication_gate_atomic_candidates_retry_and_immutable_evidence(self):
        import psycopg
        from psycopg.types.json import Jsonb
        with tempfile.TemporaryDirectory() as directory:
            job, page, region = self.source(directory)
            self.assertFalse(self.complete(job.run_id))
            first_review = self.review(job, page)
            result = persist_page_adjudication(self.db, job=job, source_page_id=page, runtime_review_id=first_review,
                actions=[self.action(region, "retry_with_recipe", recipe="contrast_psm6")])
            self.assertEqual(result["candidateCount"], 0)
            self.assertFalse(self.complete(job.run_id))
            with self.db.connect() as conn:
                retry = str(conn.execute("SELECT j.id FROM ocr_retry_jobs j JOIN ocr_adjudications o ON o.id=j.adjudication_id WHERE o.runtime_review_id=%s", [first_review]).fetchone()["id"])
            with patch("climbing_ingest_worker.evidence_computation.run_recipe", return_value={"hypothesisId": "retry", "recipe": "contrast_psm6", "text": "1 Pedra Bonita 6a", "confidence": 90, "words": [], "rejectionReason": None}):
                self.assertEqual(process_computation(self.db, "ocr_retry", retry, storage_dir=Path(directory))["state"], "succeeded")
            self.assertFalse(self.complete(job.run_id))
            second_review = self.review(job, page)
            final = persist_page_adjudication(self.db, job=job, source_page_id=page, runtime_review_id=second_review, actions=[self.action(region)])
            self.assertGreater(final["candidateCount"], 0)
            self.assertFalse(self.complete(job.run_id))
            with self.db.connect() as conn:
                conn.execute("UPDATE codex_jobs SET state='succeeded',finished_at=now() WHERE resource_id=%s AND workload='runtime_review'", [page])
            self.assertTrue(self.complete(job.run_id))
            replay = persist_page_adjudication(self.db, job=job, source_page_id=page, runtime_review_id=second_review, actions=[self.action(region)])
            self.assertTrue(replay["replayed"])
            with self.db.connect() as conn:
                with self.assertRaises(psycopg.Error), conn.transaction():
                    conn.execute("UPDATE ocr_adjudications SET action='suppress' WHERE runtime_review_id=%s", [second_review])
                with self.assertRaises(psycopg.Error), conn.transaction():
                    conn.execute("UPDATE ocr_retry_jobs SET state='queued' WHERE id=%s", [retry])

    def test_novel_transcription_creates_pending_gap_and_no_human_stamp(self):
        with tempfile.TemporaryDirectory() as directory:
            job, page, region = self.source(directory, role="picture")
            review = self.review(job, page)
            result = persist_page_adjudication(self.db, job=job, source_page_id=page, runtime_review_id=review,
                actions=[self.action(region, "ai_transcription", text="1 Pedra Bonita 6a", role="text", boundingBox=region["boundingBox"])])
            self.assertGreater(result["candidateCount"], 0)
            with self.db.connect() as conn:
                gaps = conn.execute("SELECT * FROM parser_gap_evidence WHERE review_id=%s", [review]).fetchall()
                self.assertEqual(len(gaps), 1)
                self.assertEqual(gaps[0]["human_status"], "pending")
                self.assertEqual(gaps[0]["finding_type"], "ocr_missed_text")
                self.assertEqual(gaps[0]["suggested_value_json"]["componentFixture"]["sourceCrop"]["sha256"], region["cropSha256"])
                candidates = conn.execute("SELECT raw_payload FROM candidate_entities WHERE ingestion_run_id=%s", [job.run_id]).fetchall()
                self.assertEqual(candidates[0]["raw_payload"]["name"]["evidenceOrigin"]["observedInOcr"], False)
                self.assertEqual(conn.execute("SELECT count(*) AS n FROM review_subject_stamps").fetchone()["n"], 0)

    def test_asset_exact_retry_and_metadata_mutation_rejected(self):
        import psycopg
        with tempfile.TemporaryDirectory() as directory:
            job, page, region = self.source(directory)
            with Image.open(job.storage_path) as image:
                crop = store_lossless_crop(image, box=region["boundingBox"], storage_dir=Path(directory))
            kwargs = {"job": job, "source_page_id": page, "crop": crop, "original_sha256": job.source_sha256, "source_locator": {"documentId": job.source_document_id}}
            first = persist_source_asset(self.db, **kwargs)
            self.assertEqual(first, persist_source_asset(self.db, **kwargs))
            with self.assertRaisesRegex(ValueError, "differs on exact retry"):
                persist_source_asset(self.db, **{**kwargs,"original_sha256":"f"*64})
            with self.db.connect() as conn:
                with self.assertRaises(psycopg.Error), conn.transaction():
                    conn.execute("UPDATE source_asset_evidence SET width=1 WHERE source_asset_id=%s", [first["assetId"]])


if __name__ == "__main__":
    unittest.main()
