import unittest

from rockingest_engine import access_reading as access, linked_maps as maps

CONTEXT = {
    'sectors': {'S1': {'key': 'crag', 'name': 'Crag One'}, 'S2': {'key': 'hill', 'name': 'High Hill'}},
    'parkings': {'P1': {'name': 'Lower lot', 'where': 'by the bridge', 'point': [-8.0, 40.0]}, 'P2': {'name': 'Far lot', 'where': None, 'point': None}},
    'climbs': {'C1': {'key': 'line', 'name': 'Fine Line', 'notes': ['Very high, bad landing']}},
    'said': '',
}
EMPTY = {'parkings': [], 'approaches': [], 'tide_sectors': [], 'climbs': []}
TRAIL = {'name': 'Trilho Crag One', 'points': [[-8.01, 40.01], [-8.0, 40.0001]]}


def by_field(wanted, field):
    return [item for item in wanted if item[1] == field]


class ParkingAndSectors(unittest.TestCase):
    def test_one_parking_can_serve_several_sectors(self):
        wanted = access.wanted_facts(CONTEXT, {**EMPTY, 'parkings': [{'parking': 'P1', 'sectors': ['S1', 'S2'], 'evidence': 'said so'}]}, [])
        self.assertEqual({item[0] for item in by_field(wanted, access.SERVED_BY)}, {'crag', 'hill'})

    def test_an_answer_cannot_point_at_something_that_does_not_exist(self):
        wanted = access.wanted_facts(CONTEXT, {**EMPTY, 'parkings': [{'parking': 'P9', 'sectors': ['S1'], 'evidence': ''}, {'parking': 'P1', 'sectors': ['S9'], 'evidence': ''}]}, [])
        self.assertEqual(wanted, [])


class Approaches(unittest.TestCase):
    def test_directions_for_two_sectors_are_two_approaches_each_with_one_owner(self):
        walk = {'parking': 'P1', 'directions': 'Follow the river.', 'minutes': 10, 'metres': None, 'steepness': None, 'safety': None}
        wanted = access.wanted_facts(CONTEXT, {**EMPTY, 'approaches': [{**walk, 'sector': 'S1'}, {**walk, 'sector': 'S2'}]}, [])
        self.assertEqual(sorted(item[0] for item in by_field(wanted, access.APPROACH)), ['crag', 'hill'])

    def test_a_trail_on_the_map_becomes_the_sectors_approach_and_runs_from_its_parking(self):
        wanted = access.wanted_facts(CONTEXT, EMPTY, [{'name': 'Map', 'lines': [TRAIL]}])
        ((sector, _, _, value),) = by_field(wanted, access.APPROACH)
        self.assertEqual(sector, 'crag')
        self.assertEqual(value['line']['coordinates'][0], [-8.0, 40.0001])
        self.assertEqual(value['parking']['name'], 'Lower lot')
        self.assertEqual(value['lineOrigin'], 'linked-map')
        self.assertEqual({item[0] for item in by_field(wanted, access.SERVED_BY)}, {'crag'})

    def test_the_guides_directions_join_the_drawn_trail_rather_than_repeat_it(self):
        walk = {'sector': 'S1', 'parking': 'P1', 'directions': 'Follow the river.', 'minutes': 10, 'metres': None, 'steepness': 3, 'safety': None}
        ((_, _, _, value),) = by_field(access.wanted_facts(CONTEXT, {**EMPTY, 'approaches': [walk]}, [{'name': 'Map', 'lines': [TRAIL]}]), access.APPROACH)
        self.assertEqual(value['directions'], 'Follow the river.')
        self.assertEqual(value['steepnessStars'], 3)
        self.assertIsNotNone(value['line'])

    def test_a_line_is_an_approach_only_if_its_name_says_it_walks_to_a_sector(self):
        names = {'crag': 'Crag One'}
        self.assertEqual(access.trail_sector('Percurso para Setor Crag One', names), 'crag')
        self.assertEqual(access.trail_sector('Opção trilho Crag One', names), 'crag')
        self.assertIsNone(access.trail_sector('Setor Crag One [S1]', names))
        self.assertIsNone(access.trail_sector('Trilho Elsewhere', names))


class Characteristics(unittest.TestCase):
    def test_a_climbs_note_becomes_rockexplorers_characteristics(self):
        answer = {'climb': 'C1', 'landing': 1, 'highball': True, 'height_metres': 7, 'tide': False, 'evidence': 'Very high, bad landing'}
        values = {item[3]['key']: item[3]['value'] for item in access.wanted_facts(CONTEXT, {**EMPTY, 'climbs': [answer]}, [])}
        self.assertEqual(values, {'LANDING': {'stars': 1}, 'HIGHBALL': {'heightMetres': 7}})

    def test_a_sector_the_sea_reaches_is_tide_dependent(self):
        ((subject, _, _, value),) = access.wanted_facts(CONTEXT, {**EMPTY, 'tide_sectors': [{'sector': 'S1', 'evidence': 'waves'}]}, [])
        self.assertEqual((subject, value['key']), ('crag', 'TIDE_DEPENDENT'))


class SameParking(unittest.TestCase):
    def test_a_map_and_a_page_marking_one_parking_are_one_parking(self):
        kept = access._distinct_parkings([{'name': 'P', 'where': None, 'point': [-8.0, 40.0]}, {'name': 'Lot', 'where': 'by the bridge', 'point': [-8.0001, 40.0]}])
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0]['where'], 'by the bridge')


class MapLines(unittest.TestCase):
    def test_a_map_keeps_its_lines_and_names_parkings_either_way(self):
        found = maps.parse_map("""<?xml version="1.0"?><kml xmlns="http://www.opengis.net/kml/2.2"><Document><name>M</name>
        <Placemark><name>Estacionamento 1</name><Point><coordinates>-8.1,40.1,0</coordinates></Point></Placemark>
        <Placemark><name>Trilho X</name><LineString><coordinates>-8.1,40.1,0 -8.2,40.2,0</coordinates></LineString></Placemark></Document></kml>""")
        self.assertEqual(found['markers'][0]['kind'], 'parking')
        self.assertEqual(found['lines'], [{'name': 'Trilho X', 'points': [[-8.1, 40.1], [-8.2, 40.2]]}])

    def test_a_section_code_is_not_part_of_a_name(self):
        self.assertEqual(maps.climb_name('[S1] Bloco 1 (Barco)'), 'bloco1')


class FakeEntities:
    """Just enough of the entities table for filing access onto sectors."""
    def __init__(self, rows):
        self.rows = {key: {'key': key, 'kind': kind, 'parent_key': parent} for key, kind, parent in rows}

    def execute(self, sql, params):
        rows = self.rows
        class Result:
            def __init__(self, found):
                self.found = found
            def fetchall(self):
                return self.found
            def fetchone(self):
                return self.found[0] if self.found else None
        if 'key=ANY' in sql:
            return Result([rows[key] for key in params[0] if key in rows])
        if 'parent_key=%s' in sql:
            return Result(sorted((row for row in rows.values() if row['parent_key'] == params[0] and row['kind'] == 'sector'), key=lambda row: row['key']))
        return Result([rows[params[0]]] if params[0] in rows else [])


class AccessFollowsTheOwnersLevels(unittest.TestCase):
    PARKING = {'parking': {'name': 'Gate'}}

    def test_reconciled_routes_keep_tide_evidence_without_problem_only_traits(self):
        db = FakeEntities([('climb', 'route', 'sector'), ('problem', 'problem', 'boulder')])
        wanted = [(subject, access.CHARACTERISTIC, key, {'key': key})
                  for subject in ('climb', 'problem') for key in ('LANDING', 'HIGHBALL', 'TIDE_DEPENDENT')]
        original = list(wanted)
        placed = access._onto_sectors(db, wanted)
        self.assertEqual([(subject, value['key']) for subject, _, _, value in placed],
                         [('climb', 'TIDE_DEPENDENT'), ('problem', 'LANDING'), ('problem', 'HIGHBALL'), ('problem', 'TIDE_DEPENDENT')])
        self.assertEqual(wanted, original)

    def test_what_was_said_of_a_sector_now_holding_sectors_goes_to_its_sectors(self):
        db = FakeEntities([('valley', 'area', 'region'), ('a', 'sector', 'valley'), ('b', 'sector', 'valley')])
        wanted = [('valley', access.SERVED_BY, 'P1', self.PARKING), ('valley', access.APPROACH, 'walk', {'directions': 'Follow the stream.'})]
        placed = access._onto_sectors(db, wanted)
        self.assertEqual(sorted(item[0] for item in by_field(placed, access.SERVED_BY)), ['a', 'b'])
        # One walk to two sectors has no single owner.
        self.assertEqual(by_field(placed, access.APPROACH), [])

    def test_what_was_said_of_a_place_in_a_sector_goes_to_that_sector_unless_it_has_its_own_approach(self):
        db = FakeEntities([('crag', 'sector', 'area'), ('rock', 'place', 'crag'), ('other', 'sector', 'area'), ('stone', 'place', 'other')])
        wanted = [('crag', access.APPROACH, 'own', {}), ('rock', access.APPROACH, 'rock', {}), ('stone', access.APPROACH, 'stone', {}),
                  ('rock', access.SERVED_BY, 'P1', self.PARKING)]
        placed = access._onto_sectors(db, wanted)
        self.assertEqual(sorted((item[0], item[2]) for item in by_field(placed, access.APPROACH)), [('crag', 'own'), ('other', 'stone')])
        self.assertEqual([item[0] for item in by_field(placed, access.SERVED_BY)], ['crag'])


def _parking(name, point=None, where=None, *, subject=None, area=None, label=None):
    return {'name': name, 'point': point, 'where': where, 'subject': subject, 'area': area, 'label': label}


class ParkingIdentity(unittest.TestCase):
    """Baía do Mexilhoeiro, 2026-11-10: one blue P became three parkings, one of them named after the area."""
    AREA_POINT, P_POINT = [-9.435589, 38.694108], [-9.435722, 38.694056]

    def test_a_parking_printed_in_an_area_box_is_named_by_the_printed_parking_beside_it(self):
        kept = access._distinct_parkings([
            _parking(None, self.AREA_POINT, 'park the car nearby the hot dog stand'),
            _parking('Roulote Hot Dogs', self.P_POINT, 'Blue P on Av. Rei Humberto II de Itália by a crosswalk', subject='s-roulote', area='a', label='P')])
        self.assertEqual([(p['name'], p['subject']) for p in kept], [('Roulote Hot Dogs', 's-roulote')])

    def test_a_container_parking_with_no_printed_parking_is_just_a_parking(self):
        kept = access._distinct_parkings([_parking(None, [-9.0, 38.0], 'parque de estacionamento')])
        self.assertEqual([p['name'] for p in kept], [access.GENERIC_PARKING])

    def test_the_same_printed_p_without_coordinates_on_the_same_road_and_area_is_that_parking(self):
        kept = access._distinct_parkings([
            _parking(None, self.AREA_POINT, 'park nearby the hot dog stand'),
            _parking('Roulote Hot Dogs', self.P_POINT, 'Blue P on Av. Rei Humberto II de Itália by a crosswalk', subject='s-roulote', area='a', label='P'),
            _parking('Place P', None, 'Av. Rei Humberto II de Itália, Cascais >', subject='s-p13', area='a', label='P')])
        self.assertEqual([(p['name'], p.get('alsoSubjects')) for p in kept], [('Roulote Hot Dogs', ['s-p13'])])

    def test_anything_less_than_label_area_and_road_keeps_them_apart(self):
        located = _parking('Roulote Hot Dogs', self.P_POINT, 'Blue P on Av. Rei Humberto II de Itália', subject='s1', area='a', label='P')
        for unplaced in (_parking('Place P', None, 'Av. Rei Humberto II de Itália', subject='s2', area='other', label='P'),
                         _parking('Place P2', None, 'Av. Rei Humberto II de Itália', subject='s2', area='a', label='P2'),
                         _parking('Place P', None, 'Rua do Alto da Maceira', subject='s2', area='a', label='P'),
                         _parking('Place P', None, 'by the beach', subject='s2', area='a', label='P')):
            with self.subTest(unplaced=unplaced):
                self.assertEqual(len(access._distinct_parkings([dict(located), unplaced])), 2)
        # Two located parkings with the same mark on the same road: no way to tell which, so nothing merges.
        twin = _parking('Other P', [-9.40, 38.70], 'Av. Rei Humberto II de Itália, north end', subject='s3', area='a', label='P')
        self.assertEqual(len(access._distinct_parkings([dict(located), twin, _parking('Place P', None, 'Av. Rei Humberto II de Itália', subject='s2', area='a', label='P')])), 3)

    def test_a_parking_the_source_delivered_is_referenced_by_its_subject(self):
        self.assertTrue(access.PARKING_REFERENCES)
        value = access._parking_value(_parking('Roulote Hot Dogs', self.P_POINT, subject='s1'))
        self.assertEqual(value['sourceSubjectId'], 's1')
        # The engine's vendored core schema must accept what it sends (2026-11-10: a stale artifact rejected it).
        from rockingest_engine import climbing_core
        climbing_core.validate_claim('sector', 'served_by_parking', {'schemaVersion': 1, 'parking': value, 'evidence': 'printed'})
