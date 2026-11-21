"""Train 16e (sidecar-e7, 2026-11-21): the verifier is told what a bare map-symbol parking is and how far each listed parking
is from the sector's own printed position. Dinossauros' two "Place P" pins were both rejected ("the map names the road and
not a parking"): the guide prints coordinates beside each P symbol, and "From the parking lot, walk for 250m" fits P2
(~170 m from the printed 38.754597,-9.429779), not P1 (~470 m, on Estrada da Serra itself)."""
import json
import unittest
from unittest.mock import patch

from rockingest_engine import sector_access as access

DINOSSAUROS_AT = [{'point': [-9.429833333333333, 38.754555555555555], 'where': '38°45\'16.4"N 9°25\'47.4"W | 38.754597,-9.429779'}]
SYMBOLS = {'P1': {'fact': 'f1', 'name': 'Place P', 'basis': 'printed', 'point': [-9.428349, 38.758763], 'where': '(38.758763, -9.428349)',
                  'subject': 's1', 'sharedFrom': 'page 3'},
           'P2': {'fact': 'f2', 'name': 'Place P', 'basis': 'printed', 'point': [-9.427861, 38.754778], 'where': '(38.754778, -9.427861)',
                  'subject': 's2', 'sharedFrom': 'page 3'}}
LABELLED = {'P1': {'fact': 'f3', 'name': 'Place P1', 'basis': 'printed', 'point': [-9.380472, 38.790944], 'where': '38.790939, -9.380480',
                   'subject': 's3', 'sharedFrom': 'area São Pedro', 'areaLevel': True}}
QUOTE = ('A - From Malveira towards Lagoa Azul by Estrada da Serra (N9-1), drive for about 3km and after passing the Pedra '
         'Amarela Campo Base, turn right at the road Quinta de Vale de Cavalos and park the car at the designated parking lot.')


def context(parkings):
    return {'sector': {'key': 'k', 'subject': 's', 'name': 'Dinossauros'}, 'said': [
        {'ref': 'L1', 'subject': 'DINOSSAUROS', 'field': 'access', 'text': '4 minutes from the park.'},
        {'ref': 'L2', 'subject': 'DINOSSAUROS', 'field': 'access', 'text': QUOTE}], 'parkings': parkings, 'trails': [], 'drawn': []}


class VerifierSeesWhatTheGuideShows(unittest.TestCase):
    def body(self, parkings, claims, **extra):
        seen = {}

        def invoke(task, prompt, schema, *args, **kwargs):
            seen['body'] = json.loads(prompt[len(access.VERIFY_PROMPT):])
            return {'output': {'checks': [{'claim': c['id'], 'verdict': 'rejected', 'reason': 'x'} for c in claims]}, 'provider': {}}
        with patch('rockingest_engine.provider.invoke', side_effect=invoke):
            access.perform_verify({'id': 'u', 'attempt': 0, 'input': {'stage': access.VERIFY_STAGE, 'context': context(parkings),
                                                                       'claims': claims, **extra}}, {})
        return seen['body']

    def test_dinossauros_pins_are_shown_as_the_map_s_parking_symbols_with_their_distance(self):
        claims = [{'id': 'K0P1', 'kind': 'parking_match', 'quote': QUOTE, 'parking': 'P1', 'sharedFrom': 'page 3'},
                  {'id': 'K0P2', 'kind': 'parking_match', 'quote': QUOTE, 'parking': 'P2', 'sharedFrom': 'page 3'}]
        body = self.body(SYMBOLS, claims, evidence=access.VERIFY_EVIDENCE, sectorAt=DINOSSAUROS_AT)
        self.assertEqual(body["this sector's position as the guide prints it"], [DINOSSAUROS_AT[0]['where']])
        p1, p2 = body['parkings']['P1'], body['parkings']['P2']
        self.assertEqual(p1['what'], "a parking symbol (P) printed on the guide's map, page 3, at (38.758763, -9.428349)")
        self.assertTrue(400 < p1['metresFromTheSector'] < 520 and 120 < p2['metresFromTheSector'] < 220, (p1, p2))
        self.assertEqual(body['claims'][1]['parking']['metresFromTheSector'], p2['metresFromTheSector'])
        self.assertIn('a parking symbol (P) printed on the guide', access.VERIFY_PROMPT)

    def test_a_labelled_source_s_verify_input_is_unchanged_but_for_the_distances(self):
        claims = [{'id': 'K0', 'kind': 'parking_match', 'quote': QUOTE, 'parking': 'P1', 'sharedFrom': 'area São Pedro'}]
        before = self.body(LABELLED, claims)
        after = self.body(LABELLED, claims, evidence=access.VERIFY_EVIDENCE, sectorAt=DINOSSAUROS_AT)
        self.assertNotIn('what', after['parkings']['P1'])
        distance = after['parkings']['P1'].pop('metresFromTheSector')
        self.assertGreater(distance, 0)
        after.pop("this sector's position as the guide prints it")
        after['claims'][0]['parking'] = {k: v for k, v in after['claims'][0]['parking'].items() if k != 'metresFromTheSector'}
        before['claims'][0]['parking'] = {k: v for k, v in before['claims'][0]['parking'].items() if k != 'metresFromTheSector'}
        self.assertEqual(before, after)

    def test_without_a_printed_position_or_symbol_nothing_is_added(self):
        claims = [{'id': 'K0', 'kind': 'parking_match', 'quote': QUOTE, 'parking': 'P1'}]
        body = self.body(LABELLED, claims)
        self.assertNotIn("this sector's position as the guide prints it", body)
        self.assertEqual(set(body['parkings']['P1']), {'name', 'where', 'of'})


class RejectedSymbolClaimsAreAskedOnceMore(unittest.TestCase):
    class Rows(list):
        def fetchall(self):
            return list(self)

    def db(self, rounds):
        rows = self.Rows(rounds)

        class Db:
            def execute(self, sql, params=None):
                return rows
        return Db()

    def asked(self):
        return [{'id': 'K0P1', 'parking': 'P1'}, {'id': 'K0P2', 'parking': 'P2'}]

    def test_a_rejected_symbol_claim_is_asked_again_with_the_new_evidence_once(self):
        row = {'version_id': 'v', 'input_key': 'key'}
        old = {'input': {'claims': self.asked()}, 'receipt': {'checks': [{'claim': 'K0P1', 'verdict': 'rejected', 'reason': 'x'},
                                                                         {'claim': 'K0P2', 'verdict': 'rejected', 'reason': 'x'}]}}
        again = access.rejected_under_older_evidence(self.db([old]), row, context(SYMBOLS), self.asked())
        self.assertEqual([c['id'] for c in again], ['K0P1', 'K0P2'])
        newer = {'input': {'claims': self.asked(), 'evidence': access.VERIFY_EVIDENCE},
                 'receipt': {'checks': [{'claim': 'K0P1', 'verdict': 'rejected', 'reason': 'x'}]}}
        self.assertEqual(access.rejected_under_older_evidence(self.db([old, newer]), row, context(SYMBOLS), self.asked()), [])

    def test_a_labelled_pin_s_rejection_stands_and_an_open_round_waits(self):
        row = {'version_id': 'v', 'input_key': 'key'}
        old = {'input': {'claims': [{'id': 'K0', 'parking': 'P1'}]}, 'receipt': {'checks': [{'claim': 'K0', 'verdict': 'rejected', 'reason': 'x'}]}}
        self.assertEqual(access.rejected_under_older_evidence(self.db([old]), row, context(LABELLED), [{'id': 'K0', 'parking': 'P1'}]), [])
        open_round = {'input': {'claims': self.asked()}, 'receipt': None}
        self.assertEqual(access.rejected_under_older_evidence(self.db([open_round]), row, context(SYMBOLS), self.asked()), [])

    def test_a_confirmed_claim_is_never_asked_again(self):
        row = {'version_id': 'v', 'input_key': 'key'}
        rounds = [{'input': {'claims': self.asked()}, 'receipt': {'checks': [{'claim': 'K0P1', 'verdict': 'rejected', 'reason': 'x'},
                                                                             {'claim': 'K0P2', 'verdict': 'confirmed', 'reason': 'x'}]}}]
        self.assertEqual([c['id'] for c in access.rejected_under_older_evidence(self.db(rounds), row, context(SYMBOLS), self.asked())],
                         ['K0P1'])


if __name__ == '__main__':
    unittest.main()
