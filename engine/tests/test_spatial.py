import unittest

from rockingest_engine import spatial


def raw(**changes):
    value = {key: None for key in spatial.RAW_PROPERTIES}
    value.update(basis='printed_coordinates', role='area_reference', coordinateText='38.5 N, 9.25 O', sourceDatum='WGS84')
    return {**value, **changes}


class SourceSpatialTests(unittest.TestCase):
    def test_conflicting_datum_does_not_produce_a_plausible_point(self):
        result=spatial.normalize(raw(sourceCrs='EPSG:3763',sourceDatum='WGS84',sourceAxisOrder='easting_northing',coordinateText='0, 0'))
        self.assertIsNone(result['geometry'])
        self.assertEqual(result['issues'],['source_crs_and_datum_conflict'])

    def test_stated_decimal_precision_is_not_positional_accuracy(self):
        result=spatial.observation(raw(precisionText='6 casas decimais'),'source:sector','sector')
        self.assertEqual(result['sourcePrecision']['unit'],'decimal_places')
        self.assertEqual(result['sourcePrecision']['value'],6)
        self.assertIsNone(result['positionalUncertainty'])

    def test_portuguese_sector_coordinates_have_no_invented_precision(self):
        result = spatial.normalize(raw())
        self.assertEqual(result['geometry'], {'type': 'Point', 'coordinates': [-9.25, 38.5]})
        self.assertEqual(result['raw']['role'], 'area_reference')
        self.assertIsNone(result['sourcePrecisionMeters'])
        self.assertIsNone(result['uncertaintyMeters'])
        self.assertEqual(result['axisOrder'], 'longitude_latitude')

    def test_decimal_axis_order_is_never_guessed(self):
        result = spatial.normalize(raw(coordinateText='38.5,-9.25'))
        self.assertEqual(result['status'], 'unresolved')
        self.assertIsNone(result['geometry'])
        result = spatial.normalize(raw(coordinateText='38.5,-9.25', sourceAxisOrder='latitude_longitude'))
        self.assertEqual(result['geometry']['coordinates'], [-9.25, 38.5])

    def test_an_unstated_datum_is_assumed_and_says_so(self):
        result = spatial.normalize(raw(sourceDatum=None))
        self.assertEqual(result['status'], 'normalized')
        self.assertEqual(result['assumptions'], ['wgs84_datum_assumed'])
        self.assertEqual(result['issues'], ['wgs84_datum_assumed'])
        self.assertEqual(result['raw']['coordinateText'], '38.5 N, 9.25 O')

    def test_dms_and_source_accuracy_are_separate(self):
        result = spatial.normalize(raw(coordinateText='38° 30\' 0" N, 9° 15\' 0" W',
                                      precisionText='1 m', uncertaintyText='± 150 m', extentText='1 km'))
        self.assertEqual(result['geometry']['coordinates'], [-9.25, 38.5])
        self.assertEqual(result['sourcePrecisionMeters'], 1)
        self.assertEqual(result['uncertaintyMeters'], 150)
        self.assertEqual(result['raw']['extentText'], '1 km')

    def test_camera_centre_does_not_become_a_location(self):
        result = spatial.normalize(raw(basis='map_link', coordinateText='https://www.google.com/maps/@38.5,-9.25,15z'))
        self.assertIsNone(result['geometry'])
        self.assertEqual(result['linkSemantics'], 'camera_center')
        result = spatial.normalize(raw(basis='map_link', coordinateText='https://maps.google.com/?q=38.5,-9.25', sourceDatum=None))
        self.assertEqual(result['geometry']['coordinates'], [-9.25, 38.5])

    def test_relative_location_is_retained_without_geocoding(self):
        result = spatial.normalize(raw(basis='relative_description', coordinateText=None, relativeLocation='Below the parking area.'))
        self.assertEqual(result['status'], 'unresolved')
        self.assertIsNone(result['geometry'])
        self.assertEqual(result['raw']['relativeLocation'], 'Below the parking area.')

    def test_portugal_projected_origin_uses_declared_axes(self):
        result = spatial.normalize(raw(sourceCrs='EPSG:3763', sourceDatum=None,
                                       coordinateText='0,0', sourceAxisOrder='easting_northing'))
        self.assertEqual(result['status'], 'normalized', result['issues'])
        self.assertAlmostEqual(result['geometry']['coordinates'][0], -8.133108333, places=6)
        self.assertAlmostEqual(result['geometry']['coordinates'][1], 39.668258333, places=6)
        self.assertEqual(result['sourceCrs'], 'EPSG:3763')
        self.assertTrue(result['transform']['projVersion'])

    def test_utm_requires_zone_hemisphere_and_datum(self):
        self.assertEqual(spatial.crs_identifier(raw(sourceCrs='UTM zone 29N')), 'EPSG:32629')
        self.assertIsNone(spatial.crs_identifier(raw(sourceCrs='UTM zone 29N', sourceDatum=None)))
        result = spatial.normalize(raw(sourceCrs='UTM zone 29N', coordinateText='500000,0', sourceAxisOrder='easting_northing'))
        self.assertAlmostEqual(result['geometry']['coordinates'][0], -9)
        self.assertAlmostEqual(result['geometry']['coordinates'][1], 0)

    def test_explicit_geometry_preserves_extent_and_coordinate_order(self):
        result = spatial.normalize(raw(basis='source_geometry', coordinateText=None, sourceAxisOrder='latitude_longitude',
            geometryText='{"type":"Polygon","coordinates":[[[38,-9],[38,-8],[39,-8],[38,-9]]]}'))
        self.assertEqual(result['geometry']['coordinates'][0], [[-9,38],[-8,38],[-8,39],[-9,38]])

    def test_geometry_rejects_extra_dimensions_and_open_rings(self):
        for geometry in ('{"type":"Point","coordinates":[38,-9,10]}',
                         '{"type":"Polygon","coordinates":[[[38,-9],[38,-8],[39,-8],[39,-9]]]}'):
            result = spatial.normalize(raw(basis='source_geometry', geometryText=geometry, sourceAxisOrder='latitude_longitude'))
            self.assertEqual(result['status'], 'unresolved')
            self.assertIsNone(result['geometry'])

    def test_raw_metadata_must_be_cited(self):
        self.assertEqual(spatial.literal_issues(raw(), '38.5 N, 9.25 O'), ['sourceDatum'])
        self.assertEqual(spatial.literal_issues(raw(), 'WGS84 38.5 N, 9.25 O'), [])
        self.assertEqual(spatial.literal_issues(raw(), '', visual=True), [])

    def test_malformed_source_never_becomes_zero_location(self):
        for text in ('unknown', '999 N, 9 W', '38° 60\' N, 9° 0\' W'):
            result = spatial.normalize(raw(coordinateText=text))
            self.assertEqual(result['status'], 'unresolved')
            self.assertIsNone(result['geometry'])


if __name__ == '__main__':
    unittest.main()
