from contextlib import contextmanager
from shutil import which
import unittest
from unittest.mock import patch

import foreground_boulder_guide as guide
from lettered_boulder_pdf import ScanReads
from test_scanned_lettered_pdf import FONTS, SCALE, SCAN_FONTS, captured, same, scan_pdf


ITALIC = 'NimbusSans-Italic.otf'
NARROW_ROWS = {
    '7':[('A','Silk Ladder','5a'),('B','Cork Nest','6b'),('C','Tin Cloud','6c+')],
    '46':[('A','Stone Finch','6a'),('B','Kite Garden','5c'),('C','Fern Tower','6c+')],
}


def invented(*, credit=False, long_title=False, disputed_title=False):
    words = [same(54,70,21,'ORCHARD CHAPTER')]
    rows = [('A','Lantern Glass','5a'),('B','Reed House','6b'),('C','Plow Handle','6c+')]
    if long_title or disputed_title:
        value = '2  9' if disputed_title else '29'
        words.extend(((49,190,18,'Boulder',None,'white'),(126,190,18,value,None,'white')))
    else:
        words.append((49,190,16,'Boulder 29A',None,'white'))
    for i,(tag,name,grade) in enumerate(rows):
        y = 228+26*i
        words.extend(((50,y,18,tag,None),(77,y,18,name,None),(248,y,18,grade,None)))
    if credit:
        words.extend(((61,306,16,'J.',None,'black',ITALIC),(89,306,16,'Winfield',None,'black',ITALIC),
                      (248,306,18,'8a+',None),(293,306,12,'alternate start',None)))
    words.append((51,720,12,None,'Indistinct fragments surround the diagram.'))
    def paint(draw,_):
        for x in range(345*SCALE):
            t = (x/(345*SCALE))**1.25
            tone = tuple(round(v*(1-t)+paper*t) for v,paper in zip((58,33,124),(252,251,246),strict=True))
            draw.line((46*SCALE+x,172*SCALE,46*SCALE+x,198*SCALE),fill=tone)
    return scan_pdf([(words,None)],0,paint=paint)


def narrow_neighbours(*, with_credit=True):
    panels = [(42,167,'7','Boulder',(39,24,139)),(330,167,'46','Bloc',(20,78,126))]
    words = [same(54,70,21,'ORCHARD CHAPTER')]
    for x,y,rock,title,_ in panels:
        # A low-contrast local suffix and two narrow neighboring strips.
        words.extend(((x+4,y+18,18,title,None,'white'),
                      (x+80,y+18,16,rock,None,'#a8adc2' if rock=='7' else '#bcc4d4')))
        for i,(tag,name,grade) in enumerate(NARROW_ROWS[rock]):
            row = y+57+27*i
            printed = tag+'.' if i==1 else tag
            words.extend(((x+4+(3 if i==1 else 0),row,17-2*(i==1),printed,None),
                          (x+31+6*i,row,18,name,None),(x+221,row,17,grade,None)))
    if with_credit:
        words.extend(((55,305,16,'J.',None,'black',ITALIC),(92,305,16,'Clayton',None,'black',ITALIC),
                      (263,305,17,'8a+',None),(297,305,12,'alternate start',None)))
    words.append((51,720,12,None,'Unrelated fragments surround the diagram.'))

    def paint(draw,_):
        for x,y,rock,title,tone in panels:
            for dx in range(246*SCALE):
                share = (dx/(246*SCALE))**1.8
                rgb = tuple(round(v*(1-share)+paper*share) for v,paper in zip(tone,(252,251,246),strict=True))
                draw.line((x*SCALE+dx,y*SCALE,x*SCALE+dx,(y+23)*SCALE),fill=rgb)
            # A speck and an off-baseline scrape occupy the same x-range as
            # a hypothetical last digit without having glyph-sized baseline ink.
            draw.ellipse(((x+105)*SCALE,(y+18)*SCALE,(x+108)*SCALE,(y+20)*SCALE),fill='#e8e4ea')
            draw.line(((x+111)*SCALE,(y+2)*SCALE,(x+114)*SCALE,(y+5)*SCALE),fill='#fafaeb',width=2)
    return scan_pdf([(words,None)],0,paint=paint)


@contextmanager
def read(original):
    with captured(original) as (args,pages), patch.object(guide,'captured_pages',return_value=pages):
        yield guide.read_source(args)


@unittest.skipUnless(which('tesseract') and which('pdftotext') and
                     all((FONTS/font).is_file() for font in (*SCAN_FONTS,ITALIC)),
                     'requires local Tesseract, Poppler and the synthetic fixture fonts')
class FadingPanelBindingTests(unittest.TestCase):
    def test_indented_initial_and_alternate_grade_are_held_apart_from_route_rows(self):
        with read(invented(credit=True)) as source:
            rows = source['unassignedTableRows']
            self.assertEqual([(r['rock'],r['number'],r['name'],r['grade']) for r in rows],[
                ('29A','A','Lantern Glass','5a'),('29A','B','Reed House','6b'),('29A','C','Plow Handle','6c+')])
            held, = [issue for issue in source['issues'] if issue['code']=='lettered_table_label_column_unverified']
            self.assertEqual(held['rock'],'29A')
            self.assertIn('Winfield',held['quote'])
            self.assertIn('region',held)

    def test_title_reader_recovers_the_digit_beyond_the_short_heading_crop(self):
        with read(invented(long_title=True)) as source:
            rows = source['unassignedTableRows']
            self.assertEqual([(r['rock'],r['number'],r['name']) for r in rows],[
                ('29','A','Lantern Glass'),('29','B','Reed House'),('29','C','Plow Handle')])
            self.assertTrue(all(r['sourceTable']['heading']=='Boulder 29' for r in rows[:3]))
            self.assertTrue(all(r['sourceTable']['headingIdentifierReadingSha256'] for r in rows))

    def test_separate_printed_digits_leave_the_physical_heading_unresolved(self):
        with read(invented(disputed_title=True)) as source:
            self.assertFalse(source.get('unassignedTableRows'))
            self.assertFalse(source['problems'])
            held, = [issue for issue in source['issues'] if issue['code']=='lettered_table_physical_heading_unresolved']
            self.assertIn('pageImageSha256',held)

    def test_literal_titles_and_varying_label_and_name_setbacks_keep_neighbouring_panels(self):
        with read(narrow_neighbours()) as source:
            rows = source['unassignedTableRows']
            self.assertCountEqual([(r['rock'],r['number'],r['name'],r['grade']) for r in rows],[
                (rock,letter,name,grade) for rock,rows in NARROW_ROWS.items() for letter,name,grade in rows],
                [(i.get('rock'),i.get('number'),i['code']) for i in source['issues']])
            self.assertFalse(any('Clayton' in row['name'] for row in rows))
            self.assertTrue(all(row['sourceTable']['headingIdentifierRegion']['width']>0 for row in rows))

    def test_disagreeing_isolated_ocr_does_not_override_complete_literal_and_native_ink(self):
        read_native = ScanReads.read

        def noisy_isolate(scanner, image, region, **options):
            result,error = read_native(scanner,image,region,**options)
            if options.get('alphabet') and result and len(result[0])==1:
                token,box = result[0][0]
                if token=='29A':
                    return ([('29',box)],result[1]),error
            return result,error

        with patch.object(ScanReads,'read',noisy_isolate),read(invented()) as source:
            self.assertEqual({r['rock'] for r in source['unassignedTableRows']},{'29A'})

    def test_native_trailing_digit_blocks_truncated_full_text(self):
        read_native = ScanReads.read

        def truncated_title(scanner, image, region, **options):
            result,error = read_native(scanner,image,region,**options)
            if options.get('bar') and not options.get('alphabet') and result:
                words = [(word,box) if word!='29' else ('2',{**box,'width':box['width']*.52})
                         for word,box in result[0]]
                return (words,result[1]),error
            return result,error

        with patch.object(ScanReads,'read',truncated_title),read(invented(long_title=True)) as source:
            self.assertFalse(source.get('unassignedTableRows'))
            self.assertIn('lettered_table_physical_heading_unresolved',{issue['code'] for issue in source['issues']})
