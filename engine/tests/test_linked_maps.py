import unittest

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


def rock(key, kind='boulder', parent='s', parent_kind='sector'):
    return {'key': key, 'kind': kind, 'parent_key': parent, 'parent_kind': parent_kind}


NAMES = {'fineclimb': {'problem': {'p1': rock('p1', 'problem', 'b1', 'boulder')}}, 'cragone': {'sector': {'s': rock('s', 'sector', 'a', 'area')}},
         'loose': {'problem': {'p2': rock('p2', 'problem', 's', 'sector')}}, 'twice': {'boulder': {'b2': rock('b2'), 'b3': rock('b3')}}, 'namedrock': {'boulder': {'b4': rock('b4')}}}


class MatchingMarkers(unittest.TestCase):
    def test_a_climb_gives_its_rock_a_position_and_a_sector_marker_its_sector(self):
        self.assertEqual(maps.resolve({'name': 'Fine Climb V5', 'kind': 'place'}, NAMES), 'b1')
        self.assertEqual(maps.resolve({'name': 'Crag One (Setor)', 'kind': 'sector'}, NAMES), 's')
        self.assertEqual(maps.resolve({'name': 'Named Rock', 'kind': 'place'}, NAMES), 'b4')

    def test_a_sector_named_like_a_climb_on_no_rock_is_that_sector(self):
        names = {'bigwall': {'problem': {'p': rock('p', 'problem', 's', 'sector')}, 'sector': {'s': rock('s', 'sector', 'a', 'area')}}}
        self.assertEqual(maps.resolve({'name': 'Big Wall', 'kind': 'place'}, names), 's')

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
