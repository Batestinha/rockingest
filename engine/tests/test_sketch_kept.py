"""A page's sketch fit is never wiped by a later reading that places nothing, and its boulders stay drawn."""
import unittest

from psycopg.types.json import Jsonb
from rockingest_engine import place_positions, position_contradictions as contradictions
from rockingest_engine.db import add_unit, connect, uid
from test_place_positions import PAGE
import test_engine as fixtures
import test_position_contradictions as base
from test_position_contradictions import printed, A1

FITTED = {'sketchFit': {'matched': []}, 'isMap': True}
# One printed coordinate and no scale bar or north arrow: a printed-only reading cannot place this page.
LONE = {**PAGE, 'controls': PAGE['controls'][:1], 'north': None, 'scaleBar': None, 'scaleBarMetres': None}


class SketchKeptTests(unittest.TestCase):
    setUpClass = classmethod(lambda cls: fixtures.PersistenceTests.setUpClass.__func__(cls))
    tearDownClass = classmethod(lambda cls: fixtures.PersistenceTests.tearDownClass.__func__(cls))
    setUp = fixtures.PersistenceTests.setUp
    source = fixtures.PersistenceTests.source
    guide = base.PositionContradictionTests.guide
    k = base.PositionContradictionTests.k
    entity = base.PositionContradictionTests.entity
    position = base.PositionContradictionTests.position

    def calibration(self, db, version, page, status, calibration, detail):
        work = add_unit(db, version['id'], 'map_calibration', 'earlier:' + page, {'pageId': page})
        db.execute('UPDATE units SET receipt=%s,completed_at=now() WHERE id=%s', (Jsonb({'calibrated': status == 'fitted'}), work))
        db.execute('''INSERT INTO source_map_calibrations(page_id,version_id,work_id,calibration,status,detail) VALUES(%s,%s,%s,%s,%s,%s)''',
                   (page, version['id'], work, Jsonb(calibration), status, Jsonb(detail)))

    def sketch_unit(self, db, version, page, calibrated):
        unit = add_unit(db, version['id'], 'map_calibration', 'sketch-v5:' + page, {'pageId': page, 'stage': 'sketch'})
        db.execute('UPDATE units SET receipt=%s,completed_at=now() WHERE id=%s', (Jsonb({'calibrated': calibrated, 'reason': None}), unit))

    def test_a_reading_that_places_nothing_keeps_the_pages_sketch_fit(self):
        source, version, page = self.guide()
        with connect() as db:
            self.calibration(db, version, page, 'fitted', FITTED, {'method': 'sketch'})
            unit = db.execute('SELECT * FROM units WHERE id=%s', (add_unit(db, version['id'], 'map_calibration', 'v3:' + page, {'pageId': page}),)).fetchone()
            receipt = place_positions.commit(db, unit, {'calibration': LONE, 'provider': {}})
            row = db.execute('SELECT * FROM source_map_calibrations WHERE page_id=%s', (page,)).fetchone()
        self.assertFalse(receipt['calibrated'])
        self.assertEqual(receipt['reason'], 'needs_scale_bar_and_north_arrow_or_two_coordinates')
        self.assertIn('kept', receipt)
        self.assertEqual(row['status'], 'fitted')
        self.assertEqual(row['calibration'], FITTED)

    def test_a_page_with_nothing_placed_yet_still_records_why(self):
        source, version, page = self.guide()
        with connect() as db:
            unit = db.execute('SELECT * FROM units WHERE id=%s', (add_unit(db, version['id'], 'map_calibration', 'v3:' + page, {'pageId': page}),)).fetchone()
            place_positions.commit(db, unit, {'calibration': LONE, 'provider': {}})
            row = db.execute('SELECT * FROM source_map_calibrations WHERE page_id=%s', (page,)).fetchone()
        self.assertEqual(row['status'], 'unusable')

    def test_a_sketch_fit_a_later_reading_wiped_is_read_again_once(self):
        source, version, page = self.guide()
        with connect() as db:
            self.calibration(db, version, page, 'unusable', LONE, {'reason': 'needs_scale_bar_and_north_arrow_or_two_coordinates'})
            self.sketch_unit(db, version, page, True)
            first = [str(row['page_id']) for row in place_positions.lost_sketch_pages(db, version['id'])]
            add_unit(db, version['id'], 'map_calibration', place_positions.RESTORE_VERSION + ':' + page, {'pageId': page, 'stage': 'sketch'})
            db.execute('UPDATE units SET receipt=%s,completed_at=now() WHERE input_key=%s', (Jsonb({'calibrated': True}), place_positions.RESTORE_VERSION + ':' + page))
            again = place_positions.lost_sketch_pages(db, version['id'])
        self.assertEqual(first, [page])
        self.assertEqual(again, [])

    def test_a_page_no_sketch_ever_placed_is_not_read_again_for_it(self):
        source, version, page = self.guide()
        with connect() as db:
            self.calibration(db, version, page, 'unusable', LONE, {'reason': 'needs_scale_bar_and_north_arrow_or_two_coordinates'})
            self.sketch_unit(db, version, page, False)
            found = place_positions.lost_sketch_pages(db, version['id'])
        self.assertEqual(found, [])

    def test_a_sketch_only_sector_is_not_alarmed_for_its_width_but_a_far_outlier_is(self):
        source, version, page = self.guide()
        a = printed(A1)['normalized']['geometry']['coordinates']
        with connect() as db:
            self.entity(db, source, version, 'area', 'area')
            self.entity(db, source, version, 'S', 'sector', 'area')
            for index, metres_east in enumerate((0.0, 100.0, 200.0, 300.0, 400.0, 3000.0)):
                key = 'r%d' % index
                self.entity(db, source, version, key, 'boulder', 'S')
                lon = a[0] + metres_east / (111320 * 0.7804)
                self.position(db, source, version, page, key, place_positions.observation('', '', None, lon, a[1], 1000.0, 'a sketch', level='rough'))
            found = contradictions.find(db, version['id'])
        self.assertEqual([c['subjectKey'].split(':')[-1] for c in found], ['r5'])


if __name__ == '__main__':
    unittest.main()
