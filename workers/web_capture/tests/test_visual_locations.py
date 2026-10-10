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
import workflow_fixture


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


@unittest.skipUnless(workflow_fixture.URL, 'isolated migrated PostgreSQL not requested')
class VisualLocationQueueTests(workflow_fixture.SourceWorkflowFixture):
    def setUp(self):
        super().setUp()
        self.worker=VisualLocationWorker(self.db,None)

    def test_success_is_idempotent_and_original_page_is_unchanged(self):
        self.assertEqual(self.worker.next_runnable(),self.visual_task)
        with patch.object(self.worker,'derive',return_value={'segments':[]}) as render:
            self.assertTrue(self.worker.process(self.visual_task))
            self.assertFalse(self.worker.process(self.visual_task))
            render.assert_called_once()
        self.assertIsNone(self.worker.next_runnable())
        with self.connect() as conn:
            self.assertEqual(conn.execute('SELECT artifact FROM source_pages WHERE id=%s',[self.page]).fetchone()['artifact'],{'webSnapshot':self.web})
            self.assertEqual(conn.execute('SELECT count(*) n FROM extraction_artifacts WHERE source_page_id=%s',[self.page]).fetchone()['n'],1)

    def test_failure_is_durable_and_backoff_prevents_a_busy_retry_loop(self):
        with patch.object(self.worker,'derive',side_effect=ValueError('retained_render_hash_mismatch')):
            with self.assertRaisesRegex(RuntimeError,'retained_render_hash_mismatch'):self.worker.process(self.visual_task)
        self.assertIsNone(self.worker.next_runnable())
        with self.connect() as conn:
            row=conn.execute('SELECT artifact_type,payload FROM extraction_artifacts WHERE source_page_id=%s',[self.page]).fetchone()
            self.assertEqual(row['payload']['attempt'],1)
            self.assertEqual(row['artifact_type'],'captured-html-print-locations-v1-failure')

    def test_pause_is_respected_before_selection_and_execution(self):
        import psycopg
        with psycopg.connect(workflow_fixture.URL) as conn:
            conn.execute("UPDATE source_automation_controls SET state='suspended' WHERE singleton")
        self.assertIsNone(self.worker.next_runnable())
        self.assertFalse(self.worker.process(self.visual_task))


if __name__=='__main__': unittest.main()
