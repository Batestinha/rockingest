import inspect
import math
import unittest

from rockingest_engine import place_positions as positions, spatial

WIDTH,HEIGHT=840,1191
# Page 13 of Baia do Mexilhoeiro, read off the page: labels, scale bar and north arrow.
PAGE={'isMap':True,'notes':'','controls':[
    {'coordinateText':'38°41\'33.1"N 9°26\'03.6"W','x':330/WIDTH,'y':650/HEIGHT},
    {'coordinateText':'38°41\'31.9"N 9°26\'02.6"W','x':665/WIDTH,'y':752/HEIGHT}],
    'scaleBar':{'x1':640/WIDTH,'y1':982/HEIGHT,'x2':717/WIDTH,'y2':982/HEIGHT},'scaleBarMetres':10,
    'north':{'x1':678/WIDTH,'y1':918/HEIGHT,'x2':648/WIDTH,'y2':892/HEIGHT}}


def metres(a,b):
    return math.hypot((a[0]-b[0])*111320*math.cos(math.radians(a[1])),(a[1]-b[1])*110540)


class FitTests(unittest.TestCase):
    def test_a_real_sketch_fits_its_printed_coordinates_within_ten_metres(self):
        located,reason=positions.fit(PAGE,WIDTH,HEIGHT)
        self.assertIsNone(reason)
        self.assertLess(located['residual'],10)
        self.assertEqual(located['uncertainty'],10.0)
        self.assertLess(metres(located['locate'](330/WIDTH,650/HEIGHT),(-(9+26/60+3.6/3600),38+41/60+33.1/3600)),10)

    def test_one_coordinate_with_scale_and_north_is_enough(self):
        located,_=positions.fit({**PAGE,'controls':PAGE['controls'][:1]},WIDTH,HEIGHT)
        self.assertEqual(located['controls'],1)
        ten_metres=located['locate'](407/WIDTH,650/HEIGHT),located['locate'](330/WIDTH,650/HEIGHT)
        self.assertAlmostEqual(metres(*ten_metres),10,delta=.2)

    def test_north_arrow_turns_the_page(self):
        # The arrow points up and left, so moving along it must head north.
        located,_=positions.fit(PAGE,WIDTH,HEIGHT)
        tail,head=located['locate'](.8,.75),located['locate'](.76,.72)
        self.assertGreater(head[1],tail[1])

    def test_two_coordinates_alone_fix_scale_and_rotation(self):
        located,_=positions.fit({**PAGE,'scaleBar':None,'scaleBarMetres':None,'north':None},WIDTH,HEIGHT)
        self.assertLess(located['residual'],.5)
        self.assertEqual(located['method'],'printed coordinates only')

    def test_unusable_pages_say_why_and_are_never_guessed(self):
        self.assertEqual(positions.fit({**PAGE,'isMap':False},WIDTH,HEIGHT)[1],'not_a_map')
        self.assertEqual(positions.fit({**PAGE,'controls':[]},WIDTH,HEIGHT)[1],'no_readable_coordinates')
        lone={**PAGE,'controls':PAGE['controls'][:1],'north':None}
        self.assertEqual(positions.fit(lone,WIDTH,HEIGHT)[1],'needs_scale_bar_and_north_arrow_or_two_coordinates')
        far={**PAGE,'controls':[PAGE['controls'][0],{**PAGE['controls'][1],'coordinateText':'38°42\'31.9"N 9°26\'02.6"W'}]}
        self.assertIn('disagree',positions.fit(far,WIDTH,HEIGHT)[1])


class TextAnchorTests(unittest.TestCase):
    PAGE={'geometry':{'layers':[{'text':'Bikini 38°41\'35.6"N 9º26\'06.5"W','spans':[
        {'start':0,'end':6,'box':{'x':.1,'y':.1,'width':.1,'height':.1}},
        {'start':7,'end':19,'box':{'x':.5,'y':.2,'width':.1,'height':.02}},
        {'start':20,'end':31,'box':{'x':.5,'y':.24,'width':.1,'height':.02}}]}]}}

    def test_a_coordinate_uses_its_text_position_over_the_models_reading(self):
        position=positions.anchored({'coordinateText':'38°41\'35.6"N 9°26\'06.5"W','x':.9,'y':.9},self.PAGE)
        self.assertAlmostEqual(position['x'],.55);self.assertAlmostEqual(position['y'],.23)

    def test_a_coordinate_missing_from_the_text_keeps_the_models_reading(self):
        self.assertIsNone(positions.anchored({'coordinateText':'38°41\'39.9"N 9°26\'06.5"W','x':.9,'y':.9},self.PAGE))
        self.assertIsNone(positions.anchored({'coordinateText':'38.69 N, 9.43 W','x':.9,'y':.9},self.PAGE))


class PrintedCoordinateTests(unittest.TestCase):
    def raw(self,text,basis='printed_coordinates'):
        return {'basis':basis,'coordinateText':text,'sourceCrs':None,'sourceDatum':None,'sourceAxisOrder':None,'role':'area_reference',
                'geometryText':None,'precisionText':None,'uncertaintyText':None,'extentText':None,'relativeLocation':None}

    def test_explicit_hemispheres_are_read_and_the_assumption_is_recorded(self):
        value=spatial.observation(self.raw('38°41\'33.1"N\n9°26\'03.6"W'),'s','sector')
        self.assertAlmostEqual(value['normalized']['geometry']['coordinates'][1],38.69253,places=4)
        self.assertEqual(value['raw']['datum'],'WGS84')
        self.assertIn('wgs84_datum_assumed',value['normalization']['warnings'])
        self.assertEqual(value['raw']['coordinateText'],'38°41\'33.1"N\n9°26\'03.6"W')

    def test_a_printed_pair_of_forms_uses_the_one_with_hemispheres(self):
        value=spatial.observation(self.raw('38°41\'38.8"N 9°26\'08.1"W | 38.694108, -9.435589'),'s','area')
        self.assertAlmostEqual(value['normalized']['geometry']['coordinates'][0],-9.43558,places=3)

    def test_a_bare_pair_stays_unread(self):
        self.assertIsNone(spatial.observation(self.raw('38.694108, -9.435589'),'s','area')['normalized'])

    def test_a_saved_earth_view_is_an_approximate_position(self):
        value=spatial.observation(self.raw('https://earth.google.com/web/@38.7655,-9.4897,44a,160d,35y','map_link'),'s','sector')
        self.assertEqual(value['normalized']['geometry']['coordinates'],[-9.4897,38.7655])
        self.assertIn('approximate_center_of_saved_map_view',value['normalization']['warnings'])


class WiringTests(unittest.TestCase):
    def test_the_live_maintenance_path_schedules_positions(self):
        from rockingest_engine import workflows
        source=inspect.getsource(workflows.maintain_once)
        self.assertLess(source.index('schedule_place_positions(db)'),source.index("enqueue(db, 'maintain'"))


class OneSourceNeverStopsThePass(unittest.TestCase):
    def test_a_source_that_fails_leaves_the_others_running(self):
        calls = []
        class Result:
            def __init__(self, rows): self.rows = rows
            def fetchone(self): return {'paused': False}
            def fetchall(self): return self.rows
        class Db:
            def execute(self, sql, *args): return Result([{'id': 'a'}, {'id': 'b'}])
            def transaction(self):
                class Scope:
                    def __enter__(self): return self
                    def __exit__(self, *args): return False
                return Scope()
        def one(db, version, paused):
            calls.append(version['id'])
            if version['id'] == 'a':
                raise ValueError('this source only')
        original, positions._schedule_version = positions._schedule_version, one
        try:
            with self.assertLogs(positions.__name__, 'ERROR'):
                positions.schedule(Db())
        finally:
            positions._schedule_version = original
        self.assertEqual(calls, ['a', 'b'])

    def test_a_source_nobody_has_uploaded_or_approved_has_nothing_to_deliver(self):
        class Result:
            def fetchone(self): return {'actor': None}
        class Db:
            def execute(self, *args): return Result()
        self.assertIsNone(positions.deliver(Db(), {'id': 'v', 'source_id': 's'}, [{'id': 'f'}], 'why'))


class SketchSpreading(unittest.TestCase):
    def test_boulders_without_a_known_place_do_not_sit_on_one_point(self):
        self.assertEqual(len({positions.spread(-8.13, 40.69, index) for index in range(30)}), 30)


class MapsAnchoredByTheirOwnBoulders(unittest.TestCase):
    # An invented map: north up, 0.5 metres to a pixel, on a 1000 by 1000 page.
    @staticmethod
    def anchor(x, y, noise=0.0):
        return ((x, y), (-9.0 + (x * 1000 * .5 + noise) / (111320 * math.cos(math.radians(38))), 38.0 - y * 1000 * .5 / 110540))

    def test_three_anchors_place_the_rest_of_the_map_and_say_how_good_that_is(self):
        fitted = positions.fit_from_anchors([self.anchor(.2, .2), self.anchor(.8, .3), self.anchor(.5, .9)], 1000, 1000)
        lon, lat = fitted['locate'](.5, .5)
        self.assertAlmostEqual(lon, self.anchor(.5, .5)[1][0], places=6)
        self.assertAlmostEqual(lat, self.anchor(.5, .5)[1][1], places=6)
        self.assertLess(fitted['uncertainty'], 15)

    def test_a_turned_map_works_too(self):
        turned = lambda x, y: ((y, 1 - x), self.anchor(x, y)[1])
        fitted = positions.fit_from_anchors([turned(.2, .2), turned(.8, .3), turned(.5, .9)], 1000, 1000)
        lon, lat = fitted['locate'](*turned(.5, .5)[0])
        self.assertAlmostEqual(lat, self.anchor(.5, .5)[1][1], places=6)

    def test_a_map_a_little_off_scale_is_kept_with_its_error_stated(self):
        fitted = positions.fit_from_anchors([self.anchor(.2, .2), self.anchor(.8, .3), self.anchor(.5, .9, 30), self.anchor(.1, .8)], 1000, 1000)
        self.assertGreater(fitted['uncertainty'], 15)
        self.assertLess(fitted['uncertainty'], positions.ANCHORED_LIMIT_METRES)

    def test_anchors_that_disagree_wildly_are_not_believed(self):
        self.assertIsNone(positions.fit_from_anchors([self.anchor(.2, .2), self.anchor(.8, .3), self.anchor(.5, .9, 4000)], 1000, 1000))

    def test_one_anchor_cannot_fix_scale_or_direction(self):
        self.assertIsNone(positions.fit_from_anchors([self.anchor(.2, .2)], 1000, 1000))


class ReadingAMapAgain(unittest.TestCase):
    def test_coordinates_a_little_off_scale_are_kept_rather_than_thrown_away(self):
        calibration = {'isMap': True, 'notes': '', 'scaleBar': {'x1': .1, 'y1': .95, 'x2': .2, 'y2': .95}, 'scaleBarMetres': 25, 'north': {'x1': .05, 'y1': .2, 'x2': .05, 'y2': .1},
                       'controls': [{'coordinateText': '38\u00b046\'00.0"N 9\u00b024\'30.0"W', 'x': .2, 'y': .8}, {'coordinateText': '38\u00b046\'08.0"N 9\u00b024\'30.0"W', 'x': .2, 'y': .2}, {'coordinateText': '38\u00b046\'04.0"N 9\u00b024\'18.0"W', 'x': .8, 'y': .5}]}
        located, reason = positions.fit(calibration, 1000, 1000)
        self.assertIsNone(reason)
        self.assertIn('not quite to scale', located['method'])

    def test_coordinates_far_from_agreeing_are_still_refused(self):
        calibration = {'isMap': True, 'notes': '', 'scaleBar': None, 'scaleBarMetres': None, 'north': None,
                       'controls': [{'coordinateText': '38\u00b046\'00.0"N 9\u00b024\'30.0"W', 'x': .2, 'y': .2}, {'coordinateText': '38\u00b046\'02.0"N 9\u00b024\'30.0"W', 'x': .2, 'y': .8}, {'coordinateText': '38\u00b056\'01.0"N 9\u00b014\'27.0"W', 'x': .8, 'y': .5}]}
        located, reason = positions.fit(calibration, 1000, 1000)
        self.assertIsNone(located)
        self.assertIn('disagree', reason)
