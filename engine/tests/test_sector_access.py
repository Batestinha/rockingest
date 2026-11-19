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


if __name__ == '__main__':
    unittest.main()
