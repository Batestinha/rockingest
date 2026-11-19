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

    def test_one_image_that_fails_to_decode_is_that_images_empty_result_not_the_chunks_failure(self):
        from rockingest_engine import blobs
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {'ENGINE_EVIDENCE_DIR': directory}):
            first, second = (blobs.put(self.png(colour)) for colour in ('white', 'grey'))
            unit = {'input': {'stage': qr.STAGE, 'chunk': 0, 'images': [
                {'image': first, 'pages': [{'pageId': 'p1', 'number': 1, 'containerPageId': None}]},
                {'image': second, 'pages': [{'pageId': 'p2', 'number': 2, 'containerPageId': None}]}]}}
            decoded = [RuntimeError('OpenCV: assertion failed'), []]
            with patch.dict('sys.modules', {'cv2': SimpleNamespace(__version__='test')}), \
                 patch.object(qr, 'decode', side_effect=decoded):
                receipt = qr.perform(unit, {})['receipt']
        self.assertTrue(receipt['complete'])
        broken, fine = receipt['images']
        self.assertEqual((broken['codes'], broken['issue']), ([], 'RuntimeError: OpenCV: assertion failed'))
        self.assertEqual((fine['codes'], 'issue' in fine), ([], False))

    def png(self, colour):
        data = io.BytesIO()
        Image.new('RGB', (40, 30), colour).save(data, 'PNG')
        return data.getvalue()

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



class Queue(unittest.TestCase):
    """QR decoding is CPU work: it never takes one of the paid inference slots or waits for a source's AI turn."""
    def dispatch(self, stage, blocked=False, in_flight=False):
        from rockingest_engine import place_positions, source_inference_order
        unit = {'id': 'u1', 'version_id': 'v1', 'kind': 'map_calibration', 'attempt': 0, 'input': {'stage': stage}}

        class Db:
            def execute(self, sql, params=None):
                if 'paused' in sql:
                    row = {'paused': False}
                elif 'workflow_status' in sql:
                    row = {'busy': 1} if in_flight else None
                elif 'pg_advisory_xact_lock' in sql or not sql.lstrip().startswith('SELECT'):
                    row = None
                else:
                    row = unit
                return SimpleNamespace(fetchone=lambda: row)
        with patch.object(place_positions, 'enqueue') as enqueue, \
             patch.object(source_inference_order, 'blocked', return_value=blocked) as fence:
            sent = place_positions.dispatch_calibration(Db(), 'u1')
        return sent, enqueue, fence

    def test_one_qr_chunk_at_a_time_so_a_website_capture_waits_at_most_one(self):
        sent, enqueue, _ = self.dispatch(qr.STAGE, in_flight=True)
        self.assertFalse(sent)
        enqueue.assert_not_called()
        sent, enqueue, _ = self.dispatch(qr.STAGE, in_flight=False)
        self.assertTrue(sent)

    def test_a_finished_chunk_sends_the_next_waiting_one(self):
        from rockingest_engine import place_positions
        executed = []

        class Db:
            def execute(self, sql, params=None):
                executed.append(sql)
                row = {'id': 'next-chunk'} if 'ORDER BY u.ordinal' in sql else None
                return SimpleNamespace(fetchone=lambda: row)
        with patch.object(place_positions, 'dispatch_calibration') as dispatch:
            qr.commit(Db(), {'id': 'done-chunk', 'version_id': 'v1'},
                      {'receipt': {'policy': qr.DETECTOR, 'complete': True, 'images': []}})
        dispatch.assert_called_once()
        self.assertEqual(dispatch.call_args.args[1], 'next-chunk')
        self.assertTrue(executed[0].lstrip().startswith('UPDATE units SET receipt'), 'its own receipt is stored first')

    def test_a_qr_chunk_is_enqueued_on_the_capture_worker_not_inference(self):
        sent, enqueue, fence = self.dispatch(qr.STAGE, blocked=True)
        self.assertTrue(sent, 'no AI turn holds it back')
        fence.assert_not_called()
        self.assertEqual(enqueue.call_args.kwargs['queue'], 'capture')
        self.assertNotEqual(enqueue.call_args.kwargs['queue'], 'inference')

    def test_map_work_that_calls_a_model_still_waits_its_turn_for_an_inference_slot(self):
        sent, enqueue, fence = self.dispatch('access_reading')
        self.assertTrue(sent)
        fence.assert_called_once()
        self.assertEqual(enqueue.call_args.kwargs['queue'], 'inference')
        held, enqueue, _ = self.dispatch('access_reading', blocked=True)
        self.assertFalse(held)
        enqueue.assert_not_called()

    def test_only_no_model_stages_leave_the_ai_fences(self):
        from rockingest_engine.place_positions import calls_a_model
        self.assertFalse(calls_a_model({'kind': 'map_calibration', 'input': {'stage': qr.STAGE}}))
        self.assertTrue(calls_a_model({'kind': 'map_calibration', 'input': {'stage': 'access_reading'}}))
        self.assertTrue(calls_a_model({'kind': 'map_calibration', 'input': {}}))
        self.assertTrue(calls_a_model({'kind': 'climb_assess', 'input': {'stage': qr.STAGE}}))


if __name__ == '__main__':
    unittest.main()
