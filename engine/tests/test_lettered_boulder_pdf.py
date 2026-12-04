from contextlib import closing
from hashlib import sha256
from os import environ
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

import pypdfium2

import foreground_boulder_guide as guide
from foreground_pdf_inventory import register_inventory
from lettered_boulder_pdf import parse, rows, secondary_pages, verify_panel
from rockingest_engine import auto_publish, blobs, climb_assembly, db, locations, source_appearances


def small_pdf(sheets, *, drawings=None, catalog=''):
    objects = [f'<< /Type /Catalog /Pages 2 0 R {catalog} >>'.encode(), b'',
               b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>']
    pages = []
    for index,words in enumerate(sheets):
        page = len(objects)+1
        pages.append(f'{page} 0 R')
        # DrawOrder deliberately follows the producer's list, independent of visual column order.
        commands = '\n'.join([*(drawings or {}).get(index,[]),
                              *(f'BT /F1 14 Tf {x} {y} Td ({text}) Tj ET' for x,y,text in words)]).encode()
        objects.extend([f'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 3 0 R >> >> /Contents {page+1} 0 R >>'.encode(),
                        f'<< /Length {len(commands)} >>\nstream\n'.encode()+commands+b'\nendstream'])
    objects[1] = f'<< /Type /Pages /Count {len(pages)} /Kids [{" ".join(pages)}] >>'.encode()
    pdf, offsets = bytearray(b'%PDF-1.6\n'), []
    for index,data in enumerate(objects,1):
        offsets.append(len(pdf))
        pdf.extend(f'{index} 0 obj\n'.encode()+data+b'\nendobj\n')
    xref = len(pdf)
    positions = ''.join(f'{place:010} 00000 n \n' for place in offsets)
    pdf.extend(f'xref\n0 {len(objects)+1}\n0000000000 65535 f \n{positions}trailer\n<< /Size {len(objects)+1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n'.encode())
    return bytes(pdf)


def measured_pages(path,edition):
    captured=[]
    with pypdfium2.PdfDocument(path) as document:
        for index in range(len(document)):
            with closing(document[index]) as page, closing(page.get_textpage()) as text:
                body=text.get_text_range()
                w,h=page.get_size()
                digest=sha256(body.encode()).hexdigest()
                captured.append({'id':db.stable_id(edition,index),'version_id':edition,'number':index+1,
                    'text':body,'geometry':{'layers':[locations.native(page,text,w,h)]},
                    'image_blob':sha256(f'image {index}'.encode()).hexdigest(),'sha256':digest,'blob':digest})
    return captured


def read(path):
    edition=str(uuid4())
    pages=measured_pages(path,edition)
    args=SimpleNamespace(pdf=path,sha256=sha256(path.read_bytes()).hexdigest(),version_id=edition)
    with patch.object(guide,'captured_pages',return_value=pages):
        return guide.read_source(args),pages


class TablePDFTests(unittest.TestCase):
    def test_scrambled_paint_order_missing_grade_shifted_cell_and_duplicate_label(self):
        def line(y,grade,notes,letter,name,name_x=180):
            return [(x,y,text) for x,text in ((400,notes),(name_x,name),(48,grade),(119,letter)) if text]
        tables = [(49,739,'Boulder 61'),*line(682,'Grade','Notes','Letter','Name'),
                  *line(655,'V6','High finish','d','Ivory Ladder'),
                  *line(630,'','','E','Quiet Arete'),
                  *line(605,'V5','','F','V8'),
                  *line(580,'V7','','G','Shifted',230),
                  *line(555,'V3','','H','Elm Edge'),
                  *line(530,'V3','','H','Wet Edge')]
        with TemporaryDirectory(prefix='lettered-pdf-test-') as tmp:
            path=Path(tmp)/'scrambled.pdf'
            path.write_bytes(small_pdf([[(45,744,'AREA River Basin')],[(48,741,'Lower Bank')],tables]))
            result,pages=read(path)
            panel,=parse(rows(pages[2]))[0]
            secondary=secondary_pages(path)[2]
            self.assertEqual(verify_panel(panel,secondary),{'D','E'})
            self.assertEqual(verify_panel(panel,secondary.replace('Boulder 61','Boulder 62')),set())
        self.assertEqual([(r['number'],r['name'],r['grade']) for r in result['problems']],
                         [('D','Ivory Ladder','V6'),('E','Quiet Arete',None)])
        holds=[issue for issue in result['issues'] if issue['code'].startswith('lettered_table_')]
        self.assertEqual([issue['code'] for issue in holds],[
            'lettered_table_grade_unverified','lettered_table_name_unverified','lettered_table_row_alignment_unverified',
            'lettered_table_duplicate_label','lettered_table_duplicate_label'])
        self.assertEqual({issue['pageId'] for issue in holds},{pages[2]['id']})
        self.assertTrue(all('region' in issue and issue['textSha256']==pages[2]['blob'] for issue in holds))
        self.assertEqual(result['letteredTextEvidence']['code'],'lettered_text_scope_contains_unexamined_source_evidence')
        facts=result['observations'][0]['facts']
        exact={(fact['field'],fact['value'],fact['citation']['sourceText']) for fact in facts
               if fact['subject_kind']=='problem' and fact['field'] in ('name','grade','description','source_label')}
        self.assertIn(('grade','V6','V6'),exact)
        self.assertIn(('source_label','d','d'),exact)
        self.assertIn(('name','Ivory Ladder','Ivory Ladder'),exact)
        self.assertIn(('description','High finish','High finish'),exact)
        self.assertEqual(result['photos'],[])

    @unittest.skipUnless(environ.get('ROCKINGEST_LETTERED_PDF_FIXTURES'), 'requires the three frozen independent publisher PDFs')
    def test_original_fixture_rows_and_map_legend(self):
        directory=Path(environ['ROCKINGEST_LETTERED_PDF_FIXTURES'])
        expected={'quarry':[('12','A','Driftwood','5B'),('12','B','Tide Clock','6A+'),('12','C','West Step','4'),
                            ('13','A','First Rain','6B'),('13','B','Copper Seam','6C')],
                  'terrace':[('27','A','Copper Step','V1'),('27','B','Somersault','V4'),('27','C','Morning Sky','V3')],
                  'legend':[]}
        for tag,wanted in expected.items():
            with self.subTest(tag=tag):
                result,pages=read(directory/(tag+'.pdf'))
                self.assertEqual([(r['rock'],r['number'],r['name'],r['grade']) for r in result['problems']],wanted)
                self.assertEqual(result['issues'],[])
                self.assertEqual(result['photos'],[])
                for entry in result['problems']:
                    measured=entry['sourceTable']
                    self.assertEqual(measured['pageId'],pages[2]['id'])
                    self.assertEqual(measured['cells']['name']['text'],entry['name'])
                    self.assertEqual(len(entry['sourceHolds']),3)

    @unittest.skipUnless(environ.get('ROCKINGEST_LETTERED_PDF_FIXTURES') and environ.get('ROCKINGEST_LETTERED_PDF_TEST_DSN'),
                         'requires the independent PDFs and an empty disposable PostgreSQL database')
    def test_durable_inventory_replay_and_normal_approval_eligibility(self):
        fixture=Path(environ['ROCKINGEST_LETTERED_PDF_FIXTURES'])/'quarry.pdf'
        with TemporaryDirectory(prefix='lettered-pdf-evidence-') as evidence, patch.dict(environ,{
                'ENGINE_DATABASE_URL':environ['ROCKINGEST_LETTERED_PDF_TEST_DSN'],
                'ENGINE_DATABASE_POOL':'off','ENGINE_EVIDENCE_DIR':evidence}):
            with db.connect() as conn:
                self.assertIsNone(conn.execute("SELECT to_regclass('engine_schema') initial").fetchone()['initial'])
            db.migrate()
            source,edition=(str(uuid4()) for _ in range(2))
            sha=blobs.put(fixture.read_bytes())
            version={'id':edition,'source_id':source,'sha256':sha}
            with db.connect() as conn:
                conn.execute("INSERT INTO sources(id,identity,kind,display_name) VALUES(%s,%s,'file','Fixture')",(source,'sha256:'+sha))
                conn.execute("INSERT INTO versions(id,source_id,number,sha256,original_blob,media_type) VALUES(%s,%s,1,%s,%s,'application/pdf')",
                             (edition,source,sha,sha))
                conn.execute("INSERT INTO settings(id,configuration,operation_mode,paused,proposal_review) VALUES(1,'{}','automatic',false,false) ON CONFLICT(id) DO UPDATE SET paused=false, operation_mode='automatic'")
            def approval_eligibility(version,counts):
                with db.connect() as conn:
                    return {str(fact['id']) for fact in auto_publish.clean_facts(conn,edition)}
            args=SimpleNamespace(pdf=fixture,sha256=sha,version_id=edition)
            observed=[]
            for attempt in range(2):
                result=guide.read_source(args)
                bundle=Path(environ.get('ROCKINGEST_ASSEMBLY_TEST_BUNDLE',str(climb_assembly.BUNDLE)))
                with patch.object(guide,'approve',side_effect=approval_eligibility), patch.object(climb_assembly,'BUNDLE',bundle):
                    register_inventory(version,result)
                    _, eligible=guide.verify_reading(fixture,version,result)
                with db.connect() as conn:
                    report=source_appearances.report(conn,source)
                    revisions=conn.execute('SELECT id FROM facts WHERE version_id=%s ORDER BY id',(edition,)).fetchall()
                self.assertEqual((report['identified'],report['received'],report['allViewsChecked']),(5,0,0))
                self.assertEqual((len(eligible),len(revisions)),(32,32))
                self.assertEqual(len({entry['subjectId'] for entry in report['entries']}),5)
                self.assertEqual(len({entry['rock']['sourceSubjectId'] for entry in report['entries']}),2)
                self.assertEqual({entry['rock']['citation']['printedLabel'] for entry in report['entries']},{'12','13'})
                self.assertTrue(all(entry['subjectId'] and not entry['appearances'] for entry in report['entries']))
                self.assertEqual({tuple(entry['missing']) for entry in report['entries']},{('line','location','photograph')})
                observed.append((report,eligible,revisions))
            self.assertEqual(observed[0],observed[1])
