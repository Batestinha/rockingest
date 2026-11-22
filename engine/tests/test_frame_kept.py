"""A printed frame stays with a roughly placed page whatever the commit order (sidecar-e7, 2026-11-22)."""
import inspect
import unittest

from rockingest_engine import place_positions as positions

FRAME = {'scaleBar': {'x1': .1, 'y1': .9, 'x2': .14, 'y2': .9}, 'scaleBarMetres': 20, 'north': {'x1': .5, 'y1': .6, 'x2': .5, 'y2': .4}}


class TheFrameIsKept(unittest.TestCase):
    def test_sketch_first_then_the_calibration_reading_keeps_its_frame(self):
        rough = {'sketchFit': {'level': 'rough'}, 'scaleBar': None, 'scaleBarMetres': None, 'north': None}
        self.assertEqual(positions.frame_kept(rough, {**FRAME, 'isMap': True}), FRAME)

    def test_calibration_first_then_the_sketch_reading_keeps_it_as_before(self):
        source = inspect.getsource(positions.commit)
        self.assertIn("printed = {key: (current['calibration'] or {}).get(key) for key in PRINTED_KEYS} if current else {}", source)
        self.assertIn("frame = frame_kept(current['calibration'], result['calibration'])", source)

    def test_a_real_fit_or_a_frame_already_there_is_left_alone(self):
        self.assertEqual(positions.frame_kept({'sketchFit': {'level': 'fitted'}}, FRAME), {})
        self.assertEqual(positions.frame_kept({'sketchFit': {'level': 'rough'}, **FRAME}, {**FRAME, 'scaleBarMetres': 50}), {})
        self.assertEqual(positions.frame_kept({'sketchFit': {'level': 'rough'}}, {'scaleBar': None, 'north': None}), {})


if __name__ == '__main__':
    unittest.main()
