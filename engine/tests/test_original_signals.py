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

    def blockers(self, db, element, evidence, identity=None):
        with patch.object(signals, 'needs_links', return_value=True):
            return signals.absence_blockers(db, VERSION, element, evidence, identity=identity, climb='climb-1')

    ROCK = {'name': 'A Climb', 'printedLabel': '3', 'rocks': ['Big Boulder']}

    def test_only_a_position_that_names_this_climb_or_its_rock_contradicts_its_absence(self):
        db, shown = self.evidence(LINKS)
        # The map's marker "Crag - Big Boulder" names this climb's rock; the crag's Earth view places no climb.
        self.assertEqual(self.blockers(db, 'location', shown, self.ROCK), ['original_location_signal:1'])
        self.assertEqual(signals.refused('location', shown, self.ROCK), ['original_location_signal:1'])
        # A climb on another rock is not held by that marker or by the sector's view: its absence is judged as usual.
        other = {'name': 'Another Climb', 'printedLabel': '9', 'rocks': ['Unnamed boulder']}
        self.assertEqual(self.blockers(db, 'location', shown, other), [])
        self.assertIn('Crag - Big Boulder', signals.unattributed_note(shown, other))
        self.assertIn('views', signals.unattributed_note(shown, other))
        # Not every element: map links say nothing about a photograph. Only the source's own linked
        # documents (its topos, test_attachment_evidence) hold a photograph or a line back.
        with patch.object(signals, 'linked_documents', return_value={}):
            self.assertEqual(self.blockers(db, 'photograph', shown), [])
        unread = {shown[0]['id']: [{'url': CRAG + '/topos.pdf', 'state': 'unread'}]}
        with patch.object(signals, 'linked_documents', return_value=unread):
            self.assertEqual(self.blockers(db, 'line', shown), ['original_linked_document:1'])
            self.assertEqual(self.blockers(db, 'location', shown, self.ROCK), ['original_location_signal:1'])

    def test_a_rock_is_named_only_by_its_full_name_as_a_whole_segment(self):
        self.assertTrue(signals.names('Ponta Atlântica - Placa Sul', 'Placa Sul'))
        self.assertTrue(signals.names('PONTA ATLANTICA - placa sul', 'Placa Sul'), 'case and accents never decide')
        self.assertFalse(signals.names('Placa Sul Norte', 'Placa Sul'), 'part of a longer name is another place')
        self.assertFalse(signals.names('Praia - Placa', 'Placa'), 'a generic word names no rock')
        self.assertFalse(signals.names('Sector X - Unnamed boulder', 'Unnamed boulder'), 'a placeholder names nothing')
        self.assertFalse(signals.attributable('Crag - 3', {'name': 'A Climb', 'printedLabel': '3', 'rocks': []}),
                         'a bare number on a map is not this climb\'s printed number')

    def test_printed_coordinates_hold_only_when_their_line_names_this_climb_or_its_rock(self):
        own = [{'id': 'p1', 'text': 'Big Boulder: 38.7812, -9.4915\nParking: 38.7800, -9.4900', 'originalLinks': []}]
        signals_found = signals.position_signals(own, self.ROCK)
        self.assertEqual([s['attributable'] for s in signals_found], [True, False])
        self.assertEqual(signals.refused('location', own, self.ROCK), ['original_location_signal:1'])

    def test_after_its_one_recheck_a_held_climb_is_parked_never_accepted(self):
        db, shown = self.evidence(LINKS)
        with patch.object(signals, 'location_state', return_value='parked'):
            self.assertEqual(self.blockers(db, 'location', shown, self.ROCK), ['original_location_signal_parked:1'])

    def test_a_stored_verdict_knows_its_climb_only_for_a_per_climb_question(self):
        from rockingest_engine import climb_assessment
        who = {'id': 'c1', 'kind': 'PROBLEM', 'name': 'A Climb', 'printedLabel': '3',
               'context': [{'id': 'r1', 'kind': 'BOULDER', 'name': 'Big Boulder'}, {'id': 's1', 'kind': 'SECTOR', 'name': 'Crag'}]}
        self.assertEqual(climb_assessment.signals_identity(who)['rocks'], ['Big Boulder'])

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


class RecoveryCanCiteTheMap(unittest.TestCase):
    """Native recovery sees a page's map links and can cite a marker, under native validation."""
    def packet(self):
        import test_interpretation_v2 as fixtures
        packet, graph = fixtures.sample()
        for anchor in packet['anchors']:
            anchor.update(pageId=page(1, CRAG)['id'], sourceUrl=CRAG)
        return packet, graph

    def test_a_document_s_map_links_join_one_target_anchor_once(self):
        db = db_with([{'pageId': page(1, CRAG)['id'], 'url': CRAG, 'links': LINKS}])
        packet, _ = self.packet()
        text = [a for a in packet['anchors'] if a['kind'] == 'text']
        once = signals.with_page_links(db, VERSION['id'], packet)
        carrying = [a for a in once['anchors'] if a.get('sourceLinks')]
        self.assertEqual(len(carrying), 1)
        self.assertIn(carrying[0]['id'], set(packet['targets']) | {text[0]['id']})
        self.assertEqual([l['scope'] for l in carrying[0]['sourceLinks']], ['page', 'page'])
        marker = carrying[0]['sourceLinks'][0]['linkedMap']['markers'][1]
        self.assertEqual(marker['geometryText'], '{"type":"Point","coordinates":[-9.11,38.11]}')
        self.assertEqual(signals.with_page_links(db, VERSION['id'], once), once)

    def test_a_link_a_block_already_carries_is_not_repeated(self):
        db = db_with([{'pageId': page(1, CRAG)['id'], 'url': CRAG, 'links': LINKS}])
        packet, _ = self.packet()
        packet['anchors'][0]['sourceLinks'] = [{'text': 'Explore', 'url': LINKS[1]['href'], 'sourceHref': LINKS[1]['href']}]
        added = signals.with_page_links(db, VERSION['id'], packet)
        urls = [l['url'] for a in added['anchors'] for l in a.get('sourceLinks') or []]
        self.assertEqual(sorted(urls), sorted({LINKS[0]['href'], LINKS[1]['href']}))

    def test_the_model_reads_each_marker_s_exact_geometry_and_each_line_by_its_ends(self):
        from rockingest_engine import interpretation as engine
        db = db_with([{'pageId': page(1, CRAG)['id'], 'url': CRAG, 'links': LINKS}])
        packet, _ = self.packet()
        shown = engine.prompt_packet(signals.with_page_links(db, VERSION['id'], packet), False)
        link = next(l for a in shown['anchors'] for l in a.get('sourceLinks') or [] if l.get('linkedMap'))
        self.assertEqual(link['scope'], 'page')
        self.assertEqual(link['linkedMap']['lines'], [{'name': 'Path to Crag', 'start': [-9.1, 38.1], 'end': [-9.11, 38.11], 'points': 3}])
        self.assertEqual(link['linkedMap']['markers'][1]['name'], 'Crag - Big Boulder')

    def test_a_marker_supports_a_location_only_with_its_exact_geometry(self):
        from rockingest_engine import knowledge as k, spatial
        db = db_with([{'pageId': page(1, CRAG)['id'], 'url': CRAG, 'links': LINKS}])
        packet, graph = self.packet()
        packet = signals.with_page_links(db, VERSION['id'], packet)
        carrier = next(a for a in packet['anchors'] if a.get('sourceLinks'))
        claim = graph['claims'][0]
        claim.update(field='location', value='Big Boulder', evidence=[carrier['id']], spatial={key: None for key in
            ('coordinateText','sourceCrs','sourceDatum','sourceAxisOrder','geometryText',
             'precisionText','uncertaintyText','extentText','relativeLocation')})
        claim['spatial'].update(basis='source_geometry', role='subject_position', sourceCrs='WGS 84',
            sourceAxisOrder='longitude_latitude', geometryText='{"type": "Point", "coordinates": [-9.11, 38.11]}')
        codes = {i['code'] for i in k.validate(graph, packet)}
        self.assertNotIn('unsupported_location_metadata', codes)
        self.assertEqual(spatial.normalize(claim['spatial'])['geometry'], {'type': 'Point', 'coordinates': [-9.11, 38.11]})
        # A point the map does not hold is invented, however plausible.
        claim['spatial']['geometryText'] = '{"type":"Point","coordinates":[-9.12,38.11]}'
        self.assertIn('unsupported_location_metadata', {i['code'] for i in k.validate(graph, packet)})
        # Nor does a marker support a claim that does not cite the anchor carrying its link.
        claim['spatial']['geometryText'] = '{"type":"Point","coordinates":[-9.11,38.11]}'
        claim['evidence'] = [a['id'] for a in packet['anchors'] if not a.get('sourceLinks')][:1]
        if claim['evidence']:
            self.assertIn('unsupported_location_metadata', {i['code'] for i in k.validate(graph, packet)})


class ReadingVersions(unittest.TestCase):
    """A newer map-links reading replaces an earlier one only once it has settled."""
    def db(self, readings):
        signals._cache.clear()
        db = FakeDb()
        db.rows = {key: ({'id': unit} if unit else None) for key, (unit, _) in readings.items()}
        db.receipts = {unit: {'id': unit, 'receipt': receipt([{'pageId': page(1, CRAG)['id'], 'url': CRAG, 'links': LINKS}], complete)}
                       for unit, complete in readings.values() if unit}
        return db

    def test_an_earlier_reading_stands_while_the_newer_one_is_pending(self):
        old, new = signals.LINKS_VERSIONS[-1], signals.LINKS_VERSIONS[0]
        self.assertNotEqual(old, new)
        found = signals.index(self.db({old: ('u-old', True), new: (None, None)}), VERSION)
        self.assertEqual(found['unit'], 'u-old')
        self.assertTrue(found['complete'])

    def test_the_newest_settled_reading_wins_unless_it_is_incomplete(self):
        old, new = signals.LINKS_VERSIONS[-1], signals.LINKS_VERSIONS[0]
        self.assertEqual(signals.index(self.db({old: ('u-old', True), new: ('u-new', True)}), VERSION)['unit'], 'u-new')
        self.assertEqual(signals.index(self.db({old: ('u-old', True), new: ('u-new', False)}), VERSION)['unit'], 'u-old')
        self.assertEqual(signals.index(self.db({old: ('u-old', False), new: ('u-new', False)}), VERSION)['unit'], 'u-new')
        self.assertIsNone(signals.index(self.db({old: (None, None), new: (None, None)}), VERSION))


if __name__ == '__main__':
    unittest.main()
