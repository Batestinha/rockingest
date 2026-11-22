"""A walk "from the parking" starts at the only parking in the sector's scope (sidecar-e7, 2026-11-22: Vale das Acácias' Merlin,
Vietcong and Pico waited on parking_connection because the verifier read "N minutes from the parking" as naming no parking,
while their area page prints exactly one)."""
import inspect
import unittest

from rockingest_engine import sector_access as sa

AREA = {'name': 'Vale das Acácias', 'point': [-9.409472, 38.777333], 'basis': 'printed', 'areaLevel': True,
        'sharedFrom': 'area Vale das Acácias'}


def claim(quote, parking='P1', ident='A0P1'):
    return [{'id': ident, 'kind': 'approach_parking', 'quote': quote, 'parking': parking}]


class AWalkFromTheParkingStartsAtTheOnlyParking(unittest.TestCase):
    def test_the_only_parking_in_scope_is_confirmed_with_its_reason(self):
        found = sa.rule_confirmed({'parkings': {'P1': AREA}}, claim('1 minute from the parking. ... Pass through the gate'))
        self.assertEqual(found['A0P1']['rule'], 'only parking in scope')
        self.assertEqual(found['A0P1']['where'], 'area Vale das Acácias')

    def test_two_parkings_in_scope_stay_the_verifiers(self):
        other = {**AREA, 'name': 'Capuchos', 'point': [-9.437, 38.785]}
        self.assertEqual(sa.rule_confirmed({'parkings': {'P1': AREA, 'P2': other}}, claim('5 minutes from the parking')), {})

    def test_two_pins_of_one_place_are_one_parking(self):
        twin = {**AREA, 'point': [-9.409500, 38.777400]}
        self.assertIn('A0P1', sa.rule_confirmed({'parkings': {'P1': AREA, 'P2': twin}}, claim('5 minutes from the parking')))

    def test_a_looked_up_landmark_is_not_a_parking_the_guide_states(self):
        landmark = {**AREA, 'basis': 'geocoded_landmark'}
        self.assertEqual(sa.rule_confirmed({'parkings': {'P1': landmark}}, claim('5 minutes from the parking')), {})

    def test_words_naming_another_parking_or_no_start_are_not_this_one(self):
        self.assertEqual(sa.rule_confirmed({'parkings': {'P1': AREA}}, claim('10 minutes from parking P2')), {})
        self.assertEqual(sa.rule_confirmed({'parkings': {'P1': AREA}}, claim('A short walk through the forest')), {})
        self.assertIn('A0P1', sa.rule_confirmed({'parkings': {'P1': AREA}}, claim('5 minutes from parking P1')))

    def test_the_guides_other_languages(self):
        self.assertIn('A0P1', sa.rule_confirmed({'parkings': {'P1': AREA}}, claim('A 5 minutos do parque, seguir o trilho')))
        self.assertIn('A0P1', sa.rule_confirmed({'parkings': {'P1': AREA}}, claim('10 min desde el aparcamiento')))

    def test_where_a_sector_is_seen_from_or_near_is_not_where_the_walk_starts(self):
        # Serra da Freita, 2026-11-22 parity: "visível a partir do estacionamento", "muito próxima do estacionamento".
        for quote in ('o setor é visível a partir do estacionamento', 'A primeira parte do setor é muito próxima do estacionamento',
                      'The boulders are visible from the parking'):
            self.assertEqual(sa.rule_confirmed({'parkings': {'P1': AREA}}, claim(quote)), {}, quote)
        self.assertIn('A0P1', sa.rule_confirmed({'parkings': {'P1': AREA}}, claim('a 10 min do estacionamento, seguir o trilho')))

    def test_only_approach_parking_claims(self):
        other = [{'id': 'K0', 'kind': 'parking_match', 'quote': 'from the parking', 'parking': 'P1'}]
        self.assertEqual(sa.rule_confirmed({'parkings': {'P1': AREA}}, other), {})

    def test_the_settled_reading_counts_them_and_the_writer_records_why(self):
        settled = inspect.getsource(sa.settled_reading)
        self.assertIn("confirmed |= set(rule_confirmed((read.get('input') or {}).get('context') or {}, read['receipt'].get('claims'), verdicts))", settled)
        source = inspect.getsource(sa)
        self.assertLess(source.index("ruled = rule_confirmed(context, unit['receipt'].get('claims'), unit.get('_verdicts'))"),
                        source.index("wanted = wanted_facts(context, unit['receipt']['reading'], confirmed, held)"))
        self.assertIn('audit(db, None, RULE_CONFIRMED, unit', source)


KALASH = ('The quote is Kalash’s own access line, “5 minutes from the parking.” It does not name Place P or any landmark or place '
          'that identifies the parking shared from area Peninha. “The parking” is generic and could mean another parking. The pin at a '
          'bicycle parking called Home in Colares is never named in the guide, so it does not tie this pin to those words.')
MERLIN = ('Those words never name Vale das Acácias, nor any landmark or place that parking is at. “The parking” could be any car park; '
          'the pin on Estrada dos Capuchos is a public-map finding, not the guide’s words, and does not identify the parking.')


class AVerifierRejectionTheRuleAnswersAndOneItDoesNot(unittest.TestCase):
    def ruled(self, reason):
        return sa.rule_confirmed({'parkings': {'P1': AREA}}, claim('5 minutes from the parking.'), {'A0P1': ('rejected', reason)})

    def test_a_rejection_only_for_the_words_naming_no_parking_is_answered(self):
        # Peninha Kalash and Vale das Acácias Merlin, 2026-11-22: the verifier's own reasons.
        self.assertIn('A0P1', self.ruled(KALASH))
        self.assertIn('A0P1', self.ruled(MERLIN))

    def test_a_rejection_for_another_reason_stands(self):
        for reason in ('The walk starts at the Capuchos parking, a different start from the area parking; the words are generic.',
                       'The quote is not in the sector’s own lines: it is the generic line of another sector.',
                       'It names another parking: the sector is reached from a different access by the road.'):
            self.assertEqual(self.ruled(reason), {}, reason)
        self.assertEqual(sa.rule_confirmed({'parkings': {'P1': AREA}}, claim('5 minutes from the parking.'), {'A0P1': ('rejected', '')}), {},
                         'a rejection with no reason stands')

    def test_an_unanswered_or_confirmed_claim_is_unaffected(self):
        self.assertIn('A0P1', sa.rule_confirmed({'parkings': {'P1': AREA}}, claim('5 minutes from the parking.'), {}))


if __name__ == '__main__':
    unittest.main()
