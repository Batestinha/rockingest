"""A sector's access is read from its own evidence, and every claim must quote it."""
import json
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


ADRAGA_PARKING = ('Seguir de carro até à Praia da Adraga (perto de Almoçageme) e estacionar no parque de estacionamento grande '
                  'junto ao restaurante da praia.')
ADRAGA_TIDE_WALK = 'Na maré baixa, atravessar pelo areal da Praia da Adraga até à Praia do Cavalo.'
ABANO_WAY = ('Drive and park at Forte do Guincho and follow the obvious trail heading north. Alternatively, you can park at '
             'Biscaia and access the cliffs from that side.')


def shared(ref, text, read_for, fact):
    return {'ref': ref, 'subject': read_for.split(' of ')[-1], 'field': 'access', 'fact': fact, 'page': 'page-' + fact,
            'text': text, 'shared': read_for}


def walk(quote, parking):
    return {'parking': parking, 'quote': quote, 'minutes': None, 'metres': None, 'steepness': None, 'safety': None}


class ASubSectorIsReadFromItsSiblingsPage(unittest.TestCase):
    """Cabo, 2026-11-19: Praia Adraga's boulders are listed in Praia do Cavalo's route table and Boulder do Abano's in
    Cinzentos's (sector Guincho). Their own readings said nothing about reaching them, so they were never read and
    their climbs waited for good. Words read for the sibling apply only once verified for THIS sector."""
    def adraga(self):
        return {'sector': {'key': 'adraga', 'subject': 'adraga-subject', 'name': 'Praia Adraga'},
                'said': [shared('L1', ADRAGA_PARKING, 'page of Praia do Cavalo', 'cavalo-parking'),
                         shared('L2', ADRAGA_TIDE_WALK, 'page of Praia do Cavalo', 'cavalo-access')],
                'parkings': {'P1': {'name': 'Parking Praia Cavalo', 'point': [-9.4846197, 38.8015367], 'basis': 'map_pin',
                                    'where': 'on the map the guide links to', 'sharedFrom': 'area Praia da Adraga'}},
                'trails': [], 'drawn': []}

    def abano(self):
        return {'sector': {'key': 'abano', 'subject': 'abano-subject', 'name': 'Boulder do Abano'},
                'said': [shared('L1', ABANO_WAY, 'page of Guincho', 'cinzentos-access')],
                'parkings': {'P1': {'name': 'Forte do Guincho', 'point': [-9.4725, 38.7303], 'basis': 'geocoded_landmark',
                                    'where': 'looked up as Forte do Guincho near this sector'}},
                'trails': [], 'drawn': []}

    def test_the_reader_is_told_whose_words_and_whose_map_pin_they_are(self):
        shown = access.shown(self.adraga())
        self.assertIn('read for the page of Praia do Cavalo', shown['lines']['L1'])
        self.assertEqual(shown['parkings']['P1']['of'], 'area Praia da Adraga')
        self.assertNotIn('read for', access.shown(CONTEXT)['lines']['L1'], "a sector's own words read as before")

    def test_adraga_gets_the_beach_restaurant_lot_at_the_map_pin_but_not_cavalo_s_walk(self):
        reading = {'parkings': [{'parking': 'P1', 'name': 'parque de estacionamento grande junto ao restaurante da praia',
                                 'quote': 'estacionar no parque de estacionamento grande junto ao restaurante da praia'}],
                   'approaches': [walk('atravessar pelo areal da Praia da Adraga até à Praia do Cavalo', 'P1')], 'tide': []}
        context = self.adraga()
        owed = {c['id']: c for c in access.claims(context, reading)}
        self.assertEqual(sorted(owed), ['A0', 'K0', 'SA0', 'SK0'])
        self.assertEqual(owed['SK0']['readFor'], 'page of Praia do Cavalo')
        self.assertEqual(access.wanted_facts(context, reading, confirmed={'K0', 'A0'}), [],
                         "words read for Praia do Cavalo are never this sector's until verified for it")
        facts = access.wanted_facts(context, reading, confirmed={'K0', 'SK0', 'A0'})
        self.assertEqual([field for field, *_ in facts], ['served_by_parking'], "Cavalo's tide walk was rejected for Adraga")
        self.assertEqual(facts[0][2]['parking']['point'], [-9.4846197, 38.8015367], "the area's map pin, written for Adraga")
        self.assertEqual(facts[0][3]['fact'], 'cavalo-parking', 'cited from the sibling page that states it')
        self.assertFalse(access.mapped(context, context['parkings']['P1']), "another place's pin is not this sector's own map")

    def test_abano_gets_forte_do_guincho_and_the_trail_from_it(self):
        reading = {'parkings': [{'parking': 'P1', 'name': 'Forte do Guincho', 'quote': 'Drive and park at Forte do Guincho'}],
                   'approaches': [walk('park at Forte do Guincho and follow the obvious trail heading north', 'P1')], 'tide': []}
        context = self.abano()
        self.assertEqual(sorted(c['id'] for c in access.claims(context, reading)), ['A0', 'K0', 'SA0', 'SK0'],
                         'a looked-up landmark and words read for another sector: all verified')
        facts = access.wanted_facts(context, reading, confirmed={'K0', 'SK0', 'A0', 'SA0'})
        self.assertEqual([field for field, *_ in facts], ['served_by_parking', 'approach_route'])
        self.assertEqual(facts[1][2]['parking']['name'], 'Forte do Guincho')
        self.assertIn('follow the obvious trail heading north', facts[1][2]['directions'])
        without = access.wanted_facts(context, reading, confirmed={'K0', 'SK0', 'A0'})
        self.assertEqual([field for field, *_ in without], ['served_by_parking'], 'an unconfirmed shared walk is not stated')


class Rows:
    def __init__(self, rows):
        self.rows = rows

    def fetchall(self):
        return self.rows

    def fetchone(self):
        return self.rows[0] if self.rows else None


class Script:
    """A fake database answering shared_lines' two reads in order."""
    def __init__(self, *answers):
        self.answers = list(answers)

    def execute(self, sql, params=None):
        return Rows(self.answers.pop(0))


class OnlyASiblingsOwnPageIsShared(unittest.TestCase):
    STRUCTURE = {'nodes': {'area': {'kind': 'AREA', 'name': 'Praia da Adraga', 'parentSubjectId': None},
                           'adraga': {'kind': 'SECTOR', 'name': 'Praia Adraga', 'parentSubjectId': 'area'},
                           'cavalo': {'kind': 'SECTOR', 'name': 'Praia do Cavalo', 'parentSubjectId': 'area'},
                           'aroeira': {'kind': 'SECTOR', 'name': 'Praia da Aroeira', 'parentSubjectId': 'south'},
                           'south': {'kind': 'AREA', 'name': 'Sul', 'parentSubjectId': None}},
                 'legacy': {'cavalo-reading': 'cavalo', 'aroeira-reading': 'aroeira', 'area-reading': 'area'},
                 'legacyRocks': {}}

    def lines(self, read):
        from unittest.mock import patch
        def lines(db, version, subjects, budget, shared=None):
            return [{'subject': s, 'shared': shared} for s in sorted(subjects) if s in ('cavalo', 'area')]
        with patch.object(access, '_lines', side_effect=lines), \
                patch('rockingest_engine.climb_omission_evidence.sector_members', side_effect=lambda db, v, st, node: {node}):
            return access.shared_lines(Script([{'page_id': 'p1'}, {'page_id': 'p2'}], read), {'id': 'v'}, self.STRUCTURE,
                                       {'subject': 'adraga'}, {'adraga'}, {'size': 0, 'seen': set()})

    def test_the_page_of_one_sibling_counts_and_a_guide_wide_list_does_not(self):
        said, used = self.lines([{'page_id': 'p1', 'source_subject_id': 'cavalo-reading'},
                                 {'page_id': 'p1', 'source_subject_id': 'adraga'},
                                 {'page_id': 'p2', 'source_subject_id': 'cavalo-reading'},
                                 {'page_id': 'p2', 'source_subject_id': 'aroeira-reading'}])
        self.assertEqual(used, {'cavalo': 'page of Praia do Cavalo', 'area': 'area Praia da Adraga'})
        self.assertEqual([line['shared'] for line in said], ['page of Praia do Cavalo', 'area Praia da Adraga'])

    def test_a_page_of_a_sector_elsewhere_is_never_shared(self):
        said, used = self.lines([{'page_id': 'p1', 'source_subject_id': 'aroeira-reading'}])
        self.assertEqual(used, {'area': 'area Praia da Adraga'}, 'only the area: Aroeira is not a sibling')

    def test_a_page_listing_two_siblings_is_not_one_sibling_s_page(self):
        structure = {**self.STRUCTURE, 'nodes': {**self.STRUCTURE['nodes'],
                     'alvidrar': {'kind': 'SECTOR', 'name': 'Pirâmide de Alvidrar', 'parentSubjectId': 'area'}},
                     'legacy': {**self.STRUCTURE['legacy'], 'alvidrar-reading': 'alvidrar'}}
        self.STRUCTURE, old = structure, self.STRUCTURE
        try:
            said, used = self.lines([{'page_id': 'p1', 'source_subject_id': 'cavalo-reading'},
                                     {'page_id': 'p1', 'source_subject_id': 'alvidrar-reading'}])
        finally:
            self.STRUCTURE = old
        self.assertNotIn('cavalo', used)


CINZENTOS_PIN = {'name': 'Parking Cinzentos', 'point': [-9.472199, 38.740308], 'where': 'on the map the guide links to'}
CAVALO_PIN = {'name': 'Parking Praia Cavalo', 'point': [-9.4846197, 38.8015367], 'where': 'on the map the guide links to'}


class SiblingAccessIsInheritedOnlyOnceVerified(unittest.TestCase):
    """Cabo da Roca, 2026-11-20: Boulder do Abano and Praia Adraga were read from a sibling's page and claimed nothing."""
    ABANO = {'sector': {'key': 'abano', 'subject': 'fb4a697e', 'name': 'Boulder do Abano'},
             'said': [{'ref': 'L1', 'subject': 'Cinzentos', 'field': 'access', 'fact': 'f1', 'page': 'p1', 'shared': 'page of Guincho',
                       'text': 'Dirigir até Forte do Guincho e estacionar. Em seguida, seguir o trilho bem marcado em direção ao norte.'}],
             'parkings': {'P1': {**CINZENTOS_PIN, 'basis': 'map_pin', 'sharedFrom': 'page of Guincho'}}, 'trails': [], 'drawn': [],
             'inherited': [
                 {'ref': 'I1', 'field': 'served_by_parking', 'fact': 'be878c95', 'from': 'page of Guincho',
                  'value': {'schemaVersion': 1, 'parking': CINZENTOS_PIN, 'evidence': 'The parking pin “Parking Cinzentos” on the guide\'s linked map “sector cinzentos”.'},
                  'text': 'page of Guincho: parking “Parking Cinzentos”.'},
                 {'ref': 'I2', 'field': 'approach_route', 'fact': 'f07ddd32', 'from': 'page of Guincho',
                  'value': {'schemaVersion': 1, 'name': 'Acesso Cinzentos', 'metres': None, 'minutes': None, 'parking': CINZENTOS_PIN,
                            'directions': None, 'lineOrigin': 'linked-map', 'safetyStars': None, 'steepnessStars': None,
                            'line': {'type': 'LineString', 'coordinates': [[-9.472199, 38.740308], [-9.4718888, 38.7409654]]}},
                  'text': 'page of Guincho: from “Parking Cinzentos”, the walk “Acesso Cinzentos” drawn on the guide\'s map'}]}
    NOTHING = {'approaches': [], 'parkings': [], 'tide': []}

    def test_the_sibling_s_parking_and_walk_are_each_asked_for_this_sector(self):
        asked = {c['id']: c for c in access.claims(self.ABANO, self.NOTHING)}
        # With no lines of its own, the page's single pin is also asked as its only parking (2026-11-20).
        self.assertEqual(sorted(asked), ['I1', 'I2', 'O0'], 'Proposed whatever the reader claimed')
        self.assertTrue(all(c['kind'] == 'inherited_applies' and c['inheritedFrom'] == 'page of Guincho'
                            for ref, c in asked.items() if ref != 'O0'))
        self.assertEqual((asked['O0']['kind'], asked['O0']['readFor']), ('only_parking', 'page of Guincho'))

    def test_abano_gets_forte_do_guincho_s_parking_and_trail_once_confirmed_for_it(self):
        wanted = access.wanted_facts(self.ABANO, self.NOTHING, {'I1', 'I2'})
        self.assertEqual(sorted(field for field, *_ in wanted), ['approach_route', 'served_by_parking'])
        parking = next(value for field, _i, value, _l in wanted if field == 'served_by_parking')
        self.assertEqual(parking['parking']['point'], CINZENTOS_PIN['point'])
        self.assertEqual({line['fact'] for *_rest, line in wanted}, {'be878c95', 'f07ddd32'}, 'Cited as the sibling\'s own facts')

    def test_a_refused_inheritance_writes_nothing_and_the_sector_stays_held(self):
        self.assertEqual(access.wanted_facts(self.ABANO, self.NOTHING, set()), [])
        self.assertEqual([f for f, *_ in access.wanted_facts(self.ABANO, self.NOTHING, {'I1'})], ['served_by_parking'],
                         'Only what was confirmed for this sector')

    def test_a_walk_confirmed_from_a_refused_parking_is_held_never_written(self):
        # The assembler delivers an approach's parking as one of the sector's parkings: a walk alone would bring the
        # refused parking in through the back door.
        held = []
        self.assertEqual(access.wanted_facts(self.ABANO, self.NOTHING, {'I2'}, held), [])
        self.assertEqual(held, [{'kind': 'inherited_walk_parking_unconfirmed', 'walk': 'Acesso Cinzentos',
                                 'parking': 'Parking Cinzentos', 'from': 'page of Guincho'}])

    def test_a_walk_from_the_sector_s_own_mapped_parking_needs_no_inherited_parking(self):
        own = {**self.ABANO, 'parkings': {'P1': {**CINZENTOS_PIN, 'basis': 'map_pin'}}}
        self.assertEqual([f for f, *_ in access.wanted_facts(own, self.NOTHING, {'I2'})], ['approach_route'])

    ADRAGA = {'sector': {'key': 'adraga', 'subject': 'd8bd98db', 'name': 'Praia Adraga'},
              'said': [{'ref': 'L1', 'subject': 'Praia do Cavalo', 'field': 'access', 'fact': 'f2', 'page': 'p2',
                        'shared': 'page of Praia do Cavalo',
                        'text': 'Seguir de carro até à Praia da Adraga (perto de Almoçageme) e estacionar no amplo estacionamento junto ao restaurante da praia.'}],
              'parkings': {'P1': {**CAVALO_PIN, 'basis': 'map_pin', 'sharedFrom': 'page of Praia do Cavalo'}}, 'trails': [], 'drawn': []}
    WORDED = {'approaches': [], 'tide': [], 'parkings': [{'name': 'amplo estacionamento junto ao restaurante da praia', 'parking': None,
              'quote': 'estacionar no amplo estacionamento junto ao restaurante da praia'}]}

    def test_a_worded_parking_is_asked_against_the_sibling_s_pin(self):
        asked = {c['id']: c for c in access.claims(self.ADRAGA, self.WORDED)}
        self.assertEqual(asked['K0P1']['kind'], 'parking_match')
        self.assertEqual(asked['K0P1']['sharedFrom'], 'page of Praia do Cavalo')
        self.assertIn('SK0', asked, 'and whether the words reach this sector at all')

    def test_adraga_s_beach_lot_is_the_pin_once_both_are_confirmed(self):
        wanted = access.wanted_facts(self.ADRAGA, self.WORDED, {'K0P1', 'SK0'})
        self.assertEqual([field for field, *_ in wanted], ['served_by_parking'], 'A placed parking; no walk, so C asks')
        self.assertEqual(wanted[0][2]['parking']['point'], CAVALO_PIN['point'])
        self.assertEqual(access.wanted_facts(self.ADRAGA, self.WORDED, {'SK0'}), [], 'Not the pin: the lot stays unplaced')
        self.assertEqual(access.wanted_facts(self.ADRAGA, self.WORDED, {'K0P1'}), [], 'Not this sector\'s words: nothing')

    def test_inherited_items_are_read_from_the_shared_places_own_facts(self):
        rows = [{'id': 'be878c95', 'field': 'served_by_parking', 'source_subject_id': 'guincho',
                 'value': self.ABANO['inherited'][0]['value']},
                {'id': 'f07ddd32', 'field': 'approach_route', 'source_subject_id': 'guincho',
                 'value': self.ABANO['inherited'][1]['value']}]
        found = access.inherited_access(Script(rows), {'id': 'v'}, {'guincho': 'page of Guincho'})
        self.assertEqual([(i['ref'], i['field'], i['fact']) for i in found],
                         [('I1', 'approach_route', 'f07ddd32'), ('I2', 'served_by_parking', 'be878c95')])
        self.assertIn('Acesso Cinzentos', found[0]['text'])
        self.assertIn('Parking Cinzentos', found[1]['text'])


class AroeiraKeepsBothParkingsAndStopsRewritingThem(unittest.TestCase):
    """Cabo da Roca, 2026-11-20: both of Praia da Aroeira's parkings were printed under the sector's name. Their shared
    identity made apply() write one over the other on every pass (fact 14714309: 441 revisions, ~95 an hour)."""
    CONTEXT = {'sector': {'key': 'aroeira', 'subject': 'a3948562', 'name': 'Praia da Aroeira'},
               'said': [{'ref': 'L1', 'subject': 'Praia da Aroeira', 'field': 'access', 'fact': 'f1', 'page': 'p1',
                         'text': 'estacionar perto do posto de turismo junto ao farol. A zona de estacionamento alternativo, cerca '
                                 'de um quilómetro antes do farol, perto da placa “Praia da Ursa”, é propensa a assaltos.'}],
               'parkings': {'P1': {'name': 'Parking Farol Cabo Roca', 'point': [-9.4967643, 38.781799],
                                   'where': 'on the map the guide links to', 'basis': 'map_pin'},
                            'P2': {'name': 'Praia da Aroeira', 'point': None, 'basis': 'printed',
                                   'where': 'estacionar perto do posto de turismo junto ao farol.'},
                            'P3': {'name': 'Praia da Aroeira', 'point': None, 'basis': 'printed',
                                   'where': 'estacionar cerca de um quilómetro antes do farol, perto de uma placa'}},
               'trails': [], 'drawn': []}
    READING = {'approaches': [], 'tide': [], 'parkings': [
        {'name': 'posto de turismo junto ao farol', 'parking': 'P2', 'quote': 'estacionar perto do posto de turismo junto ao farol.'},
        {'name': 'zona de estacionamento alternativo', 'parking': 'P3',
         'quote': 'A zona de estacionamento alternativo, cerca de um quilómetro antes do farol, perto da placa “Praia da Ursa”'}]}

    def test_two_parkings_under_one_name_are_two_facts_the_first_keeping_its_identity(self):
        wanted = access.wanted_facts(self.CONTEXT, self.READING, {'K0', 'K1'})
        identities = [identity for _f, identity, *_rest in wanted]
        self.assertEqual(len(identities), 2)
        self.assertEqual(identities[0], 'aroeira|v2|Praia da Aroeira', 'The first keeps the fact it has (14714309)')
        self.assertTrue(identities[1].startswith('aroeira|v2|Praia da Aroeira|'), identities[1])

    def test_a_parking_printed_under_the_sector_s_name_is_named_as_the_guide_names_it(self):
        wanted = access.wanted_facts(self.CONTEXT, self.READING, {'K0', 'K1'})
        self.assertEqual([value['parking']['name'] for _f, _i, value, _l in wanted],
                         ['posto de turismo junto ao farol', 'zona de estacionamento alternativo'])
        self.assertEqual(wanted[0][1], 'aroeira|v2|Praia da Aroeira', 'The fact stays the same one')

    def test_a_name_that_is_not_the_guide_s_words_or_a_proper_name_stays(self):
        unquoted = {**self.READING, 'parkings': [{**self.READING['parkings'][0], 'name': 'lighthouse car park'}]}
        self.assertEqual(access.wanted_facts(self.CONTEXT, unquoted, {'K0'})[0][2]['parking']['name'], 'Praia da Aroeira')
        own = {**self.CONTEXT, 'parkings': {**self.CONTEXT['parkings'], 'P2': {**self.CONTEXT['parkings']['P2'], 'name': 'Parque do Farol'}}}
        self.assertEqual(access.landmark_named(own, own['parkings']['P2'], self.READING['parkings'][0])['name'], 'Parque do Farol')

    def test_one_parking_stated_twice_is_one_fact(self):
        twice = {**self.READING, 'parkings': [self.READING['parkings'][0], {**self.READING['parkings'][0], 'quote': 'estacionar perto do posto de turismo'}]}
        self.assertEqual(len(access.wanted_facts(self.CONTEXT, twice, {'K0', 'K1'})), 1)

    def passes(self, reading, count=2):
        from unittest.mock import patch
        store, revisions = {}, []

        class Db:
            def execute(self, sql, params=None):
                if sql.startswith('SELECT citation'):
                    return Rows([{'citation': {}, 'evidence_sha256': 'e', 'page_id': 'p1'}])
                if sql.startswith('SELECT * FROM facts WHERE id='):
                    row = store.get(str(params[0]))
                    return Rows([dict(row)] if row else [])
                if sql.lstrip().startswith('INSERT INTO facts'):
                    store[str(params[0])] = {'id': str(params[0]), 'value': params[8].obj, 'removed': False}
                elif sql.startswith('UPDATE facts SET value'):
                    store[str(params[1])].update(value=params[0].obj, removed=False)
                return Rows([])
        unit = {'id': 'u1', 'input': {'context': self.CONTEXT}, 'receipt': {'reading': reading}}
        place = {'kind': 'SECTOR', 'subject': 'a3948562', 'name': 'Praia da Aroeira'}
        with patch.object(access, 'enabled', return_value=True), \
                patch('rockingest_engine.map_access.outline_places', return_value=({'aroeira': place}, {'nodes': {}, 'legacy': {}})), \
                patch('rockingest_engine.place_positions._approved', return_value=True), \
                patch('rockingest_engine.place_positions._subject', return_value={'source_subject_id': 'a3948562', 'kind': 'sector', 'name': 'Praia da Aroeira'}), \
                patch('rockingest_engine.place_positions.deliver'), \
                patch.object(access, 'settled_reading', return_value=(unit, {'K0', 'K1'})), \
                patch('rockingest_engine.fact_revisions.observation_id', return_value='obs'), \
                patch('rockingest_engine.fact_revisions.materialize', side_effect=lambda *a, **k: revisions.append(a[1]['id'])), \
                patch('rockingest_engine.db.audit'):
            counts = []
            for _ in range(count):
                before = len(revisions)
                access.apply(Db(), {'id': 'v', 'source_id': 's'})
                counts.append(len(revisions) - before)
        return counts

    def test_a_second_pass_writes_no_revision(self):
        self.assertEqual(self.passes(self.READING), [2, 0], 'Two parkings once, then nothing: the loop is gone')

    def test_an_unchanged_reading_re_applied_writes_nothing(self):
        one = {**self.READING, 'parkings': self.READING['parkings'][:1]}
        self.assertEqual(self.passes(one, 3), [1, 0, 0])


class TheHeldClimbsTravelWithTheReadingButNotItsKey(unittest.TestCase):
    """The dispatcher queues readings that wake held climbs first (train 7): the count rides in the input, outside the key."""
    def due(self, blocked):
        from unittest.mock import patch
        context = {**CONTEXT, '_blocked': blocked}

        class Db:
            def execute(self, sql, params=None):
                return Rows([])
        with patch.object(access, 'enabled', return_value=True), \
                patch('rockingest_engine.map_access.outline_places',
                      return_value=({'sector-key': {'kind': 'SECTOR', 'subject': 'sector-subject', 'name': 'A Sector'}}, {'nodes': {}})), \
                patch.object(access, 'sector_context', side_effect=lambda *a: dict(context)):
            return access.due(Db(), {'id': 'v'})

    def test_the_count_is_in_the_input_and_the_key_does_not_change_with_it(self):
        (six,), (none,) = self.due(6), self.due(0)
        self.assertEqual((six['input']['blockedClimbs'], none['input']['blockedClimbs']), (6, 0))
        self.assertEqual(six['key'], none['key'], 'A sector is read again only when its own evidence changes')

    def test_the_verification_carries_it_on(self):
        from unittest.mock import patch
        added = []

        class Db:
            def execute(self, sql, params=None):
                return Rows([])
        # An inherited item is always verified for this sector, so the reading owes a verification.
        context = {**CONTEXT, 'inherited': [{'ref': 'I1', 'field': 'served_by_parking', 'fact': 'f9', 'from': 'page of B',
                                             'value': {}, 'text': 'page of B: parking “B lot”.'}]}
        unit = {'id': 'u', 'version_id': 'v', 'input_key': 'k', 'input': {'stage': access.STAGE, 'context': context, 'blockedClimbs': 4}}
        reading = {'approaches': [], 'tide': [], 'parkings': []}
        with patch('rockingest_engine.db.add_unit', side_effect=lambda db, version, kind, key, data: added.append(data)), \
                patch('rockingest_engine.db.audit'), patch.object(access, 'plan_landmarks'):
            access.commit(Db(), unit, {'reading': reading, 'provider': 'p'})
        self.assertEqual([a['blockedClimbs'] for a in added], [4])


class NothingWrittenIsSaidOnceNeverSkippedSilently(unittest.TestCase):
    def test_a_sector_with_no_words_anywhere_is_audited_once_per_evidence_state(self):
        from unittest.mock import patch
        context = {'sector': {'key': 'k', 'subject': 's', 'name': 'Quiet'}, 'said': [], 'parkings': {}, 'trails': [], 'drawn': []}
        audits = []
        with patch('rockingest_engine.db.audit', side_effect=lambda db, actor, action, resource, details: audits.append(details)):
            self.assertTrue(access.not_stated(Script([]), {'id': 'v'}, 'k', {'subject': 's', 'name': 'Quiet'}, context, 3))
            self.assertFalse(access.not_stated(Script([{'?column?': 1}]), {'id': 'v'}, 'k', {'subject': 's', 'name': 'Quiet'}, context, 3))
        self.assertEqual([(a['sector'], a['blockedClimbs']) for a in audits], [('k', 3)])


ABANO_WHERE = 'Near Forte do Guincho, you can also find some boulders'
CINZENTOS_WAY = 'Drive and park at Forte do Guincho and follow the marked trail heading north'


class AbanoIsReadWithItsOwnWhereabouts(unittest.TestCase):
    """Cabo, 2026-11-20: Boulder do Abano's verifier refused Cinzentos' "park at Forte do Guincho" for Abano, having never
    seen the guide's own words placing Abano "near Forte do Guincho" (location_description, never a reading field)."""
    STRUCTURE = {'nodes': {'guincho': {'kind': 'AREA', 'name': 'Guincho', 'parentSubjectId': None},
                           'abano': {'kind': 'SECTOR', 'name': 'Boulder do Abano', 'parentSubjectId': 'guincho'},
                           'cinzentos': {'kind': 'SECTOR', 'name': 'Cinzentos', 'parentSubjectId': 'guincho'}},
                 'legacy': {}, 'legacyRocks': {}}

    def context(self, own=(), where=(ABANO_WHERE,), sibling=(CINZENTOS_WAY,)):
        from unittest.mock import patch
        calls = []

        def lines(db, version, subjects, budget, shared=None, fields=access.TEXT_FIELDS, most=access.MOST_SAID, whereabouts=False):
            calls.append((sorted(subjects), shared, whereabouts))
            texts = where if whereabouts else sibling if 'cinzentos' in subjects else () if shared else own
            found = []
            for text in texts:
                if access.plain(text) in budget['seen']:
                    continue
                budget['seen'].add(access.plain(text))
                found.append({'subject': sorted(subjects)[0], 'field': 'location_description' if whereabouts else 'access',
                              'text': text, 'fact': 'f', 'page': 'p', **({'shared': shared} if shared else {}),
                              **({'whereabouts': True} if whereabouts else {})})
            return found

        class Db:
            def execute(self, sql, params=None):
                return Rows([{'n': 2}] if 'count(*)' in sql else [])
        with patch.object(access, '_lines', side_effect=lines), \
                patch.object(access, 'shared_places', return_value=(['cinzentos'], 'guincho')), \
                patch.object(access, 'landmarks', return_value=[]), \
                patch('rockingest_engine.climb_omission_evidence.sector_members', side_effect=lambda db, v, st, node: {node}):
            found = access.sector_context(Db(), {'id': 'v'}, self.STRUCTURE, 'abano-key',
                                          {'subject': 'abano', 'name': 'Boulder do Abano'})
        return found, calls

    def test_the_verifier_sees_cinzentos_parking_beside_abano_s_own_whereabouts(self):
        context, _calls = self.context()
        self.assertEqual([(line['text'], line.get('shared'), line.get('whereabouts')) for line in context['said']],
                         [(CINZENTOS_WAY, 'page of Cinzentos', None), (ABANO_WHERE, None, True)])
        lines = access.shown(context)['lines']
        self.assertIn('read for the page of Cinzentos', lines['L1'])
        self.assertIn(access.WHEREABOUTS_LABEL, lines['L2'])
        self.assertNotIn('read for', lines['L2'], "Abano's own words, not another place's")
        self.assertIn(access.WHEREABOUTS_LABEL, access.VERIFY_PROMPT)

    def test_its_own_words_are_quotable_but_never_a_shared_claim(self):
        context, _calls = self.context()
        reading = {'parkings': [{'parking': None, 'name': 'Forte do Guincho', 'quote': 'park at Forte do Guincho'}],
                   'approaches': [], 'tide': []}
        kept, refused = access.checked(reading, [line['text'] for line in context['said']])
        self.assertEqual((len(kept['parkings']), refused), (1, []))
        self.assertEqual([c['kind'] for c in access.claims(context, kept)], ['shared_applies'],
                         "the parking is in Cinzentos' words: verified for Abano, never assumed")

    def test_whereabouts_alone_make_no_reading(self):
        context, _calls = self.context(sibling=())
        self.assertEqual(context['said'], [], 'nothing about reaching it: still not stated')

    def test_numbered_access_keeps_its_own_parking_evidence_and_verifies_the_start(self):
        from unittest.mock import patch
        parkings = [{'name': 'Place P' + str(n), 'basis': 'printed', 'point': [-9.38, 38.78 + n / 100],
                     'sharedFrom': 'area Tapada', 'areaLevel': True, 'where': 'guide map'} for n in (1, 2)]
        heading = '20 minutes from parking P1'
        arrow = '< P1 (950m)'
        with patch.object(access, 'area_parkings', return_value=parkings):
            context, calls = self.context(own=('Opening in ruined wall', arrow), sibling=(),
                where=(heading, '30 minutes from parking P2', 'Near a ruined wall'))
        self.assertEqual([line['text'] for line in context['said'] if line.get('whereabouts')], [heading])
        self.assertIn((['abano'], None, True), calls)
        self.assertEqual(set(context['parkings']), {'P1', 'P2'})
        self.assertEqual(access.worth_listing([{'field': 'access', 'text': arrow}], parkings), parkings)
        self.assertEqual(access.worth_listing([{'field': 'access', 'text': '< P3 (950m)'}], parkings), [])

        quote = 'Opening in ruined wall...20 minutes from parking P1'
        reading = {'approaches': [{'quote': quote, 'parking': None, 'minutes': 20, 'metres': None,
                                   'steepness': None, 'safety': None}], 'parkings': [], 'tide': []}
        asked = [c for c in access.claims(context, reading) if c['kind'] == 'approach_parking']
        self.assertEqual([(c['id'], c['parking']) for c in asked], [('A0P1', 'P1')])
        def start(confirmed):
            return next(v['parking'] for kind, _, v, _ in access.wanted_facts(context, reading, confirmed)
                        if kind == 'approach_route')
        self.assertIsNone(start(set()))
        self.assertEqual(start({'A0P1'})['point'], parkings[0]['point'])

    def test_a_printed_parking_keeps_its_page_directions_for_independent_matching(self):
        from unittest.mock import patch
        parking = {'name': 'Place P', 'basis': 'printed', 'point': [-9.46, 38.77], 'where': 'printed point',
                   'sharedFrom': 'area Peninha', 'areaLevel': True, 'fact': 'pin'}
        line = {'page': 5, 'pageId': 'page-5', 'subject': 'Peninha', 'parkingsOnPage': ['P1'],
                'fact': 'fact', 'revision': 'revision', 'text': 'Park at the Sanctuary of Peninha.'}
        own = ('1 minute from the parking.',)
        with patch.object(access, 'area_parkings', return_value=[parking]), \
                patch.object(access, 'parking_page_directions', return_value=[], create=True):
            before, _ = self.context(own=own, sibling=())
        with patch.object(access, 'area_parkings', return_value=[parking]), \
                patch.object(access, 'parking_page_directions', return_value=[line], create=True):
            after, _ = self.context(own=own, sibling=())
        self.assertEqual(after.get('parkingPageDirections'), [line])
        self.assertNotEqual(access.sector_key('sector', before), access.sector_key('sector', after))
        self.assertNotIn(line['text'], [s['text'] for s in after['said']])
        body = access.shown(after)
        self.assertIn({'page': 5, 'subject': 'Peninha', 'parkingsOnPage': ['P1'], 'text': line['text']},
                      body["directions on the listed parkings' original pages"])
        reading = {'parkings': [{'name': 'Sanctuary parking', 'parking': 'P1', 'quote': '1 minute from the parking.'}],
                   'approaches': [], 'tide': []}
        self.assertTrue(any(c['kind'] == 'parking_match' for c in access.claims(after, reading)))
        self.assertFalse(any(field == 'served_by_parking' for field, *_ in access.wanted_facts(after, reading, set())))

    def test_a_sector_read_from_its_own_words_is_read_as_before(self):
        context, calls = self.context(own=('Park by the fort.',))
        self.assertEqual([(line['text'], line.get('whereabouts')) for line in context['said']], [('Park by the fort.', None)],
                         'no link to verify, so no whereabouts: its key (and settled reading) are unchanged')
        self.assertFalse(any(shared or where for _subjects, shared, where in calls), "no sibling, area or whereabouts read")

    def test_words_already_shown_are_not_repeated(self):
        context, _calls = self.context(where=(CINZENTOS_WAY, ABANO_WHERE))
        self.assertEqual([line['text'] for line in context['said']], [CINZENTOS_WAY, ABANO_WHERE])


class WhereaboutsAreReadFromTheirOwnFieldAndBudget(unittest.TestCase):
    def test_lines_read_the_whereabouts_field_flag_them_and_keep_to_their_budget(self):
        seen = []

        class Db:
            def execute(self, sql, params=None):
                seen.append(params)
                return Rows([{'id': 1, 'page_id': 'p', 'field': 'location_description', 'subject_name': 'Abano', 'text': ABANO_WHERE},
                             {'id': 2, 'page_id': 'p', 'field': 'location_description', 'subject_name': 'Abano', 'text': 'x' * 3000}])
        budget = {'size': access.MOST_SAID, 'seen': set()}
        found = access._lines(Db(), {'id': 'v'}, {'abano'}, {'size': 0, 'seen': budget['seen']}, fields=access.WHEREABOUTS,
                              most=access.MOST_WHEREABOUTS, whereabouts=True)
        self.assertEqual(seen[0][2:], (['location_description'], []), 'only the whereabouts field, no spatial roles')
        self.assertEqual([(line['text'], line['whereabouts']) for line in found], [(ABANO_WHERE, True)],
                         'a full access budget does not crowd them out; their own cap drops an overlong one')


ADRAGA_WORDS = ('Seguir de carro até à Praia da Adraga (perto de Almoçageme) e estacionar no amplo estacionamento junto ao '
                'restaurante da praia.')
CAVALO_POINT = [-9.4846197, 38.8015367]
CAVALO_KEY = '-9.484620,38.801537'
# What Nominatim's reverse lookup returned at the Cavalo pin (2026-11-20).
CAVALO_REVERSE = {'category': 'amenity', 'type': 'parking', 'name': '', 'lon': '-9.4847050', 'lat': '38.8009434',
                  'display_name': 'Rua Praia da Adraga, Casa da Adraga, Praia Grande, Colares, Sintra, Lisboa, 2705-063, Portugal'}


class AdragaSPinIsShownWhereItLies(unittest.TestCase):
    """Cabo, 2026-11-20: Adraga's verifier refused "the large lot beside the beach restaurant" as the pin "Parking Praia
    Cavalo": "nothing in the lines places that map pin". It could not see where the pin is. The pin lies at a car park on
    Rua Praia da Adraga, about 90 m from Restaurante Adraga: the verifier now sees that, and still decides."""
    def context(self):
        return {'sector': {'key': 'adraga', 'subject': 'adraga-subject', 'name': 'Praia Adraga'},
                'said': [{**shared('L1', ADRAGA_WORDS, 'page of Praia do Cavalo', 'cavalo-parking')}],
                'parkings': {'P1': {'name': 'Parking Praia Cavalo', 'point': CAVALO_POINT, 'basis': 'map_pin',
                                    'where': 'on the map the guide links to', 'sharedFrom': 'page of Praia do Cavalo'},
                             'P2': {'name': 'Forte', 'point': [-9.3, 38.9], 'basis': 'geocoded_landmark', 'where': 'looked up as Forte'}},
                'trails': [], 'drawn': [],
                'inherited': [{'ref': 'I2', 'field': 'served_by_parking', 'fact': 'f2', 'from': 'page of Praia do Cavalo',
                               'value': {'parking': {'name': 'Parking Praia Cavalo', 'point': CAVALO_POINT}},
                               'text': 'page of Praia do Cavalo: parking “Parking Praia Cavalo”.'}]}

    def reading(self, lookup='restaurante, Praia da Adraga'):
        return {'approaches': [], 'tide': [], 'parkings': [{'parking': None, 'name': 'amplo estacionamento junto ao restaurante da praia',
                                                             'quote': ADRAGA_WORDS, 'lookup': lookup}]}

    def test_a_lookup_is_sent_only_when_its_words_are_the_guide_s(self):
        context = self.context()
        self.assertEqual(access.grounded_lookup(context, self.reading()['parkings'][0]), 'restaurante, Praia da Adraga')
        self.assertIsNone(access.grounded_lookup(context, self.reading('Restaurante O Pescador, Adraga')['parkings'][0]),
                          'a name the lines never say is never searched')
        self.assertEqual(access.landmark_queries(context, self.reading()),
                         [{'name': 'amplo estacionamento junto ao restaurante da praia', 'query': 'restaurante, Praia da Adraga'},
                          {'name': 'amplo estacionamento junto ao restaurante da praia',
                           'query': 'amplo estacionamento junto ao restaurante da praia'}])
        self.assertEqual([q['query'] for q in access.landmark_queries(context, self.reading(None))],
                         ['amplo estacionamento junto ao restaurante da praia'], 'as before without one')

    def test_each_claim_asks_about_its_pin_and_a_looked_up_landmark_needs_none(self):
        context = self.context()
        claims = [{'id': 'K0P1', 'parking': 'P1'}, {'id': 'I2'}, {'id': 'K1', 'parking': 'P2'}, {'id': 'SK0'}]
        self.assertEqual(access.claim_points(context, claims), {'K0P1': CAVALO_KEY, 'I2': CAVALO_KEY})

    def commit(self, known):
        from unittest.mock import patch
        added, planned = [], []

        class Db:
            def execute(self, sql, params=None):
                if "receipt->'pins'" in sql:
                    return Rows([{'pins': [{'point': k, 'liesAt': v} for k, v in known.items()]}] if known else [])
                return Rows([])
        unit = {'id': 'u', 'version_id': 'v', 'input_key': 'k', 'input': {'stage': access.STAGE, 'context': self.context(),
                                                                          'blockedClimbs': 5}}
        with patch('rockingest_engine.db.add_unit', side_effect=lambda db, version, kind, key, data: added.append((key, data))), \
                patch('rockingest_engine.db.audit'), \
                patch.object(access, 'plan_landmarks', side_effect=lambda *a, **k: planned.append(k)):
            access.commit(Db(), unit, {'reading': self.reading(), 'provider': 'p'})
        return added, planned

    def test_the_verification_waits_for_the_pin_s_geography(self):
        added, (planned,) = self.commit({})
        self.assertEqual(added, [], 'not verified before the map is asked')
        self.assertEqual(planned['pins'], [CAVALO_KEY])
        self.assertEqual(sorted(c['id'] for c in planned['verify']['claims']), ['I2', 'K0P1', 'O0', 'SK0'])
        self.assertEqual(planned['verify']['blockedClimbs'], 5)

    def test_a_point_already_looked_up_is_never_looked_up_again(self):
        added, (planned,) = self.commit({CAVALO_KEY: 'a car park'})
        (key, data), = added
        self.assertEqual((key, data['pinsAt']), ('k:verify', {CAVALO_KEY: 'a car park'}))
        self.assertEqual((planned['pins'], planned['verify']), ([], None))

    def test_the_lookup_reverses_each_pin_and_then_plans_the_verification(self):
        from unittest.mock import patch
        with patch('rockingest_engine.sketch_inference.reverse', return_value=CAVALO_REVERSE), \
                patch('rockingest_engine.sketch_inference.search') as search:
            result = access.perform_geocode({'input': {'around': None, 'queries': [{'name': 'n', 'query': 'q'}],
                                                       'pins': [CAVALO_KEY]}})
        search.assert_not_called()  # no anchor, so no free search
        (pin,) = result['pins']
        self.assertIn('amenity=parking: Rua Praia da Adraga, Casa da Adraga', pin['liesAt'])
        self.assertIn('m from the pin)', pin['liesAt'])
        added = []
        unit = {'id': 'g', 'version_id': 'v', 'input': {'sector': 'adraga', 'verifyKey': 'k:verify', 'known': {'other': 'x'},
                                                        'verify': {'stage': access.VERIFY_STAGE, 'claims': [{'id': 'K0P1'}]}}}

        class Db:
            def execute(self, sql, params=None):
                return Rows([])
        with patch('rockingest_engine.db.add_unit', side_effect=lambda db, version, kind, key, data: added.append((key, data))), \
                patch('rockingest_engine.db.audit'):
            access.commit_geocode(Db(), unit, result)
        (key, data), = added
        self.assertEqual(key, 'k:verify')
        self.assertEqual(sorted(data['pinsAt']), [CAVALO_KEY, 'other'])

    def test_a_lookup_outage_retries_and_never_verifies_without_the_geography(self):
        from unittest.mock import patch
        from rockingest_engine.sketch_inference import LookupUnavailable
        with patch('rockingest_engine.sketch_inference.reverse', side_effect=OSError('timed out')):
            with self.assertRaises(LookupUnavailable):
                access.perform_geocode({'input': {'around': None, 'queries': [], 'pins': [CAVALO_KEY]}})

    def test_the_verifier_sees_where_the_pin_lies_and_is_told_it_proves_nothing_alone(self):
        from unittest.mock import patch
        sent = []
        unit = {'id': 'u', 'attempt': 0, 'input': {'context': self.context(), 'pinsAt': {CAVALO_KEY: 'parking: Rua Praia da Adraga'},
                'claims': [{'id': 'K0P1', 'kind': 'parking_match', 'quote': ADRAGA_WORDS, 'parking': 'P1', 'name': 'amplo'},
                           {'id': 'SK0', 'kind': 'shared_applies', 'quote': ADRAGA_WORDS, 'readFor': 'page of Praia do Cavalo'}]}}
        with patch('rockingest_engine.provider.invoke', side_effect=lambda kind, prompt, *a, **k: sent.append(prompt) or
                   {'output': {'checks': []}, 'provider': 'p'}):
            access.perform_verify(unit, {})
        body = json.loads(sent[0][len(access.VERIFY_PROMPT):])
        claims = {c['id']: c for c in body['claims']}
        self.assertEqual(claims['K0P1']['pinLiesAt'], 'parking: Rua Praia da Adraga')
        self.assertNotIn('pinLiesAt', claims['SK0'])
        self.assertIn('never confirms a claim by itself', access.VERIFY_PROMPT)

    def test_a_lookup_unit_already_there_never_leaves_the_verification_unplanned(self):
        from unittest.mock import patch
        added = []

        class Db:
            def execute(self, sql, params=None):
                if 'SELECT input,receipt FROM units' in sql:
                    return Rows([{'input': {'stage': access.GEOCODE_STAGE}, 'receipt': {'pins': [{'point': CAVALO_KEY, 'liesAt': 'car park'}]}}])
                return Rows([])
        with patch('rockingest_engine.db.add_unit', side_effect=lambda db, version, kind, key, data: added.append((key, data))), \
                patch.object(access, 'anchor', return_value=CAVALO_POINT):
            access.plan_landmarks(Db(), {'version_id': 'v', 'input_key': 'k'}, self.context(), self.reading(),
                                  pins=[CAVALO_KEY], verify={'stage': access.VERIFY_STAGE, 'claims': []}, known={})
        self.assertEqual(added, [('k:verify', {'stage': access.VERIFY_STAGE, 'claims': [], 'pinsAt': {CAVALO_KEY: 'car park'}})])


class APointIsLookedUpOnceAndPolitely(unittest.TestCase):
    def test_reverse_is_cached_per_point_and_goes_through_the_rate_limited_fetch(self):
        from unittest.mock import patch
        from rockingest_engine import sketch_inference
        sketch_inference._reverse.cache_clear()
        with patch.object(sketch_inference, '_fetch', return_value=CAVALO_REVERSE) as fetch:
            sketch_inference.reverse(-9.48461971, 38.80153671)
            sketch_inference.reverse(-9.4846197, 38.8015367)
        sketch_inference._reverse.cache_clear()
        (request,), _ = fetch.call_args
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(request.get_header('User-agent'), sketch_inference.LOOKUP_AGENT)
        self.assertIn('/reverse?', request.full_url)


RESTAURANT = {'name': 'amplo estacionamento junto ao restaurante da praia', 'query': 'restaurante, Praia da Adraga',
              'status': 'found', 'point': [-9.4849053, 38.8023307], 'horizontalUncertaintyMetres': 7.0, 'placeRank': 30,
              'found': 'Restaurante Adraga, Rua Praia da Adraga, Casa da Adraga, Praia Grande, Colares'}


class ALandmarkBesideAParkingIsNeverTheParking(unittest.TestCase):
    """Adraga, 2026-11-20: the grounded search "restaurante, Praia da Adraga" found the restaurant (7 m), which was then offered
    as the parking itself; the next reading took it over the mapped car-park pin 66 m away that had just been confirmed."""
    def db(self, *items):
        class Db:
            def execute(self, sql, params=None):
                return Rows([{'receipt': {'landmarks': list(items)}}])
        return Db()

    def test_only_a_search_for_the_parking_s_own_name_can_be_a_parking(self):
        own = {**RESTAURANT, 'query': RESTAURANT['name'], 'name': RESTAURANT['name']}
        legacy = {k: v for k, v in own.items() if k != 'query'}
        self.assertEqual(access.landmarks(self.db(RESTAURANT), {'id': 'v'}, 'adraga'), [])
        self.assertEqual(len(access.landmarks(self.db(own), {'id': 'v'}, 'adraga')), 1)
        self.assertEqual(len(access.landmarks(self.db(legacy), {'id': 'v'}, 'adraga')), 1, 'units planned before keep their meaning')

    def test_the_landmark_is_shown_with_each_listed_parking_s_distance(self):
        (near,) = access.near_landmarks(self.db(RESTAURANT, {**RESTAURANT, 'query': 'praia', 'horizontalUncertaintyMetres': 900.0}),
                                        {'id': 'v'}, 'adraga')
        self.assertEqual(near['query'], 'restaurante, Praia da Adraga')
        context = {'sector': {'name': 'Praia Adraga'}, 'said': [], 'trails': [], 'landmarks': [near],
                   'parkings': {'P1': {'name': 'Parking Praia Cavalo', 'point': CAVALO_POINT, 'where': 'on the map'}}}
        (line,) = access.shown(context)[access.LANDMARKS_SHOWN]
        self.assertIn('Restaurante Adraga', line)
        self.assertRegex(line, r'P1 Parking Praia Cavalo \d+ m')
        self.assertIn('never itself a parking', access.PROMPT)

    def test_a_sector_without_such_a_search_keeps_its_key(self):
        self.assertNotIn(access.LANDMARKS_SHOWN, access.shown({'sector': {'name': 'x'}, 'said': [], 'parkings': {}, 'trails': []}))


if __name__ == '__main__':
    unittest.main()
