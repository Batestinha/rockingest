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


class RefusedIsNotAbsent(unittest.TestCase):
    def test_a_kind_kept_empty_but_refused_keeps_its_earlier_facts(self):
        source = inspect.getsource(access.apply)
        self.assertIn("unread = sorted(field for field, kind in RETIRED_KINDS.items() if not kept.get(kind)", source)
        self.assertIn('AND NOT f.field=ANY(%s)', source)
        self.assertEqual(access.RETIRED_KINDS, {'served_by_parking': 'parkings', 'approach_route': 'approaches'})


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
