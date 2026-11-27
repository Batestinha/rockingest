"""A sector with no parking of its own sees the parkings its guide's area states (São Pedro, Mexilhoeiro, 2026-11-20)."""
import inspect
import os
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4

from psycopg.types.json import Jsonb

from rockingest_engine import place_positions, sector_access as access

AREA_P = {'name': 'Baía do Mexilhoeiro', 'point': [-9.435589, 38.694108], 'where': '38°41\'38.8"N 9°26\'08.1"W', 'basis': 'printed',
          'subject': 'area', 'fact': 'fact-1', 'sharedFrom': 'area Baía do Mexilhoeiro', 'areaLevel': True}


def context(parkings, said=()):
    return {'sector': {'key': 'sector-key', 'subject': 'node', 'name': 'Preto e Branco'},
            'said': [{'ref': f'L{i}', 'field': 'access', 'subject': 'Preto e Branco', 'text': text, **extra}
                     for i, (text, extra) in enumerate(said, 1)],
            'parkings': {f'P{i}': p for i, p in enumerate(parkings, 1)}, 'trails': [], 'drawn': []}


EMPTY = {'parkings': [], 'approaches': [], 'tide': []}


class TheOnlyParkingOfTheArea(unittest.TestCase):
    def test_one_area_parking_and_no_own_words_of_parking_is_the_only_parking(self):
        ctx = context([AREA_P], said=[('Sit start with jug and exit with cracks.', {})])
        self.assertEqual(access.only_parking(ctx), ('P1', AREA_P))

    def test_one_place_printed_twice_or_beside_a_cafe_is_one_parking(self):
        near = {**AREA_P, 'name': 'Roulote Hot Dogs', 'point': [-9.435722, 38.694056]}
        self.assertEqual(access.only_parking(context([AREA_P, near]))[0], 'P1')

    def test_distinct_area_parkings_stay_held_unless_words_pick_one(self):
        # Vivendas guard: three coordinates that are not one place are never "the only parking".
        far = {**AREA_P, 'name': 'Parking 2', 'point': [-9.427861, 38.754778]}
        self.assertIsNone(access.only_parking(context([AREA_P, far])))

    def test_own_words_of_parking_or_another_positioned_parking_never_inherit(self):
        self.assertIsNone(access.only_parking(context([AREA_P], said=[('10 minutes from the parking P1.', {})])))
        self.assertIsNone(access.only_parking(context([AREA_P], said=[('Estacionar junto à igreja.', {})])))
        own = {'name': 'Sector lot', 'point': [-9.43, 38.69], 'basis': 'printed', 'subject': 's'}
        self.assertIsNone(access.only_parking(context([AREA_P, own])))
        region = {**AREA_P, 'areaLevel': False, 'sharedFrom': 'area Sintra'}
        self.assertIsNone(access.only_parking(context([region])), 'a region parking is matched by words only')
        # Words read for another place are not this sector's own: they do not stop the area's only parking.
        shared = context([AREA_P], said=[('Park at the lot.', {'shared': 'page of Porco Voador'})])
        self.assertEqual(access.only_parking(shared)[0], 'P1')

    def test_it_is_a_verified_claim_and_only_a_confirmed_one_is_written(self):
        ctx = context([AREA_P])
        found = access.claims(ctx, EMPTY)
        self.assertEqual([(c['id'], c['kind'], c['parking'], c['onlyParking']) for c in found], [('O0', 'only_parking', 'P1', True)])
        self.assertIn('Baía do Mexilhoeiro', found[0]['quote'])
        with patch('rockingest_engine.climbing_core.validate_claim'):
            self.assertEqual(access.wanted_facts(ctx, EMPTY, set()), [])
            wanted = access.wanted_facts(ctx, EMPTY, {'O0'})
        self.assertEqual([(f, i) for f, i, _v, _l in wanted], [('served_by_parking', 'sector-key|v2|Baía do Mexilhoeiro')])
        self.assertEqual(wanted[0][2]['parking']['point'], AREA_P['point'])
        self.assertEqual(wanted[0][3], {'fact': 'fact-1', 'inheritedFrom': 'area Baía do Mexilhoeiro'}, 'cited as the area statement')
        with_words = {'parkings': [{'quote': 'Park by the church.', 'name': 'church', 'parking': None}], 'approaches': [], 'tide': []}
        own = context([AREA_P], said=[('Park by the church.', {})])
        self.assertFalse([c for c in access.claims(own, with_words) if c['kind'] == 'only_parking'])

    def test_a_sector_with_no_lines_of_its_own_inherits_its_sibling_page_s_single_pin(self):
        # Praia da Ursa Norte (Cabo da Roca): every line is read for the page of Praia da Ursa, which pins one parking.
        pin = {'name': 'Parking Farol Cabo Roca', 'point': [-9.4987, 38.7804], 'basis': 'map_pin', 'sharedFrom': 'page of Praia da Ursa'}
        page = context([pin], said=[('Partindo de Cascais ou Sintra, estacionar perto do posto de turismo junto ao farol.',
                                     {'shared': 'page of Praia da Ursa'})])
        self.assertEqual(access.only_parking(page), ('P1', pin))
        reading = {'parkings': [{'quote': 'estacionar perto do posto de turismo junto ao farol', 'name': 'farol', 'parking': 'P1'}],
                   'approaches': [], 'tide': []}
        self.assertTrue(access.inheriting(page, reading), 'its only parking words are the page\'s')
        self.assertIn('O0', [c['id'] for c in access.claims(page, reading)])
        own = context([pin], said=[('Ursa Norte: subir pela falésia.', {})])
        self.assertIsNone(access.only_parking(own), 'an access line of its own: matched by words only')
        placed = context([pin], said=[('x', {'shared': 'page of Praia da Ursa'}), ('along the northern part of the beach', {'whereabouts': True})])
        self.assertEqual(access.only_parking(placed)[0], 'P1', 'where the guide places it is not an access line')
        parked = context([pin], said=[('x', {'shared': 'page of Praia da Ursa'}), ('beside the car park', {'whereabouts': True})])
        self.assertIsNone(access.only_parking(parked), 'unless it speaks of parking')
        lookup = context([pin, {'name': 'Forte do Guincho', 'point': [-9.47, 38.73], 'basis': 'geocoded_landmark'}],
                         said=[('x', {'shared': 'page of Praia da Ursa'})])
        self.assertEqual(access.only_parking(lookup)[0], 'P1', 'a looked-up landmark is not a parking the guide states')
        two = context([pin, {**pin, 'name': 'Other lot', 'point': [-9.49, 38.79]}], said=[('x', {'shared': 'page of Praia da Ursa'})])
        self.assertIsNone(access.only_parking(two), 'the page pins two places')
        printed = context([{**pin, 'basis': 'printed'}], said=[('x', {'shared': 'page of Praia da Ursa'})])
        self.assertIsNone(access.only_parking(printed), 'a pin, not a printed parking of the sibling')

    def test_a_confirmed_sibling_pin_is_written_citing_that_pin_never_a_keyerror(self):
        # Cabo da Roca, 2026-11-21: Praia Adraga's only parking is the pin Praia do Cavalo's page maps. A map pin has no
        # fact id in the context, and parking['fact'] rolled back the whole positions pass every round once O0 was confirmed.
        pin = {'name': 'Parking Praia Cavalo', 'point': [-9.4803, 38.8167], 'basis': 'map_pin', 'sharedFrom': 'page of Praia do Cavalo'}
        page = context([pin], said=[('Estacionar no parque da Praia do Cavalo.', {'shared': 'page of Praia do Cavalo'})])
        self.assertIn('O0', [c['id'] for c in access.claims(page, EMPTY)])
        with patch('rockingest_engine.climbing_core.validate_claim'):
            self.assertEqual(access.wanted_facts(page, EMPTY, set()), [])
            ((field, identity, value, line),) = access.wanted_facts(page, EMPTY, {'O0'})
        self.assertEqual((field, identity), ('served_by_parking', 'sector-key|v2|Parking Praia Cavalo'))
        self.assertEqual(value['parking']['point'], pin['point'])
        self.assertEqual(line, {'fact': None, 'inheritedFrom': 'page of Praia do Cavalo',
                                'pin': {'name': 'Parking Praia Cavalo', 'point': pin['point']}}, 'apply cites the map fact of that pin')

    def test_an_uncited_fact_is_skipped_and_said_once_while_the_rest_of_the_pass_is_written(self):
        source = inspect.getsource(access.apply)
        self.assertIn('cited = cited_fact(db, version, line, structure)', source)
        self.assertIn('uncited.append(identity)', source)
        self.assertLess(source.index('uncited.append(identity)'), source.index('continue', source.index('uncited.append(identity)')))
        self.assertIn("'access.sector_citation_missing'", source)
        self.assertNotIn("(line['fact'],)", source, 'the citation is looked up through cited_fact only')

    def test_the_verifier_is_told_what_the_flag_means(self):
        self.assertIn('"onlyParking"', access.VERIFY_PROMPT)
        self.assertIn("'onlyParking': True", inspect.getsource(access.perform_verify))


class ListedOnlyWhereTheyCanSettleSomething(unittest.TestCase):
    def test_own_words_of_parking_or_one_area_place_list_them_and_nothing_else_does(self):
        p1, p2 = {**AREA_P, 'name': 'Place P1'}, {**AREA_P, 'name': 'Place P2', 'point': [-9.3864, 38.785852]}
        words = [{'text': '10 minutes from the parking P1.', 'field': 'access'}]
        self.assertEqual(access.worth_listing(words, [p1, p2]), [p1, p2], 'the words may name one')
        self.assertEqual(access.worth_listing([], [AREA_P]), [AREA_P], 'the area\'s only parking')
        self.assertEqual(access.worth_listing([{'text': 'Sit start.', 'field': 'description'}], [p1, p2]), [],
                         'two places and no words: a re-read would settle nothing')
        self.assertEqual(access.worth_listing(words, []), [])


class WiredWhereTheSectorHasNoParking(unittest.TestCase):
    def test_area_parkings_are_listed_only_without_a_positioned_parking_of_its_own(self):
        source = inspect.getsource(access.sector_context)
        self.assertIn("if not any(parking.get('point') for parking in parkings):", source)
        self.assertIn('parkings += worth_listing(said, area_parkings(', source)
        self.assertLess(source.index('area_parkings('), source.index('for landmark in landmarks('))

    def test_a_sector_the_claim_now_applies_to_is_read_again_once(self):
        source = inspect.getsource(access.sector_context)
        self.assertIn("**({'onlyParking': only[0]} if only else {})", source, 'in the context, so in the reading key')

    def test_a_version_whose_wake_reached_the_bound_is_read_again_next_round(self):
        self.assertIn('wake_more.add(str(version', inspect.getsource(access.apply))
        self.assertIn('if key in wake_more:', inspect.getsource(place_positions.schedule))


@unittest.skipUnless(os.environ.get('ENGINE_DATABASE_URL'), 'isolated PostgreSQL required')
class WhatTheAreaStates(unittest.TestCase):
    def setUp(self):
        import psycopg
        from psycopg.rows import dict_row
        url = urlsplit(os.environ['ENGINE_DATABASE_URL'])
        self.assertIn(url.hostname, ('localhost', '127.0.0.1', 'database-test'))
        self.assertEqual(url.path, '/rockingest_test')
        self.db = psycopg.connect(os.environ['ENGINE_DATABASE_URL'], row_factory=dict_row)
        self.addCleanup(self.db.close)
        self.db.execute('''CREATE TEMP TABLE facts(id uuid,version_id uuid,subject_key text,subject_name text,field text,value jsonb,
              ready boolean DEFAULT true,uncertain boolean DEFAULT false,superseded boolean DEFAULT false,removed boolean DEFAULT false);
            CREATE TEMP TABLE source_entity_bindings(entity_key text,source_subject_id uuid);
            CREATE TEMP TABLE entities(key text,version_id uuid,parent_key text);''')
        self.version = {'id': str(uuid4())}
        self.area, self.legacy_area, self.sector, self.region = (str(uuid4()) for _ in range(4))
        self.structure = {'nodes': {self.region: {'kind': 'REGION', 'name': 'Sintra', 'parentSubjectId': None},
                                    self.area: {'kind': 'AREA', 'name': 'São Pedro', 'parentSubjectId': self.region},
                                    self.sector: {'kind': 'SECTOR', 'name': 'Blackwoods', 'parentSubjectId': self.area}},
                          'legacy': {self.legacy_area: self.area}, 'legacyRocks': {}}
        for subject in (self.area, self.legacy_area, self.sector, self.region):
            self.bind(subject, None)

    def bind(self, subject, parent):
        self.db.execute('INSERT INTO source_entity_bindings VALUES(%s,%s)', ('key-' + subject, subject))
        self.db.execute('INSERT INTO entities VALUES(%s,%s,%s)', ('key-' + subject, self.version['id'], 'key-' + parent if parent else None))

    def parking(self, subject, name, point=(-9.380480, 38.790939), **flags):
        value = {'role': 'parking', 'raw': {'coordinateText': f'{point[1]}, {point[0]}'} if point else {'relativeLocation': 'Rua da Santa Eufémia'},
                 'normalized': {'geometry': {'type': 'Point', 'coordinates': list(point)} if point else None}}
        self.db.execute('''INSERT INTO facts(id,version_id,subject_key,subject_name,field,value,uncertain) VALUES(%s,%s,%s,%s,'spatial_observation',%s,%s)''',
                        (str(uuid4()), self.version['id'], 'key-' + subject, name, Jsonb(value), flags.get('uncertain', False)))

    def test_the_area_and_its_places_but_never_a_sector_s_or_a_doubtful_one(self):
        p1 = str(uuid4()); self.bind(p1, self.legacy_area)  # a place under the reading the outline adopted as the area
        p2 = str(uuid4()); self.bind(p2, self.legacy_area)
        mine = str(uuid4()); self.bind(mine, self.sector)
        self.parking(p1, 'Place P1')
        self.parking(p1, 'Place P1')  # printed twice: one parking
        self.parking(p2, 'Place P2', point=(-9.3864, 38.785852))
        self.parking(p2, 'Place P2', point=None)  # an address without a point is not listed
        self.parking(mine, 'Sector lot', point=(-9.39, 38.79))
        self.parking(self.legacy_area, 'Bairro', point=(-9.3, 38.7), uncertain=True)
        self.parking(self.region, 'Sintra station', point=(-9.38, 38.80))
        found = access.area_parkings(self.db, self.version, self.structure, self.sector)
        self.assertEqual(sorted((p['name'], p['sharedFrom'], p['areaLevel']) for p in found),
                         [('Place P1', 'area São Pedro', True), ('Place P2', 'area São Pedro', True), ('Sintra station', 'area Sintra', False)])
        self.assertTrue(all(p['basis'] == 'printed' and p['fact'] for p in found))

    def test_a_sector_outside_any_area_lists_none(self):
        lone = {'nodes': {self.sector: {'kind': 'SECTOR', 'name': 'Lone', 'parentSubjectId': None}}, 'legacy': {}}
        self.assertEqual(access.area_parkings(self.db, self.version, lone, self.sector), [])

    def test_only_current_approved_directions_of_the_pin_or_its_parent_on_its_page_are_shown(self):
        db, version = self.db, self.version['id']
        db.execute('''ALTER TABLE facts ADD COLUMN page_id uuid, ADD COLUMN citation jsonb,
            ADD COLUMN delivery_revision_id uuid, ADD COLUMN verification_note text''')
        for table in ('pages', 'source_fact_revisions', 'decisions', 'decision_requests'):
            db.execute(f'CREATE TEMP TABLE {table} AS SELECT * FROM public.{table} WITH NO DATA')
        page, other_page, place, request = (str(uuid4()) for _ in range(4))
        self.bind(place, self.area)
        db.execute('INSERT INTO pages(id,version_id,number) VALUES(%s,%s,5),(%s,%s,6)', (page, version, other_page, version))
        db.execute("INSERT INTO decision_requests(id,state,input) VALUES(%s,'committed','{}')", (request,))
        self.parking(place, 'Place P')
        pin = str(db.execute("SELECT id FROM facts WHERE field='spatial_observation'").fetchone()['id'])
        listed = {'P1': {'fact': pin, 'basis': 'printed', 'point': [1, 2]}}

        def approve(fact, on_page):
            revision = str(uuid4())
            db.execute('INSERT INTO source_fact_revisions(id,fact_id,observation_id,revision,sha256) VALUES(%s,%s,%s,1,%s)',
                       (revision, fact, str(uuid4()), revision))
            db.execute('UPDATE facts SET delivery_revision_id=%s,page_id=%s,citation=%s WHERE id=%s',
                       (revision, on_page, Jsonb({'pageId': on_page}), fact))
            db.execute("""INSERT INTO decisions(id,request_id,fact_id,fact_sha256,decision,created_at)
                VALUES(%s,%s,%s,%s,'approved',now())""", (str(uuid4()), request, fact, revision))

        def direction(subject, on_page, words):
            fact = str(uuid4())
            db.execute("""INSERT INTO facts(id,version_id,subject_key,subject_name,field,value)
                VALUES(%s,%s,%s,'Peninha','access',%s)""", (fact, version, 'key-' + subject, Jsonb(words)))
            approve(fact, on_page)
            return fact

        approve(pin, page)
        words = 'Park in the Sanctuary parking.'
        wanted = direction(self.area, page, words)
        direction(self.area, other_page, 'Park beside the old bridge.')
        direction(self.sector, page, 'Park beside the beach.')
        direction(self.area, page, 'Follow the river.')
        removed = direction(place, page, 'Park beside the chapel.')
        db.execute('UPDATE facts SET removed=true WHERE id=%s', (removed,))
        rows = access.parking_page_directions(db, version, listed)
        self.assertEqual([(r['fact'], r['text'], r['page'], r['parkingsOnPage']) for r in rows], [(wanted, words, 5, ['P1'])])
        self.assertEqual(access.parking_page_directions(db, str(uuid4()), listed), [])
        db.execute("UPDATE decisions SET decision='rejected' WHERE fact_id=%s", (wanted,))
        self.assertEqual(access.parking_page_directions(db, version, listed), [])


@unittest.skipUnless(os.environ.get('ENGINE_DATABASE_URL'), 'isolated PostgreSQL required')
class TheCitationOfAnInheritedPin(unittest.TestCase):
    """cited_fact: a map pin's citation is its sibling's own map fact, by name and point (Cabo da Roca, 2026-11-21)."""
    POINT = [-9.4987, 38.7804]

    def setUp(self):
        import psycopg
        from psycopg.rows import dict_row
        from rockingest_engine import map_access
        url = urlsplit(os.environ['ENGINE_DATABASE_URL'])
        self.assertIn(url.hostname, ('localhost', '127.0.0.1', 'database-test'))
        self.assertEqual(url.path, '/rockingest_test')
        self.db = psycopg.connect(os.environ['ENGINE_DATABASE_URL'], row_factory=dict_row)
        self.addCleanup(self.db.close)
        self.db.execute('''CREATE TEMP TABLE facts(id uuid,version_id uuid,subject_key text,field text,value jsonb,citation jsonb,
              evidence_sha256 text,page_id uuid,recipe text,superseded boolean DEFAULT false,removed boolean DEFAULT false);
            CREATE TEMP TABLE guide_outline_nodes(entity_key text,version_id uuid,subject_id uuid);''')
        self.version = {'id': str(uuid4())}
        self.sibling, self.other = str(uuid4()), str(uuid4())
        self.structure = {'nodes': {self.sibling: {'kind': 'SECTOR', 'name': 'Praia da Ursa'},
                                    self.other: {'kind': 'SECTOR', 'name': 'Cabo da Roca'}}}
        self.recipe = map_access.RECIPE
        for subject in (self.sibling, self.other):
            self.db.execute('INSERT INTO guide_outline_nodes VALUES(%s,%s,%s)', ('key-' + subject, self.version['id'], subject))

    def pin_fact(self, subject, fact_id, page, *, point=POINT, **flags):
        self.db.execute('''INSERT INTO facts(id,version_id,subject_key,field,value,citation,evidence_sha256,page_id,recipe,superseded)
            VALUES(%s,%s,%s,'served_by_parking',%s,%s,%s,%s,%s,%s)''',
            (fact_id, self.version['id'], 'key-' + subject, Jsonb({'parking': {'name': 'Parking Farol Cabo Roca', 'point': point}}),
             Jsonb({'page': page}), 'e' + page, page, self.recipe, flags.get('superseded', False)))

    def line(self, **pin):
        return {'fact': None, 'inheritedFrom': 'page of Praia da Ursa',
                'pin': {'name': 'Parking Farol Cabo Roca', 'point': self.POINT, **pin}}

    def test_the_sibling_s_own_map_fact_not_another_page_pinning_the_same_lot(self):
        self.pin_fact(self.other, '00000000-0000-4000-8000-000000000001', str(uuid4()))  # the lighthouse lot on another page
        page = str(uuid4())
        self.pin_fact(self.sibling, 'ffffffff-0000-4000-8000-000000000001', page)
        cited = access.cited_fact(self.db, self.version, self.line(), self.structure)
        self.assertEqual((str(cited['page_id']), cited['citation'], cited['evidence_sha256']), (page, {'page': page}, 'e' + page))

    def test_a_pin_whose_map_fact_is_gone_or_moved_cites_nothing(self):
        self.pin_fact(self.sibling, str(uuid4()), str(uuid4()), superseded=True)
        self.pin_fact(self.sibling, str(uuid4()), str(uuid4()), point=[-9.49, 38.79])
        self.assertIsNone(access.cited_fact(self.db, self.version, self.line(), self.structure))
        self.assertIsNone(access.cited_fact(self.db, self.version, {**self.line(), 'inheritedFrom': 'page of Renamed'}, self.structure))
        self.assertIsNone(access.cited_fact(self.db, self.version, {'fact': None, 'inheritedFrom': 'area X'}, self.structure))

    def test_a_line_with_its_own_fact_is_cited_by_that_fact(self):
        own = str(uuid4()); page = str(uuid4())
        self.pin_fact(self.other, own, page)
        cited = access.cited_fact(self.db, self.version, {'fact': own, 'inheritedFrom': 'area São Pedro'}, self.structure)
        self.assertEqual(str(cited['page_id']), page)


if __name__ == '__main__':
    unittest.main()
