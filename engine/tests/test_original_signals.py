import unittest
from unittest.mock import patch

from rockingest_engine import climb_omission_evidence as original
from rockingest_engine import original_signals as signals
from rockingest_engine.fact_revisions import wire_digest

VERSION = {'id': '00000000-0000-0000-0000-0000000000a1', 'source_id': '00000000-0000-0000-0000-0000000000b1'}
MAP = {'id': 'map-one', 'name': 'Crag Map',
       'markers': [{'name': 'Crag - Parking', 'kind': 'parking', 'point': [-9.1, 38.1]},
                   {'name': 'Crag - Big Boulder', 'kind': 'place', 'point': [-9.11, 38.11]}],
       'lines': [{'name': 'Path to Crag', 'points': [[-9.1, 38.1], [-9.105, 38.105], [-9.11, 38.11]]}]}
PARKING_ONLY = {'id': 'map-two', 'name': 'Parking Map',
                'markers': [{'name': 'Parking', 'kind': 'parking', 'point': [-9.2, 38.2]}], 'lines': []}


def receipt(pages, complete=True):
    return {'policy': signals.LINKS_VERSION, 'complete': complete, 'pages': pages}


class FakeDb:
    """Only the receipt lookups index() makes."""
    def __init__(self, links=None, maps=None):
        self.rows = {signals.LINKS_VERSION: links, signals.MAPS_VERSION: maps}
        self.receipts = {r['id']: r for r in (links, maps) if r}
        self.receipt_reads = 0

    def execute(self, sql, params):
        if len(params) == 1:
            self.receipt_reads += 1
            row = {'receipt': self.receipts[params[0]]['receipt']}
        else:
            found = self.rows.get(params[1])
            row = {'id': found['id']} if found else None
        return type('R', (), {'fetchone': lambda _self: row})()


def page(number, url, text='Some words', image=None, **extra):
    return {'id': '00000000-0000-0000-0000-%012d' % number, 'number': number, 'sha256': 'a' * 64,
            'image_blob': image, 'text': text, 'title': 'T%d' % number, 'url': url, **extra}


CRAG = 'https://www.example.org/crags/crag'
LINKS = [{'kind': 'my_map', 'mapId': 'map-one', 'text': 'Location', 'href': 'https://www.google.com/maps/d/viewer?mid=map-one'},
         {'kind': 'earth_view', 'point': [-9.11, 38.11], 'text': 'Explore', 'href': 'https://earth.google.com/web/@38.11,-9.11,1a'}]


def db_with(pages, maps=(MAP,), complete=True):
    signals._cache.clear()
    links = {'id': 'u-links', 'receipt': receipt(pages, complete)}
    found = {'id': 'u-maps', 'receipt': {'maps': list(maps)}} if maps is not None else None
    return FakeDb(links, found)


class ShowingTheOriginal(unittest.TestCase):
    def test_a_page_without_links_is_unchanged(self):
        db = db_with([{'pageId': page(1, CRAG)['id'], 'url': CRAG, 'links': LINKS}])
        plain = [page(2, 'https://www.example.org/other')]
        self.assertEqual(signals.annotate(db, VERSION, plain), plain)
        # ...so its evidence, manifest and question keep their identity.
        self.assertEqual(original.evidence(signals.annotate(db, VERSION, plain)), original.evidence(plain))
        self.assertEqual(wire_digest(original.manifest(signals.annotate(db, VERSION, plain))),
                         wire_digest(original.manifest(plain)))

    def test_a_document_shows_its_links_once_with_the_map_it_leads_to(self):
        db = db_with([{'pageId': page(1, CRAG)['id'], 'url': CRAG, 'links': LINKS}])
        # A block of the same document, a second block, and the URL spelled differently.
        pages = [page(5, CRAG), page(6, CRAG + '/'), page(7, 'http://example.org/crags/crag')]
        shown = signals.annotate(db, VERSION, pages)
        self.assertEqual([bool(p.get('originalLinks')) for p in shown], [True, False, False])
        linked = shown[0]['originalLinks'][0]
        self.assertEqual(linked['map']['markers'][1]['name'], 'Crag - Big Boulder')
        self.assertEqual(linked['map']['lines'], [{'name': 'Path to Crag', 'start': [-9.1, 38.1], 'end': [-9.11, 38.11], 'points': 3}])
        self.assertNotEqual(original.manifest(shown), original.manifest(pages))

    def test_only_a_location_question_shows_links(self):
        db = db_with([{'pageId': page(1, CRAG)['id'], 'url': CRAG, 'links': LINKS}])
        pages = [page(1, CRAG)]
        self.assertIs(original.original_links(db, VERSION, 'photograph', pages), pages)
        self.assertTrue(original.original_links(db, VERSION, 'location', pages)[0]['originalLinks'])

    def test_receipts_are_read_once_per_version(self):
        db = db_with([{'pageId': page(1, CRAG)['id'], 'url': CRAG, 'links': LINKS}])
        for _ in range(5):
            signals.annotate(db, VERSION, [page(1, CRAG)])
        self.assertEqual(db.receipt_reads, 2)

    def test_links_go_with_the_first_part_of_a_long_page(self):
        db = db_with([{'pageId': page(1, CRAG)['id'], 'url': CRAG, 'links': LINKS}])
        shown = signals.annotate(db, VERSION, [page(1, CRAG, text='x' * 40000)])
        parts = [p for batch in original.batches(shown) for p in batch]
        self.assertEqual([bool(p.get('originalLinks')) for p in parts], [True, False, False])

    def test_a_pdf_page_is_found_by_its_number(self):
        db = db_with([{'number': 12, 'links': [LINKS[1]]}])
        shown = signals.annotate(db, VERSION, [page(12, None), page(13, None)])
        self.assertEqual([bool(p.get('originalLinks')) for p in shown], [True, False])


class RefusingAnAbsence(unittest.TestCase):
    def evidence(self, links, maps=(MAP,), complete=True):
        db = db_with([{'pageId': page(1, CRAG)['id'], 'url': CRAG, 'links': links}], maps, complete)
        shown, _ = original.evidence(signals.annotate(db, VERSION, [page(1, CRAG)]))
        return db, shown

    def blockers(self, db, element, evidence):
        with patch.object(signals, 'needs_links', return_value=True):
            return signals.absence_blockers(db, VERSION, element, evidence)

    def test_a_map_marker_or_a_coordinate_contradicts_a_location_absence(self):
        db, shown = self.evidence(LINKS)
        self.assertEqual(self.blockers(db, 'location', shown), ['original_location_signal:2'])
        self.assertEqual(signals.refused('location', shown), ['original_location_signal:2'])
        # Not every element: links say nothing about a photograph.
        self.assertEqual(self.blockers(db, 'photograph', shown), [])

    def test_a_parking_alone_does_not_locate_a_rock(self):
        db, shown = self.evidence([{'kind': 'my_map', 'mapId': 'map-two', 'text': 'Parking', 'href': 'h'}], maps=(PARKING_ONLY,))
        self.assertEqual(self.blockers(db, 'location', shown), [])

    def test_nothing_is_accepted_before_the_links_are_read(self):
        signals._cache.clear()
        with patch.object(signals, 'needs_links', return_value=True):
            self.assertEqual(signals.absence_blockers(FakeDb(), VERSION, 'location', []), ['original_links_pending'])

    def test_nor_before_the_maps_they_lead_to(self):
        db, shown = self.evidence([LINKS[0]], maps=None)
        self.assertIsNone(shown[0]['originalLinks'][0]['mapRead'])
        self.assertEqual(self.blockers(db, 'location', shown), ['original_links_pending'])

    def test_a_map_that_could_not_be_read_is_not_a_position(self):
        db, shown = self.evidence([{**LINKS[0], 'mapId': 'map-gone'}])
        self.assertIs(shown[0]['originalLinks'][0]['mapRead'], False)
        self.assertEqual(self.blockers(db, 'location', shown), [])

    def test_an_incomplete_links_read_is_unexamined_evidence(self):
        db, shown = self.evidence(LINKS, complete=False)
        self.assertEqual(self.blockers(db, 'location', shown), ['original_links_unread'])

    def test_a_source_without_web_pages_or_pdf_needs_no_links(self):
        with patch.object(signals, 'needs_links', return_value=False):
            self.assertEqual(signals.absence_blockers(FakeDb(), VERSION, 'location', []), [])


class Spellings(unittest.TestCase):
    def test_one_spelling_of_an_address(self):
        self.assertEqual(signals.url_key('https://www.Example.org/a%C3%A7o/'), signals.url_key('http://example.org/aço'))
        self.assertNotEqual(signals.url_key('https://example.org/a'), signals.url_key('https://example.org/b'))


if __name__ == '__main__':
    unittest.main()
