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
from lettered_boulder_pdf import ScanReads, read_fading_tables
from rockingest_engine import blobs, capture, db


WIDTH, HEIGHT = 620, 780
SCALE = 2
FONTS = Path(environ.get('ROCKINGEST_SCANNED_TEST_FONTS','/usr/share/fonts/urw-base35'))
SCAN_FONTS = ('NimbusSans-Regular.otf','NimbusMonoPS-Regular.otf')


def stream(data, metadata=''):
    return f'<< {metadata} /Length {len(data)} >>\nstream\n'.encode()+data+b'\nendstream'


def scan_pdf(sheets, style, *, paint=None):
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
        if paint:
            paint(draw,len(pages)-1)
        for (x,y,right,bottom), color in bars or []:
            draw.rectangle(tuple(p*SCALE for p in (x,y,right,bottom)),fill=color)
        text = []
        for x,y,size,printed,embedded,*ink in words:
            # The string in the image is independent of the embedded OCR; None omits a layer.
            inverted = any(x0<=x<=x1 and y0<y<y1 and color=='#304253' for (x0,y0,x1,y1),color in bars or [])
            if printed is not None:
                font = ImageFont.truetype(str(FONTS/(ink[1] if len(ink)>1 else SCAN_FONTS[style])),size*SCALE)
                draw.text((x*SCALE,y*SCALE),printed,font=font,fill=ink[0] if ink else 'white' if inverted else 'black',anchor='ls')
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


def fading_guide(*, assigned=False, repeat=1):
    panels = [(29,201,[('A','Moonshell','6a'),('B','Reed House','7b+'),('C','Plow Handle','5+')]),
              (57,345,[('A','Tide Basket','6c'),('B','Pocket Train',None),('C','Aster Bowl X','4+')])]
    words = [same(61,74,20,'LOW BANK CHAPTER')]
    for rock,y,rows in panels:
        words.append((49,y+18,18,f'Bloc {rock}',None,'white'))
        for i,(label,name,grade) in enumerate(rows):
            row = y+51+i*25
            words.extend(((50,row,17,label,None),(77,row,17,name+(' *' if i==0 else ''),None)))
            if grade:
                words.append((248,row,17,grade,None))
            words.append((300,row,12,'low wall',None))
    words.extend([(423,141,14,'Boulder 45',None),(416,169,15,'A   Fern Rope   9c',None),
                  (45,532,18,'Compass',None,'white'),(49,568,17,'N   Bearings   6c',None),
                  (49,587,17,'E   Northing   8b',None),(75,720,12,None,'The embedded scan text is disordered and incomplete.')])
    def paint(draw,index):
        if assigned and index<2:
            return
        def band(x,y,w,h,body):
            for col in range(w*SCALE):
                t = (col/(w*SCALE))**1.25
                tone = tuple(round(v*(1-t)+paper*t) for v,paper in zip(body,(252,251,246),strict=True))
                draw.line((x*SCALE+col,y*SCALE,x*SCALE+col,(y+h)*SCALE),fill=tone)
        for _,y,_ in panels:
            band(46,y,346,26,(31,94,105))
        band(42,514,319,25,(85,51,100))
        draw.rectangle((411*SCALE,106*SCALE,590*SCALE,413*SCALE),fill='#758186')
        draw.rectangle((420*SCALE,123*SCALE,488*SCALE,148*SCALE),fill='#dcc4ae')
        draw.line((520*SCALE,127*SCALE,560*SCALE,282*SCALE),fill='#a83325',width=4)
        draw.line((37*SCALE,100*SCALE,37*SCALE,678*SCALE),fill='#615656',width=2)
        # A visible unlettered emblem occupies one grade cell.
        cx,cy=251*SCALE,410*SCALE
        draw.polygon([(cx-8,cy),(cx+15,cy-7),(cx+25,cy+2),(cx+2,cy+7)],fill='#32754a')
    sheets = [(words,None)]*repeat
    if assigned:
        sheets[:0] = [([same(52,88,24,'AREA Copper Fields')],None),([same(51,110,24,'Sector: Mallow Basin')],None)]
    return scan_pdf(sheets,0,paint=paint),[(str(rock),label,name,grade) for rock,_,rows in panels for label,name,grade in rows]


@unittest.skipUnless(which('tesseract') and which('pdftotext') and all((FONTS/font).is_file() for font in SCAN_FONTS),
                     'requires local Tesseract, Poppler and the synthetic fixture fonts')
class FadingLetteredPDFTests(unittest.TestCase):
    def test_scoped_panel_rows_wait_separately_for_an_unprinted_place(self):
        for assigned in (False,True):
            with self.subTest(assigned=assigned):
                original,wanted = fading_guide(assigned=assigned)
                with captured(original) as (args,pages), patch.object(guide,'captured_pages',return_value=pages):
                    source = guide.read_source(args)
                rows = source['problems'] if assigned else source.get('unassignedTableRows',[])
                self.assertEqual([(r['rock'],r['number'],r['name'],r['grade']) for r in rows],wanted,source['issues'])
                self.assertEqual(len(source['observations']),int(assigned))
                self.assertFalse(source['photos'])
                self.assertFalse(source['maps'])
                for row in rows:
                    proof = row['sourceTable']
                    self.assertEqual(proof['sourceLayout'],'fading_lettered_boulder_table')
                    self.assertEqual(proof['pageImageSha256'],pages[-1]['image_blob'])
                    self.assertEqual(proof['textSha256'],pages[-1]['blob'])
                    self.assertEqual(proof['cells']['name']['text'],row['name'])
                    self.assertNotEqual(proof['headingRegion'],proof['rowRegion'])
                    if not assigned:
                        self.assertEqual(row['unassignedScope'],['area','sector'])
                        self.assertIsNone(row['sector'])
                    if row['grade'] is None:
                        self.assertNotIn('grade',proof['cells'])
                        self.assertIn('lettered_table_grade_unverified',{h['code'] for h in row['sourceHolds']})

    @unittest.skipUnless(environ.get('ROCKINGEST_SCOPED_FADING_PDF_PAGE'), 'requires the individually released first-page image')
    def test_scoped_training_image_has_one_unreadable_grade_cell(self):
        path = Path(environ['ROCKINGEST_SCOPED_FADING_PDF_PAGE'])
        self.assertEqual(sha256(path.read_bytes()).hexdigest(),'eb85280e41922feed2498c568e08c804b3566b27b97f06ff5ab6bf31a6f93764')
        with Image.open(path) as source:
            panels,holds = read_fading_tables(source.convert('RGB'),ScanReads())
        self.assertEqual([(panel['rock'],entry['number'],entry['name'],entry['grade'])
                          for panel in panels for entry in panel['entries']],[
            ('7','A','Estemuerte','7a'),('7','B','El remanente','6a+'),
            ('8','A','La rodilla de Luxor','6a'),('8','B','Viruta','4'),
            ('8','C','Madagascar','3+'),('8','D','Encantados','4+'),
            ('9','A','Boulder king','5+'),('9','B','El camaleón','6a'),('9','C','El cocodrilo',None)])
        unknown = [(hold['rock'],hold['number']) for hold in holds if hold['code']=='lettered_table_grade_unverified']
        self.assertEqual(unknown,[('9','C')])
