import hashlib
import os
import uuid
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from climbing_web_capture.visual_evidence import render_bytes
from climbing_web_capture.visual_locations import VisualLocationWorker


class VisualLocationTests(unittest.TestCase):
    def test_real_pinned_renderer_records_actual_printed_lines_and_stacked_pages(self):
        with TemporaryDirectory() as scratch:
            html = '<html><body><h1>Bikini</h1><table><tr><td>Trikini</td><td>6c+/7a</td></tr></table>' + ''.join(
                f'<p>Climbing source line {i} with retained facts.</p>' for i in range(70)) + '</body></html>'
            path = Path(scratch)/'source.html'
            path.write_text(html)
            page = SimpleNamespace(normalized_storage_path=path, normalized_sha256=hashlib.sha256(path.read_bytes()).hexdigest(), relevant_assets=[])
            png, locations = render_bytes(page)
            self.assertEqual(locations['imageSha256'], hashlib.sha256(png).hexdigest())
            self.assertEqual(locations['normalizedHtmlSha256'], page.normalized_sha256)
            self.assertGreater(locations['height'], 1700)
            trikini = next(s for s in locations['segments'] if s['text']=='Trikini')
            self.assertIn('tr:nth-of-type(1)', trikini['domPath'])
            self.assertGreater(trikini['boundingBox']['height'], 0)
            self.assertTrue(any(s['boundingBox']['y']*locations['height']>1700 for s in locations['segments']))

    def test_backfill_rejects_any_changed_source_render(self):
        with TemporaryDirectory() as scratch:
            worker=VisualLocationWorker(None, SimpleNamespace(root=Path(scratch)))
            with patch('climbing_web_capture.visual_locations.render_bytes', return_value=(b'changed', {})):
                with self.assertRaisesRegex(ValueError, 'retained_render_hash_mismatch'):
                    worker.derive({'normalizedHtml':{'sha256':'a'*64},'visualEvidence':{'sha256':'b'*64}})


@unittest.skipUnless(os.getenv('VISUAL_LOCATION_TEST_DATABASE_URL'), 'isolated PostgreSQL not requested')
class VisualLocationQueueTests(unittest.TestCase):
    def setUp(self):
        import psycopg
        from psycopg.rows import dict_row
        from psycopg.types.json import Jsonb
        url=os.environ['VISUAL_LOCATION_TEST_DATABASE_URL']
        self.assertTrue(url.endswith('/rockingest_activity_test'))
        self.connect=lambda:psycopg.connect(url, row_factory=dict_row, options='-c search_path=visual_location_test,public')
        with self.connect() as conn:
            conn.execute('CREATE SCHEMA visual_location_test')
            conn.execute('CREATE TABLE source_pages(id uuid,ingestion_run_id uuid,artifact jsonb,created_at timestamptz DEFAULT now())')
            conn.execute('CREATE TABLE extraction_artifacts(ingestion_run_id uuid,source_page_id uuid,artifact_type text,extractor_name text,extractor_version text,payload jsonb,created_at timestamptz DEFAULT now())')
            conn.execute('CREATE FUNCTION rockingest_automation_allowed() RETURNS boolean LANGUAGE sql AS $$ SELECT true $$')
            conn.execute('CREATE FUNCTION rockingest_cycle_allowed(uuid) RETURNS boolean LANGUAGE sql AS $$ SELECT true $$')
            self.page=str(uuid.uuid4())
            self.web={'normalizedHtml':{'sha256':'a'*64},'visualEvidence':{'renderer':'captured-html-print-v1','sha256':'b'*64}}
            conn.execute('INSERT INTO source_pages(id,ingestion_run_id,artifact) VALUES(%s,%s,%s)',[self.page,str(uuid.uuid4()),Jsonb({'webSnapshot':self.web})])
        self.worker=VisualLocationWorker(SimpleNamespace(connect=self.connect),None)

    def tearDown(self):
        with self.connect() as conn: conn.execute('DROP SCHEMA visual_location_test CASCADE')

    def test_success_is_idempotent_and_original_page_is_unchanged(self):
        self.assertEqual(self.worker.next_runnable(),self.page)
        with patch.object(self.worker,'derive',return_value={'segments':[]}) as render:
            self.assertTrue(self.worker.process(self.page))
            self.assertFalse(self.worker.process(self.page))
            render.assert_called_once()
        self.assertIsNone(self.worker.next_runnable())
        with self.connect() as conn:
            self.assertEqual(conn.execute('SELECT artifact FROM source_pages').fetchone()['artifact'],{'webSnapshot':self.web})
            self.assertEqual(conn.execute('SELECT count(*) n FROM extraction_artifacts').fetchone()['n'],1)

    def test_failure_is_durable_and_backoff_prevents_a_busy_retry_loop(self):
        with patch.object(self.worker,'derive',side_effect=ValueError('retained_render_hash_mismatch')):
            with self.assertRaisesRegex(RuntimeError,'retained_render_hash_mismatch'):self.worker.process(self.page)
        self.assertIsNone(self.worker.next_runnable())
        with self.connect() as conn:
            row=conn.execute('SELECT artifact_type,payload FROM extraction_artifacts').fetchone()
            self.assertEqual(row['payload']['attempt'],1)
            self.assertEqual(row['artifact_type'],'captured-html-print-locations-v1-failure')

    def test_pause_is_respected_before_selection_and_execution(self):
        with self.connect() as conn:
            conn.execute('CREATE OR REPLACE FUNCTION rockingest_automation_allowed() RETURNS boolean LANGUAGE sql AS $$ SELECT false $$')
        self.assertIsNone(self.worker.next_runnable())
        self.assertFalse(self.worker.process(self.page))


if __name__=='__main__': unittest.main()
