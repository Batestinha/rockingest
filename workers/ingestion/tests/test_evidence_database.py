"""Cross-migration integration in the explicitly isolated disposable PostgreSQL lane."""
import hashlib
import base64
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
from climbing_ingest_worker.source_asset_storage import persist_source_asset, store_lossless_crop, promote_page_assets
from climbing_ingest_worker.parsers import PageArtifact
from climbing_ingest_worker.georeference import gdal_project
from climbing_ingest_worker.topo_matching import match_run_topos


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
        if Path("/contract-migrations/036.sql").exists():
            migrations.append(Path("/contract-migrations/036.sql"))
        migrations += sorted(path for path in Path("db/migrations").glob("0*.sql") if 37 <= int(path.name[:3]) <= 44)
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
            workspace=str(uuid4())
            stack_hash='c'*64
            conn.execute("INSERT INTO ocr_stack_manifests(sha256,manifest) VALUES(%s,%s)",[stack_hash,Jsonb({'sha256':stack_hash,'fixture':True})])
            conn.execute("INSERT INTO workspace_documents(id) VALUES(%s)",[workspace])
            conn.execute("INSERT INTO source_versions(workspace_document_id,source_document_id) VALUES(%s,%s)",[workspace,document])
            conn.execute("""INSERT INTO processing_generations(workspace_document_id,ordinal,state,input_source_document_id,ocr_stack_sha256)
                VALUES(%s,1,'provisional',%s,%s)""",[workspace,document,stack_hash])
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
            # The experiment is not reusable until its affected expectation,
            # independent regressions and runtime/code identity are receipted.
            with self.db.connect() as conn:
                row=conn.execute("""SELECT q.*,g.ocr_stack_sha256 FROM quality_attempts q JOIN processing_generations g ON g.id=q.generation_id
                    JOIN ocr_retry_jobs j ON j.quality_attempt_id=q.id WHERE j.id=%s""",[retry]).fetchone()
                expectation=str(uuid4())
                conn.execute("""INSERT INTO verified_extraction_expectations(id,generation_id,source_page_id,region_id,crop_sha256,bounding_box,
                    extraction_version,expectation_kind,expected,verification_state,machine_verification)
                    VALUES(%s,%s,%s,%s,%s,%s,'test','ocr_text',%s,'machine_verified',%s)""",
                    [expectation,row['generation_id'],page,region['regionId'],region['cropSha256'],Jsonb(region['boundingBox']),
                     Jsonb({'text':'1 Pedra Bonita 6a'}),Jsonb({'verifier':'fixture-independent-visual'})])
                conn.execute("""INSERT INTO ocr_improvement_receipts(receipt_sha256,generation_id,quality_attempt_id,ocr_stack_sha256,
                    effective_recipe,expectation_ids,baseline_result,replacement_result,regression_result,deployment_identity,state,deployed_at)
                    VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'deployed',now())""",['d'*64,row['generation_id'],row['id'],row['ocr_stack_sha256'],
                     Jsonb(row['effective_input']['effectiveRecipe']),[expectation],Jsonb({'passed':False}),
                     Jsonb({'passed':True,'changedEvidence':True}),Jsonb({'positivePassed':True,'negativePassed':True,
                       'triggerSourceDocumentId':job.source_document_id,'heldOutSourceDocumentIds':[str(uuid4()),str(uuid4())]}),
                     Jsonb({'parserVersion':'test','runtime':'isolated'})])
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
                self.assertEqual(conn.execute("""SELECT count(*) AS n FROM review_subject_stamps s
                    JOIN review_subject_revisions r ON r.subject_id=s.subject_id AND r.revision=s.revision
                    WHERE %s=ANY(r.source_document_ids)""",[job.source_document_id]).fetchone()["n"], 0)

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

    def test_ocr_region_promotion_has_exact_reviewable_asset_and_no_human_stamp(self):
        with tempfile.TemporaryDirectory() as directory:
            job,page,region=self.source(directory,role="legend")
            artifact=PageArtifact(1,300,180,job.storage_path,None,{"imageRegions":[],"ocrRegionSet":{"regions":[region]}},page)
            first=promote_page_assets(self.db,job=job,page=artifact,storage_dir=Path(directory))
            self.assertEqual(first,promote_page_assets(self.db,job=job,page=artifact,storage_dir=Path(directory)))
            self.assertEqual(len(first),1)
            with self.db.connect() as conn:
                rows=conn.execute("""SELECT a.id,a.asset_type,e.sha256,e.source_to_crop,e.source_locator
                    FROM source_assets a JOIN source_asset_evidence e ON e.source_asset_id=a.id
                    WHERE a.source_document_id=%s AND a.source_page_id=%s AND e.ingestion_run_id=%s AND e.sha256=%s""",
                    [job.source_document_id,page,job.run_id,region["cropSha256"]]).fetchall()
                self.assertEqual(len(rows),1)
                self.assertEqual(str(rows[0]["id"]),first[0]["assetId"])
                self.assertEqual(rows[0]["asset_type"],"ocr_region")
                self.assertEqual(rows[0]["source_to_crop"],region["sourceToCrop"])
                self.assertEqual(rows[0]["source_locator"]["ocrRegionId"],region["regionId"])
                self.assertEqual(conn.execute("""SELECT count(*) AS n FROM review_subject_stamps s
                    JOIN review_subject_revisions r ON r.subject_id=s.subject_id AND r.revision=s.revision
                    WHERE %s=ANY(r.source_document_ids)""",[job.source_document_id]).fetchone()["n"],0)

    def test_retained_asset_promotion_keeps_historical_run_and_page_exact(self):
        from climbing_ingest_worker.promote_retained_assets import promote_retained_page
        with tempfile.TemporaryDirectory() as directory:
            job,page,region=self.source(directory,role="legend")
            other,other_page,_=self.source(directory,role="text")
            with self.db.connect() as conn:
                before=conn.execute("SELECT artifact FROM source_pages WHERE id=%s",[page]).fetchone()["artifact"]
            first=promote_retained_page(self.db,ingestion_run_id=job.run_id,source_page_id=page,storage_dir=Path(directory))
            self.assertEqual(first,promote_retained_page(self.db,ingestion_run_id=job.run_id,source_page_id=page,storage_dir=Path(directory)))
            self.assertFalse(first["humanStampCreated"])
            with self.assertRaisesRegex(ValueError,"exact original run"):
                promote_retained_page(self.db,ingestion_run_id=other.run_id,source_page_id=page,storage_dir=Path(directory))
            with self.db.connect() as conn:
                asset=conn.execute("SELECT * FROM source_asset_evidence WHERE source_asset_id=%s",[first["assetIds"][0]]).fetchone()
                self.assertEqual(str(asset["ingestion_run_id"]),job.run_id)
                self.assertEqual(str(asset["source_page_id"]),page)
                self.assertEqual(asset["sha256"],region["cropSha256"])
                self.assertEqual(conn.execute("SELECT artifact FROM source_pages WHERE id=%s",[page]).fetchone()["artifact"],before)
                self.assertEqual(conn.execute("SELECT count(*) AS n FROM extraction_artifacts WHERE source_page_id=%s AND artifact_type='source_asset_set_v1'",[page]).fetchone()["n"],1)
                self.assertEqual(conn.execute("""SELECT count(*) AS n FROM review_subject_stamps s
                    JOIN review_subject_revisions r ON r.subject_id=s.subject_id AND r.revision=s.revision
                    WHERE %s=ANY(r.source_document_ids)""",[job.source_document_id]).fetchone()["n"],0)

    def subject(self, conn, job, kind, payload, *, revision=1, subject_id=None):
        from psycopg.types.json import Jsonb
        subject_id = subject_id or str(uuid4())
        if revision == 1:
            conn.execute("INSERT INTO review_subjects(id,subject_kind) VALUES(%s,%s)", [subject_id,kind])
        conn.execute("""INSERT INTO review_subject_revisions(subject_id,revision,payload_json,source_document_ids,citation_ids,
            evidence_context_json,dependency_sha256,origin,reason) VALUES(%s,%s,%s,%s,%s,'{}',%s,'machine','fixture')""",
            [subject_id,revision,Jsonb(payload),[job.source_document_id],["fixture-citation"],"a"*64])
        return subject_id

    def test_alignment_job_binds_actor_asset_revision_and_computed_geometry(self):
        from psycopg.types.json import Jsonb
        with tempfile.TemporaryDirectory() as directory:
            job, page, region = self.source(directory)
            with Image.open(job.storage_path) as image:
                crop = store_lossless_crop(image, box=region["boundingBox"], storage_dir=Path(directory))
            asset = persist_source_asset(self.db, job=job, source_page_id=page, crop=crop, original_sha256=job.source_sha256, source_locator={"pageNumber":1})
            actor, stamp, feature = str(uuid4()), str(uuid4()), str(uuid4())
            pixels = [[0,0],[300,0],[300,180],[0,180],[150,90]]
            coordinates = gdal_project([[485000+x*.2,4286000-y*.2] for x,y in pixels], "EPSG:32629", "EPSG:4326")
            anchors = [{"id":str(uuid4()),"pixel":pixel,"coordinates":coordinate,"crs":"EPSG:4326","role":"check" if i==4 else "fit",
                        "reference":f"Independent reference {i}","uncertaintyMeters":1}
                       for i,(pixel,coordinate) in enumerate(zip(pixels,coordinates))]
            request = {"assetId":asset["assetId"],"anchors":anchors,"sourcePrecisionMeters":1}
            with self.db.connect() as conn:
                conn.execute("INSERT INTO runtime_settings(key,value_json) VALUES('extraction.georeferencingEnabled','true') ON CONFLICT(key) DO UPDATE SET value_json='true'")
                asset_subject = self.subject(conn, job, "topo_asset", {"assetId":asset["assetId"]})
                conn.execute("""INSERT INTO review_subject_stamps(id,subject_id,revision,dependencies_sha256,reviewer_topomare_user_id,decision)
                    VALUES(%s,%s,1,%s,%s,'approve')""", [stamp,asset_subject,"a"*64,actor])
                map_payload = {"schemaVersion":"rockingest-access-map.v1","assetStampId":stamp,"assetSubjectId":asset_subject,
                    "features":[{"id":feature,"imageGeometry":{"type":"Point","coordinates":[.5,.5]},"disposition":"unresolved"}]}
                map_subject = self.subject(conn, job, "access_map", map_payload)
                computation = str(conn.execute("""INSERT INTO evidence_computation_jobs(kind,subject_id,expected_revision,request_json,requested_by_user_id)
                    VALUES('affine_georeference',%s,1,%s,%s) RETURNING id""", [map_subject,Jsonb(request),actor]).fetchone()["id"])
            result = process_computation(self.db, "affine_georeference", computation, storage_dir=Path(directory))
            self.assertEqual(result["state"], "succeeded")
            self.assertEqual(result["georeferencing"]["state"], "georeference_proposed")
            self.assertTrue(all(anchor["reviewerUserId"]==actor for anchor in result["georeferencing"]["anchors"]))
            with self.db.connect() as conn:
                payload = conn.execute("SELECT payload FROM extraction_artifacts WHERE id=%s",[result["artifactId"]]).fetchone()["payload"]
                self.assertEqual(payload["geographicFeatures"][0]["featureId"],feature)
                self.assertLess(payload["geographicFeatures"][0]["uncertaintyMeters"],10)
                stale = str(conn.execute("""INSERT INTO evidence_computation_jobs(kind,subject_id,expected_revision,request_json,requested_by_user_id)
                    VALUES('affine_georeference',%s,1,%s,%s) RETURNING id""", [map_subject,Jsonb(request),actor]).fetchone()["id"])
                self.subject(conn,job,"access_map",map_payload,revision=2,subject_id=map_subject)
            with self.assertRaisesRegex(ValueError,"stale_revision"):
                process_computation(self.db,"affine_georeference",stale,storage_dir=Path(directory))
            with self.db.connect() as conn:
                self.assertEqual(conn.execute("SELECT state FROM evidence_computation_jobs WHERE id=%s",[stale]).fetchone()["state"],"failed")

    def test_topo_matching_waits_for_adjudication_and_retains_competing_source_labels(self):
        from psycopg.types.json import Jsonb
        with tempfile.TemporaryDirectory() as directory:
            job,page,region = self.source(directory)
            feature, asset = str(uuid4()), str(uuid4())
            self.db.write_extraction_artifact(job=job,source_page_id=page,artifact_type="topo_hypothesis_v1",extractor_name="fixture",extractor_version="fixture",
                payload={"assetId":asset,"features":[{"id":feature,"displayLabel":"1"}]})
            with self.assertRaisesRegex(ValueError,"wait"):
                match_run_topos(self.db,job.run_id)
            review = self.review(job,page)
            persist_page_adjudication(self.db,job=job,source_page_id=page,runtime_review_id=review,actions=[self.action(region)])
            with self.db.connect() as conn:
                candidate = conn.execute("SELECT id FROM candidate_entities WHERE ingestion_run_id=%s LIMIT 1",[job.run_id]).fetchone()["id"]
                identity = {"hierarchy":[{"kind":"crag","name":"Pedra"}],"hierarchyCertain":True,"sourceLabel":"1"}
                conn.execute("INSERT INTO candidate_identity_contexts(candidate_id,revision,identity_json,origin,reason) VALUES(%s,1,%s,'source_native','fixture')",[candidate,Jsonb(identity)])
            result = match_run_topos(self.db,job.run_id)
            with self.db.connect() as conn:
                payload = conn.execute("SELECT payload FROM extraction_artifacts WHERE id=%s",[result["artifactIds"][0]]).fetchone()["payload"]
                self.assertEqual(payload["matches"][0]["sourceCandidateId"],str(candidate))
                self.assertNotIn("reconciliationTarget",payload["matches"][0])
                first_source_state = payload["sourceStateSha256"]
                if Path("/contract-migrations/036.sql").exists():
                    self.assertEqual(first_source_state,conn.execute("SELECT input_sha256 FROM current_reconciliation_source_inputs WHERE ingestion_run_id=%s",[job.run_id]).fetchone()["input_sha256"])
                competitor = str(conn.execute("""INSERT INTO candidate_entities(ingestion_run_id,source_document_id,source_page_id,entity_type,display_name,raw_payload)
                    VALUES(%s,%s,%s,'boulder_problem','Competing route','{}') RETURNING id""",[job.run_id,job.source_document_id,page]).fetchone()["id"])
                conn.execute("INSERT INTO candidate_identity_contexts(candidate_id,revision,identity_json,origin,reason) VALUES(%s,1,%s,'source_native','fixture')",[competitor,Jsonb(identity)])
            changed = match_run_topos(self.db,job.run_id)
            self.assertNotEqual(result["artifactIds"],changed["artifactIds"])
            with self.db.connect() as conn:
                payload = conn.execute("SELECT payload FROM extraction_artifacts WHERE id=%s",[changed["artifactIds"][0]]).fetchone()["payload"]
                self.assertEqual(payload["matches"][0]["status"],"needs_match_review")
                self.assertEqual(len(payload["matches"][0]["candidateIds"]),2)
                if first_source_state:
                    self.assertNotEqual(payload["sourceStateSha256"],first_source_state)

    def qr_request(self,directory):
        from climbing_ingest_worker.map_extraction import parse_map_payload
        from climbing_ingest_worker.qr_requests import enqueue_qr_capture_requests
        job,page,region=self.source(directory)
        review=self.review(job,page)
        persist_page_adjudication(self.db,job=job,source_page_id=page,runtime_review_id=review,actions=[self.action(region)])
        url="https://maps.app.goo.gl/fixture"
        payload={"schemaVersion":"qr_observations_v1","sourceDocumentId":job.source_document_id,"sourcePageId":page,"items":[{
            "decoded":True,"rawPayloadBase64":base64.b64encode(url.encode()).decode(),"payloadSha256":hashlib.sha256(url.encode()).hexdigest(),
            "location":parse_map_payload(url)}]}
        artifact=self.db.write_extraction_artifact(job=job,source_page_id=page,artifact_type="qr_observations_v1",extractor_name="fixture",extractor_version="fixture",payload=payload)
        request=enqueue_qr_capture_requests(self.db,artifact_id=artifact,job=job,source_page_id=page,payload=payload)[0]
        self.assertEqual(enqueue_qr_capture_requests(self.db,artifact_id=artifact,job=job,source_page_id=page,payload=payload),[])
        return job,page,artifact,request

    def test_qr_capture_binds_raw_source_redirect_files_and_terminal_artifact(self):
        import httpx
        import psycopg
        from types import SimpleNamespace
        from climbing_web_capture.qr_capture import QrCaptureWorker,capture_link
        from climbing_web_capture.storage import ContentAddressedStore
        with tempfile.TemporaryDirectory() as directory:
            job,page,original,request_id=self.qr_request(directory)
            config=SimpleNamespace(user_agent="FixtureCapture/1")
            store=ContentAddressedStore(Path(directory))
            worker=QrCaptureWorker(self.db,config,store)
            request=worker.claim(request_id)
            self.assertEqual(request["attempt_count"],1)
            self.assertIsNone(worker.claim(request_id))
            with httpx.Client(transport=httpx.MockTransport(lambda request:httpx.Response(302,headers={"Location":"https://maps.google.com/?q=38.5,-9.25"})
                if request.url.host=="maps.app.goo.gl" else httpx.Response(200,content=b"source response"))) as client:
                result=capture_link(request,config=config,store=store,client=client,resolver=lambda host,port:["93.184.216.34"])
            artifact_id=worker.finish(request,result)
            with self.db.connect() as conn:
                row=conn.execute("SELECT * FROM qr_capture_requests WHERE id=%s",[request_id]).fetchone()
                self.assertEqual(row["state"],"succeeded")
                self.assertEqual(str(row["result_artifact_id"]),artifact_id)
                artifact=conn.execute("SELECT * FROM extraction_artifacts WHERE id=%s",[artifact_id]).fetchone()
                self.assertEqual(artifact["payload"]["originalQrArtifactId"],original)
                self.assertEqual(artifact["payload"]["items"][0]["coordinates"],[-9.25,38.5])
                attempt=conn.execute("SELECT * FROM qr_capture_attempts WHERE request_id=%s",[request_id]).fetchone()
                self.assertEqual(attempt["capture_manifest_storage_path"],artifact["storage_path"])
                self.assertEqual(attempt["capture_json"]["responseSha256"],hashlib.sha256(b"source response").hexdigest())
                self.assertEqual(conn.execute("SELECT count(*) AS n FROM extraction_artifacts WHERE ingestion_run_id=%s AND storage_path IS NOT NULL",[job.run_id]).fetchone()["n"],2)
                with self.assertRaises(psycopg.Error),conn.transaction():
                    conn.execute("UPDATE qr_capture_requests SET state='queued',result_artifact_id=NULL WHERE id=%s",[request_id])
                with self.assertRaises(psycopg.Error),conn.transaction():
                    conn.execute("UPDATE qr_capture_attempts SET capture_json='{}' WHERE request_id=%s",[request_id])
            with self.assertRaisesRegex(RuntimeError,"lease lost"):
                worker.finish(request,result)

    def test_qr_capture_interrupted_claims_end_after_three_attempts(self):
        import psycopg
        from types import SimpleNamespace
        from climbing_web_capture.qr_capture import QrCaptureWorker
        from climbing_web_capture.storage import ContentAddressedStore
        with tempfile.TemporaryDirectory() as directory:
            job,page,original,request_id=self.qr_request(directory)
            worker=QrCaptureWorker(self.db,SimpleNamespace(user_agent="FixtureCapture/1"),ContentAddressedStore(Path(directory)))
            for number in (1,2,3):
                with self.db.connect() as conn:
                    conn.execute("UPDATE qr_capture_requests SET available_at=now() WHERE id=%s",[request_id])
                request=worker.claim(request_id)
                self.assertEqual(request["attempt_count"],number)
                with self.db.connect() as conn:
                    with self.assertRaises(psycopg.Error),conn.transaction():
                        conn.execute("UPDATE qr_capture_requests SET attempt_count=0 WHERE id=%s",[request_id])
                    with self.assertRaises(psycopg.Error),conn.transaction():
                        conn.execute("UPDATE qr_capture_requests SET request_json='{}' WHERE id=%s",[request_id])
                    conn.execute("UPDATE qr_capture_requests SET lease_expires_at=now()-interval '1 second' WHERE id=%s",[request_id])
                worker.next_runnable()
            self.assertIsNone(worker.claim(request_id))
            with self.db.connect() as conn:
                self.assertEqual(conn.execute("SELECT state FROM qr_capture_requests WHERE id=%s",[request_id]).fetchone()["state"],"failed")
                self.assertEqual(conn.execute("SELECT count(*) AS n FROM qr_capture_attempts WHERE request_id=%s",[request_id]).fetchone()["n"],3)
                with self.assertRaises(psycopg.Error),conn.transaction():
                    conn.execute("""INSERT INTO qr_capture_requests(qr_artifact_id,qr_item_index,ingestion_run_id,source_document_id,source_page_id,request_json)
                        VALUES(%s,1,%s,%s,%s,'{}')""",[original,job.run_id,job.source_document_id,page])


if __name__ == "__main__":
    unittest.main()
