import copy
import hashlib
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4

from PIL import Image, ImageDraw

from climbing_ingest_worker.evidence import pixel_box
from climbing_ingest_worker.evidence_computation import retry_crop


class OcrRetryCropTest(unittest.TestCase):
    def setUp(self):
        # Exact geometry from Praia da Ursa page 5's failed live retry.
        self.image = Image.new('RGB', (1191, 1684), 'white')
        ImageDraw.Draw(self.image).rectangle((220, 840, 960, 871), fill='black')
        self.region = {'sourcePixelBox': [206, 833, 966, 879],
            'sourceToCrop': [1, 0, -206, 0, 1, -833],
            'boundingBox': {'x': 206 / 1191, 'y': 833 / 1684,
                            'width': 760 / 1191, 'height': 46 / 1684}}
        self.crop = self.image.crop(self.region['sourcePixelBox'])
        out = io.BytesIO()
        self.crop.save(out, format='PNG')
        self.digest = hashlib.sha256(out.getvalue()).hexdigest()
        self.addCleanup(self.image.close)
        self.addCleanup(self.crop.close)

    def test_native_integer_crop_survives_normalized_coordinate_rounding(self):
        self.assertEqual(pixel_box(self.region['boundingBox'], 1191, 1684), (206, 833, 967, 879))
        before = copy.deepcopy(self.region)
        with retry_crop(self.image, self.region, self.digest) as result:
            self.assertEqual(result.size, (760, 46))
            self.assertEqual(result.tobytes(), self.crop.tobytes())
        self.assertEqual(self.region, before)

    def test_changed_evidence_and_invalid_locators_still_fail_closed(self):
        for change in [{'sourcePixelBox': [206, 833, 967, 879]},
                       {'sourcePixelBox': [206.0, 833, 966, 879]},
                       {'sourcePixelBox': [206, 833, 1192, 879]},
                       {'sourceToCrop': [1, 0, -205, 0, 1, -833]},
                       {'boundingBox': {'x': .5, 'y': .5, 'width': .1, 'height': .1}}]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                retry_crop(self.image, {**self.region, **change}, self.digest)
        with self.assertRaisesRegex(ValueError, 'digest changed'):
            retry_crop(self.image, self.region, 'f' * 64)

    def test_legacy_crop_without_integer_coordinates_still_requires_exact_digest(self):
        region = {'boundingBox': {'x': 0, 'y': 0, 'width': 1, 'height': 1}}
        out = io.BytesIO()
        self.image.save(out, format='PNG')
        with retry_crop(self.image, region, hashlib.sha256(out.getvalue()).hexdigest()) as result:
            self.assertEqual(result.size, self.image.size)


@unittest.skipUnless(os.environ.get('PRESENTATION_TEST_DATABASE_URL'), 'isolated PostgreSQL required')
class OcrRetryDatabaseTest(unittest.TestCase):
    def test_native_retry_persists_exact_crop_result_and_queues_followup_review(self):
        from psycopg.types.json import Jsonb
        from climbing_ingest_worker import workflow
        from climbing_ingest_worker.workflow import Database
        from climbing_ingest_worker.evidence_computation import process_computation, next_computation
        from climbing_ingest_worker.ocr_quality import attempt_fingerprint
        from climbing_ingest_worker.ocr_regions import extract_region_set
        url = os.environ['PRESENTATION_TEST_DATABASE_URL']
        self.assertEqual(urlsplit(url).path, '/rockingest_unattended_final')
        self.assertEqual(os.environ.get('TOPO_QA_DISPOSABLE'), '1')
        admin, runtime = Database(url), Database(url.replace('climbing@','climbing_runtime@'))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / 'retained-geometry.png'
            image = Image.new('RGB', (1191, 1684), 'white')
            self.addCleanup(image.close)
            ImageDraw.Draw(image).rectangle((220, 840, 960, 871), fill='black')
            image.save(path)
            hypothesis = {'hypothesisId': 'baseline', 'recipe': 'contrast_psm6',
                'text': 'Pedra Bonita 6a', 'confidence': 90, 'words': [], 'rejectionReason': None}
            regions = extract_region_set(image, {'regions': [{'role': 'picture',
                'boundingBox': {'x': 206 / 1191, 'y': 833 / 1684, 'width': 760 / 1191, 'height': 46 / 1684}}]},
                manifest={}, recipe_runner=lambda *_: hypothesis)
            region = regions['regions'][0]
            # Bind the exact historical crop, including its normalized-roundoff edge.
            region.update(sourcePixelBox=[206, 833, 966, 879], sourceToCrop=[1, 0, -206, 0, 1, -833])
            buffer = io.BytesIO()
            image.crop(region['sourcePixelBox']).save(buffer, format='PNG')
            region['cropSha256'] = hashlib.sha256(buffer.getvalue()).hexdigest()
            region['adjudication'] = {'action': 'retry_with_recipe', 'recipe': 'contrast_psm6'}
            document, run, page, workspace, generation, review, adjudication, attempt, retry = [str(uuid4()) for _ in range(9)]
            stack = hashlib.sha256(generation.encode()).hexdigest()
            fingerprint, effective = attempt_fingerprint(crop_sha256=region['cropSha256'], recipe='contrast_psm6',
                source_page_id=page, region_id=region['regionId'], ocr_stack_sha256=stack)
            with admin.connect() as conn:
                conn.execute("INSERT INTO source_documents(id,original_filename,media_type,sha256,storage_path) VALUES(%s,'Retained OCR geometry.png','image/png',%s,%s)",
                    [document, hashlib.sha256(path.read_bytes()).hexdigest(), str(path)])
                conn.execute("INSERT INTO ingestion_runs(id,source_document_id,status,page_count,next_page_number) VALUES(%s,%s,'completed',1,2)", [run, document])
                conn.execute("INSERT INTO source_pages(id,source_document_id,ingestion_run_id,page_number,width,height,image_storage_path,artifact) VALUES(%s,%s,%s,1,1191,1684,%s,%s)",
                    [page, document, run, str(path), Jsonb({'ocrRegionSet': regions})])
                conn.execute('INSERT INTO workspace_documents(id) VALUES(%s)', [workspace])
                conn.execute('INSERT INTO ocr_stack_manifests(sha256,manifest) VALUES(%s,%s)', [stack, Jsonb({'sha256': stack})])
                conn.execute("INSERT INTO processing_generations(id,workspace_document_id,ordinal,state,input_source_document_id,ocr_stack_sha256) VALUES(%s,%s,1,'provisional',%s,%s)",
                    [generation, workspace, document, stack])
                conn.execute("INSERT INTO llm_runtime_reviews(id,ingestion_run_id,source_document_id,source_page_id,provider,prompt_version,status) VALUES(%s,%s,%s,%s,'codex','fixture','reviewed')",
                    [review, run, document, page])
                conn.execute("INSERT INTO ocr_adjudications(id,ingestion_run_id,source_document_id,source_page_id,region_id,runtime_review_id,sequence,action,retry_attempt,crop_sha256,payload) VALUES(%s,%s,%s,%s,%s,%s,1,'retry_with_recipe',1,%s,%s)",
                    [adjudication, run, document, page, region['regionId'], review, region['cropSha256'], Jsonb(region)])
                conn.execute("INSERT INTO quality_attempts(id,generation_id,source_page_id,region_id,ordinal,effective_fingerprint,effective_input,state) VALUES(%s,%s,%s,%s,1,%s,%s,'testing')",
                    [attempt, generation, page, region['regionId'], fingerprint, Jsonb(effective)])
                conn.execute('INSERT INTO ocr_retry_jobs(id,adjudication_id,quality_attempt_id) VALUES(%s,%s,%s)', [retry, adjudication, attempt])
            with admin.connect() as conn:
                source=conn.execute('SELECT workflow_run_id,workflow_task_id FROM ingestion_runs WHERE id=%s',[run]).fetchone()
            def retire_fixture():
                with admin.connect() as conn:
                    workflow.transition(conn,'supersede',runId=str(source['workflow_run_id']),reason='isolated_ocr_fixture_finished')
            self.addCleanup(retire_fixture)
            with workflow.claim(runtime,'rockingest-ingestion','foreground',task_id=str(source['workflow_task_id'])) as owned:
                self.assertIsNotNone(owned)
                with runtime.connect() as conn:
                    owned.checkpoint(conn,'page:1',{'sourcePageId':page,'fixture':'upstream page boundary'})
                    owned.finish(conn,{'fixture':'upstream extraction boundary'})
            def recognize(crop, recipe):
                self.assertEqual(crop.size, (760, 46))
                self.assertEqual(recipe, 'contrast_psm6')
                return hypothesis
            with patch('climbing_ingest_worker.evidence_computation.run_recipe', side_effect=recognize) as recognize_call:
                with patch.object(workflow.Claim,'finish',side_effect=SystemExit(137)):
                    with self.assertRaises(SystemExit):process_computation(runtime,'ocr_retry',retry,storage_dir=root)
                with admin.connect() as conn:
                    self.assertEqual(conn.execute("SELECT count(*) AS n FROM extraction_artifacts WHERE ingestion_run_id=%s AND artifact_type='ocr_region_retry_v1'",[run]).fetchone()['n'],0)
                    self.assertEqual(conn.execute('SELECT state FROM quality_attempts WHERE id=%s',[attempt]).fetchone()['state'],'testing')
                self.assertEqual(next_computation(runtime,ocr_only=True),('ocr_retry',retry))
                self.assertEqual(process_computation(runtime, 'ocr_retry', retry, storage_dir=root)['state'], 'succeeded')
                self.assertEqual(recognize_call.call_count,2)
            with admin.connect() as conn:
                saved = conn.execute('SELECT state,artifact_id,attempt_count FROM ocr_retry_jobs WHERE id=%s', [retry]).fetchone()
                self.assertEqual(saved['state'], 'succeeded')
                self.assertEqual(saved['attempt_count'], 2)
                payload = conn.execute('SELECT payload FROM extraction_artifacts WHERE id=%s', [saved['artifact_id']]).fetchone()['payload']
                self.assertEqual(payload['region']['cropSha256'], region['cropSha256'])
                self.assertIsNotNone(conn.execute("SELECT id FROM codex_jobs WHERE workload='runtime_review' AND resource_id=%s AND state='queued'", [page]).fetchone())
            # A later decision for the same crop can resolve a retained failed
            # attempt, but that resolution still needs a fenced core receipt.
            obsolete, request, resolution, next_attempt = [str(uuid4()) for _ in range(4)]
            next_fingerprint,next_effective=attempt_fingerprint(crop_sha256=region['cropSha256'],recipe='adaptive_psm6',
                source_page_id=page,region_id=region['regionId'],ocr_stack_sha256=stack)
            with admin.connect() as conn:
                conn.execute("""INSERT INTO quality_attempts(id,generation_id,source_page_id,region_id,ordinal,effective_fingerprint,effective_input,state)
                    VALUES(%s,%s,%s,%s,2,%s,%s,'testing')""",
                    [next_attempt,generation,page,region['regionId'],next_fingerprint,Jsonb(next_effective)])
                for identifier, sequence, action in [(request, 2, 'retry_with_recipe'), (resolution, 3, 'retain')]:
                    later_review=str(uuid4())
                    conn.execute("""INSERT INTO llm_runtime_reviews(id,ingestion_run_id,source_document_id,source_page_id,provider,prompt_version,status)
                        VALUES(%s,%s,%s,%s,'codex','fixture','reviewed')""",[later_review,run,document,page])
                    conn.execute("""INSERT INTO ocr_adjudications(id,ingestion_run_id,source_document_id,source_page_id,
                        region_id,runtime_review_id,sequence,action,retry_attempt,crop_sha256,payload)
                        VALUES(%s,%s,%s,%s,%s,%s,%s,%s,1,%s,%s)""",
                        [identifier,run,document,page,region['regionId'],later_review,sequence,action,region['cropSha256'],Jsonb(region)])
                conn.execute("""INSERT INTO ocr_retry_jobs(id,adjudication_id,quality_attempt_id,state,error_code)
                    VALUES(%s,%s,%s,'failed','retained_failed_attempt')""",[obsolete,request,next_attempt])
            with patch('climbing_ingest_worker.evidence_computation.run_recipe', side_effect=AssertionError('resolved crop must not run OCR again')):
                with patch.object(workflow.Claim,'finish',side_effect=SystemExit(137)):
                    with self.assertRaises(SystemExit):process_computation(runtime,'ocr_retry',obsolete,storage_dir=root)
                with admin.connect() as conn:
                    self.assertEqual(conn.execute('SELECT state FROM quality_attempts WHERE id=%s',[next_attempt]).fetchone()['state'],'testing',
                        'A lost completion must roll back the quality cancellation too')
                self.assertEqual(next_computation(runtime,ocr_only=True),('ocr_retry',obsolete))
                result=process_computation(runtime,'ocr_retry',obsolete,storage_dir=root)
                self.assertEqual(result,{'state':'succeeded','resolvedByAdjudication':resolution})
            with admin.connect() as conn:
                saved=conn.execute("""SELECT job.state,job.error_code,result.evidence FROM ocr_retry_jobs job
                    JOIN workflow_results result ON result.task_id=job.workflow_task_id AND result.result_key='$complete'
                    WHERE job.id=%s""",[obsolete]).fetchone()
                self.assertEqual(saved['state'],'failed')
                self.assertEqual(saved['error_code'],'retained_failed_attempt')
                self.assertEqual(saved['evidence']['resolvedByAdjudication'],resolution)
                self.assertEqual(conn.execute('SELECT state FROM quality_attempts WHERE id=%s',[next_attempt]).fetchone()['state'],'cancelled')
