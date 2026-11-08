import unittest

from rockingest_engine import coordinate_axes, spatial


def observation(text, crs=None, datum=None):
    raw = {key: None for key in spatial.RAW_PROPERTIES}
    raw.update(basis='printed_coordinates', role='parking', coordinateText=text, sourceCrs=crs, sourceDatum=datum)
    return spatial.observation(raw, 'subject', 'place')


class SourceAxisOrderTests(unittest.TestCase):
    # Synthetic places: one printed in both forms establishes the convention.
    PAIRED = ['40°12\'36.0"N 8°24\'18.0"W | 40.210000, -8.405000', '40°12\'00.0"N\n8°24\'00.0"W']

    def test_paired_forms_establish_latitude_first(self):
        self.assertEqual(coordinate_axes.stated_axis_order(self.PAIRED), 'latitude_longitude')

    def test_paired_forms_establish_longitude_first(self):
        self.assertEqual(coordinate_axes.stated_axis_order(['40°12\'36.0"N 8°24\'18.0"W | -8.405000, 40.210000']), 'longitude_latitude')

    def test_no_pairs_or_disagreeing_pairs_establish_nothing(self):
        self.assertIsNone(coordinate_axes.stated_axis_order([]))
        self.assertIsNone(coordinate_axes.stated_axis_order(['(40.21, -8.405)', '40°12\'36.0"N 8°24\'18.0"W']))
        # The decimal form is far from the marked one in either order.
        self.assertIsNone(coordinate_axes.stated_axis_order(['40°12\'36.0"N 8°24\'18.0"W | 41.5, -7.1']))
        # Two pairs stating different conventions settle nothing.
        self.assertIsNone(coordinate_axes.stated_axis_order([
            '40°12\'36.0"N 8°24\'18.0"W | 40.210000, -8.405000', '40°12\'00.0"N 8°24\'00.0"W | -8.400000, 40.200000']))

    def test_a_bare_pair_is_still_never_guessed(self):
        value = observation('(40.215000, -8.401000)')
        self.assertIsNone(value['normalized'])
        self.assertIsNone(coordinate_axes.upgraded({**value, 'raw': {**value['raw']}}, None))

    def test_a_bare_pair_is_read_in_the_established_order_and_says_so(self):
        value = coordinate_axes.upgraded(observation('(40.215000, -8.401000)'), 'latitude_longitude')
        self.assertEqual(value['normalized']['geometry'], {'type': 'Point', 'coordinates': [-8.401, 40.215]})
        self.assertEqual(value['raw']['coordinateText'], '(40.215000, -8.401000)')
        self.assertEqual(value['raw']['axisOrder'], 'latitude_longitude')
        self.assertEqual(value['raw']['datum'], 'WGS84')
        self.assertIn('wgs84_datum_assumed', value['normalization']['warnings'])
        self.assertIn(coordinate_axes.WARNING, value['normalization']['warnings'])
        self.assertEqual(value['role'], 'parking')
        swapped = coordinate_axes.upgraded(observation('(-8.401000, 40.215000)'), 'longitude_latitude')
        self.assertEqual(swapped['normalized']['geometry']['coordinates'], [-8.401, 40.215])

    def test_an_order_already_recorded_for_the_text_stands(self):
        # Earlier readings kept the stated order in raw.axisOrder but could not read it without a stated CRS.
        value = observation('(40.215000, -8.401000)')
        value['raw']['axisOrder'] = 'latitude_longitude'
        for order in (None, 'longitude_latitude'):
            result = coordinate_axes.upgraded(value, order)
            self.assertEqual(result['normalized']['geometry']['coordinates'], [-8.401, 40.215])
            self.assertNotIn(coordinate_axes.WARNING, result['normalization']['warnings'])

    def test_typeset_and_run_together_forms_are_read(self):
        for text in ('40°12’36.0”N 8°24’18.0”W', '40°12\'36.0"N8°24\'18.0"W'):
            value = observation(text)
            for got, want in zip(value['normalized']['geometry']['coordinates'], [-8.405, 40.21]):
                self.assertAlmostEqual(got, want, places=9, msg=text)
            self.assertEqual(value['raw']['coordinateText'], text)
        self.assertEqual(coordinate_axes.stated_axis_order(['40°12’36.0”N 8°24’18.0”W | 40.210000, -8.405000']), 'latitude_longitude')

    def test_a_stated_projected_crs_is_not_overridden(self):
        value = observation('(40.215000, -8.401000)', crs='EPSG:3763')
        self.assertIsNone(coordinate_axes.upgraded(value, 'latitude_longitude'))


if __name__ == '__main__':
    unittest.main()
