import io
import unittest

from PIL import Image

from rockingest_engine import blobs, capture, locations


def pdf_fixture(rotation=0):
    content = b'BT /F1 18 Tf 1 0 0 1 45 120 Tm (Moedinhas 7A+) Tj ET'
    objects = [b'<< /Type /Catalog /Pages 2 0 R >>', b'<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
               f'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 340 250] /CropBox [10 20 310 220] /Rotate {rotation} /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>'.encode(),
               b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>',
               b'<< /Length '+str(len(content)).encode()+b' >>\nstream\n'+content+b'\nendstream']
    result = b'%PDF-1.7\n'; offsets = [0]
    for number, obj in enumerate(objects, 1):
        offsets.append(len(result)); result += f'{number} 0 obj\n'.encode()+obj+b'\nendobj\n'
    xref = len(result)
    result += b'xref\n0 6\n0000000000 65535 f \n'+b''.join(f'{n:010d} 00000 n \n'.encode() for n in offsets[1:])
    return result+f'trailer\n<< /Root 1 0 R /Size 6 >>\nstartxref\n{xref}\n%%EOF'.encode()


class LocationTests(unittest.TestCase):
    def assert_ink_under_boxes(self, page, located):
        self.assertEqual(len(located['boxes']), 2)
        with Image.open(blobs.path(page['image_blob'])) as image:
            for bounds in located['boxes']:
                x, y, w, h = [bounds[k] for k in ('x','y','width','height')]
                self.assertTrue(0 <= x < x+w <= 1 and 0 <= y < y+h <= 1)
                crop = image.crop((int(x*image.width), int(y*image.height), int((x+w)*image.width)+1, int((y+h)*image.height)+1)).convert('L')
                self.assertGreater(sum(value < 100 for value in crop.getdata())/(crop.width*crop.height), .08)

    def locate(self, page, quote='Moedinhas 7A+'):
        return locations.locate({'sourceText': quote}, dict(id='page',number=1,**page))

    def test_native_crop_and_all_page_rotations_align_with_actual_pixels(self):
        for rotation in (0,90,180,270):
            with self.subTest(rotation=rotation):
                blob = blobs.put(pdf_fixture(rotation))
                page = capture.render_page(blob, 'application/pdf', 1)
                self.assert_ink_under_boxes(page, self.locate(page))
                self.assertEqual(page['geometry']['presentation']['rotation'], (-rotation)%360)

    def test_scanned_image_ocr_has_real_word_coordinates(self):
        pdf = capture.render_page(blobs.put(pdf_fixture()), 'application/pdf', 1)
        page = capture.render_page(pdf['image_blob'], 'image/png', 1)
        self.assert_ink_under_boxes(page, self.locate(page))

    def test_mismatched_image_and_unmatched_quotes_never_invent_locations(self):
        page = capture.render_page(blobs.put(pdf_fixture()), 'application/pdf', 1)
        self.assertEqual(self.locate(page, 'Moedinhas 9C')['boxes'], [])
        self.assertEqual(self.locate({**page, 'image_blob': '0'*64})['boxes'], [])

    def test_whitespace_matches_across_lines_and_reports_repeated_occurrences(self):
        layer = {'text': 'Moedinhas\r\n7A+\nMoedinhas 7A+', 'spans': [
            {'start': 0, 'end': 9, 'box': {'x': .1, 'y': .1, 'width': .1, 'height': .02}, 'rotation': 0, 'textHeight': 12},
            {'start': 11, 'end': 14, 'box': {'x': .1, 'y': .2, 'width': .1, 'height': .02}, 'rotation': 0, 'textHeight': 12},
            {'start': 15, 'end': 28, 'box': {'x': .1, 'y': .4, 'width': .1, 'height': .02}, 'rotation': 0, 'textHeight': 12}]}
        self.assertEqual(len(self.locate({'image_blob':'a'*64,'geometry':locations.geometry([layer],'a'*64)})['boxes']), 3)
