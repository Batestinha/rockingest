import inspect
import math
import unittest
from unittest.mock import patch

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
        self.assertLess(source.index("catalogue_upkeep(db)"),source.index("enqueue(db, 'maintain'"))
        self.assertIn("'schedule_place_positions', schedule_place_positions)",inspect.getsource(workflows.catalogue_upkeep))


class OneSourceNeverStopsThePass(unittest.TestCase):
    def test_a_source_that_fails_leaves_the_others_running(self):
        calls = []
        class Result:
            def __init__(self, rows): self.rows = rows
            def fetchone(self): return {'paused': False}
            def fetchall(self): return self.rows
        class Db:
            def execute(self, sql, *args): return Result([{'id': 'a'}, {'id': 'b'}])
            def commit(self): pass
            def rollback(self): pass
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


class FacingPagesAndPrintedDistances(unittest.TestCase):
    """A sketch spread over two pages, and a page that prints how far places are instead of a scale bar."""
    LEFT={'page_id':'left','width':WIDTH,'height':HEIGHT,'calibration':{**PAGE,'controls':[]}}
    RIGHT={'isMap':True,'notes':'','controls':[PAGE['controls'][1]],'scaleBar':None,'scaleBarMetres':None,'north':None,
           'continuesFacingPage':True,'distanceLabels':[]}

    def test_the_right_page_of_a_spread_takes_the_left_pages_bar_and_arrow(self):
        self.assertEqual(positions.fit(self.RIGHT,WIDTH,HEIGHT)[1],'needs_scale_bar_and_north_arrow_or_two_coordinates')
        located,reason=positions.fit(self.RIGHT,WIDTH,HEIGHT,facing=self.LEFT)
        self.assertIsNone(reason)
        self.assertIn('facing page',located['method'])
        ten=located['locate'](742/WIDTH,752/HEIGHT),located['locate'](665/WIDTH,752/HEIGHT)
        self.assertAlmostEqual(metres(*ten),10,delta=.3)
        self.assertEqual(located['level'],'exact')

    def test_a_page_that_does_not_say_it_continues_borrows_nothing(self):
        alone={**self.RIGHT,'continuesFacingPage':False}
        self.assertIsNotNone(positions.fit(alone,WIDTH,HEIGHT,facing=self.LEFT)[1])

    def test_printed_distances_to_known_places_fix_the_scale(self):
        # One coordinate at the page centre, north up, "< Éden (350m)" printed 200 px west of it, and Éden
        # 550 m west of the coordinate: the drawing is at 1 m per pixel.
        lon,lat=-9.39,38.78
        eden=(lon-550/(111320*math.cos(math.radians(lat))),lat)
        page={'isMap':True,'notes':'','controls':[{'coordinateText':'38°46\'48.0"N 9°23\'24.0"W','x':.5,'y':.5,'beside':None}],
              'scaleBar':None,'scaleBarMetres':None,'north':{'x1':.1,'y1':.2,'x2':.1,'y2':.1},'continuesFacingPage':False,
              'distanceLabels':[{'text':'< Éden (350m)','target':'Éden','metres':350,'x':.5-200/1000,'y':.5}]}
        located,reason=positions.fit(page,1000,1000,targets={'eden':eden})
        self.assertIsNone(reason)
        self.assertIn('printed distances',located['method'])
        self.assertAlmostEqual(metres(located['locate'](.5,.5),located['locate'](.6,.5)),100,delta=5)
        self.assertIsNotNone(positions.fit(page,1000,1000,targets={})[1])


class RoughFitsSayHowSureTheyAre(unittest.TestCase):
    def test_a_rough_fit_grows_less_sure_away_from_its_anchor(self):
        from rockingest_engine import sketch_inference as sketch
        found=sketch.rough_placement({'name':'Sector','longitude':-9.4,'latitude':38.7,'uncertainty':100.0},1000,1000,{'x':.5,'y':.5},scale=1.0)
        located=positions.sketch_located(found)
        self.assertEqual(positions.uncertainty_at(located,.5,.5),100.0)
        self.assertAlmostEqual(positions.uncertainty_at(located,.9,.5),100+0.5*400,delta=2)
        value=positions.observation('','',None,-9.4,38.7,100.0,found['method'],level=found['level'])
        self.assertIn(positions.SKETCH_ONLY,value['normalization']['warnings'])
        self.assertTrue(value['positionalUncertainty']['method'].startswith('Sketch arrangement'))
        self.assertNotIn(positions.SKETCH_ONLY,positions.observation('','',None,-9.4,38.7,10.0,'bar')['normalization']['warnings'])

    def test_a_rough_fit_keeps_the_pages_north_arrow_and_scale_bar(self):
        from rockingest_engine import sketch_inference as sketch
        anchor={'name':'Sector','longitude':-9.4,'latitude':38.7,'uncertainty':100.0}
        # The arrow points left: moving right on the page heads south.
        found=sketch.rough_placement(anchor,1000,1000,{'x':.5,'y':.5},scale=2.0,north={'x1':.2,'y1':.1,'x2':.1,'y2':.1},scale_error=0.05)
        here,right=sketch.locator(found)(.5,.5),sketch.locator(found)(.6,.5)
        self.assertLess(right[1],here[1])
        self.assertAlmostEqual(metres(here,right),200,delta=2)
        self.assertEqual(found['scaleError'],0.05)
        guess=sketch._printed_guess({'scaleBar':{'x1':.1,'y1':.9,'x2':.2,'y2':.9},'scaleBarMetres':10,'north':None},1000,1000)
        self.assertAlmostEqual(guess['scale'],.1)
        drawn=sketch._printed_guess({'boulderWidths':[.04,.05,.06]},1000,1000)
        self.assertAlmostEqual(drawn['scale'],5/50)


class HumanPlacedAnchors(unittest.TestCase):
    """Boulders a person placed in the owner anchor the page that draws them; the engine supplies no point of its own."""
    GROUND = staticmethod(MapsAnchoredByTheirOwnBoulders.anchor)

    class Result:
        def __init__(self, rows): self.rows = rows
        def fetchone(self): return self.rows[0] if self.rows else None
        def fetchall(self): return self.rows

    def db(self, markers, printed=(), calibrations=()):
        marks = lambda key, x, y: ({'x': x - .02, 'y': y - .02}, {'x': x + .02, 'y': y + .02})
        bound = [{'subject_key': key, 'subject_id': 'subject-' + key, 'points': list(marks(key, x, y))} for key, x, y in markers]
        drawn = [{'id': key, 'page_id': 'p1', 'subject_key': key, 'source_label': key, 'value': {'label': key, 'geometry': {'points': list(marks(key, x, y))}}} for key, x, y in markers]
        found = [{'subject_key': key, 'points': list(marks(key, x, y)), 'coordinates': list(coordinates)} for key, x, y, coordinates in printed]
        result, calls = self.Result, []
        class Db:
            def execute(self, sql, *args):
                calls.append(sql)
                if 'FROM versions WHERE id=' in sql: return result([{'source_id': 'source-1'}])
                if 'source_entity_bindings' in sql: return result(bound)
                if "'printed_coordinates','map_link'" in sql: return result(found)
                if 'FROM source_map_calibrations c JOIN pages p' in sql: return result(list(calibrations))
                if "f.field='map_position'" in sql: return result(drawn)
                raise AssertionError('unexpected query: ' + sql[:80])
        db = Db(); db.calls = calls
        return db

    def setUp(self):
        from rockingest_engine import human_positions
        self.human = human_positions
        human_positions.forget()
        self.addCleanup(human_positions.forget)

    @staticmethod
    def placed(point, uncertainty=None):
        return {'point': point, 'uncertainty': uncertainty, 'correctedAt': '2026-11-07T10:00:00Z'}

    def test_a_boulder_a_person_placed_anchors_its_page_over_what_the_guide_prints(self):
        db = self.db([('b1', .2, .2), ('b2', .8, .3), ('b3', .5, .9), ('b4', .1, .8)],
                     printed=[('b1', .2, .2, (-9.5, 38.5)), ('b4', .1, .8, self.GROUND(.1, .8)[1])])
        # Only a point with a known precision anchors: PRECISE (8 m) and APPROXIMATE within 25 m do; 26 m does not,
        # and a point placed with no stated precision (UNKNOWN, b4) never bends the map (user decision 2026-11-10).
        owner = {'subject-b1': self.placed(self.GROUND(.2, .2)[1], 8.0), 'subject-b2': self.placed(self.GROUND(.8, .3)[1], 25.0),
                 'subject-b3': self.placed(self.GROUND(.5, .9)[1], 26.0), 'subject-b4': self.placed((-9.0, 38.0)),
                 'subject-elsewhere': self.placed((-9.0, 38.0), 5.0)}
        with patch.object(self.human, 'fetch', return_value=owner) as fetch:
            anchors = positions.anchors_on_page(db, 'v1', 'p1')
        fetch.assert_called_once_with('source-1')
        self.assertEqual(anchors, [((.2, .2), self.GROUND(.2, .2)[1]), ((.8, .3), self.GROUND(.8, .3)[1]), ((.1, .8), self.GROUND(.1, .8)[1])])

    def test_trouble_reaching_the_owner_leaves_the_printed_anchors_and_raises_nothing(self):
        db = self.db([('b1', .2, .2)], printed=[('b1', .2, .2, (-9.5, 38.5))])
        with self.assertLogs('rockingest_engine.human_positions', level='WARNING'), patch.object(self.human, 'fetch', side_effect=RuntimeError('owner down')):
            self.assertEqual(positions.anchors_on_page(db, 'v1', 'p1'), [((.2, .2), (-9.5, 38.5))])
        self.assertEqual(self.human.corrected(db, 'v1'), {})

    def test_the_owner_is_asked_once_per_source_version_in_a_pass(self):
        db = self.db([('b1', .2, .2)])
        with patch.object(self.human, 'fetch', return_value={}) as fetch:
            positions.anchors_on_page(db, 'v1', 'p1'); positions.anchors_on_page(db, 'v1', 'p2')
            self.human.forget('v1'); positions.anchors_on_page(db, 'v1', 'p1')
        self.assertEqual(fetch.call_count, 2)

    def test_the_owners_list_is_checked_before_it_is_believed(self):
        class Response:
            is_success, content, status_code = True, b'{}', 200
            def __init__(self, body): self.body = body
            def json(self): return self.body
        good = {'sourceId': 'source-1', 'positions': [{'subjectId': 's', 'point': [-9.4, 38.7], 'uncertaintyMetres': None, 'correctedAt': 'now'}]}
        for body in [{'sourceId': 'other', 'positions': []}, {**good, 'positions': [{'subjectId': 's', 'point': [-9.4], 'uncertaintyMetres': None}]},
                     {**good, 'positions': [{'subjectId': 's', 'point': [-9.4, 38.7], 'uncertaintyMetres': -1}]}]:
            with patch('httpx.Client') as client, patch.dict('os.environ', {'ROCKDB_APPROVED_DELIVERY_ORIGIN': 'http://rockdb', 'ROCKDB_APPROVED_DELIVERY_TOKEN_FILE': '/dev/null'}):
                client.return_value.__enter__.return_value.get.return_value = Response(body)
                with self.assertRaises(RuntimeError):
                    self.human.fetch('source-1')
        with patch('httpx.Client') as client, patch.dict('os.environ', {'ROCKDB_APPROVED_DELIVERY_ORIGIN': 'http://rockdb', 'ROCKDB_APPROVED_DELIVERY_TOKEN_FILE': '/dev/null'}):
            client.return_value.__enter__.return_value.get.return_value = Response(good)
            self.assertEqual(self.human.fetch('source-1'), {'s': {'point': (-9.4, 38.7), 'uncertainty': None, 'correctedAt': 'now'}})
            self.assertEqual(client.return_value.__enter__.return_value.get.call_args[0][0], 'http://rockdb/v2/catalog/sources/source-1/corrected-positions')

    def test_two_hand_placed_boulders_refit_a_page_its_printed_coordinates_placed_exactly(self):
        page = {'page_id': 'p1', 'version_id': 'v1', 'width': 1000, 'height': 1000, 'geometry': None, 'number': 1, 'status': 'fitted', 'work_id': 'w', 'calibration': {'isMap': True}}
        db = self.db([('b1', .2, .2), ('b2', .8, .3), ('b3', .5, .9)], calibrations=[page])
        exact = {'locate': lambda x, y: (-9.9, 38.9), 'uncertainty': 10.0, 'residual': 1.0, 'method': 'printed', 'controls': 2, 'textAnchors': 0, 'level': 'exact'}
        owner = {'subject-b1': self.placed(self.GROUND(.2, .2)[1], 8.0), 'subject-b2': self.placed(self.GROUND(.8, .3)[1], 10.0)}
        with patch.object(positions, 'page_fit', return_value=(exact, None)), patch.object(self.human, 'fetch', return_value=owner):
            found = {marker['subject_key']: (lon, lat, located) for marker, lon, lat, located, _ in positions.located_markers(db, {'id': 'v1'})}
        self.assertEqual(set(found), {'b3'})  # the boulders people placed anchor the fit and are never moved by it
        self.assertLess(metres(found['b3'][:2], self.GROUND(.5, .9)[1]), 1)
        self.assertIn('2 of them placed by hand', found['b3'][2]['method'])
        # One hand-placed boulder is not enough to overrule a page placed exactly by what it prints.
        self.human.forget()
        with patch.object(positions, 'page_fit', return_value=(exact, None)), patch.object(self.human, 'fetch', return_value={'subject-b1': owner['subject-b1']}):
            found = {marker['subject_key']: (lon, lat) for marker, lon, lat, _, _ in positions.located_markers(db, {'id': 'v1'})}
        self.assertEqual(found['b3'], (-9.9, 38.9))


class OneHandPlacedBoulderHangsARoughSketch(HumanPlacedAnchors):
    """A rough sketch hangs on its sector and is mostly off by where it hangs (Boulder S, ±3 km): one boulder a person
    placed with a known precision moves the page onto that point. The others stay sketch positions, surer near it."""

    def located(self, owner):
        page = {'page_id': 'p1', 'version_id': 'v1', 'width': 1000, 'height': 1000, 'geometry': None, 'number': 1, 'status': 'fitted', 'work_id': 'w', 'calibration': {'isMap': True}}
        db = self.db([('b1', .2, .2), ('b2', .8, .3), ('b3', .5, .9)], calibrations=[page])
        off = lambda x, y: (self.GROUND(x, y)[1][0] + .01, self.GROUND(x, y)[1][1])  # hung ~870 m east of the truth
        rough = {'locate': off, 'uncertainty': 3000.0, 'residual': 0.0, 'method': 'the place named Vivendas', 'controls': 1,
                 'textAnchors': 0, 'level': 'rough', 'anchorPage': {'x': .5, 'y': .5}, 'scaleError': 0.35}
        self.human.forget()
        with patch.object(positions, 'page_fit', return_value=(rough, None)), patch.object(self.human, 'fetch', return_value=owner):
            return {marker['subject_key']: (lon, lat, located) for marker, lon, lat, located, _ in positions.located_markers(db, {'id': 'v1'})}

    def test_one_precise_boulder_moves_the_rest_and_narrows_their_doubt(self):
        found = self.located({'subject-b1': self.placed(self.GROUND(.2, .2)[1], 8.0)})
        self.assertEqual(set(found), {'b2', 'b3'})  # b1 is the anchor and is never re-stated
        self.assertLess(metres(found['b3'][:2], self.GROUND(.5, .9)[1]), 1)
        doubt = found['b3'][2]['uncertainty']
        self.assertEqual(found['b3'][2]['level'], 'rough')  # still a sketch position
        self.assertLess(doubt, 3000.0)
        self.assertAlmostEqual(doubt, 10.0 + positions.REHUNG_SCALE_ERROR * metres(self.GROUND(.2, .2)[1], self.GROUND(.5, .9)[1]), delta=2)
        self.assertIn('placed by hand', found['b3'][2]['method'])

    def test_a_boulder_placed_with_no_stated_precision_moves_nothing(self):
        found = self.located({'subject-b1': self.placed(self.GROUND(.2, .2)[1])})
        self.assertEqual(set(found), {'b1', 'b2', 'b3'})
        self.assertGreater(metres(found['b3'][:2], self.GROUND(.5, .9)[1]), 800)
        self.assertGreaterEqual(found['b3'][2]['uncertainty'], 3000.0)
