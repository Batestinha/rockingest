"""Failures that retrying cannot fix settle or wait with a reason instead of failing every hour (2026-11-12)."""
import os
import tempfile
import unittest
from unittest import mock

import httpx

import base64
import json

from rockingest_engine import capture, interpretation_evidence, linked_maps, views, web_documents, web_visual_context


class Client:
    def __init__(self, error):
        self.error = error

    def stream(self, method, url):
        raise self.error

    def close(self):
        pass


class RetryLoopTests(unittest.TestCase):
    def test_an_untrusted_certificate_waits_a_day_with_its_reason(self):
        error = httpx.ConnectError('[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: unable to get local issuer certificate')
        with self.assertRaises(capture.CaptureError) as raised:
            capture.fetch('https://example.org/', client=Client(error), validate=lambda url: url)
        self.assertEqual((raised.exception.code, raised.exception.retry_after), ('website_tls_untrusted', 86400))
        # Other connection failures keep their usual handling.
        with self.assertRaises(httpx.ConnectError):
            capture.fetch('https://example.org/', client=Client(httpx.ConnectError('connection refused')), validate=lambda url: url)

    def test_a_web_source_archive_is_never_read_as_a_pdf(self):
        # Cabo da Roca's linked-map reading opened its captured web archive as a PDF: 584 failed attempts.
        with tempfile.NamedTemporaryFile(suffix='.zip', delete=False) as handle:
            handle.write(b'PK\x03\x04 a captured web archive')

        class Result:
            def __init__(self, one, many): self.one, self.many = one, many
            def fetchone(self): return self.one
            def fetchall(self): return self.many

        class Db:
            def __enter__(self): return self
            def __exit__(self, *exc): return False
            def execute(self, sql, args=()):
                return Result({'original_blob': 'archive'}, []) if 'original_blob' in sql else Result(None, [])

        try:
            with mock.patch('rockingest_engine.db.connect', return_value=Db()), \
                 mock.patch('rockingest_engine.blobs.path', return_value=handle.name), \
                 mock.patch.object(linked_maps, 'document_links', side_effect=AssertionError('opened as a PDF')):
                self.assertEqual(linked_maps.perform({'version_id': 'v'}, {}), {'maps': [], 'spots': []})
        finally:
            os.unlink(handle.name)

    def _answer(self, status, headers=None):
        client = httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(status, headers=headers or {}, text='no')),
                              follow_redirects=False)
        with self.assertRaises(capture.CaptureError) as raised:
            capture.fetch('https://example.org/', client=client, validate=lambda url: url)
        return raised.exception.code, raised.exception.retry_after

    def test_a_website_refusal_waits_a_day_and_a_bot_challenge_is_named(self):
        # lisboa.pt answered every capture with a Cloudflare challenge, retried every five minutes (85 attempts).
        self.assertEqual(self._answer(403, {'cf-mitigated': 'challenge'}), ('website_bot_challenge', 86400))
        self.assertEqual(self._answer(403), ('website_http_403', 86400))
        self.assertEqual(self._answer(404), ('website_http_404', 86400))
        self.assertEqual(self._answer(503), ('website_http_503', 300))
        for code in ('website_bot_challenge', 'website_tls_untrusted', 'website_http_403'):
            self.assertTrue(capture.website_answer(code))
            self.assertEqual(views.issue_kind(code), 'external')
        # A Rockingest check that happens to start with "website" stays a defect.
        self.assertFalse(capture.website_answer('website_inventory_image_coverage'))
        self.assertEqual(views.issue_kind('website_inventory_image_coverage'), 'defect')

    def test_an_image_served_as_an_attachment_is_still_an_image(self):
        # Next.js /_next/image answers with Content-Disposition: attachment by default (Bloco Bouldering).
        png = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==')
        def answer(body, media):
            return httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, content=body, headers={
                'content-type': media, 'content-disposition': 'attachment; filename="video_frame.webp"'})), follow_redirects=False)
        url = 'https://blocobouldering.com/_next/image?url=%2Fassets%2Fvideo_frame.jpg&w=1920&q=75'
        image = capture.fetch(url, image_only=True, client=answer(png, 'image/png'), validate=lambda u: u)
        self.assertNotIn('pdf', image)
        self.assertEqual(image['media'], 'image/png')
        # A page attachment, an unlabelled download, or a PDF body behind an image label still waits for a choice.
        self.assertEqual(capture.fetch(url, client=answer(png, 'image/png'), validate=lambda u: u), {'pdf': url})
        self.assertEqual(capture.fetch(url, image_only=True, client=answer(png, 'application/octet-stream'), validate=lambda u: u), {'pdf': url})
        self.assertEqual(capture.fetch(url, image_only=True, client=answer(b'%PDF-1.7 x', 'image/png'), validate=lambda u: u), {'pdf': url})

    def test_an_inline_image_is_read_from_the_page(self):
        gif = 'data:image/gif;base64,R0lGODlhAQABAIAAAP///wAAACH5BAEAAAAALAAAAAABAAEAAAICRAEAOw=='
        image = capture.inline_image(gif)
        self.assertEqual((image['media'], image['data'][:6]), ('image/gif', b'GIF89a'))
        self.assertEqual(capture.inline_image('data:image/svg+xml,%3Csvg%2F%3E')['data'], b'<svg/>')
        self.assertIsNone(capture.inline_image('data:text/html,<p>x</p>'))
        self.assertIsNone(capture.inline_image('data:image/png;base64,'))
        self.assertIsNone(capture.inline_image('https://example.org/a.png'))

    def test_an_asset_is_found_under_the_src_the_inventory_wrote(self):
        # The inventory sorts an image's query and percent-encodes its path; assets keep the address the page gave.
        self.assertEqual(web_documents.canonical_asset_url('https://i0.wp.com/escalava.com/a.jpg?w=800&ssl=1'),
                         'https://i0.wp.com/escalava.com/a.jpg?ssl=1&w=800')
        self.assertEqual(web_documents.canonical_asset_url('https://cdn.pumpkin.pt/2018/09/rocódromo-FCMP-1.jpg'),
                         'https://cdn.pumpkin.pt/2018/09/roc%C3%B3dromo-FCMP-1.jpg')
        # Addresses the canonical form refuses are kept as they are.
        self.assertEqual(web_documents.canonical_asset_url('data:image/gif;base64,R0lG'), 'data:image/gif;base64,R0lG')

    def test_a_settled_asset_without_an_image_is_not_missing(self):
        # Escala25: a video in an <img> settled as non_html_download; planning raised guidebook_asset_missing hourly.
        class Db:
            def execute(self, sql, args=()):
                return Result([{'url': 'https://e.org/v.mp4', 'image_blob': None, 'receipt': {'skipped': 'non_html_download'}}])
            def commit(self): pass

        class Result:
            def __init__(self, rows): self.rows = rows
            def fetchall(self): return self.rows

        content = {'blocks': [{'key': '1', 'assets': ['https://e.org/v.mp4']}]}
        with mock.patch.object(web_visual_context, 'sheets', return_value=[]):
            self.assertEqual(web_visual_context.build(Db(), 'v', content)['images'], [])

    def test_interpretation_leaves_out_assets_settled_without_an_image(self):
        # Once their render stopped failing, sources with skipped assets raised interpretation_source_asset_missing.
        class Db:
            def execute(self, sql, args=()):
                assert "receipt ? 'skipped'" in sql
                assert "receipt ? 'pdf'" in sql, 'a download offered as a PDF choice holds no image either (Bloco)'
                return Result([{'input_key': 'https://e.org/icon.svg', 'input': {'url': 'https://e.org/icon.svg'}},
                               {'input_key': 'data:image/gif;base64,R0lG', 'input': {}}])

        class Result:
            def __init__(self, rows): self.rows = rows
            def fetchall(self): return self.rows

        self.assertEqual(interpretation_evidence.settled_without_image(Db(), 'v'),
                         {'https://e.org/icon.svg', 'data:image/gif;base64,R0lG'})

    def test_plan_rounds_stop_and_the_plan_settles(self):
        added = []
        with mock.patch.object(web_documents, 'add_unit', side_effect=lambda *args: added.append(args)):
            for round_ in (web_documents.MAX_PLAN_ROUNDS - 2, web_documents.MAX_PLAN_ROUNDS - 1):
                web_documents.commit_plan(None, {'id': 'u', 'kind': 'verify_web_plan', 'version_id': 'v',
                                                 'input': {'captureId': 'c', 'round': round_, 'planBlob': 'p'}},
                                          {'assessment': {'accepted': False, 'issues': ['Not welcome.']}, 'planBlob': 'p'})
        self.assertEqual(len(added), 1, 'only the round before the limit queues a repair')
        content = {'url': 'https://example.org/', 'blocks': [{'key': '1'}, {'key': '2'}]}
        plans = {'inventory': content, 'bad': {'groups': [{'role': 'other', 'path': [], 'blocks': ['1']}]},
                 'good': {'groups': [{'role': 'general', 'path': [], 'blocks': ['1', '2']}]}}
        history = [{'kind': 'plan_web', 'input': {'captureId': 'c', 'round': 0}, 'receipt': {'planBlob': 'good'}},
                   *[{'kind': 'plan_web', 'input': {'captureId': 'c', 'round': n, 'planBlob': 'good'}, 'receipt': {'planBlob': 'bad', 'issues': ['x']}}
                     for n in range(1, web_documents.MAX_PLAN_ROUNDS)]]
        audits = []

        class Db:
            def __init__(self, units): self.units = units
            def execute(self, sql, args=()):
                return Result(self.units if 'FROM units' in sql else [])

        class Result:
            def __init__(self, rows): self.rows = rows
            def fetchall(self): return self.rows
            def fetchone(self): return self.rows[0] if self.rows else None

        put = {}
        with mock.patch('rockingest_engine.blobs.read', side_effect=lambda key: json.dumps(plans.get(key) or put[key]).encode()), \
             mock.patch('rockingest_engine.blobs.put', side_effect=lambda data: put.setdefault('neutral', json.loads(data)) and 'neutral'), \
             mock.patch.object(web_documents, 'audit', side_effect=lambda *args: audits.append(args)):
            settled = web_documents.settled_plan(Db(history), 'v', {'id': 'c', 'inventory_blob': 'inventory'})
            self.assertEqual(settled['input']['planBlob'], 'good', 'the newest structurally valid plan settles')
            self.assertEqual((audits[-1][2], audits[-1][4]['fallback'], audits[-1][4]['openIssues']), ('guidebook.plan_settled', False, ['x']))
            only_bad = [{**unit, 'input': {**unit['input'], 'planBlob': 'bad'}, 'receipt': {'planBlob': 'bad', 'issues': ['x']}} for unit in history]
            neutral = web_documents.settled_plan(Db(only_bad), 'v', {'id': 'c', 'inventory_blob': 'inventory'})
            self.assertEqual(neutral['input']['planBlob'], 'neutral')
            self.assertEqual(put['neutral'], {'groups': [{'role': 'other', 'path': [], 'blocks': ['1', '2']}]})
            self.assertTrue(audits[-1][4]['fallback'])
            # Rounds still to go, or a round still running, do not settle.
            self.assertIsNone(web_documents.settled_plan(Db(history[:2]), 'v', {'id': 'c', 'inventory_blob': 'inventory'}))
            running = [*history[:-1], {**history[-1], 'receipt': None}]
            self.assertIsNone(web_documents.settled_plan(Db(running), 'v', {'id': 'c', 'inventory_blob': 'inventory'}))


    def test_settled_outline_carries_the_receipt_prepare_reads(self):
        groups = [{'key': 'a', 'role': 'welcome', 'path': []}, {'key': 'b', 'role': 'general', 'path': []}]
        good = {'groups': [{'key': 'a', 'role': 'welcome', 'path': []}, {'key': 'b', 'role': 'general', 'path': []}]}
        history = [{'kind': 'outline_web', 'input': {'language': 'pt', 'round': 0}, 'receipt': {'planBlob': 'good', 'outlineRecipe': 'r1'}},
                   *[{'kind': 'verify_web_outline', 'input': {'language': 'pt', 'round': n, 'planBlob': 'good'},
                      'receipt': {'planBlob': 'good', 'outlineRecipe': 'r1', 'assessment': {'accepted': False, 'issues': ['x']}}}
                     for n in range(1, web_documents.MAX_PLAN_ROUNDS)]]

        class Db:
            def execute(self, sql, args=()):
                return Result(history if 'FROM units' in sql else [])

        class Result:
            def __init__(self, rows): self.rows = rows
            def fetchall(self): return self.rows
            def fetchone(self): return self.rows[0] if self.rows else None

        with mock.patch('rockingest_engine.blobs.read', return_value=json.dumps(good).encode()), \
             mock.patch.object(web_documents, 'audit'):
            settled = web_documents.settled_outline(Db(), 'v', 'pt', groups)
        self.assertEqual(settled['input'], {'language': 'pt', 'planBlob': 'good'})
        # prepare() reads accepted_outlines[language]['receipt'].get('outlineRecipe') for settled outlines too.
        self.assertEqual(settled['receipt']['outlineRecipe'], 'r1')
        self.assertTrue(settled['receipt']['settled'])

    def test_blocks_that_draw_nothing_render_as_non_visual(self):
        # Production blocks, 2026-11-12: upa! (a lone zero-width joiner), Ericeira (a paragraph holding a zero-width
        # non-joiner, and a link around an <img> whose asset is a 1x1 data: GIF). Each failed coverage every hour.
        spacer = 'data:image/gif;base64,R0lGODlhAQABAIAAAP///wAAACH5BAEAAAAALAAAAAABAAEAAAICRAEAOw=='
        blocks = [{'id': 'zwj', 'kind': 'text', 'html': '\u200d'},
                  {'id': 'zwnj', 'kind': 'text', 'html': '<p>\u200c</p>'},
                  {'id': 'pixel', 'kind': 'text', 'html': '<a href="https://mobiri.se/4329780"><img></a>', 'assets': [spacer]},
                  {'id': 'tracker', 'kind': 'text', 'html': '<img src="https://e.org/p.gif">', 'assets': ['https://e.org/p.gif']}]
        self.assertEqual([web_documents.visible_text(b) for b in blocks], ['', '', '', ''])
        self.assertEqual(web_documents.visible_text({'html': '<p>\u200dVia\u200c 6a\u200e</p>'}), 'Via 6a')

        class Db:
            def execute(self, sql, args=()):
                return Result([{'blob': 'gif'}] if 'p.blob' in sql else [])
            def commit(self): pass

        class Result:
            def __init__(self, rows): self.rows = rows
            def fetchone(self): return self.rows[0] if self.rows else None

        gif = base64.b64decode(spacer.split(',', 1)[1])
        with mock.patch('rockingest_engine.blobs.read', return_value=gif), \
             mock.patch('climbing_web_capture.visual_evidence.render_pages', side_effect=AssertionError('nothing to draw')):
            result = web_documents.render(Db(), {'version_id': 'v', 'input': {'blocks': blocks, 'path': []}})
        self.assertEqual(result, {'pages': [], 'renderedBlocks': ['zwj', 'zwnj', 'pixel', 'tracker'],
                                  'nonVisualBlocks': ['zwj', 'zwnj', 'pixel', 'tracker']})

if __name__ == '__main__':
    unittest.main()
