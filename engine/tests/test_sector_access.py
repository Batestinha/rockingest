"""A sector's access is read from its own evidence, and every claim must quote it."""
import unittest

from rockingest_engine import sector_access as access

OWN = ('Estacionar no parque junto ao forte. Seguir o trilho para norte durante 10 minutos até à praia; '
       'o sector fica à esquerda.')
OTHER = 'Partindo do retiro de surf, descer pela estrada de terra até à baía.'


class QuotesMustBeThisSectorsWords(unittest.TestCase):
    def test_the_guide_s_own_words_whatever_their_spelling(self):
        self.assertTrue(access.quoted('Seguir o trilho para norte durante 10 minutos', [OWN]))
        self.assertTrue(access.quoted('SEGUIR o  trilho para NORTE durante 10 minutos', [OWN]))
        self.assertTrue(access.quoted('ate a praia; o sector fica a esquerda', [OWN]), 'accents and case never decide')
        self.assertTrue(access.quoted('Estacionar no parque junto ao forte ... o sector fica à esquerda', [OWN]))

    def test_another_sector_s_words_are_refused(self):
        self.assertFalse(access.quoted('Partindo do retiro de surf, descer pela estrada de terra', [OWN]))
        self.assertTrue(access.quoted('Partindo do retiro de surf, descer pela estrada de terra', [OTHER]))

    def test_an_elided_quote_keeps_its_order_and_proves_something(self):
        self.assertFalse(access.quoted('o sector fica à esquerda ... Estacionar no parque', [OWN]), 'parts out of order')
        self.assertFalse(access.quoted('para norte', [OWN]), 'too short to say where it came from')
        self.assertFalse(access.quoted('Estacionar no parque ... à ... esquerda', [OWN]), 'a fragment proves nothing')
        self.assertFalse(access.quoted('', [OWN]))
        self.assertFalse(access.quoted(None, [OWN]))

    def test_a_reading_keeps_only_claims_quoted_from_this_sector(self):
        reading = {'approaches': [{'sector': 'S1', 'quote': 'Seguir o trilho para norte durante 10 minutos'},
                                  {'sector': 'S1', 'quote': 'descer pela estrada de terra até à baía'}],
                   'parkings': [{'parking': 'P1', 'evidence': 'Estacionar no parque junto ao forte'}]}
        kept, refused = access.checked(reading, [OWN])
        self.assertEqual(len(kept['approaches']), 1)
        self.assertEqual(len(kept['parkings']), 1)
        self.assertEqual([r['reason'] for r in refused], [access.REFUSED_QUOTE])
        self.assertIn('estrada de terra', refused[0]['claim']['quote'])

    def test_a_sector_is_read_again_exactly_when_its_own_evidence_changes(self):
        one = access.sector_key('sector-1', {'said': [OWN], 'maps': []})
        self.assertEqual(one, access.sector_key('sector-1', {'maps': [], 'said': [OWN]}))
        self.assertNotEqual(one, access.sector_key('sector-1', {'said': [OWN], 'maps': ['a new trail']}))
        self.assertNotEqual(one, access.sector_key('sector-2', {'said': [OWN], 'maps': []}))


CONTEXT = {'sector': {'key': 'sector-key', 'subject': 'sector-subject', 'name': 'A Sector'},
           'said': [{'ref': 'L1', 'subject': 'A Sector', 'field': 'access', 'fact': 'fact-1', 'page': 'page-1', 'text': OWN},
                    {'ref': 'L2', 'subject': 'A Sector', 'field': 'description', 'fact': 'fact-2', 'page': 'page-1',
                     'text': 'Na maré alta o acesso à praia fica cortado.'}],
           'parkings': {'P1': {'name': 'Forte Parking', 'point': [-9.1, 38.7], 'where': 'on the map the guide links to', 'basis': 'map_pin'},
                        'P2': {'name': 'Parque da Praia', 'point': [-9.2, 38.8], 'where': 'junto à praia', 'basis': 'printed'}},
           'trails': [], 'drawn': []}


class WordsAloneDoNotSettleAParking(unittest.TestCase):
    def reading(self, parking='P2'):
        return {'approaches': [{'parking': parking, 'quote': 'Seguir o trilho para norte durante 10 minutos',
                                'minutes': 10, 'metres': None, 'steepness': None, 'safety': None}],
                'parkings': [{'parking': parking, 'name': 'parque junto ao forte', 'quote': 'Estacionar no parque junto ao forte'}],
                'tide': [{'quote': 'Na maré alta o acesso à praia fica cortado'}]}

    def test_a_parking_named_in_the_quote_needs_no_check_and_one_matched_by_meaning_does(self):
        owed = access.claims(CONTEXT, self.reading('P2'))
        self.assertEqual([c['kind'] for c in owed], ['approach_parking', 'parking_match'], 'the words do not name "Parque da Praia"')
        named = {**CONTEXT, 'parkings': {'P1': {**CONTEXT['parkings']['P1'], 'name': 'parque junto ao forte'}}}
        self.assertEqual([c['kind'] for c in access.claims(named, self.reading('P1'))], ['approach_parking'],
                         'the parking is named in its own quote, but not in the walk')

    def test_only_confirmed_links_are_published_and_the_walk_keeps_its_words(self):
        unconfirmed = access.wanted_facts(CONTEXT, self.reading('P2'), confirmed=set())
        fields = [field for field, *_ in unconfirmed]
        self.assertEqual(fields, ['approach_route', 'characteristic'], 'an unconfirmed parking is not stated')
        walk = unconfirmed[0][2]
        self.assertIsNone(walk['parking'])
        self.assertEqual(walk['directions'], 'Seguir o trilho para norte durante 10 minutos')
        self.assertEqual(unconfirmed[0][3]['fact'], 'fact-1', 'cited from the line that holds the words')
        confirmed = access.wanted_facts(CONTEXT, self.reading('P2'), confirmed={'A0', 'K0'})
        self.assertEqual([field for field, *_ in confirmed], ['served_by_parking', 'approach_route', 'characteristic'])
        self.assertEqual(confirmed[1][2]['parking']['name'], 'Parque da Praia')
        self.assertEqual(confirmed[2][2]['key'], 'TIDE_DEPENDENT')

    def test_a_worded_parking_with_no_listed_place_is_never_placed(self):
        reading = {'approaches': [], 'tide': [],
                   'parkings': [{'parking': None, 'name': 'parque junto ao forte', 'quote': 'Estacionar no parque junto ao forte'}]}
        self.assertEqual(access.wanted_facts(CONTEXT, reading, confirmed=set()), [])


class TheGuidesOwnMapAndItsWordsAgree(unittest.TestCase):
    """map_access states what the guide's own maps draw; the words never restate or silently override it."""
    def reading(self, parking, quote='Seguir o trilho para norte durante 10 minutos'):
        return {'approaches': [{'parking': parking, 'quote': quote, 'minutes': None, 'metres': None, 'steepness': None, 'safety': None}],
                'parkings': [{'parking': parking, 'name': 'Forte Parking', 'quote': 'Estacionar no parque junto ao forte'}] if parking else [],
                'tide': []}

    def drawn(self, parking='Forte Parking'):
        return {**CONTEXT, 'drawn': [{'name': 'Acesso Praia', 'parking': parking}], 'trails': ['Acesso Praia']}

    def test_a_parking_the_map_states_is_one_parking(self):
        facts = access.wanted_facts(CONTEXT, self.reading('P1'), confirmed={'A0', 'K0'})
        self.assertNotIn('served_by_parking', [f for f, *_ in facts], 'the map pin is stated by map_access')
        same_point = {**CONTEXT, 'parkings': {**CONTEXT['parkings'], 'P2': {**CONTEXT['parkings']['P2'], 'point': [-9.1, 38.7]}}}
        self.assertTrue(access.mapped(same_point, same_point['parkings']['P2']), 'the same point is the same parking')
        self.assertFalse(access.mapped(CONTEXT, CONTEXT['parkings']['P2']), 'another place is another parking: both stand')

    def test_a_walk_the_map_draws_is_the_trail_and_a_contradiction_is_held(self):
        held = []
        self.assertEqual(access.wanted_facts(self.drawn(), self.reading('P1'), confirmed={'A0', 'K0'}, held=held), [])
        self.assertEqual(held, [], 'the walk from the drawn trail\'s parking is that trail')
        self.assertEqual(access.wanted_facts(self.drawn(), self.reading(None), confirmed=set(), held=held), [],
                         'words with no start beside a drawn trail are that walk, not a second one')
        conflict = self.reading('P2', quote='Pelo Acesso Praia, seguir o trilho para norte')
        own = {**self.drawn(), 'said': [CONTEXT['said'][0], {**CONTEXT['said'][0], 'ref': 'L3', 'fact': 'fact-3',
                                         'text': 'Pelo Acesso Praia, seguir o trilho para norte durante 10 minutos.'}]}
        self.assertEqual([f for f, *_ in access.wanted_facts(own, conflict, confirmed={'A0', 'K0'}, held=held)], ['served_by_parking'])
        self.assertEqual([h['kind'] for h in held], ['contradicts_map'], 'a different parking for the drawn trail is held, never picked')


class ALookedUpLandmarkIsAlwaysVerified(unittest.TestCase):
    def test_a_geocoded_parking_is_never_settled_by_words(self):
        context = {**CONTEXT, 'parkings': {'P3': {'name': 'parque junto ao forte', 'point': [-9.3, 38.9], 'basis': 'geocoded_landmark',
                                                  'where': 'looked up as Forte, Portugal near this sector'}}}
        reading = {'approaches': [], 'tide': [],
                   'parkings': [{'parking': 'P3', 'name': 'parque junto ao forte', 'quote': 'Estacionar no parque junto ao forte'}]}
        self.assertEqual([c['kind'] for c in access.claims(context, reading)], ['parking_match'],
                         'even with its name in the quote, a looked-up place must be verified')
        self.assertEqual(access.wanted_facts(context, reading, confirmed=set()), [])
        (fact,) = access.wanted_facts(context, reading, confirmed={'K0'})
        self.assertEqual(fact[2]['parking']['point'], [-9.3, 38.9])


class OnlyAPreciseLookupIsAParking(unittest.TestCase):
    def test_a_village_is_no_parking_and_a_named_car_park_is(self):
        village = {'lat': '38.7700', 'lon': '-9.4860', 'boundingbox': ['38.7620', '38.7780', '-9.4960', '-9.4760'],
                   'display_name': 'Espinhaço, Colares, Sintra, Lisboa, Portugal'}
        car_park = {'lat': '38.7810', 'lon': '-9.4980', 'boundingbox': ['38.7806', '38.7814', '-9.4985', '-9.4975'],
                    'display_name': 'Parque de estacionamento, Rua do Farol, Colares'}
        self.assertGreater(access.extent_metres(village), 1000)
        self.assertLess(access.extent_metres(car_park), 100)
        self.assertFalse(access.placeable({'status': 'found', 'point': [-9.486, 38.77], 'horizontalUncertaintyMetres': access.extent_metres(village)}))
        self.assertTrue(access.placeable({'status': 'found', 'point': [-9.498, 38.781], 'horizontalUncertaintyMetres': access.extent_metres(car_park)}))
        self.assertFalse(access.placeable({'status': 'found', 'point': [-9.498, 38.781], 'horizontalUncertaintyMetres': None}),
                         'no extent, no placed parking')

    def test_a_lookup_records_the_extent_of_the_place_it_found(self):
        from unittest.mock import patch
        village = [{'lat': '38.7700', 'lon': '-9.4860', 'place_rank': 19, 'boundingbox': ['38.7620', '38.7780', '-9.4960', '-9.4760'],
                    'display_name': 'Espinhaço, Colares'}]
        with patch('rockingest_engine.sketch_inference.search', return_value=village):
            result = access.perform_geocode({'input': {'around': [-9.49, 38.78], 'queries': ['Espinhaço']}})
        (item,) = result['landmarks']
        self.assertGreater(item['horizontalUncertaintyMetres'], 1000)
        self.assertFalse(access.placeable(item))


class ArribasDireitasHasOneEspinhacoParking(unittest.TestCase):
    """Cabo, 2026-11-19: Arribas Direitas carried the map's "Parking Espinhaço", the words' "estacionamento de
    Espinhaço", a bare "Parking", and two text-only approaches beside the map's trail."""
    LINE = 'Estacionar no estacionamento de Espinhaço e seguir o trilho para sul até às arribas.'

    def context(self):
        return {'sector': {'key': 'arribas', 'subject': 'arribas-subject', 'name': 'Arribas Direitas'},
                'said': [{'ref': 'L1', 'subject': 'Arribas Direitas', 'field': 'access', 'fact': 'f1', 'page': 'p1', 'text': self.LINE}],
                'parkings': {'P1': {'name': 'Parking Espinhaço', 'point': [-9.4870, 38.7710], 'basis': 'map_pin', 'where': 'on the map'},
                             'P2': {'name': 'estacionamento de Espinhaço', 'point': [-9.4600, 38.7900], 'basis': 'printed', 'where': 'Espinhaço'},
                             'P3': {'name': 'Parking', 'point': None, 'basis': 'printed', 'where': None}},
                'drawn': [{'name': 'Acesso Arribas Direitas', 'parking': 'Parking Espinhaço'}], 'trails': ['Acesso Arribas Direitas']}

    def test_one_parking_and_the_trail_is_the_walk(self):
        self.assertTrue(access.same_parking({'name': 'estacionamento de Espinhaço'}, {'name': 'Parking Espinhaço'}))
        self.assertFalse(access.same_parking({'name': 'Parking'}, {'name': 'Parking Espinhaço'}), 'a bare word names no place')
        reading = {'parkings': [{'parking': 'P2', 'name': 'estacionamento de Espinhaço', 'quote': 'Estacionar no estacionamento de Espinhaço'},
                                {'parking': 'P3', 'name': 'Parking', 'quote': 'Estacionar no estacionamento'}],
                   'approaches': [{'parking': 'P2', 'quote': 'Estacionar no estacionamento de Espinhaço e seguir o trilho para sul',
                                   'minutes': None, 'metres': None, 'steepness': None, 'safety': None},
                                  {'parking': None, 'quote': 'seguir o trilho para sul até às arribas',
                                   'minutes': None, 'metres': None, 'steepness': None, 'safety': None}],
                   'tide': []}
        held = []
        facts = access.wanted_facts(self.context(), reading, confirmed={'A0', 'K0', 'K1'}, held=held)
        self.assertEqual(facts, [], 'the map states the one Espinhaço parking and draws the walk: nothing is stated twice')
        self.assertEqual(held, [])


class TheWholeGuideReadingIsRetiredWhereverTheOutlinePutIt(unittest.TestCase):
    def test_the_sector_its_adopted_readings_and_its_rocks(self):
        structure = {'nodes': {'S': {'kind': 'SECTOR', 'parentSubjectId': None}, 'R': {'kind': 'BOULDER', 'parentSubjectId': 'S'},
                               'T': {'kind': 'SECTOR', 'parentSubjectId': None}},
                     'legacy': {'a50b1fae': 'S', 'old-rock-sector': 'R', 'elsewhere': 'T', 'rejected': None},
                     'legacyRocks': {'bloco-superior': 'S'}}
        self.assertEqual(access.adopted_subjects(structure, 'S'), {'S', 'R', 'a50b1fae', 'old-rock-sector', 'bloco-superior'})


if __name__ == '__main__':
    unittest.main()
