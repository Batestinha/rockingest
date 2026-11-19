import importlib.util
import io
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PIL import Image

from rockingest_engine import source_qr as qr

OPENCV = importlib.util.find_spec('cv2') is not None


def code_tile(payload, size):
    import cv2
    code = cv2.QRCodeEncoder.create().encode(payload)
    return Image.fromarray(code).resize((size, size), Image.Resampling.NEAREST)


@unittest.skipUnless(OPENCV, 'the bounded QR decoder needs OpenCV')
class Decoding(unittest.TestCase):
    def test_several_codes_one_turned_and_an_image_without_any(self):
        # Ported from the retired worker's test_native_qr_multiple_rotated_payloads_and_negative_image.
        payloads = ['geo:38.5,-9.25', 'https://maps.google.com/?q=38.6,-9.3']
        canvas = Image.new('RGB', (1100, 600), 'white')
        for index, payload in enumerate(payloads):
            canvas.paste(code_tile(payload, 360).rotate(90 * index), (60 + 550 * index, 100))
        decoded = qr.decode(canvas)
        self.assertEqual(len(decoded), 2)
        self.assertEqual({code['payload'] for code in decoded}, set(payloads))
        self.assertTrue(all(code['decoded'] and not code['issues'] for code in decoded))
        self.assertTrue(all(0 <= x <= 1 and 0 <= y <= 1 for code in decoded for x, y in code['polygon']))
        self.assertEqual(qr.decode(Image.new('RGB', (200, 150), 'white')), [])

    def test_a_region_is_where_the_code_is_in_the_original_image_however_it_was_decoded(self):
        canvas = Image.new('RGB', (5000, 3000), 'white')  # decoded downscaled to 2048 px
        canvas.paste(code_tile('https://maps.app.goo.gl/AbC123', 900), (3000, 1500))
        (code,) = qr.decode(canvas)
        region = code['region']
        # The code lies inside the pasted tile (whose white quiet zone surrounds it) and fills most of it.
        self.assertGreaterEqual(region['x'], 3000 / 5000)
        self.assertGreaterEqual(region['y'], 1500 / 3000)
        self.assertLessEqual(region['x'] + region['width'], 3900 / 5000)
        self.assertLessEqual(region['y'] + region['height'], 2400 / 3000)
        self.assertGreater(region['width'] * 5000, .7 * 900)
        self.assertGreater(region['height'] * 3000, .7 * 900)

    def test_decoding_is_deterministic(self):
        canvas = Image.new('RGB', (800, 800), 'white')
        canvas.paste(code_tile('https://maps.google.com/?q=40.1,-8.2', 300), (250, 250))
        self.assertEqual(qr.decode(canvas), qr.decode(canvas))

    def test_bounds(self):
        with self.assertRaisesRegex(ValueError, 'qr_image_pixel_bound'):
            qr.decode(SimpleNamespace(width=8000, height=6000, size=(8000, 6000)))


class Chunks(unittest.TestCase):
    def db(self, rows):
        db = Mock()
        db.execute.return_value.fetchall.return_value = rows
        return db

    def test_each_image_is_read_once_in_fixed_chunks(self):
        rows = [{'id': f'p{n}', 'number': n, 'image_blob': 'shared' if n in (1, 2) else f'img{n}', 'container_page_id': None}
                for n in range(1, qr.CHUNK + 3)]
        planned, bounded = qr.plan(self.db(rows), 'v')
        self.assertFalse(bounded)
        self.assertEqual([len(value['images']) for _, value in planned], [qr.CHUNK, 1])
        shared = planned[0][1]['images'][0]
        self.assertEqual((shared['image'], [p['pageId'] for p in shared['pages']]), ('shared', ['p1', 'p2']))
        self.assertEqual(planned, qr.plan(self.db(rows), 'v')[0], 'the same capture plans the same units')
        self.assertTrue(all(key.startswith(qr.UNIT_VERSION + ':') for key, _ in planned))

    def test_more_images_than_the_bound_are_said_to_be_left_out(self):
        rows = [{'id': f'p{n}', 'number': n, 'image_blob': f'img{n}', 'container_page_id': None} for n in range(qr.MOST_IMAGES + 1)]
        _, bounded = qr.plan(self.db(rows), 'v')
        self.assertTrue(bounded)

    def test_without_opencv_a_chunk_settles_saying_so(self):
        with patch.dict('sys.modules', {'cv2': None}):
            receipt = qr.perform({'input': {'stage': qr.STAGE, 'chunk': 0, 'images': []}}, {})['receipt']
        self.assertEqual(receipt['complete'], False)
        self.assertIn('opencv_unavailable', receipt['error'])


@unittest.skipUnless(OPENCV, 'the bounded QR decoder needs OpenCV')
class Units(unittest.TestCase):
    def test_a_chunk_records_each_images_codes_and_why_an_image_could_not_be_read(self):
        from rockingest_engine import blobs
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {'ENGINE_EVIDENCE_DIR': directory}):
            canvas = Image.new('RGB', (600, 600), 'white')
            canvas.paste(code_tile('https://maps.app.goo.gl/AbC123', 300), (150, 150))
            data = io.BytesIO(); canvas.save(data, 'PNG')
            good, bad = blobs.put(data.getvalue()), blobs.put(b'not an image')
            unit = {'input': {'stage': qr.STAGE, 'chunk': 0, 'images': [
                {'image': good, 'pages': [{'pageId': 'p1', 'number': 1, 'containerPageId': None}]},
                {'image': bad, 'pages': [{'pageId': 'p2', 'number': 2, 'containerPageId': None}]}]}}
            receipt = qr.perform(unit, {})['receipt']
        self.assertTrue(receipt['complete'])
        first, second = receipt['images']
        self.assertEqual([c['payload'] for c in first['codes']], ['https://maps.app.goo.gl/AbC123'])
        self.assertEqual((first['width'], first['height']), (600, 600))
        self.assertEqual(second['codes'], [])
        self.assertIn('UnidentifiedImageError', second['issue'])



if __name__ == '__main__':
    unittest.main()
