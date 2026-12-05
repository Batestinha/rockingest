"""Invented printed headers and ordinary unassigned rows from sealed PDF captures."""
from contextlib import nullcontext
from copy import deepcopy
from io import BytesIO
from os import environ
from shutil import which
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from PIL import Image, ImageDraw, ImageFont

import foreground_boulder_guide as foreground
import foreground_pdf_inventory as inventory
import lettered_boulder_pdf as reader
from rockingest_engine import blobs, source_pdf_scan_resume as checkpoint
from test_scanned_lettered_pdf import FONTS, SCAN_FONTS, captured, same, scan_pdf


FONT = FONTS / SCAN_FONTS[0]
NEEDS_OCR = bool(FONT.is_file() and which('tesseract') and which('pdftotext'))


def captured_sheet(number, *, header=None, side='left', header2=None, body=(), graphic=False):
    width,height = 900,1120
    paper = Image.new('RGB',(width,height),'#faf9f3')
    draw = ImageDraw.Draw(paper)

    def band(label,side):
        left = 20 if side=='left' else 600
        draw.rectangle((left,5,left+280,52),fill='#47281c')
        draw.text((left+16,12),label,font=ImageFont.truetype(str(FONT),30),fill='white')

    if header:
        band(header,side)
    if header2:
        band(header2,'right' if side=='left' else 'left')
    if graphic:
        draw.rectangle((20,5,300,52),fill='#47281c')
        draw.ellipse((63,15,175,40),fill='white')
    text,spans = '',[]
    for y,visible,embedded in body:
        font = ImageFont.truetype(str(FONT),31)
        draw.text((63,y),visible,font=font,fill='black')
        if embedded:
            left,top,right,bottom = draw.textbbox((63,y),visible,font=font)
            box = {'x':left/width,'y':top/height,'width':(right-left)/width,'height':(bottom-top)/height}
            spans.append({'start':len(text),'end':len(text)+len(embedded),'rotation':0,'box':box})
            text += embedded+'\n'
    with BytesIO() as raw:
        paper.save(raw,format='PNG')
        image = blobs.put(raw.getvalue())
    content = blobs.put(text.encode())
    return {'version_id':'edition','number':number,'id':f'page-{number}','image_blob':image,'text':text,
            'blob':content,'width':width,'height':height,'geometry':{'imageSha256':image,
            'imageRegions':[{'width':1,'height':1}],'layers':[{'text':text,'spans':spans}]}}


@skipUnless(NEEDS_OCR,'needs Tesseract, Poppler and the synthetic fixture font')
class PrintedChapter(TestCase):
    def setUp(self):
        temp = self.enterContext(TemporaryDirectory(prefix='pdf-printed-chapter-tests-'))
        self.enterContext(patch.dict(environ,ENGINE_EVIDENCE_DIR=temp))

    def read(self,specs):
        return {page['number']:reader.read_running_header_page(page,reader.ScanReads(),raster_opener=opener)
                for page,opener in specs}

    def test_exact_sector_literal_follows_mirrored_header_with_typed_area_witness(self):
        opener = captured_sheet(1,body=((139,'Área: Vale Claro','Área: Vale Claro'),
                                       (198,'Sector: Évora','Sector: Évora')))
        left = captured_sheet(2,header='ÉVORA')
        right = captured_sheet(3,header='Évora',side='right')
        opposite = captured_sheet(4,header='Evora')
        readings = self.read([(opener,False),(left,False),(right,False),(opposite,False)])
        scopes = reader.running_header_scopes(readings)
        self.assertEqual(set(scopes),{2,3},readings)
        first = scopes[2]
        self.assertEqual((first['kind'],first['name']),('sector','Évora'))
        self.assertEqual(first['printedHeader']['quote'],'ÉVORA')
        self.assertEqual(first['repeatedHeader']['quote'],'Évora')
        self.assertEqual(first['printedHeader']['side'],'left')
        self.assertEqual(first['repeatedHeader']['side'],'right')
        self.assertEqual(first['printedHeader']['pageImageSha256'],left['image_blob'])
        self.assertEqual(first['sectionAnchor']['pageTextSha256'],opener['blob'])
        self.assertEqual(first['areaAnchor']['quote'],'Área: Vale Claro')
        self.assertEqual(first['sectionAnchor']['quote'],'Sector: Évora')
        self.assertIsNotNone(first['printedHeader']['region'])
        self.assertNotEqual(first['printedHeader']['visualReadingSha256'],first['sectionAnchor']['visualReadingSha256'])

    def test_raster_map_title_supports_printed_chapter_without_a_geographic_level(self):
        opener = captured_sheet(1,body=((146,'Map of Granite Hollow',None),))
        left = captured_sheet(2,header='GRANITE HOLLOW')
        right = captured_sheet(3,header='GRANITE HOLLOW',side='right')
        readings = self.read([(opener,True),(left,False),(right,False)])
        self.assertEqual(set(reader.running_header_scopes(readings)),{2,3},readings)
        scope = reader.running_header_scopes(readings)[3]
        self.assertEqual((scope['kind'],scope['name']),('printedChapter','Granite Hollow'))
        self.assertEqual(scope['sectionAnchor']['role'],'map')
        self.assertIsNone(scope['areaAnchor'])
        self.assertEqual(reader.running_header_scopes({1:readings[1],2:readings[2]}),{})

    def test_one_side_can_be_evidence_with_a_repeat_and_a_typed_sector_without_area(self):
        opener = captured_sheet(1,body=((139,'Sector map: Bracken','Sector map: Bracken'),))
        left = captured_sheet(2,header='BRACKEN')
        another = captured_sheet(3,header='BRACKEN')
        readings = self.read([(opener,False),(left,False),(another,False)])
        result = reader.running_header_scopes(readings)
        self.assertEqual(set(result),{2,3},readings)
        self.assertEqual(result[2]['kind'],'sector')
        self.assertIsNone(result[2]['areaAnchor'])

    def test_advertising_navigation_competing_and_graphic_fixtures_do_not_bind(self):
        scenarios = [
            [(captured_sheet(1,body=((150,'Map Legend','Map Legend'),)),True),
             (captured_sheet(2,header='Ropeworks'),False),(captured_sheet(3,header='Ropeworks',side='right'),False)],
            [(captured_sheet(1,body=((150,'Sector Index','Sector Index'),)),False),
             (captured_sheet(2,header='Index'),False),(captured_sheet(3,header='Index',side='right'),False)],
            [(captured_sheet(1,body=((150,'Sector: Juniper','Sector: Juniper'),)),False),
             (captured_sheet(2,header='Juniper',header2='Ash Hollow'),False),(captured_sheet(3,header='Juniper'),False)],
            [(captured_sheet(1,body=((150,'Chapter: Cairn','Chapter: Cairn'),)),False),
             (captured_sheet(2,graphic=True),False),(captured_sheet(3,graphic=True),False)],
            [(captured_sheet(1,body=((150,'Photo: Mallow','Photo: Mallow'),)),False),
             (captured_sheet(2,header='Mallow'),False),(captured_sheet(3,header='Mallow'),False)],
            [(captured_sheet(1,body=((150,'Sector: Mallow','Sector: Bramble'),)),False),
             (captured_sheet(2,header='Mallow'),False),(captured_sheet(3,header='Mallow'),False)],
        ]
        for scenario in scenarios:
            with self.subTest(scenario=scenario[0][0]['text']):
                readings = self.read(scenario)
                self.assertEqual(reader.running_header_scopes(readings),{},readings)

    def test_post_table_checkpoint_resumes_without_reopening_sealed_pages(self):
        pages = [captured_sheet(1,body=((147,'Chapter: Puddles','Chapter: Puddles'),)),
                 captured_sheet(2,header='PUDDLES'),captured_sheet(3,header='PUDDLES',side='right')]
        saved = {}

        def identity(kind,data):
            return kind,checkpoint.digest(data)

        def load(kind,data):
            return saved.get(identity(kind,data))

        def seal(kind,data,value):
            saved[identity(kind,data)] = {'value':deepcopy(value)}
            return value

        earlier = checkpoint.ScanSlice('source','edition','original','basis')
        table = earlier.input_for(pages[1],'table')
        seal(checkpoint.PAGE,table,['prior source table'])
        held = [{'page':2,'name':'Amber Chime'},{'page':3,'name':'Mossbell'}]
        visits = []

        def image(page):
            visits.append(page['number'])
            return original_render(page)

        original_render = reader.rendered_page
        with patch.object(reader,'rendered_page',side_effect=image), patch.object(checkpoint,'MAX_SLICE_PAGES',2):
            for pass_number in (1,2):
                scan = checkpoint.ScanSlice('source','edition','original','basis')
                scan.restore,scan.seal,scan.progress = load,seal,lambda *args:{'processedPageThrough':3,'sealedOpticalReads':7}
                progress = foreground.read_printed_scopes(pages,held,scan)
                if pass_number==1:
                    initial = {'scanReading':{'processedPageThrough':3,'sealedOpticalReads':7}}
                    self.assertTrue(checkpoint.advanced(initial,{'scanReading':progress}))
                    self.assertEqual(progress['nextHeaderPage'],3)
                    self.assertNotIn('printedScope',held[0])
                else:
                    self.assertIsNone(progress)
        self.assertEqual(visits,[1,2,3])
        self.assertEqual(load(checkpoint.PAGE,table)['value'],['prior source table'])
        self.assertEqual({row['printedScope']['name'] for row in held},{'Puddles'})

    def test_ordinary_reader_preserves_every_held_row_and_inventory_identity(self):
        anchor = [(45,145,24,'Chapter: Varnish','Chapter: Varnish')]

        def panel(rock,side):
            left = 45 if side=='left' else 444
            words = [(left+15,29,19,'VARNISH',None,'white'),(49,219,18,f'Bloc {rock}',None,'white')]
            for i,(label,name,grade) in enumerate((('A','Moonshell','6a'),('B','Reed House','7b+'),('C','Plow Handle','5+'))):
                y = 252+i*25
                words.extend(((50,y,17,label,None),(77,y,17,name,None),(248,y,17,grade,None)))
            words.append(same(75,720,12,'The embedded scan text is incomplete.'))
            return words,[((left,5,left+156,35),'#482217')]

        def paint(draw,index):
            if index==0:
                return
            for x in range(346*2):
                ratio = (x/(346*2))**1.25
                color = tuple(round(v*(1-ratio)+paper*ratio) for v,paper in zip((31,94,105),(252,251,246),strict=True))
                draw.line((46*2+x,201*2,46*2+x,227*2),fill=color)

        pdf = scan_pdf([(anchor,None),panel(29,'left'),panel(57,'right')],0,paint=paint)
        with captured(pdf) as (args,pages), patch.object(foreground,'captured_pages',return_value=pages):
            with patch.object(foreground,'read_printed_scopes',return_value=None):
                stock = foreground.read_source(args)
            candidate = foreground.read_source(args)
        rows = candidate['unassignedTableRows']
        self.assertEqual(len(rows),6,candidate['issues'])
        self.assertEqual({row['printedScope']['name'] for row in rows},{'Varnish'})
        self.assertEqual(stock,{**candidate,'unassignedTableRows':[{k:v for k,v in row.items() if k!='printedScope'} for row in rows]})
        version = {'id':args.version_id,'sha256':args.sha256}
        with (patch.object(inventory,'connect',return_value=nullcontext(None)),
              patch.object(inventory,'reader_revision',return_value='same-inventory-basis'),
              patch.object(inventory.source_appearances,'inventory') as receive):
            inventory.register_inventory(version,stock)
            inventory.register_inventory(version,candidate)
        old,new = [call.args[3] for call in receive.call_args_list]
        self.assertEqual([x['sourceRowKey'] for x in new],[x['sourceRowKey'] for x in old])
        self.assertTrue(all(x['subjectId'] is None and x['source']['printedScope'] for x in new))
        for row in new:
            row['source'].pop('printedScope')
        self.assertEqual(old,new)
