"""A reading that refused what the guide says never erases the sector's earlier access (Monte da Cruz, 2026-11-20)."""
import inspect
import unittest

from rockingest_engine import sector_access as access

LINES = ['7 minutes from park A / 4 minutes from park B.',
         'A - Same access as Dinossauros, but keep walking another 200m on the dirt road.',
         'Overhangs with crimps and pockets.', 'Landing mostly good.', 'B - From Malveira drive for about 1km.']


class ElidedAcrossLines(unittest.TestCase):
    def test_an_elision_joining_the_end_of_one_line_to_the_next_is_the_guides_words(self):
        self.assertTrue(access.quoted('7 minutes from park A ... A - Same access as Dinossauros, but keep walking another 200m', LINES))

    def test_parts_far_apart_out_of_order_or_invented_are_not(self):
        self.assertFalse(access.quoted('A - Same access as Dinossauros ... 7 minutes from park A', LINES), 'out of order')
        self.assertFalse(access.quoted('7 minutes from park A ... B - From Malveira drive for about 1km', LINES), 'four lines apart')
        self.assertFalse(access.quoted('7 minutes from park A ... walk up the stairs to the boulders', LINES), 'not said')

    def test_within_one_line_as_before(self):
        self.assertTrue(access.quoted('A - Same access as Dinossauros ... another 200m on the dirt road', LINES))


class AWalkingTimeHeadingJoinsItsWalk(unittest.TestCase):
    """Train 16a (2026-11-21): the sector heading's walking time and its directions paragraph are different lines, often pages
    apart; 41 such quotes in 17 sources were refused and their sectors' climbs held on sector_access_incomplete."""
    DINOSSAUROS = ['4 minutes from the park.',
                   'A - From Malveira towards Lagoa Azul by Estrada da Serra (N9-1), drive for about 3km and park the car at the designated parking lot.',
                   'B - From Malveira towards Alcabideche on N247-5 drive for 1.7km and park the car on the parking lot 100m before the N9-1 junction.',
                   'From the parking lot, walk for 250m on the dirt road to get to the boulders.']

    def test_dinossauros_heading_on_page_two_joins_its_walk_on_page_three(self):
        self.assertTrue(access.quoted('4 minutes from the park. ... From the parking lot, walk for 250m on the dirt road to get to the '
                                      'boulders.', self.DINOSSAUROS))

    def test_four_dots_are_an_elision(self):
        lines = ['10 minutes from parking P2.', 'From P2, pass the gate and walk for about 600m on the dirt road.']
        self.assertTrue(access.quoted('10 minutes from parking P2....From P2, pass the gate and walk for about 600m', lines))
        self.assertTrue(access.quoted('Estacionar no parque junto ao forte....o sector fica à esquerda',
                                      ['Estacionar no parque junto ao forte. Seguir o trilho; o sector fica à esquerda.']))

    def test_another_parking_s_walking_time_never_joins_this_walk(self):
        lines = ['15 minutes from parking P2.', 'Overhangs.', 'Landings.', 'Sit starts.', 'From P1, take the dirt road uphill for 350m.']
        self.assertFalse(access.quoted('15 minutes from parking P2 ... From P1, take the dirt road uphill', lines))
        self.assertFalse(access.quoted('7 minutes from park A ... B - From Malveira drive for about 1km', LINES), 'route B is not park A')
        self.assertTrue(access.quoted('15 minutes from parking P2 ... From P2, take the dirt road uphill',
                                      ['15 minutes from parking P2.', 'Overhangs.', 'Landings.', 'From P2, take the dirt road uphill for 350m.']))

    def test_a_walking_time_closing_the_quote_joins_its_walk_too(self):
        # Satã-Satã, 2026-11-22: the area's directions and the map's label first, the sector's own walking time last.
        lines = ['Campo Base N >', 'From Malveira da Serra towards Lagoa Azul, drive for about 3km on Estrada da Serra (N9-1) and park at '
                 'the Pedra Amarela Campo Base entrance.', 'From the Pedra Amarela Campo Base entrance, take the trail on the opposite side '
                 'of the road N9-1. After 120m take the right path. After 180m you arrive to a dirt road and the boulders are on the slope '
                 'behind.', 'P 300m >', '< Obélix', '< Peter Pan (200m)', '< Satã-Satã (60m)', '4 minutes from the parking.']
        self.assertTrue(access.quoted('From the Pedra Amarela Campo Base entrance, take the trail on the opposite side of the road N9-1. '
                                      'After 120m take the right path. After 180m you arrive to a dirt road and the boulders are on the '
                                      'slope behind. ... P 300m > ... 4 minutes from the parking.', lines))
        self.assertFalse(access.quoted('From the Pedra Amarela Campo Base entrance, take the trail ... 9 minutes from the parking.', lines),
                         'a walking time the guide does not print')
        self.assertFalse(access.quoted('Overhangs with crimps and pockets on the slope ... 4 minutes from the parking.',
                                       lines + ['Overhangs with crimps and pockets.']), 'words not in its lines')
        other = ['15 minutes from parking P2.', 'Overhangs.', 'From P1, take the dirt road uphill for 350m.']
        self.assertFalse(access.quoted('From P1, take the dirt road uphill ... 15 minutes from parking P2', other), 'another parking\'s time')

    def test_only_a_walking_time_heading_joins_from_afar(self):
        far = ['Overhangs with crimps and pockets.', 'Landing mostly good.', 'Sit starts.', 'Morning sun.',
               'From the parking lot, walk for 250m on the dirt road.']
        self.assertFalse(access.quoted('Overhangs with crimps and pockets. ... From the parking lot, walk for 250m', far))
        self.assertFalse(access.quoted('4 minutes from the park. ... walk up the stairs to the boulders', self.DINOSSAUROS), 'not said')


class RefusedIsNotAbsent(unittest.TestCase):
    def test_a_kind_kept_empty_but_refused_keeps_its_earlier_facts(self):
        source = inspect.getsource(access.apply)
        self.assertIn("unread = sorted(field for field, kind in RETIRED_KINDS.items() if not kept.get(kind)", source)
        self.assertIn('AND NOT f.field=ANY(%s)', source)
        self.assertEqual(access.RETIRED_KINDS, {'served_by_parking': 'parkings', 'approach_route': 'approaches'})


class PrintedParkingDistance(unittest.TestCase):
    quote = '1 minute from the parking. ... < P 50m'

    def setUp(self):
        self.lines = [{'subject': 'Peninha Nova', 'field': 'access', 'page': page, 'text': text}
                      for page, text in [('heading', '1 minute from the parking.'), ('map', '< Cabo da Roca (N247)'),
                                         ('other', 'Kalash 200m >'), ('map', '< P 50m')]]
        self.context = {'sector': {'name': 'Peninha Nova', 'key': 'nova'}, 'said': self.lines,
                        'parkings': {'P1': {'name': 'Place P', 'basis': 'printed', 'point': [-9.46, 38.77]}}}
        self.approach = {'quote': self.quote, 'parking': None, 'metres': 50, 'minutes': 1}

    def test_current_and_previously_refused_readings_keep_the_citation_and_owe_the_parking_check(self):
        texts = [line['text'] for line in self.lines]
        reading = {'parkings': [], 'approaches': [self.approach], 'tide': []}
        self.assertEqual(access.checked(reading, texts, context=self.context), (reading, []))
        empty, refused = access.checked(reading, texts)
        self.assertEqual(access.recovered_quotes(self.context, {'reading': empty, 'refused': refused}), (reading, []))
        self.assertIs(access._line_of(self.context, self.quote), self.lines[0])
        self.assertIn('A0P1', [claim['id'] for claim in access.claims(self.context, reading)])

    def test_distance_direction_and_sector_must_match_the_print(self):
        for quote in (self.quote.replace('50m', '500m'), self.quote.replace('< P 50m', 'P 50m >'), '< P 50m'):
            self.assertIsNone(access.parking_distance_citation(self.context, quote))
        for other in ({'subject': 'Kalash'}, {'shared': 'area Peninha'}, {'field': 'description'}, {'page': None}):
            lines = [*self.lines[:-1], {**self.lines[-1], **other}]
            self.assertIsNone(access.parking_distance_citation({**self.context, 'said': lines}, self.quote))

    def test_conflicting_arrows_or_ambiguous_parkings_stay_unresolved(self):
        lines = [*self.lines, {**self.lines[-1], 'text': '< P 150m'}]
        self.assertIsNone(access.parking_distance_citation({**self.context, 'said': lines}, self.quote))
        parking = self.context['parkings']['P1']
        for parks in ({}, {'P1': {**parking, 'basis': 'geocoded_landmark'}}, {'P1': parking, 'P2': parking}):
            self.assertIsNone(access.parking_distance_citation({**self.context, 'parkings': parks}, self.quote))


if __name__ == '__main__':
    unittest.main()


class RecoveredWithoutReading(unittest.TestCase):
    CONTEXT = {'sector': {'key': 'mdc', 'subject': 's', 'name': 'Monte da Cruz'},
               'said': [{'field': 'access', 'subject': 's', 'text': t} for t in LINES], 'parkings': {}}

    def test_a_quote_refused_before_the_fix_is_kept_and_an_invented_one_stays_refused(self):
        good = {'quote': '7 minutes from park A ... A - Same access as Dinossauros, but keep walking another 200m', 'parking': None,
                'minutes': 7, 'metres': None, 'steepness': None, 'safety': None}
        bad = {'quote': 'walk up the stairs to the boulders', 'parking': None}
        receipt = {'reading': {'parkings': [], 'approaches': [], 'tide': []},
                   'refused': [{'kind': 'approaches', 'claim': good, 'reason': access.REFUSED_QUOTE},
                               {'kind': 'approaches', 'claim': bad, 'reason': access.REFUSED_QUOTE}]}
        reading, refused = access.recovered_quotes(self.CONTEXT, receipt)
        self.assertEqual(reading['approaches'], [good])
        self.assertEqual([r['claim'] for r in refused], [bad])

    def test_nothing_to_recover_returns_the_same_reading(self):
        receipt = {'reading': {'parkings': [], 'approaches': [], 'tide': []}, 'refused': []}
        self.assertIs(access.recovered_quotes(self.CONTEXT, receipt)[0], receipt['reading'])
