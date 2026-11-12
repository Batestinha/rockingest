import unittest

from rockingest_engine.roped_grades import aid_only, free_and_aid, french, printed_values, roman


class RopedGradeNotation(unittest.TestCase):
    """User decision 2026-11-12: a roped grade's scale may come from unambiguous notation, cited as derived."""

    def test_french_notation_is_a_french_route_grade(self):
        for printed in ('6a', '6a+', '7b+', '5c', '3c', '6c/6c+', '7a/+', '6b/c', '8a / 8a+'):
            self.assertTrue(french([printed]), printed)

    def test_roman_numerals_plain_digits_and_uncertain_readings_stay_unresolved(self):
        # UIAA and the Iberian Roman-numeral habit read IV+ and V differently; digits are shared by several scales.
        for printed in ('IV+', 'V', 'III ou IV', '5', '6-', '6A', '7B+', '6b?', '6b/A1', 'A1', 'Proj.', ''):
            self.assertFalse(french([printed]), printed)

    def test_every_value_must_be_french(self):
        self.assertTrue(french(['6a', '6a+']))
        self.assertFalse(french(['6a', 'V+']))
        self.assertFalse(french([]))

    def test_printed_values_reads_strings_and_source_alternatives(self):
        self.assertEqual(printed_values(' 6b+ '), ['6b+'])
        self.assertEqual(printed_values({'type': 'source_alternatives', 'value': None,
                                         'alternatives': [{'value': '6a'}, {'value': '6a+'}, {'value': None}]}), ['6a', '6a+'])
        self.assertEqual(printed_values({'type': 'source_alternatives', 'value': None, 'alternatives': []}), [])
        self.assertEqual(printed_values(None), [])

    def test_an_aid_grade_alone_is_an_aid_grade(self):
        for printed in ('A0', 'A1', ' A2 ', 'A3+', 'A5-'):
            self.assertTrue(aid_only(printed), printed)
        for printed in ('6b/A1', 'A6', 'a1', 'A1 (1 pas)', {'value': 'A1'}):
            self.assertFalse(aid_only(printed), printed)

    def test_roman_numerals_below_six(self):
        for printed in ('V+', 'IV', 'III+', 'IVº', 'IV+/V', ' V '):
            self.assertTrue(roman(printed), printed)
        for printed in ('VI', 'VI+', '6a', 'V+, IV', 'A1', 'v+', None):
            self.assertFalse(roman(printed), printed)

    def test_a_free_grade_with_an_aid_grade_states_both(self):
        for printed, expected in (('6b/A1', ('6b', 'A1')), ('A0/7a', ('7a', 'A0')), ('6c (A0)', ('6c', 'A0')),
                                  ('V+/A1', ('V+', 'A1')), (' 6b+ / A0 ', ('6b+', 'A0'))):
            self.assertEqual(free_and_aid(printed), expected, printed)
        # A qualifier, a third grade or two aid grades keep the cell as printed.
        for printed in ('6b/A1 (1 passo)', '6c/A1 (7a+/b)', 'A3+/A4', 'IV, V/A1', 'A1', '6b', '6b?/A1', None):
            self.assertIsNone(free_and_aid(printed), printed)


if __name__ == '__main__':
    unittest.main()
