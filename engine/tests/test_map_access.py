import unittest
import uuid

from rockingest_engine import map_access as access

# A synthetic guide: an area with three sectors, each sector page linking its own map.
PLACES = {
    'coast': {'kind': 'REGION', 'name': 'Coastline', 'aliases': [], 'parent': None},
    'north': {'kind': 'AREA', 'name': 'North Cliffs', 'aliases': [], 'parent': 'coast'},
    'bay': {'kind': 'SECTOR', 'name': 'Seal Bay', 'aliases': ['Baía da Foca'], 'parent': 'north'},
    'cove': {'kind': 'SECTOR', 'name': 'Gull Cove', 'aliases': [], 'parent': 'north'},
    'point': {'kind': 'SECTOR', 'name': 'Storm Point', 'aliases': [], 'parent': 'north'},
    'grey': {'kind': 'CLIFF', 'name': 'Grey Wall', 'aliases': [], 'parent': 'bay'},
    'red': {'kind': 'CLIFF', 'name': 'Red Slab', 'aliases': [], 'parent': 'cove'},
}
LOT = [-8.0, 40.0]
MAIN = [LOT, [-8.003, 40.003], [-8.006, 40.006]]
BAY_MAP = {'id': 'map-bay-000000000000000000', 'name': 'sector Seal Bay', 'markers': [
    {'name': 'Seal Bay - Grey Wall', 'kind': 'place', 'point': [-8.0061, 40.0062]},
    {'name': 'Parking Lot', 'kind': 'parking', 'point': LOT}], 'lines': [
    {'name': 'Acesso Seal Bay', 'points': list(reversed(MAIN))},  # drawn from the crag to the car
    {'name': 'Acesso Grey Wall', 'points': [[-8.006, 40.0061], [-8.0065, 40.0068]]},  # leaves the main trail
    {'name': 'Fronteira', 'points': [[-8.01, 40.0], [-8.01, 40.01]]}]}  # not a trail
COVE_MAP = {'id': 'map-cove-00000000000000000', 'name': 'sector Gull Cove', 'markers': [
    {'name': 'Gull Cove', 'kind': 'place', 'point': [-8.02, 40.02]},
    {'name': 'Parking Lot', 'kind': 'parking', 'point': [-8.0002, 40.0001]}], 'lines': [
    # The way to Gull Cove is drawn under the name of the bay it passes.
    {'name': 'Acesso Seal Bay', 'points': [LOT, [-8.01, 40.01], [-8.0199, 40.0199]]}]}
AREA_MAP = {'id': 'map-north-0000000000000000', 'name': '3 area North Cliffs', 'markers': [
    {'name': 'Storm Point - Big Block', 'kind': 'place', 'point': [-7.98, 40.0]},
    {'name': 'Gull Cove sector Red Slab', 'kind': 'place', 'point': [-8.02, 40.022]},
    {'name': 'Parking Lot', 'kind': 'parking', 'point': [-8.0002, 40.0001]}], 'lines': [
    {'name': 'Acesso Seal Bay', 'points': MAIN},  # the same trail as the bay's own map draws
    {'name': 'Acesso alternativo', 'points': [LOT, [-7.9801, 40.0001]]},
    {'name': 'Trilho Red Slab', 'points': [LOT, [-8.0201, 40.0219]]},
    {'name': 'Acesso Seal Bay 2', 'points': [LOT, [-8.0059, 40.0058]]},
    {'name': 'Acesso nowhere', 'points': [LOT, [-8.05, 39.95]]}]}


def page(number, title, map_id, earth=None):
    links = [{'kind': 'my_map', 'mapId': map_id, 'text': 'Location',
              'href': f'https://www.google.com/maps/d/edit?mid={map_id}'}]
    if earth:
        links.append({'kind': 'earth_view', 'point': earth, 'text': 'Explore', 'href': 'https://earth.google.com/web/@x'})
    return {'pageId': str(uuid.uuid5(uuid.NAMESPACE_URL, title)), 'number': number, 'title': title,
            'url': f'https://guide.example.org/{number}', 'links': links}


PAGES = [page(1, 'Seal Bay', BAY_MAP['id'], earth=[-8.006, 40.006]), page(2, 'Gull Cove', COVE_MAP['id'], earth=[-8.02, 40.02]),
         page(3, 'North Cliffs', AREA_MAP['id'])]


def plan(maps=(BAY_MAP, COVE_MAP, AREA_MAP), pages=PAGES, preferred=()):
    return access.plan(list(maps), pages, PLACES, preferred)


def trails(result, sector):
    return [a for a in result['approaches'] if a['sector'] == sector]


class MapsBelongToTheirPages(unittest.TestCase):
    def test_the_page_that_links_a_map_and_the_maps_title_say_which_place_it_is_of(self):
        places = access.Places({**PLACES, 'twin-area': {'kind': 'AREA', 'name': 'Twin Peaks', 'aliases': [], 'parent': 'coast'},
                                'twin': {'kind': 'SECTOR', 'name': 'Twin Peaks', 'aliases': [], 'parent': 'twin-area'}})
        self.assertEqual(access.attribute(places, 'sector Twin Peaks', ['Twin Peaks']), 'twin')
        self.assertEqual(access.attribute(places, '2 area Twin Peaks', ['Twin Peaks']), 'twin-area')
        self.assertIsNone(access.attribute(places, 'Twin Peaks', ['Twin Peaks']))  # two places share the name
        self.assertEqual(access.attribute(places, 'sector Foca', ['Baía da Foca']), 'bay')  # the page title's alias decides
        self.assertIsNone(access.attribute(places, 'sector Elsewhere', ['Nowhere Beach']))

    def test_a_map_no_captured_page_links_says_nothing(self):
        self.assertEqual(plan(pages=[PAGES[0]])['approaches'], plan(maps=[BAY_MAP], pages=[PAGES[0]])['approaches'])


class TrailsAndParkings(unittest.TestCase):
    def test_a_trail_on_a_sectors_map_runs_from_its_parking_and_the_parking_serves_the_sector(self):
        result = plan()
        main = next(t for t in trails(result, 'bay') if t['name'] == 'Acesso Seal Bay')
        self.assertEqual(main['points'][0], LOT)  # oriented from the parking, though drawn the other way
        self.assertEqual(main['parking']['point'], LOT)
        self.assertEqual(main['map'], BAY_MAP['id'])  # the sector's own drawing, not the area map's copy
        self.assertEqual(main['copies'], [(AREA_MAP['id'], 0)])
        self.assertEqual([p['parking']['name'] for p in result['parkings'] if p['sector'] == 'bay'], ['Parking Lot'])

    def test_a_branch_is_one_walk_from_the_parking(self):
        branch = next(t for t in trails(plan(), 'bay') if t['name'] == 'Acesso Grey Wall')
        self.assertEqual(branch['branchOf'], 0)
        self.assertEqual(branch['points'][:3], MAIN)
        self.assertEqual(branch['points'][-1], [-8.0065, 40.0068])
        self.assertTrue(branch['startsAtParking'])

    def test_a_sectors_own_map_draws_its_way_under_another_name(self):
        (cove,) = trails(plan(), 'cove')[:1]
        self.assertEqual((cove['name'], cove['basis'], cove['map']), ('Acesso Seal Bay', 'own_map', COVE_MAP['id']))

    def test_a_trail_named_for_a_rock_leads_to_its_sector(self):
        self.assertIn('Trilho Red Slab', [t['name'] for t in trails(plan(), 'cove')])

    def test_an_unnamed_trail_leads_where_its_end_reaches_a_marker(self):
        (point,) = trails(plan(), 'point')
        self.assertEqual((point['name'], point['basis']), ('Acesso alternativo', 'marker'))

    def test_a_trail_name_containing_a_places_name_names_it(self):
        self.assertIn('Acesso Seal Bay 2', [t['name'] for t in trails(plan(), 'bay')])
        places = access.Places({**PLACES, 'arco': {'kind': 'CLIFF', 'name': 'Arco', 'aliases': [], 'parent': 'cove'}})
        self.assertEqual(places.trail_sector('Acesso Arco Norte'), 'cove')
        self.assertIsNone(places.trail_sector('Acesso Marco Geodésico'))  # whole words only

    def test_what_is_not_a_trail_or_reaches_nothing_is_not_an_approach(self):
        result = plan()
        names = [t['name'] for t in result['approaches']]
        self.assertNotIn('Fronteira', names)
        self.assertNotIn('Acesso nowhere', names)
        self.assertEqual([(s['name'], s['reason']) for s in result['skipped']], [('Acesso nowhere', 'no_place_reached')])

    def test_one_parking_pinned_on_two_maps_is_one_parking(self):
        parkings = access.canonical_parkings([BAY_MAP, COVE_MAP, AREA_MAP])
        self.assertEqual([(p['name'], p['point'], len(p['pins'])) for p in parkings], [('Parking Lot', LOT, 3)])
        # The map the access reading believes gives the point, so both readings of the pin are one parking.
        parkings = access.canonical_parkings([BAY_MAP, COVE_MAP, AREA_MAP], preferred=[AREA_MAP['id']])
        self.assertEqual(parkings[0]['point'], [-8.0002, 40.0001])

    def test_the_plan_is_the_same_whatever_order_pages_arrive_in(self):
        self.assertEqual(plan(pages=list(reversed(PAGES))), plan())


class Facts(unittest.TestCase):
    def test_facts_are_rockexplorer_access_claims_that_cite_the_page_the_link_and_the_feature(self):
        wanted = access.wanted_facts(uuid.uuid4(), plan())
        served = [w for w in wanted if w[1] == 'served_by_parking' and w[0] == 'bay']
        ((_, _, identity, value, citation),) = served
        self.assertEqual(value['parking'], {'name': 'Parking Lot', 'point': LOT, 'where': access.WHERE})
        self.assertIn(BAY_MAP['id'], value['evidence'])
        self.assertIn('https://guide.example.org/1', value['evidence'])
        self.assertEqual(citation['pageId'], PAGES[0]['pageId'])
        self.assertEqual(citation['locator']['href'], PAGES[0]['links'][0]['href'])
        self.assertEqual(citation['locator']['feature']['kind'], 'parking')
        approaches = [w for w in wanted if w[1] == 'approach_route' and w[0] == 'bay']
        for _, _, _, value, citation in approaches:
            self.assertEqual(value['lineOrigin'], 'linked-map')
            self.assertIsNone(value['directions'])
            self.assertEqual(value['line']['coordinates'][0], LOT)
            self.assertEqual(citation['locator']['feature']['kind'], 'trail')
        self.assertEqual(len({w[2] for w in wanted}), len(wanted))  # every statement has its own identity

    def test_a_trail_the_access_reading_already_states_with_its_line_is_not_stated_twice(self):
        result = plan()
        drawn = {'bay-subject': [list(reversed(MAIN))]}
        wanted = access.wanted_facts(uuid.uuid4(), result, drawn, {'bay': 'bay-subject'})
        names = [w[3]['name'] for w in wanted if w[1] == 'approach_route' and w[0] == 'bay']
        self.assertNotIn('Acesso Seal Bay', names)
        self.assertIn('Acesso Grey Wall', names)

    def test_outline_access_follows_the_outline_from_earlier_readings(self):
        structure = {'nodes': {'s-bay': {'kind': 'SECTOR', 'parentSubjectId': 's-north'},
                               's-grey': {'kind': 'CLIFF', 'parentSubjectId': 's-bay'},
                               's-north': {'kind': 'AREA', 'parentSubjectId': None}},
                     'legacy': {'old-bay': 's-bay', 'old-grey': 's-grey', 'old-area': 's-north', 'rejected': None},
                     'legacyRocks': {'old-rock': 's-bay'}}
        self.assertEqual([access._outline_sector(structure, s) for s in ('s-bay', 's-grey', 'old-bay', 'old-grey', 'old-rock')],
                         ['s-bay'] * 5)
        self.assertEqual([access._outline_sector(structure, s) for s in ('old-area', 'rejected', 'unknown')], [None] * 3)



class UnvisitedVersions(unittest.TestCase):
    def test_closed_captures_no_interpretation_visits_still_have_their_map_links_read(self):
        from unittest.mock import Mock, patch
        from rockingest_engine import place_positions, source_map_links
        db = Mock()
        wanted = {'key': 'map-qr-v1:0:abc', 'input': {'stage': 'map_qr', 'chunk': 0, 'images': []}}
        with patch.object(source_map_links, 'unvisited', return_value=[{'version_id': 'feed'}]), \
             patch.object(source_map_links, 'due', return_value=[wanted]) as due, \
             patch.object(source_map_links, 'undispatched', return_value=['unit-new', 'unit-waiting']), \
             patch.object(place_positions, 'add_unit', return_value='unit-new') as add, \
             patch.object(place_positions, 'dispatch_calibration') as dispatch:
            place_positions.schedule_unread_map_links(db)
        due.assert_called_once_with(db, 'feed')
        add.assert_called_once_with(db, 'feed', 'map_calibration', wanted['key'], wanted['input'])
        self.assertEqual([call.args for call in dispatch.call_args_list], [(db, 'unit-new'), (db, 'unit-waiting')])


class QrLinks(unittest.TestCase):
    def test_a_map_a_page_prints_as_a_qr_code_belongs_to_it_like_a_linked_one(self):
        printed = dict(PAGES[1])
        printed['links'] = [{'kind': 'my_map', 'mapId': COVE_MAP['id'], 'href': 'https://www.google.com/maps/d/viewer?mid=' + COVE_MAP['id'],
                             'text': '', 'qr': {'payload': 'x', 'region': {'x': 0, 'y': 0, 'width': .1, 'height': .1}, 'image': 'img'}},
                            *[link for link in PAGES[1]['links'] if link['kind'] != 'my_map']]
        result = plan(pages=[PAGES[0], printed, PAGES[2]])
        (cove,) = [t for t in trails(result, 'cove') if t['map'] == COVE_MAP['id']]
        self.assertEqual(cove['link']['qr']['image'], 'img')


if __name__ == '__main__':
    unittest.main()
