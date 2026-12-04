from contextlib import contextmanager
from hashlib import sha256
from os import environ
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4
from zlib import compress

from PIL import Image, ImageDraw, ImageFont

import foreground_boulder_guide as guide
from rockingest_engine import blobs, capture, db


WIDTH, HEIGHT = 620, 780
SCALE = 2
FONTS = Path(environ.get('ROCKINGEST_SCANNED_TEST_FONTS','/usr/share/fonts/urw-base35'))
SCAN_FONTS = ('NimbusSans-Regular.otf','NimbusMonoPS-Regular.otf')


def stream(data, metadata=''):
    return f'<< {metadata} /Length {len(data)} >>\nstream\n'.encode()+data+b'\nendstream'


def scan_pdf(sheets, style):
    """Independent visible scan and selectable OCR layers. Baselines are in source points."""
    font_name = ('Helvetica','Courier')[style]
    objects = [b'<< /Type /Catalog /Pages 2 0 R >>', b'',
               f'<< /Type /Font /Subtype /Type1 /BaseFont /{font_name} >>'.encode()]
    pages = []
    for words, bars in sheets:
        page = len(objects)+1
        pages.append(f'{page} 0 R')
        raster = Image.new('RGB',(WIDTH*SCALE,HEIGHT*SCALE),(252,251,246))
        draw = ImageDraw.Draw(raster)
        for (x,y,right,bottom), color in bars or []:
            draw.rectangle(tuple(p*SCALE for p in (x,y,right,bottom)),fill=color)
        text = []
        for x,y,size,printed,embedded in words:
            # The string in the image is independent of the embedded OCR; None omits a layer.
            inverted = any(x0<=x<=x1 and y0<y<y1 and color=='#304253' for (x0,y0,x1,y1),color in bars or [])
            if printed is not None:
                font = ImageFont.truetype(str(FONTS/SCAN_FONTS[style]),size*SCALE)
                draw.text((x*SCALE,y*SCALE),printed,font=font,fill='white' if inverted else 'black',anchor='ls')
            if embedded is not None:
                text.append(f'BT /F1 {size} Tf 3 Tr {x} {HEIGHT-y} Td ({embedded}) Tj ET')
        commands = f'q {WIDTH} 0 0 {HEIGHT} 0 0 cm /Scan Do Q\n'+'\n'.join(text)
        objects.extend([
            (f'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {WIDTH} {HEIGHT}] /Resources '
             f'<< /Font << /F1 3 0 R >> /XObject << /Scan {page+2} 0 R >> >> /Contents {page+1} 0 R >>').encode(),
            stream(commands.encode()), stream(compress(raster.tobytes()),
                f'/Type /XObject /Subtype /Image /ColorSpace /DeviceRGB /BitsPerComponent 8 '
                f'/Width {raster.width} /Height {raster.height} /Filter /FlateDecode')])
    objects[1] = f'<< /Type /Pages /Count {len(pages)} /Kids [{" ".join(pages)}] >>'.encode()
    pdf, offsets = bytearray(b'%PDF-1.6\n'), []
    for index,data in enumerate(objects,1):
        offsets.append(len(pdf))
        pdf.extend(f'{index} 0 obj\n'.encode()+data+b'\nendobj\n')
    xref = len(pdf)
    positions = ''.join(f'{place:010} 00000 n \n' for place in offsets)
    pdf.extend(f'xref\n0 {len(objects)+1}\n0000000000 65535 f \n{positions}trailer\n<< /Size {len(objects)+1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n'.encode())
    return bytes(pdf)


def same(x,y,size,text):
    return x,y,size,text,text


def guide_and_expected(style):
    if style==0:
        cover = [same(48,85,24,'AREA Glass Orchard')]
        sector = [same(48,122,23,'Sector: Lantern Grove')]
        raster_panel = [((48,160,397,195),'#304253')]
        def sheet(number, rows, extra=()):
            words = [same(62,185,20,f'Boulder {number}'),*extra]
            for i,(letter,name,grade) in enumerate(rows):
                y = 228+i*29
                words.extend((same(56,y,18,letter),same(111,y,18,name)))
                if isinstance(grade,tuple):
                    words.append((346,y,18,*grade))
                elif grade:
                    words.append(same(346,y,18,grade))
            # A caption and a nearby unrelated difficulty remain in the native layer.
            words.extend((same(445,228,17,'Slab photo'),same(445,257,17,'8A')))
            return words,raster_panel
        sheets = [(cover,None),(sector,None),
                  sheet(32,[('A','Amber Chime','6A'),('B','Pinwheel','6B'),('C','Plum Shadow',(None,'7A')),
                            ('D','Mist Bottle',('7B',None)),('E','Blue Bridge','6C')],
                        [same(379,228+29*4,17,'Overlapping')]),
                  sheet(47,[('A','Kite Nest','5C'),('B','Pearl Frame','6A'),('C','Silver Fern','6B')]),
                  sheet(83,[('N','Bearing','5A'),('E','Arrow','5B')], [same(53,150,16,'Compass')]),
                  sheet(84,[('A','Trainer','5A'),('B','Trainer Plus','5B')], [same(53,150,16,'Grade key')]),
                  ([same(58,125,23,'Sector: Inaccessible Hollow'),(58,140,21,None,'Sector: Upper Grove')],None),
                  sheet(85,[('A','Lost Dial','5A'),('B','Unseen Rope','5B')])]
        wanted = [('32','A','Amber Chime','6A'),('32','B','Pinwheel','6B'),('32','C','Plum Shadow',None),
                  ('32','D','Mist Bottle',None),('47','A','Kite Nest','5C'),('47','B','Pearl Frame','6A'),
                  ('47','C','Silver Fern','6B')]
        return scan_pdf(sheets,style),wanted

    cover = [same(76,88,25,'AREA Copper Fen')]
    sector = [same(267,114,20,'Secteur: Bramble Pocket')]
    raster_panel = [((250,192,588,237),'#a6bbaa')]
    def sheet(number, rows):
        words = [same(379,222,21,str(number))]
        for i,(letter,name,grade) in enumerate(rows):
            y = 265+i*35
            words.extend((same(266,y,18,letter),same(306,y,18,name),same(533-len(grade)*11,y,18,grade)))
        words.extend((same(39,265,17,'Wall photo'),same(41,300,17,'V9')))
        return words,raster_panel
    sheets = [(cover,None),(sector,None),
              sheet(7,[('A.','Quartz Cup','V2'),('B.','Clover Ripple','V10'),('C.','Dust Harp','V3')]),
              sheet(9,[('A.','Copper Veil','V5'),('B.','Paper Anvil','V3'),('C.','Juniper Song','V4')])]
    wanted = [('7','A','Quartz Cup','V2'),('7','B','Clover Ripple','V10'),('7','C','Dust Harp','V3'),
              ('9','A','Copper Veil','V5'),('9','B','Paper Anvil','V3'),('9','C','Juniper Song','V4')]
    return scan_pdf(sheets,style),wanted


@contextmanager
def captured(original):
    with TemporaryDirectory(prefix='scanned-lettered-pdf-') as scratch, patch.dict(environ,ENGINE_EVIDENCE_DIR=scratch):
        edition = str(uuid4())
        original_sha = blobs.put(original)
        original_path = blobs.path(original_sha)
        pages = []
        for page in range(1,capture.file_info(original_sha,'application/pdf')['pages']+1):
            result = capture.render_page(original_sha,'application/pdf',page,recognize_text=False)
            text = blobs.put(result['text'].encode())
            pages.append({**result,'id':db.stable_id(edition,'page',page),'version_id':edition,
                          'number':page,'sha256':text,'blob':text})
        yield SimpleNamespace(pdf=original_path,sha256=original_sha,version_id=edition),pages


@unittest.skipUnless(which('tesseract') and which('pdftotext') and all((FONTS/font).is_file() for font in SCAN_FONTS),
                     'requires local Tesseract, Poppler and the synthetic fixture fonts')
class ScannedLetteredPDFTests(unittest.TestCase):
    def test_invented_scans_recover_literal_rows_and_retain_uncertain_evidence(self):
        for style in range(2):
            with self.subTest(style=style):
                original, wanted = guide_and_expected(style)
                with captured(original) as (args,pages), patch.object(guide,'captured_pages',return_value=pages):
                    source = guide.read_source(args)
                    self.assertEqual(source,guide.read_source(args))
                got = [(x['rock'],x['number'],x['name'],x['grade']) for x in source['problems']]
                self.assertEqual(got,wanted,source['issues'])
                self.assertEqual({x['page'] for x in source['problems']},{3,4})
                self.assertFalse(source['photos'])
                self.assertFalse(source['maps'])
                self.assertNotIn('pages',source['letteredTextEvidence'])
                self.assertIn('unexamined',source['letteredTextEvidence']['code'])
                proofs_by_page = {}
                for item in source['problems']:
                    cite = item['sourceTable']
                    page = pages[item['page']-1]
                    self.assertEqual(cite['sourceLayout'],'scanned_lettered_boulder_table')
                    self.assertEqual(cite['pageImageSha256'],page['image_blob'])
                    self.assertEqual(cite['textSha256'],page['blob'])
                    self.assertEqual(cite['sectorEvidence']['name'],item['sector'])
                    self.assertEqual(cite['cells']['name']['text'],item['name'])
                    self.assertEqual(set(cite['cells']),{'name','label','grade'} if item['grade'] else {'name','label'})
                    self.assertTrue(all(hold['pageId']==page['id'] for hold in item['sourceHolds']))
                    proofs_by_page[item['page']] = cite['visualReadingSha256']
                for graph in source['observations']:
                    for fact in graph['facts']:
                        if fact['subject_kind']!='problem' or fact['field'] not in {'grade','source_label','name'}:
                            continue
                        citation = fact['citation']
                        locator = citation['locator']
                        self.assertEqual(citation['sourceText'],fact['value'])
                        self.assertEqual(locator['evidenceKind'],'visual')
                        self.assertGreater(locator['region']['width'],0)
                        self.assertEqual(locator['imageSha256'],pages[citation['pageNumber']-1]['image_blob'])
                        self.assertEqual(locator['climbTable']['visualReadingSha256'],proofs_by_page[citation['pageNumber']])
                if style==0:
                    negative = {(x.get('rock'),x.get('number'),x['code']) for x in source['issues'] if 'code' in x}
                    self.assertIn(('32','C','lettered_table_grade_unverified'),negative)
                    self.assertIn(('32','D','lettered_table_grade_unverified'),negative)
                    self.assertIn(('32','E','lettered_table_row_alignment_unverified'),negative)
                    self.assertIn(('83',None,'lettered_table_non_climb_graphic'),negative)
                    self.assertIn(('84',None,'lettered_table_non_climb_graphic'),negative)
                    self.assertIn(('85','A','lettered_table_sector_context_unverified'),negative)
