import io
import unittest
import tempfile
from pathlib import Path

from PIL import Image

from rockingest_engine import blobs, capture, locations


def pdf_fixture(rotation=0, photo=False):
    content = b'BT /F1 18 Tf 1 0 0 1 45 120 Tm (Moedinhas 7A+) Tj ET'
    if photo:
        content+=b' q 80 0 0 50 70 40 cm /Im1 Do Q'
    image_resource=' /XObject << /Im1 6 0 R >>' if photo else ''
    objects = [b'<< /Type /Catalog /Pages 2 0 R >>', b'<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
               f'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 340 250] /CropBox [10 20 310 220] /Rotate {rotation} /Resources << /Font << /F1 4 0 R >>{image_resource} >> /Contents 5 0 R >>'.encode(),
               b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>',
               b'<< /Length '+str(len(content)).encode()+b' >>\nstream\n'+content+b'\nendstream']
    if photo:
        image=io.BytesIO();Image.new('RGB',(80,50),'red').save(image,format='JPEG');data=image.getvalue()
        objects.append(f'<< /Type /XObject /Subtype /Image /Width 80 /Height 50 /ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode /Length {len(data)} >>\nstream\n'.encode()+data+b'\nendstream')
    result = b'%PDF-1.7\n'; offsets = [0]
    for number, obj in enumerate(objects, 1):
        offsets.append(len(result)); result += f'{number} 0 obj\n'.encode()+obj+b'\nendobj\n'
    xref = len(result)
    result += f'xref\n0 {len(objects)+1}\n0000000000 65535 f \n'.encode()+b''.join(f'{n:010d} 00000 n \n'.encode() for n in offsets[1:])
    return result+f'trailer\n<< /Root 1 0 R /Size {len(objects)+1} >>\nstartxref\n{xref}\n%%EOF'.encode()


class LocationTests(unittest.TestCase):
    def test_photo_regions_follow_actual_pdf_pixels_through_crops_and_rotations(self):
        for rotation in (0,90,180,270):
            with self.subTest(rotation=rotation):
                page=capture.render_page(blobs.put(pdf_fixture(rotation,photo=True)),'application/pdf',1)
                self.assertEqual(len(page['geometry']['imageRegions']),1)
                region=page['geometry']['imageRegions'][0]
                with Image.open(blobs.path(page['image_blob'])) as image:
                    x=(region['x']+region['width']/2)*image.width;y=(region['y']+region['height']/2)*image.height
                    red,green,blue=image.convert('RGB').getpixel((int(x),int(y)))
                    self.assertGreater(red,200);self.assertLess(green,30);self.assertLess(blue,30)

    def test_provider_detail_uses_only_the_requested_source_region(self):
        from rockingest_engine.provider import evidence_images
        original=Image.new('RGB',(800,600),'white')
        original.paste('red',(0,0,400,300)); original.paste('blue',(400,300,800,600))
        data=io.BytesIO();original.save(data,format='PNG');sha=blobs.put(data.getvalue())
        with tempfile.TemporaryDirectory() as root:
            full,detail=evidence_images(Path(root),sha,dict(x=.5,y=.5,width=.5,height=.5))
            self.assertEqual(full.read_bytes(),data.getvalue())
            with Image.open(detail) as image:
                self.assertEqual(image.size,(1600,1200))
                self.assertEqual(image.getpixel((800,600)),(0,0,255))
            self.assertEqual(evidence_images(Path(root),sha),(full,))

    def test_verified_map_region_is_not_replaced_by_an_unrelated_matching_letter(self):
        page={'id':'map','number':2,'image_blob':'a'*64,'width':840,'height':1191,'geometry':None}
        cite={'sourceText':'P','locator':{'evidenceKind':'visual','imageSha256':'a'*64,
                                        'region':dict(x=.46,y=.20,width=.06,height=.055)}}
        actual=locations.locate(cite,page)
        self.assertEqual(len(actual['boxes']),1)
        self.assertLess(actual['boxes'][0]['x'],.46)
        self.assertGreater(actual['boxes'][0]['width'],.06)
        self.assertEqual(locations.locate(cite,{**page,'image_blob':'b'*64})['boxes'],[])

    def assert_ink_under_boxes(self, page, located):
        self.assertEqual(len(located['boxes']), 1)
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

    def test_line_outline_has_clearance_around_every_glyph_at_all_rotations(self):
        for rotation in (0, 90, 180, 270):
            page = capture.render_page(blobs.put(pdf_fixture(rotation)), 'application/pdf', 1)
            located = self.locate(page)['boxes']
            self.assertEqual(len(located), 1)
            outline = located[0]
            for span in page['geometry']['layers'][0]['spans']:
                ink = span['box']
                self.assertLess(outline['x'], ink['x'])
                self.assertLess(outline['y'], ink['y'])
                self.assertGreater(outline['x']+outline['width'], ink['x']+ink['width'])
                self.assertGreater(outline['y']+outline['height'], ink['y']+ink['height'])

    def test_columns_and_separate_lines_do_not_merge(self):
        spans = [dict(box=dict(x=x,y=y,width=.1,height=.02),rotation=0,textHeight=20)
                 for x,y in ((.1,.1),(.5,.1),(.1,.15))]
        boxes = locations.line_boxes(spans, 1000, 1000)
        self.assertEqual(len(boxes), 3)

    def test_adjacent_padded_lines_share_one_outline_instead_of_crossing_neighbouring_text(self):
        spans = [dict(box=dict(x=.5,y=y,width=w,height=.012),rotation=0,textHeight=16)
                 for y,w in ((.2,.3),(.216,.28),(.232,.1))]
        boxes = locations.line_boxes(spans,1000,1000)
        self.assertEqual(len(boxes),1)
        self.assertLess(boxes[0]['y'],.2)
        self.assertGreater(boxes[0]['y']+boxes[0]['height'],.244)

    def test_repeated_grade_is_located_inside_its_own_entry(self):
        text = 'Other 7A+\nMoedinhas 7A+'
        spans = [dict(start=6,end=9,box=dict(x=.2,y=.1,width=.1,height=.02),rotation=0,textHeight=12),
                 dict(start=19,end=22,box=dict(x=.2,y=.3,width=.1,height=.02),rotation=0,textHeight=12)]
        page = dict(id='page',number=1,image_blob='a'*64,geometry=locations.geometry([dict(text=text,spans=spans)],'a'*64))
        citation = dict(sourceText='7A+',locator={'contextCitations':[dict(pageId='page',sourceText='Moedinhas 7A+')]})
        boxes = locations.locate(citation,page)['boxes']
        self.assertEqual(len(boxes),1)
        self.assertGreater(boxes[0]['y'],.2)
