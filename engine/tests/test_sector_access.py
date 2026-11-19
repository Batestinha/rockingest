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
                        'P2': {'name': 'Parque do Forte', 'point': [-9.11, 38.71], 'where': 'on the map the guide links to', 'basis': 'map_pin'}},
           'trails': []}


class WordsAloneDoNotSettleAParking(unittest.TestCase):
    def reading(self, parking='P2'):
        return {'approaches': [{'parking': parking, 'quote': 'Seguir o trilho para norte durante 10 minutos',
                                'minutes': 10, 'metres': None, 'steepness': None, 'safety': None}],
                'parkings': [{'parking': parking, 'name': 'parque junto ao forte', 'quote': 'Estacionar no parque junto ao forte'}],
                'tide': [{'quote': 'Na maré alta o acesso à praia fica cortado'}]}

    def test_a_parking_named_in_the_quote_needs_no_check_and_one_matched_by_meaning_does(self):
        owed = access.claims(CONTEXT, self.reading('P2'))
        self.assertEqual([c['kind'] for c in owed], ['approach_parking', 'parking_match'], 'the words do not name "Parque do Forte"')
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
        self.assertEqual(confirmed[1][2]['parking']['name'], 'Parque do Forte')
        self.assertEqual(confirmed[2][2]['key'], 'TIDE_DEPENDENT')

    def test_a_worded_parking_with_no_listed_place_is_never_placed(self):
        reading = {'approaches': [], 'tide': [],
                   'parkings': [{'parking': None, 'name': 'parque junto ao forte', 'quote': 'Estacionar no parque junto ao forte'}]}
        self.assertEqual(access.wanted_facts(CONTEXT, reading, confirmed=set()), [])


if __name__ == '__main__':
    unittest.main()
