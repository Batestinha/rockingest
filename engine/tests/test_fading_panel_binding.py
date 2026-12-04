from contextlib import contextmanager
from shutil import which
import unittest
from unittest.mock import patch

import foreground_boulder_guide as guide
from test_scanned_lettered_pdf import FONTS, SCALE, SCAN_FONTS, captured, same, scan_pdf


ITALIC = 'NimbusSans-Italic.otf'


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
