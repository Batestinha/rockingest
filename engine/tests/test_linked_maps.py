import unittest
import json
import tempfile
from pathlib import Path
from unittest.mock import patch

from rockingest_engine import linked_maps as maps

KML = """<?xml version="1.0"?><kml xmlns="http://www.opengis.net/kml/2.2"><Document><name>A Guide Map</name><Folder>
<Placemark><name>Crag One (Setor)</name><Point><coordinates>-8.25,40.85,0</coordinates></Point></Placemark>
<Placemark><name>Crag One (Parking)</name><Point><coordinates>-8.26,40.84,0</coordinates></Point></Placemark>
<Placemark><name>Fine Climb V5 CS V6</name><Point><coordinates>-8.2501,40.8501,0</coordinates></Point></Placemark>
<Placemark><name>A Trail</name><LineString><coordinates>-8.1,40.1,0 -8.2,40.2,0</coordinates></LineString></Placemark>
</Folder></Document></kml>"""


def named(**kinds):
    return kinds


class ReadingAMap(unittest.TestCase):
    def test_markers_with_their_kind(self):
        found = maps.parse_map(KML)
        self.assertEqual(found['name'], 'A Guide Map')
        self.assertEqual([(m['name'], m['kind']) for m in found['markers']], [('Crag One (Setor)', 'sector'), ('Crag One (Parking)', 'parking'), ('Fine Climb V5 CS V6', 'place')])
        self.assertEqual(found['markers'][0]['point'], [-8.25, 40.85])

    def test_a_marker_name_loses_what_a_map_adds_to_it(self):
        for marker, plain in (('Fine Climb V5 CS V6', 'fineclimb'), ('Other Line CS (Proj.)', 'otherline'), ('Warm Up CS 6b', 'warmup'), ('Big One AKA The Large', 'bigone'), ('Crag One (Setor)', 'cragone'), ('23 - Far Line CS (V8)', 'farline'), ('Part II', 'partii'), ('Bloco X (V?)', 'blocox')):
            self.assertEqual(maps.climb_name(marker), plain)


class FindingMaps(unittest.TestCase):
    def test_a_map_link_says_its_id(self):
        self.assertEqual(maps.map_ids_behind('https://www.google.com/maps/d/u/0/edit?mid=abcdefghijklmnopqrstuvwx&usp=sharing', get=lambda url: self.fail('no need to fetch')), {'abcdefghijklmnopqrstuvwx'})

    def test_a_printed_address_leads_to_maps_through_its_page_and_scripts(self):
        pages = {'https://guide.example/maps': '<html><script src="/a/page.js"></script><script src="https://other.example/x.js"></script></html>',
                 'https://guide.example/a/page.js': 'x="https://www.google.com/maps/d/embed?mid=zyxwvutsrqponmlkjihgfedcba"'}
        self.assertEqual(maps.map_ids_behind('https://guide.example/maps', get=pages.__getitem__), {'zyxwvutsrqponmlkjihgfedcba'})

    def test_a_page_that_cannot_be_read_finds_nothing(self):
        def broken(url):
            raise OSError('no')
        self.assertEqual(maps.map_ids_behind('https://guide.example/maps', get=broken), set())


class CapturedWebMaps(unittest.TestCase):
    MAP_ID = 'abcdefghijklmnopqrstuvwx'
    URL = 'https://www.google.com/maps/d/edit?mid=' + MAP_ID + '&usp=sharing'

    class Result:
        def __init__(self, rows):
            self.rows = rows

        def fetchall(self):
            return self.rows

        def fetchone(self):
            return self.rows[0] if self.rows else None

    class Database:
        def __init__(self, captures=None, text='Open the guide map'):
            self.captures = captures if captures is not None else [{'inventory_blob': 'inventory', 'blob': 'html'}]
            self.text = text

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, sql, params):
            if 'FROM captured_documents' in sql:
                return CapturedWebMaps.Result(self.captures)
            if 'SELECT original_blob' in sql:
                return CapturedWebMaps.Result([{'original_blob': 'captured-website'}])
            if 'SELECT number,text' in sql:
                return CapturedWebMaps.Result([{'number': 1, 'text': self.text}])
            raise AssertionError('Unexpected database access: ' + sql)

    def fixture(self, directory, *, assembled=False):
        inventory = {'url': 'https://guide.example/sector'}
        if assembled:
            inventory['assembledHtmlSha256'] = 'assembled'
        files = {'captured-website': b'PK retained website archive, not a PDF',
                 'inventory': json.dumps(inventory).encode(),
                 'html': ('<a href="' + self.URL.replace('&', '&amp;') + '">Map</a>').encode()}
        if assembled:
            files['assembled'] = files['html']
            files['html'] = b'<a href="https://guide.example/old">Old navigation</a>'
        paths = {}
        for key, data in files.items():
            paths[key] = Path(directory) / key
            paths[key].write_bytes(data)
        return paths

    def test_website_href_is_read_even_when_displayed_text_contains_no_url(self):
        with tempfile.TemporaryDirectory() as directory:
            paths = self.fixture(directory)
            with patch('rockingest_engine.db.connect', return_value=self.Database()), \
                    patch('rockingest_engine.blobs.path', side_effect=paths.__getitem__), \
                    patch('rockingest_engine.blobs.read', side_effect=lambda key: paths[key].read_bytes()), \
                    patch.object(maps, 'document_links', side_effect=AssertionError('web archive is not PDF')), \
                    patch.object(maps, '_get', return_value=KML) as get:
                result = maps.perform({'version_id': 'source-version'}, {})
        get.assert_called_once_with('https://www.google.com/maps/d/kml?mid=' + self.MAP_ID + '&forcekml=1')
        self.assertEqual(result['maps'][0]['id'], self.MAP_ID)
        self.assertEqual(result['maps'][0]['markers'][0]['point'], [-8.25, 40.85])
        self.assertEqual(result['spots'], [])

    def test_retained_assembled_html_is_used_instead_of_the_older_raw_response(self):
        with tempfile.TemporaryDirectory() as directory:
            paths = self.fixture(directory, assembled=True)
            with patch('rockingest_engine.blobs.path', side_effect=paths.__getitem__), \
                    patch('rockingest_engine.blobs.read', side_effect=lambda key: paths[key].read_bytes()):
                self.assertEqual(maps.captured_map_ids(self.Database(), 'v'), {self.MAP_ID})

    def test_only_direct_google_map_targets_contribute_ids(self):
        urls = [self.URL, self.URL.replace('www.google.com', 'google.com.attacker.invalid'),
                self.URL.replace('/maps/d/', '/search/'), self.URL.replace('https:', 'javascript:'),
                self.URL.replace('www.google.com', 'user:password@www.google.com')]
        for selected, expected in ((urls, {self.MAP_ID}), (urls[1:], set())):
            reader = maps.CapturedMapLinks('https://guide.example/')
            reader.feed(''.join('<a href="' + url + '">map</a>' for url in selected))
            self.assertEqual(reader.identifiers, expected)

    def test_relative_links_honor_the_captured_base_and_script_text_is_not_a_link(self):
        reader = maps.CapturedMapLinks('https://guide.example/')
        reader.feed('<script>const example=\'<a href="' + self.URL + '">\';</script>')
        self.assertEqual(reader.identifiers, set())
        reader.feed('<base href="https://www.google.com/"><a href="/maps/d/edit?mid=' + self.MAP_ID + '">Map</a>')
        self.assertEqual(reader.identifiers, {self.MAP_ID})

    def test_an_oversized_capture_inventory_fails_before_reading_source_bytes(self):
        with self.assertRaisesRegex(ValueError, 'captured_map_page_limit'), \
                patch('rockingest_engine.blobs.read', side_effect=AssertionError('must not read')):
            maps.captured_map_ids(self.Database([{}] * (maps.MOST_CAPTURED_PAGES + 1)), 'v')

    def test_total_read_budget_stops_before_opening_the_next_blob(self):
        with tempfile.TemporaryDirectory() as directory:
            paths = self.fixture(directory)
            with patch('rockingest_engine.blobs.path', side_effect=paths.__getitem__), \
                    patch('rockingest_engine.blobs.read', side_effect=lambda key: paths[key].read_bytes()) as read, \
                    patch.object(maps, 'MOST_CAPTURED_BYTES', paths['inventory'].stat().st_size):
                with self.assertRaisesRegex(ValueError, 'captured_map_byte_limit'):
                    maps.captured_map_ids(self.Database(), 'v')
                self.assertEqual(read.call_args_list, [unittest.mock.call('inventory')])

    def test_distinct_map_count_is_bounded_even_when_the_links_are_short(self):
        reader = maps.CapturedMapLinks('https://guide.example/')
        with patch.object(maps, 'MOST_CAPTURED_MAP_LINKS', 1), self.assertRaisesRegex(ValueError, 'captured_map_link_limit'):
            reader.feed('<a href="' + self.URL + '">one</a><a href="' + self.URL.replace(self.MAP_ID, 'zyxwvutsrqponmlkjihgfedcba') + '">two</a>')

    def test_a_malformed_oversized_target_is_not_followed(self):
        with self.assertRaisesRegex(ValueError, 'captured_map_link_invalid'):
            maps.CapturedMapLinks('https://guide.example/').feed('<a href="' + self.URL + 'x' * 4096 + '">map</a>')


def rock(key, kind='boulder', parent='s', parent_kind='sector'):
    return {'key': key, 'kind': kind, 'parent_key': parent, 'parent_kind': parent_kind}


NAMES = {'fineclimb': {'problem': {'p1': rock('p1', 'problem', 'b1', 'boulder')}}, 'cragone': {'sector': {'s': rock('s', 'sector', 'a', 'area')}},
         'loose': {'problem': {'p2': rock('p2', 'problem', 's', 'sector')}}, 'twice': {'boulder': {'b2': rock('b2'), 'b3': rock('b3')}}, 'namedrock': {'boulder': {'b4': rock('b4')}}}


class MatchingMarkers(unittest.TestCase):
    def source_names(self, rows):
        class Database:
            def execute(self, sql, params):
                return CapturedWebMaps.Result(rows)
        return maps.subjects_by_name(Database(), 'source-version')

    def test_a_map_can_qualify_a_cliff_with_its_recorded_parent(self):
        names = self.source_names([{**rock('c', 'cliff', 'area', 'area'),
                                    'name': 'Parede do Arpão', 'parent_names': ['Ultramar']}])
        self.assertEqual(maps.resolve({'name': 'Ultramar - Parede do Arpão', 'kind': 'place'}, names), 'c')
        self.assertIsNone(maps.resolve({'name': 'Elsewhere - Parede do Arpão', 'kind': 'place'}, names))

    def test_an_internal_sector_label_keeps_its_actual_parent_scope(self):
        names = self.source_names([{**rock('c', 'cliff', 'area', 'area'),
                                    'name': 'Arco', 'parent_names': ['Praia da Aroeira']}])
        self.assertEqual(maps.resolve({'name': 'Praia da Aroeira sector Arco', 'kind': 'place'}, names), 'c')
        self.assertIsNone(maps.resolve({'name': 'Praia da Ursa sector Arco', 'kind': 'place'}, names))

    def test_parent_names_disambiguate_shared_names_without_guessed_ancestry(self):
        names = self.source_names([{**rock('a', 'cliff', 'p1', 'area'), 'name': 'Arco', 'parent_names': ['One']},
                                   {**rock('b', 'cliff', 'p2', 'area'), 'name': 'Arco', 'parent_names': ['Two']},
                                   {**rock('c', 'cliff', None, None), 'name': 'Gaivota', 'parent_names': []}])
        self.assertEqual(maps.resolve({'name': 'One - Arco', 'kind': 'place'}, names), 'a')
        self.assertIsNone(maps.resolve({'name': 'Arco', 'kind': 'place'}, names))
        self.assertIsNone(maps.resolve({'name': 'One - Gaivota', 'kind': 'place'}, names))

    def test_qualified_spelling_collisions_remain_ambiguous(self):
        names = self.source_names([{**rock('a', 'cliff', 'p', 'area'), 'name': 'Arco', 'parent_names': ['One']},
                                   {**rock('b', 'boulder'), 'name': 'One Arco', 'parent_names': []}])
        self.assertIsNone(maps.resolve({'name': 'One - Arco', 'kind': 'place'}, names))

    def test_bloco_and_boulder_are_equivalent_only_for_boulder_names(self):
        names = self.source_names([{**rock('b'), 'name': 'Boulder do Abano', 'parent_names': []},
                                   {**rock('r', 'route', 'c', 'cliff'), 'name': 'Boulder Dreams', 'parent_names': []}])
        self.assertEqual(maps.resolve({'name': 'Bloco do Abano', 'kind': 'place'}, names), 'b')
        self.assertIsNone(maps.resolve({'name': 'Bloco Dreams', 'kind': 'place'}, names))

    def test_cliffs_can_be_identified_directly_or_by_their_routes(self):
        # LOW_CLIFF is a retired kind (e419153, 2026-11-14): never emitted, retained facts decode it as BOULDER
        # (climbing_core), and no current entity carries it (0 on 2026-11-20). A cliff, and a boulder, are the rocks.
        for kind in maps.ROCK_KINDS:
            with self.subTest(kind=kind):
                names = {'wall': {kind: {'c': rock('c', kind)}},
                         'line': {'route': {'r': rock('r', 'route', 'c', kind)}}}
                self.assertEqual(maps.resolve({'name': 'Wall', 'kind': 'place'}, names), 'c')
                self.assertEqual(maps.resolve({'name': 'Line 6a+', 'kind': 'place'}, names), 'c')
        self.assertNotIn('low_cliff', maps.ROCK_KINDS)

    def test_a_broader_place_name_cannot_locate_a_child_rock_through_a_route(self):
        for kind in ('area', 'place', 'region'):
            with self.subTest(kind=kind):
                names = self.source_names([
                    {**rock('general', kind, None, None), 'name': 'Ultramar'},
                    {**rock('north', 'cliff', 'general', kind), 'name': 'Ultramar - Norte'},
                    {**rock('route', 'route', 'north', 'cliff'), 'name': 'Ultramar'},
                ])
                self.assertIsNone(maps.resolve({'name': 'Ultramar', 'kind': 'place'}, names))
                self.assertEqual(maps.resolve({'name': 'Ultramar - Norte', 'kind': 'place'}, names), 'north')

    def test_a_sector_name_stays_with_the_sector_when_a_child_route_shares_it(self):
        names = self.source_names([
            {**rock('sector', 'sector', 'a', 'area'), 'name': 'Ultramar'},
            {**rock('route', 'route', 'north', 'cliff'), 'name': 'Ultramar'},
        ])
        self.assertEqual(maps.resolve({'name': 'Ultramar', 'kind': 'place'}, names), 'sector')
        self.assertEqual(maps.resolve({'name': 'Ultramar (Setor)', 'kind': 'sector'}, names), 'sector')

    def test_a_problem_name_shared_with_a_place_does_not_locate_its_boulder(self):
        names = self.source_names([
            {**rock('place', 'place', None, None), 'name': 'Bay'},
            {**rock('problem', 'problem', 'boulder', 'boulder'), 'name': 'Bay'},
        ])
        self.assertEqual(maps.spot_targets([{'line': 'Bay', 'point': [-9.4, 38.7]}], names), {})

    def test_a_name_shared_by_a_cliff_and_boulder_needs_a_sector_scope(self):
        names = {'same': {'cliff': {'c': rock('c', 'cliff', 's1')},
                          'boulder': {'b': rock('b', 'boulder', 's2')}}}
        self.assertIsNone(maps.resolve({'name': 'Same', 'kind': 'place'}, names))
        self.assertEqual(maps.resolve({'name': '[S1] Same', 'kind': 'place'}, names, {'S1': 's1'}), 'c')
        self.assertEqual(maps.resolve({'name': '[S2] Same', 'kind': 'place'}, names, {'S2': 's2'}), 'b')

    def test_a_sector_tag_cannot_move_a_named_rock_from_another_sector(self):
        names = {'wall': {'cliff': {'c': rock('c', 'cliff', 's1')},
                          'sector': {'other': rock('other', 'sector', 'a', 'area')}}}
        self.assertIsNone(maps.resolve({'name': '[S2] Wall', 'kind': 'place'}, names, {'S2': 's2'}))

    def test_a_climb_gives_its_rock_a_position_and_a_sector_marker_its_sector(self):
        self.assertEqual(maps.resolve({'name': 'Fine Climb V5', 'kind': 'place'}, NAMES), 'b1')
        self.assertEqual(maps.resolve({'name': 'Crag One (Setor)', 'kind': 'sector'}, NAMES), 's')
        self.assertEqual(maps.resolve({'name': 'Named Rock', 'kind': 'place'}, NAMES), 'b4')

    def test_a_sector_named_like_a_climb_on_no_rock_is_that_sector(self):
        names = {'bigwall': {'problem': {'p': rock('p', 'problem', 's', 'sector')}, 'sector': {'s': rock('s', 'sector', 'a', 'area')}}}
        self.assertEqual(maps.resolve({'name': 'Big Wall', 'kind': 'place'}, names), 's')

    def test_a_graded_marker_marks_its_climb_never_the_sector_that_shares_the_name(self):
        # Penoita, 2026-11-22: "Anti social" (the sector) and "Anti social 6b+ CS" (a climb) both resolved to the sector, the
        # two points disagreed, and the sector stayed unplaced; so did Bom Teton, Bosque Encantado, Kings of Fighter and more.
        names = {'antisocial': {'sector': {'s1': {**rock('s1', 'sector', 'a', 'area'), 'outline_node': True},
                                           's2': rock('s2', 'sector', 'a', 'area')},
                                'problem': {'p1': rock('p1', 'problem', 'b1', 'boulder'), 'p2': rock('p2', 'problem', 'b2', 'boulder')}},
                 'kingkonglines': {'sector': {'k': {**rock('k', 'sector', 'a', 'area'), 'outline_node': True}},
                                   'problem': {'q': rock('q', 'problem', 'b3', 'boulder')}}}
        self.assertIsNone(maps.resolve({'name': 'Anti social 6b+ CS', 'kind': 'place'}, names), 'which of two climbs is unknown')
        self.assertEqual(maps.resolve({'name': 'Anti social', 'kind': 'place'}, names), 's1', 'the sector keeps its own marker')
        self.assertEqual(maps.resolve({'name': 'King Kong Lines 7a CS', 'kind': 'place'}, names), 'b3', 'a known climb gives its rock')
        self.assertEqual(maps.resolve({'name': 'King Kong Lines', 'kind': 'place'}, names), 'k')
        self.assertTrue(maps.names_a_climb('Natal à vista 6b (CS proj.)'))
        self.assertFalse(maps.names_a_climb('Parque de Merendas Da Penoita'))

    def test_a_climb_on_no_rock_and_a_shared_name_say_nothing(self):
        self.assertIsNone(maps.resolve({'name': 'Loose V1', 'kind': 'place'}, NAMES))
        self.assertIsNone(maps.resolve({'name': 'Twice', 'kind': 'place'}, NAMES))

    def test_a_map_about_somewhere_else_is_not_believed(self):
        here = [{'name': n, 'kind': 'place'} for n in ('Fine Climb', 'Crag One', 'Named Rock')]
        self.assertTrue(maps.believable(here, NAMES))
        other = [{'name': f'Elsewhere {n}', 'kind': 'place'} for n in range(30)] + here
        self.assertFalse(maps.believable(other, NAMES))
        self.assertFalse(maps.believable(here[:2], NAMES))

    def test_parking_is_not_counted(self):
        self.assertFalse(maps.believable([{'name': 'Crag One', 'kind': 'parking'}] * 5, NAMES))

    def test_marks_for_one_rock_must_agree(self):
        self.assertIsNotNone(maps.agreed_point([[-8.25, 40.85], [-8.2501, 40.85]]))
        self.assertIsNone(maps.agreed_point([[-8.25, 40.85], [-8.30, 40.85]]))

    def test_a_spot_beside_a_climb_finds_its_rock(self):
        self.assertEqual(maps.spot_targets([{'page': 4, 'line': '2 - Fine Climb (V9)', 'point': [-8.1, 40.1]}], NAMES), {'b1': [[-8.1, 40.1]]})


if __name__ == '__main__':
    unittest.main()


class PrintedAddresses(unittest.TestCase):
    def test_an_address_printed_without_its_scheme_is_followed_but_an_email_is_not(self):
        found = maps.printed_addresses('Mapas em climbyard.eu/croquis. Contacto climbyard@gmail.com, versão 1.2.3, 40.69, -8.12.')
        self.assertEqual(found, {'https://climbyard.eu/croquis.'})
        self.assertEqual(maps.printed_addresses('see https://x.example/a and www.other.pt'), {'https://x.example/a', 'https://www.other.pt'})


class SectorTags(unittest.TestCase):
    NAMES = {'barco': {'sector': {'s1': rock('s1', 'sector', 'a', 'area')}}, 'biodiversidade': {'sector': {'s2': rock('s2', 'sector', 'a', 'area')}},
             'bloco1': {'boulder': {'b1': rock('b1', 'boulder', 's1'), 'b7': rock('b7', 'boulder', 's2')}}, 'bloco9': {'boulder': {'b9': rock('b9', 'boulder', 's1')}}}
    MARKERS = [{'name': 'Setor Barco [S1]', 'kind': maps.marker_kind('Setor Barco [S1]'), 'point': [-8.27, 41.43]},
               {'name': 'Setor Biodiversidade [S2]', 'kind': maps.marker_kind('Setor Biodiversidade [S2]'), 'point': [-8.27, 41.43]},
               {'name': '[S1] Bloco 1 (Barco)', 'kind': 'place', 'point': [-8.27, 41.43]}, {'name': '[S2] Bloco 1', 'kind': 'place', 'point': [-8.27, 41.43]},
               {'name': 'Bloco 1', 'kind': 'place', 'point': [-8.27, 41.43]}, {'name': '[S1] Bloco 9', 'kind': 'place', 'point': [-8.27, 41.43]}]

    def test_a_sector_marker_names_its_sector_and_its_tag(self):
        self.assertEqual([m['kind'] for m in self.MARKERS[:2]], ['sector', 'sector'])
        self.assertEqual(maps.sector_scopes(self.MARKERS, self.NAMES), {'S1': 's1', 'S2': 's2'})

    def test_a_tag_tells_two_blocks_of_one_number_apart_and_an_untagged_one_says_nothing(self):
        scopes = maps.sector_scopes(self.MARKERS, self.NAMES)
        self.assertEqual(maps.resolve(self.MARKERS[2], self.NAMES, scopes), 'b1')
        self.assertEqual(maps.resolve(self.MARKERS[3], self.NAMES, scopes), 'b7')
        self.assertIsNone(maps.resolve(self.MARKERS[4], self.NAMES, scopes))
        self.assertEqual(maps.resolve(self.MARKERS[5], self.NAMES, scopes), 'b9')
        self.assertTrue(maps.believable(self.MARKERS, self.NAMES))


class OneSectorTwoEntities(unittest.TestCase):
    """Penoita (2026-11-20): each sector is both the reading that named it and the outline's place for it."""

    def names(self, *rows):
        names = {}
        for key, outline in rows:
            names.setdefault('antisocial', {}).setdefault('sector', {})[key] = {'key': key, 'kind': 'sector', 'parent_key': None,
                                                                              'outline_node': outline, 'parent_kind': None}
        return names

    def test_the_outline_place_is_the_sector_a_map_marker_positions(self):
        from rockingest_engine import linked_maps
        marker = {'name': 'Anti social', 'kind': 'place', 'point': [-8.0, 40.0]}
        with patch.object(linked_maps, 'climb_name', return_value='antisocial'):
            self.assertEqual(linked_maps.resolve(marker, self.names(('reading', False), ('outline', True))), 'outline')
            self.assertIsNone(linked_maps.resolve(marker, self.names(('a', True), ('b', True))), 'two outline places: says nothing')
            self.assertIsNone(linked_maps.resolve(marker, self.names(('a', False), ('b', False))), 'two readings: says nothing')
            self.assertEqual(linked_maps.resolve(marker, self.names(('only', False))), 'only')


class OneRockTwoEntities(unittest.TestCase):
    """Cabo da Roca (2026-11-22): the Espinhaço map's "Boulder Moedinhas" met the reading's boulder 42e4e8d3 and the adopted
    outline's 2c207882, positioned neither, and the climb on it waited on pending_work:location after its recovery ran."""

    def names(self, *rows):
        return maps.subjects_by_name(type('D', (), {'execute': lambda s, sql, params: CapturedWebMaps.Result([
            {**rock(key, 'boulder'), 'name': 'Moedinhas', 'parent_names': [], 'outline_node': outline} for key, outline in rows])})(),
            'source-version')

    def test_the_outline_rock_is_the_one_a_map_marker_positions(self):
        marker = {'name': 'Boulder Moedinhas', 'kind': 'place', 'point': [-9.4936, 38.7698]}
        self.assertEqual(maps.resolve(marker, self.names(('reading', False), ('outline', True))), 'outline')
        self.assertIsNone(maps.resolve(marker, self.names(('a', True), ('b', True))), 'two outline rocks: says nothing')
        self.assertIsNone(maps.resolve(marker, self.names(('a', False), ('b', False))), 'two readings: says nothing')

    def test_a_map_may_name_a_boulder_with_its_type(self):
        names = self.names(('only', False))
        for name in ('Boulder Moedinhas', 'Bloco Moedinhas', 'Moedinhas'):
            self.assertEqual(maps.resolve({'name': name, 'kind': 'place'}, names), 'only', name)
        route = maps.subjects_by_name(type('D', (), {'execute': lambda s, sql, params: CapturedWebMaps.Result([
            {**rock('r', 'route', 'c', 'cliff'), 'name': 'Moedinhas', 'parent_names': []}])})(), 'v')
        self.assertIsNone(maps.resolve({'name': 'Boulder Moedinhas', 'kind': 'place'}, route), 'only boulders take the type')


def _linked_pdf(path, pages, linked):
    """A real PDF with `pages` blank pages and one map link annotation on each page number in `linked` (1-based)."""
    import ctypes
    import io
    import pypdfium2
    import pypdfium2.raw as raw
    document = pypdfium2.PdfDocument.new()
    for number in range(1, pages + 1):
        page = document.new_page(595, 842)
        if number in linked:
            annot = raw.FPDFPage_CreateAnnot(page.raw, raw.FPDF_ANNOT_LINK)
            raw.FPDFAnnot_SetRect(annot, ctypes.byref(raw.FS_RECTF(100, 700, 300, 680)))
            raw.FPDFAnnot_SetURI(annot, b'https://goo.gl/maps/page%d' % number)
            raw.FPDFPage_CloseAnnot(annot)
        raw.FPDFPage_GenerateContent(page.raw)
        page.close()
    buffer = io.BytesIO()
    document.save(buffer)
    document.close()
    Path(path).write_bytes(buffer.getvalue())


class APdfIsReadWithBoundedMemory(unittest.TestCase):
    """Porto's 867 MiB guide passed the capture job's 768 MiB limit with one document open over every page (2026-11-21)."""
    def test_links_are_found_reopening_every_25_pages_and_text_is_read_only_where_a_link_is(self):
        import pypdfium2
        opened, texts = [], []
        real_document, real_textpage = pypdfium2.PdfDocument, pypdfium2.PdfPage.get_textpage

        def counted_document(*args, **kwargs):
            opened.append(1)
            return real_document(*args, **kwargs)

        def counted_textpage(page, *args, **kwargs):
            texts.append(1)
            return real_textpage(page, *args, **kwargs)

        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'guide.pdf'
            _linked_pdf(path, 60, {1, 30, 55})
            with patch.object(pypdfium2, 'PdfDocument', counted_document), \
                    patch.object(pypdfium2.PdfPage, 'get_textpage', counted_textpage):
                links = maps.document_links(str(path))
        self.assertEqual([(link['page'], link['url']) for link in links],
                         [(1, 'https://goo.gl/maps/page1'), (30, 'https://goo.gl/maps/page30'), (55, 'https://goo.gl/maps/page55')])
        self.assertEqual(len(opened), 3, 'pages 1-25, 26-50 and 51-60')
        self.assertEqual(len(texts), 3, 'a text page only for the three pages with a link')

