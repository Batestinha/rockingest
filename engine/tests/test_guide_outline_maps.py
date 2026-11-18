import unittest
from unittest.mock import patch

from rockingest_engine import guide_outline


class Rows:
    def __init__(self, rows):
        self.rows = rows

    def fetchall(self):
        return self.rows

    def fetchone(self):
        return self.rows[0] if self.rows else None


class FakeDb:
    """Answers the two reads map_media makes itself: page images and staged receipts."""
    def __init__(self, pages=(), receipts=None):
        self.pages = [{'id': n, 'number': n, 'image_blob': 'blob-%d' % n} for n in pages]
        self.receipts = receipts or {}

    def execute(self, sql, params=()):
        if 'FROM pages' in sql:
            return Rows(self.pages)
        if 'FROM climb_media_assets' in sql:
            receipt = self.receipts.get(params[0])
            return Rows([{'receipt': receipt}] if receipt else [])
        raise AssertionError('unexpected query: ' + sql)


VERSION = {'id': '00000000-0000-0000-0000-000000000001', 'source_id': '00000000-0000-0000-0000-000000000002'}
REGION = 'region'


def structure(status='PRESENT', pages=(1456, 1581)):
    return {'nodes': {REGION: {'nodeId': 'node-region', 'guideMaps': {'status': status, 'pageNumbers': list(pages),
            'reason': 'printed overview'}}}, 'legacy': {}}


def staged(db, version, node, subject, number, order, page, *, plan=False):
    if not page:
        return None
    return {'subjectId': subject, 'drawing': None, 'media': {'id': 'page-%d' % number, 'kind': 'SOURCE_MAP',
            'source': {'page': number, 'role': 'PAGE', 'order': order, 'mapId': 'map-%d' % number}}}


class OutlineMapTests(unittest.TestCase):
    def test_outline_pages_publish_when_no_direct_assignment_exists(self):
        # Cabo da Roca 2026-11-18: no source_maps rows for any outline place, so every
        # PRESENT statement waited forever and held 45 of 51 v2 climbs.
        with patch('rockingest_engine.climb_assets.map_attachments', return_value=[]), \
                patch.object(guide_outline, 'outline_page', side_effect=staged):
            media, waiting = guide_outline.map_media(FakeDb(pages=(1456, 1581)), VERSION, structure(), [REGION])
        self.assertEqual(waiting, [])
        self.assertEqual([m['media']['source']['page'] for m in media], [1456, 1581])
        self.assertEqual([m['media']['source']['order'] for m in media], [0, 1])

    def test_a_missing_page_image_still_waits(self):
        with patch('rockingest_engine.climb_assets.map_attachments', return_value=[]), \
                patch.object(guide_outline, 'outline_page', side_effect=staged):
            media, waiting = guide_outline.map_media(FakeDb(pages=(1456,)), VERSION, structure(), [REGION])
        self.assertEqual((media, waiting), ([], [REGION]))

    def test_direct_figures_keep_their_pages_and_outline_fills_only_the_rest(self):
        direct = {'subjectId': REGION, 'id': 'figure-page', 'assetId': 'asset-1456', 'kind': 'SOURCE_MAP',
                  'attribution': 'guide', 'source': {'page': 1456, 'role': 'PAGE', 'order': 0, 'mapId': 'direct'}}
        receipts = {'asset-1456': {'sha256': 'a' * 64, 'byteSize': 10, 'mimeType': 'image/jpeg'}}
        with patch('rockingest_engine.climb_assets.map_attachments', return_value=[direct]), \
                patch.object(guide_outline, 'outline_page', side_effect=staged) as outline:
            media, waiting = guide_outline.map_media(FakeDb(pages=(1456, 1581), receipts=receipts), VERSION,
                                                     structure(), [REGION])
        self.assertEqual(waiting, [])
        self.assertEqual([m['media']['id'] for m in media], ['figure-page', 'page-1581'])
        self.assertEqual([call.args[4] for call in outline.call_args_list], [1581])
        self.assertEqual(media[1]['media']['source']['order'], 1)

    def test_a_legacy_composite_awaiting_reassembly_no_longer_holds_the_place(self):
        hold = {'subjectId': REGION, 'id': 'hold', 'assetId': 'hold', 'kind': 'SOURCE_MAP', 'unavailable': True}
        with patch('rockingest_engine.climb_assets.map_attachments', return_value=[hold]), \
                patch.object(guide_outline, 'outline_page', side_effect=staged):
            media, waiting = guide_outline.map_media(FakeDb(pages=(1456, 1581)), VERSION, structure(), [REGION])
        self.assertEqual(waiting, [])
        self.assertNotIn('hold', [m['media']['id'] for m in media])

    def test_absent_statement_is_unchanged(self):
        with patch('rockingest_engine.climb_assets.map_attachments', return_value=[]):
            self.assertEqual(guide_outline.map_media(FakeDb(), VERSION, structure('ABSENT', ()), [REGION]), ([], []))


if __name__ == '__main__':
    unittest.main()
