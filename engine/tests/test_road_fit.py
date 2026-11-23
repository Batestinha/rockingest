"""A sheet with its own scale bar and north arrow is fitted to the road it draws (train 20; sidecar-e7 2026-11-22: Pedra do Urso's
sheets draw road N339 with a 20 m bar and a north arrow, yet their rocks were placed only by arrangement)."""
import math
import os
import unittest
from urllib.parse import urlsplit
from uuid import uuid4

from rockingest_engine import place_positions as positions
from rockingest_engine import sketch_inference as sketch

WIDTH, HEIGHT, SCALE = 1000, 800, 0.5          # metres per pixel: the page spans 500 m × 400 m
TX, TY = -100.0, 300.0                          # where the page's origin truly is, in metres east / north of the anchor
ANCHOR = {'longitude': -7.53, 'latitude': 40.30}
FRAME = sketch._Frame(ANCHOR['longitude'], ANCHOR['latitude'])
NORTH_UP = {'x1': .5, 'y1': .6, 'x2': .5, 'y2': .4}
PRINTED = {'scale': SCALE, 'scale_error': sketch.SCALE_ERROR['bar'], 'north': NORTH_UP}


def page_of(east, north):
    return {'x': (east - TX) / SCALE / WIDTH, 'y': -(north - TY) / SCALE / HEIGHT}


def lonlat(points):
    return [list(FRAME.degrees(e, n)) for e, n in points]


L_ROAD = [(-300, 0), (0, 0), (200, 0), (200, 150), (200, 600)]
DRAWN_L = [page_of(e, n) for e, n in [(50, 0), (120, 0), (200, 0), (200, 60), (200, 120)]]


class TheSheetsOwnFrameAndItsRoad(unittest.TestCase):
    def test_a_bend_fixes_where_the_sheet_is_and_the_residual_is_on_the_road(self):
        fit = sketch.fit_to_road(DRAWN_L, [lonlat(L_ROAD)], WIDTH, HEIGHT, PRINTED, ANCHOR, 'N 339')
        self.assertIsNotNone(fit)
        self.assertEqual(fit['level'], 'fitted')
        self.assertEqual(len(fit['matched']), 3)
        self.assertLess(fit['residual'], 1.0)
        here = sketch.locator(fit)(*(lambda p: (p['x'], p['y']))(page_of(150, 100)))
        self.assertLess(math.hypot(*(a - b for a, b in zip(FRAME.metres(*here), (150, 100)))), 2.0)
        located = positions.sketch_located(fit)
        self.assertGreaterEqual(positions.uncertainty_at(located, .9, .9), fit['uncertainty'], 'doubt grows away from the road')

    def test_a_straight_road_cannot_say_where_along_it_the_sheet_is(self):
        straight = [(-600, 0), (600, 0)]
        drawn = [page_of(e, 0) for e in (0, 60, 120, 180)]
        self.assertIsNone(sketch.fit_to_road(drawn, [lonlat(straight)], WIDTH, HEIGHT, PRINTED, ANCHOR, 'N 339'))

    def test_only_the_pages_own_bar_and_north_arrow(self):
        self.assertIsNone(sketch.fit_to_road(DRAWN_L, [lonlat(L_ROAD)], WIDTH, HEIGHT, {**PRINTED, 'north': None}, ANCHOR, 'N 339'))
        guessed = {**PRINTED, 'scale_error': sketch.SCALE_ERROR['boulders']}
        self.assertIsNone(sketch.fit_to_road(DRAWN_L, [lonlat(L_ROAD)], WIDTH, HEIGHT, guessed, ANCHOR, 'N 339'))

    def test_a_short_stretch_or_a_road_elsewhere_is_no_fit(self):
        short = [page_of(e, 0) for e in (50, 60, 70)]
        self.assertIsNone(sketch.fit_to_road(short, [lonlat(L_ROAD)], WIDTH, HEIGHT, PRINTED, ANCHOR, 'N 339'))
        far = [(e + 20000, n) for e, n in L_ROAD]
        self.assertIsNone(sketch.fit_to_road(DRAWN_L, [lonlat(far)], WIDTH, HEIGHT, PRINTED, ANCHOR, 'N 339'))

    def test_a_road_fit_preserves_the_printed_controls_and_measured_residual(self):
        fit = sketch.fit_to_road(DRAWN_L, [lonlat(L_ROAD)], WIDTH, HEIGHT, PRINTED, ANCHOR, 'N 339')
        self.assertIsNotNone(fit)
        self.assertEqual(fit['matched'], ['N 339', "the page's scale bar", "the page's north arrow"])
        located = positions.sketch_located(fit)
        self.assertEqual((located['level'], located['controls']), ('fitted', 3))
        self.assertGreater(located['residual'], 0)
        self.assertLessEqual(located['residual'], sketch.ROAD_FIT_MOST_RESIDUAL)
        self.assertEqual(located['residual'], fit['residual'])
        rough = sketch.rough_placement({**ANCHOR, 'name': 'the place', 'uncertainty': 1000.0}, WIDTH, HEIGHT)
        self.assertEqual(positions.sketch_located(rough)['level'], 'rough')


@unittest.skipUnless(os.environ.get('ENGINE_DATABASE_URL'), 'isolated PostgreSQL required')
class TheRefitPass(unittest.TestCase):
    def setUp(self):
        import psycopg
        from psycopg.rows import dict_row
        from psycopg.types.json import Jsonb
        url = urlsplit(os.environ['ENGINE_DATABASE_URL'])
        self.assertIn(url.hostname, ('localhost', '127.0.0.1', 'database-test'))
        self.db = psycopg.connect(os.environ['ENGINE_DATABASE_URL'], row_factory=dict_row)
        self.addCleanup(self.db.close)
        self.db.execute('''CREATE TEMP TABLE source_map_calibrations(page_id uuid PRIMARY KEY,version_id uuid,calibration jsonb,detail jsonb);
            CREATE TEMP TABLE pages(id uuid PRIMARY KEY,width integer,height integer);
            CREATE TEMP TABLE facts(page_id uuid,field text,subject_kind text,value jsonb,superseded boolean,removed boolean);''')
        self.version = {'id': str(uuid4())}
        def sheet(road, points):
            page = str(uuid4())
            calibration = {'sketchFit': sketch.rough_placement({**ANCHOR, 'name': 'the place', 'uncertainty': 1000.0}, WIDTH, HEIGHT),
                           'scaleBar': {'x1': .1, 'y1': .9, 'x2': .14, 'y2': .9}, 'scaleBarMetres': 20, 'north': NORTH_UP,
                           'landmarksRead': [{'kind': 'road', 'name': 'N 339', 'points': points, 'lines': [lonlat(road)]}]}
            self.db.execute('INSERT INTO pages VALUES(%s,%s,%s)', (page, WIDTH, HEIGHT))
            self.db.execute('INSERT INTO source_map_calibrations VALUES(%s,%s,%s,NULL)', (page, self.version['id'], Jsonb(calibration)))
            return page
        self.bent = sheet(L_ROAD, DRAWN_L)
        self.straight = sheet([(-600, 0), (600, 0)], [page_of(e, 0) for e in (0, 60, 120, 180)])

    def fit(self, page):
        return self.db.execute('SELECT calibration FROM source_map_calibrations WHERE page_id=%s', (page,)).fetchone()['calibration']

    def test_the_bent_sheet_is_fitted_and_the_straight_one_tried_once(self):
        self.assertEqual(sketch.refit_from_roads(self.db, self.version), 1)
        self.assertEqual(self.fit(self.bent)['sketchFit']['level'], 'fitted')
        self.assertEqual(self.fit(self.bent)['beforeRoadFit']['level'], 'rough')
        self.assertEqual(self.fit(self.straight)['sketchFit']['level'], 'rough')
        self.assertIn('roadFitTried', self.fit(self.straight))
        self.assertEqual(sketch.refit_from_roads(self.db, self.version), 0, 'nothing is tried again')


if __name__ == '__main__':
    unittest.main()
