import io
import json
import os
import copy
from contextlib import closing
import re
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from climbing_ingest_worker.capture_formats import extract_archive, validate_docx, PreparationError, normalized_entry
from climbing_ingest_worker.capture_cleanup import (clean_pdf, pdf_snapshot, validate_pdf, run_offline,
    RECIPE, PDF_SYNTAX_REPAIR_VERSION)
from climbing_ingest_worker.capture_preparation import publish, process_preparation, delete_replaced_inputs
from climbing_ingest_worker.evidence import file_sha256


class ArchiveTests(unittest.TestCase):
    def archive(self, entries, *, compression=zipfile.ZIP_STORED):
        root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        source=root/'source.zip'
        with zipfile.ZipFile(source,'w',compression=compression) as archive:
            for name,data in entries:
                archive.writestr(name,data)
        return source,root/'out'

    def test_pdf_and_unsupported_are_hashed_without_unsafe_output_names(self):
        source,dest=self.archive([('topos/á.pdf',b'%PDF-1.7\nfixture'),('notes.txt',b'note')])
        entries=extract_archive(source,dest)
        self.assertEqual([e['name'] for e in entries],['topos/á.pdf','notes.txt'])
        self.assertEqual(entries[0]['mediaType'],'application/pdf')
        self.assertIsNone(entries[1]['mediaType'])
        self.assertEqual(entries[0]['sha256'],file_sha256(entries[0]['path']))

    def test_traversal_links_duplicates_nested_and_spoofing(self):
        link=zipfile.ZipInfo('link.pdf');link.create_system=3;link.external_attr=(stat.S_IFLNK|0o777)<<16
        examples=[[('../x.pdf',b'%PDF-')], [('a.pdf',b'%PDF-'),('a.pdf',b'%PDF-')],
          [(link,b'/outside')],[('inside.zip',b'PK\x03\x04')],[('lie.pdf',b'not a PDF')],
          [('hidden.bin',b'PK\x03\x04')],[('hidden.bin',b'\x1f\x8bcompressed')],
          [('renamed.docx',b'PK\x03\x04nested archive')],[('notes.txt',b'unsupported')]]
        for entries in examples:
            with self.subTest(entries=entries):
                source,dest=self.archive(entries)
                with self.assertRaises((PreparationError,zipfile.BadZipFile)):extract_archive(source,dest)

    def test_limits_use_decimal_bytes_and_per_entry_ratio(self):
        source,dest=self.archive([('huge.pdf',b'%PDF-'+b'x'*1_000_000)],compression=zipfile.ZIP_DEFLATED)
        with self.assertRaisesRegex(PreparationError,'compression_limit'):extract_archive(source,dest)
        source,dest=self.archive([(str(i)+'.pdf',b'%PDF-') for i in range(501)])
        with self.assertRaisesRegex(PreparationError,'entry_limit'):extract_archive(source,dest)

    def test_paths_reject_drive_backslash_and_normalization_duplicates(self):
        for name in ['C:/a.pdf','/a.pdf','a\\b.pdf','a/./b.pdf','a//b.pdf','a\x00.pdf']:
            with self.assertRaises(PreparationError):normalized_entry(name)
        source,dest=self.archive([('a\u0301.pdf',b'%PDF-'),('á.pdf',b'%PDF-')])
        with self.assertRaises(PreparationError):extract_archive(source,dest)

    def test_docx_rejects_macros_and_external_content(self):
        core=[('[Content_Types].xml',b'<Types><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>'),
              ('_rels/.rels',b'<Relationships/>'),('word/document.xml',b'<document/>')]
        source,dest=self.archive(core);validate_docx(source,dest)
        for entry in [('word/vbaProject.bin',b'macro'),('word/_rels/document.xml.rels',b'<Relationships><Relationship TargetMode="External" Type="image" Target="https://example.com/image"/></Relationships>'),
                      ('word/document.xml',b'<!DOCTYPE x [<!ENTITY data SYSTEM "file:///etc/passwd">]><x>&data;</x>')]:
            source,dest=self.archive([item for item in core if item[0]!=entry[0]]+[entry])
            with self.assertRaises(PreparationError):validate_docx(source,dest)


class PdfCleanupTests(unittest.TestCase):
    def test_line_agreement_preserves_supported_names_without_admitting_neighbouring_conflicts(self):
        from climbing_ingest_worker.capture_cleanup import admit_cleanup_lines
        region={'role':'text','hypotheses':[
            {'recipe':'gray','text':'1 São João 6b+ ?\nAproximacão'},
            {'recipe':'contrast','text':'1 São João 6b+ ?\nAproximação'},
            {'recipe':'adaptive','text':'1 Sao Joao 6b+ ?\nAproximacao'}]}
        self.assertEqual(admit_cleanup_lines(region)['admittedText'],'1 São João 6b+ ?')
        self.assertNotIn('admittedText',admit_cleanup_lines({**region,'role':'picture'}))
        self.assertNotIn('admittedText',admit_cleanup_lines({**region,'hypotheses':[region['hypotheses'][0]]*2}))

    def pdf(self,root,hidden=False):
        import pikepdf
        source=root/'source.pdf'
        with pikepdf.Pdf.new() as pdf:
            page=pdf.add_blank_page(page_size=(400,500))
            page.Resources=pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=pdf.make_indirect(
                pikepdf.Dictionary(Type=pikepdf.Name.Font,Subtype=pikepdf.Name.Type1,BaseFont=pikepdf.Name.Helvetica))))
            content=b'BT /F1 14 Tf 25 450 Td (1 Sao Joao 6a+ ?) Tj ET\n20 40 120 100 re S\n'
            if hidden:
                content+=b'BT /F1 14 Tf 3 Tr 25 200 Td (ROCK TEXTURE GIBBERISH 999) Tj ET\n'
            page.Contents=pdf.make_stream(content)
            page.Annots=pikepdf.Array([pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.Annot,
                Subtype=pikepdf.Name.Link,Rect=pikepdf.Array([20,40,140,140]),Border=pikepdf.Array([0,0,0]),
                A=pikepdf.Dictionary(S=pikepdf.Name.URI,URI=pikepdf.String('https://example.com/topo'))))])
            pdf.docinfo['/Title']='Synthetic repair fixture'
            pdf.save(source,object_stream_mode=pikepdf.ObjectStreamMode.disable)
        return source

    def test_clean_native_pdf_keeps_exact_bytes(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);source=self.pdf(root);digest=file_sha256(source)
            output,receipt=clean_pdf(source,root)
            self.assertEqual(output,source);self.assertEqual(file_sha256(output),digest)
            self.assertTrue(receipt['validation']['passed'])

    def damaged_xref_pdf(self, root):
        source = self.pdf(root)
        data = source.read_bytes()
        info = int(re.search(rb'/Info (\d+) 0 R', data).group(1))
        offset = int(re.search(rb'startxref\s+(\d+)', data).group(1))
        lines = data[offset:].splitlines(keepends=True)
        self.assertEqual(lines[1].split()[0], b'0')
        lines[2 + info] = b'0000000000' + lines[2 + info][10:]
        source.write_bytes(data[:offset] + b''.join(lines))
        return source

    def test_recoverable_xref_is_repaired_with_exact_visual_and_text_equivalence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); source = self.damaged_xref_pdf(root)
            original = source.read_bytes()
            with self.assertRaisesRegex(PreparationError, 'pdf_invalid'):
                pdf_snapshot(source)
            before = pdf_snapshot(source, allow_syntax_warnings=True)
            self.assertTrue(before['syntaxWarnings'])
            output, receipt = clean_pdf(source, root)
            self.assertNotEqual(output, source)
            self.assertEqual(source.read_bytes(), original)
            after = pdf_snapshot(output)
            self.assertEqual(after['syntaxWarnings'], [])
            self.assertEqual(before['pages'], after['pages'])
            repair = receipt['validation']['syntaxRepair']
            self.assertEqual(repair['version'], PDF_SYNTAX_REPAIR_VERSION)
            self.assertEqual(repair['inputSha256'], file_sha256(source))
            self.assertEqual(repair['outputSha256'], file_sha256(output))
            self.assertTrue(repair['validation']['passed'])

    def test_syntax_repair_rejects_changed_render_text_geometry_or_annotations(self):
        for key, replacement in [('renderSha256', 'changed'), ('visibleText', []),
                ('hiddenText', [{'text': 'invented'}]), ('width', 1), ('annotations', [])]:
            with self.subTest(key=key), tempfile.TemporaryDirectory() as directory:
                root = Path(directory); source = self.damaged_xref_pdf(root)
                def snapshot(path, **kwargs):
                    result = copy.deepcopy(pdf_snapshot(path, **kwargs))
                    if path.name == 'syntax-normalized.pdf':
                        result['pages'][0][key] = replacement
                    return result
                with patch('climbing_ingest_worker.capture_cleanup.pdf_snapshot', side_effect=snapshot):
                    with self.assertRaises(PreparationError):
                        clean_pdf(source, root)

    def test_syntax_repair_does_not_accept_encrypted_pdf(self):
        import pikepdf
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); source = self.pdf(root); encrypted = root/'encrypted.pdf'
            with pikepdf.open(source) as pdf:
                pdf.save(encrypted, encryption=pikepdf.Encryption(owner='fixture-owner', user=''))
            with self.assertRaisesRegex(PreparationError, 'pdf_invalid'):
                clean_pdf(encrypted, root)

    def test_invisible_gibberish_removed_without_visual_or_link_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);source=self.pdf(root,hidden=True)
            (root/'regions-1.json').write_text(json.dumps({'regions':[]}))
            with patch('climbing_ingest_worker.parsers.DoclingParser._converter',return_value=None):
                output,receipt=clean_pdf(source,root)
            self.assertNotEqual(file_sha256(output),file_sha256(source))
            self.assertTrue(source.is_file())
            before,after=pdf_snapshot(source),pdf_snapshot(output)
            self.assertEqual(before['pages'][0]['renderSha256'],after['pages'][0]['renderSha256'])
            self.assertEqual(after['pages'][0]['hiddenText'],[])
            self.assertEqual(before['pages'][0]['annotations'],after['pages'][0]['annotations'])
            self.assertTrue(receipt['validation']['passed'])

    def test_image_only_pdf_embeds_the_already_accepted_words_without_fresh_ocr(self):
        from PIL import Image,ImageDraw,ImageFont
        from reportlab.pdfgen.canvas import Canvas
        from reportlab.lib.utils import ImageReader
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);source=root/'scan.pdf'
            image=Image.new('RGB',(1000,500),'white');draw=ImageDraw.Draw(image)
            draw.text((100,100),'1 São João 6b+ ?',font=ImageFont.truetype('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf',40),fill='black')
            canvas=Canvas(str(source),pagesize=(500,250));canvas.drawImage(ImageReader(image),0,0,500,250);canvas.save()
            region={'regionId':'route','role':'text','boundingBox':{'x':.05,'y':.1,'width':.9,'height':.3},
              'admittedText':'1 São João 6b+ ?','admissionBasis':'ocr_variant_agreement','hypotheses':[{
                'hypothesisId':'accepted','recipe':'contrast_psm6','text':'1 São João 6b+ ?','imageWidth':900,'imageHeight':150,
                'preprocessing':{'rotation':0,'deskewDegrees':0},'words':[{'text':text,'confidence':90,'pixelBox':[index*130,10,110,70]}
                  for index,text in enumerate(['1','São','João','6b+','?'])]}]}
            (root/'regions-1.json').write_text(json.dumps({'width':1000,'height':500,'regions':[region]}))
            output,receipt=clean_pdf(source,root)
            self.assertNotEqual(output,source)
            self.assertFalse(receipt['finalExtraction']['freshOcr'])
            self.assertIn('São João 6b+ ?', ' '.join(item['text'] for item in pdf_snapshot(output)['pages'][0]['hiddenText']))
            self.assertEqual(pdf_snapshot(source)['pages'][0]['renderSha256'],pdf_snapshot(output)['pages'][0]['renderSha256'])

    def test_rebuilds_supported_portuguese_routes_and_keeps_rotated_vector_page(self):
        from PIL import Image, ImageDraw, ImageFont
        from reportlab.pdfgen.canvas import Canvas
        from reportlab.lib.utils import ImageReader
        from pikepdf import Pdf
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);source=root/'mixed.pdf'
            image=Image.new('RGB',(1200,800),'white')
            draw=ImageDraw.Draw(image);font=ImageFont.truetype('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf',42)
            draw.text((90,110),'1 São João 6b+ ?',font=font,fill='black')
            canvas=Canvas(str(source),pagesize=(600,400))
            canvas.drawImage(ImageReader(image),0,0,600,400)
            text=canvas.beginText(30,30);text.setTextRenderMode(3);text.textLine('zqxvzxv rock texture junk');canvas.drawText(text)
            canvas.showPage();canvas.setPageRotation(90);canvas.setFont('Helvetica',16)
            canvas.drawString(40,80,'Native vector map 6a ?');canvas.line(40,60,120,60);canvas.save()
            (root/'regions-1.json').write_text(json.dumps({'width':1200,'height':800,'regions':[{'regionId':'route','role':'text',
              'boundingBox':{'x':.05,'y':.1,'width':.85,'height':.2},'admittedText':'1 São João 6b+ ?',
              'admissionBasis':'ocr_variant_agreement','hypotheses':[{'hypothesisId':'positioned','recipe':'contrast_psm6',
                'text':'1 São João 6b+ ?','imageWidth':1000,'imageHeight':200,'preprocessing':{'rotation':0,'deskewDegrees':0},
                'words':[{'text':text,'confidence':90,'pixelBox':[index*120,20,100,80]}
                  for index,text in enumerate(['1','São','João','6b+','?'])]}]}]}))
            (root/'regions-2.json').write_text(json.dumps({'regions':[]}))
            output,receipt=clean_pdf(source,root)
            before,after=pdf_snapshot(source),pdf_snapshot(output)
            self.assertEqual([p['renderSha256'] for p in before['pages']],[p['renderSha256'] for p in after['pages']])
            extracted=' '.join(t['text'] for t in after['pages'][0]['hiddenText'])
            self.assertIn('São',extracted);self.assertIn('João',extracted,receipt['issues']);self.assertIn('6b+',extracted)
            self.assertNotIn('zqxvzxv',extracted)
            self.assertTrue(receipt['validation']['passed'])

    def test_visual_mismatch_fails_without_deleting_input(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);source=self.pdf(root);before=pdf_snapshot(source)
            after=json.loads(json.dumps(before));after['pages'][0]['renderSha256']='changed'
            with self.assertRaisesRegex(PreparationError,'visual_mismatch'):validate_pdf(before,after,{})
            self.assertTrue(source.is_file())

    def test_rebuilt_layer_tolerates_only_extraction_whitespace(self):
        page={'width':100,'height':100,'rotation':0,'mediaBox':'box','cropBox':'box',
              'annotations':[],'renderSha256':'same','visibleText':[],'hiddenText':[]}
        before={'pages':[page]}
        region={'regionId':'route','role':'text','boundingBox':{'x':0,'y':0,'width':1,'height':1},
            'admittedText':'São João 6b+ ?','admissionBasis':'ocr_variant_agreement','hypotheses':[{
                'hypothesisId':'accepted','text':'São João 6b+ ?','imageWidth':100,'imageHeight':100,
                'preprocessing':{'rotation':0,'deskewDegrees':0},'words':[
                    {'text':text,'confidence':90,'pixelBox':[index*20,10,15,10]}
                    for index,text in enumerate(['São','João','6b+','?'])]}]}
        allowed={'1':{'width':100,'height':100,'regions':[region]}}
        def rebuilt(text):
            result=copy.deepcopy(before)
            result['pages'][0]['hiddenText']=[{'text':text,'box':[0,0,80,20],
                'boundingBox':{'x':0,'y':0,'width':.8,'height':.2}}]
            return result
        self.assertTrue(validate_pdf(before,rebuilt('SãoJoão 6b+\n?'),allowed,
            rebuilt_text_layer=True)['passed'])
        for text,code in (('SãoJoão 6b+ X?','unsupported_text_layer'),
                          ('JoãoSão 6b+ ?','unsupported_text_layer'),
                          ('SãoJoão 6b+ \x02?','unsupported_text_layer'),
                          ('SãoJoão 6b+','adopted_text_missing')):
            with self.subTest(text=text), self.assertRaisesRegex(PreparationError,code):
                validate_pdf(before,rebuilt(text),allowed,rebuilt_text_layer=True)

    def test_snapshot_restores_only_pdfium_flagged_hyphen_markers(self):
        import pikepdf
        import pypdfium2 as pdfium
        import pypdfium2.raw as raw
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);source=self.pdf(root)
            with pikepdf.open(source, allow_overwriting_input=True) as pdf:
                page=pdf.pages[0]
                page.Contents=pdf.make_stream(page.Contents.read_bytes()+
                    b'BT /F1 14 Tf 3 Tr 25 200 Td (route-) Tj ET\n'
                    b'BT /F1 14 Tf 3 Tr 25 180 Td (name) Tj ET\n')
                pdf.save(source)
            with pdfium.PdfDocument(source) as document:
                with closing(document[0]) as page, closing(page.get_textpage()) as textpage:
                    self.assertTrue(any(raw.FPDFText_GetUnicode(textpage,i)==2 and
                        raw.FPDFText_IsHyphen(textpage,i)==1
                        for i in range(raw.FPDFText_CountChars(textpage))))
            hidden=' '.join(span['text'] for span in pdf_snapshot(source)['pages'][0]['hiddenText'])
            self.assertEqual(hidden,'route- name')

    def test_promotion_hash_check_and_replay(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);source=self.pdf(root);target=root/'stored'/'cleaned.pdf';digest=file_sha256(source)
            publish(source,target,digest);publish(source,target,digest)
            self.assertEqual(file_sha256(target),digest)
            with self.assertRaises(PreparationError):publish(source,root/'bad','0'*64)
            self.assertTrue(source.exists())

    def test_offline_process_cannot_open_network_socket(self):
        import sys
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            run_offline([sys.executable,'-c','import socket\ntry: socket.socket(socket.AF_INET)\nexcept PermissionError: pass\nelse: raise RuntimeError("network available")'],scratch=root)

    def test_failed_offline_tool_retains_bounded_diagnostics_after_scratch_cleanup(self):
        import sys
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            with self.assertRaises(PreparationError) as raised:
                run_offline([sys.executable,'-c',
                    'import sys;sys.stderr.write("x"*10000+"\\nfinal converter failure\\n");sys.exit(7)'],scratch=root)
            error=raised.exception
        self.assertEqual(error.code,'preparation_tool_failed')
        self.assertEqual(error.diagnostics['exitCode'],7)
        log=error.diagnostics['logs']['preparation.log']
        self.assertLessEqual(len(log.encode()),4096)
        self.assertTrue(log.endswith('final converter failure\n'))

    def test_nested_offline_failure_keeps_root_exit_and_converter_log(self):
        import sys
        from climbing_ingest_worker.capture_cleanup import OFFLINE_FAILURE_DIAGNOSTICS_VERSION
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            diagnostic={'version':OFFLINE_FAILURE_DIAGNOSTICS_VERSION,'exitCode':6,
                        'logs':{'converter.log':'No space left on device'}}
            (root/'error.json').write_text(json.dumps({'code':'preparation_tool_failed','diagnostics':diagnostic}))
            with self.assertRaises(PreparationError) as raised:
                run_offline([sys.executable,'-c','raise SystemExit(1)'],scratch=root)
            self.assertEqual(raised.exception.diagnostics,diagnostic)

    def test_timeout_kills_children_and_retains_input(self):
        import sys
        import time
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);source=self.pdf(root)
            child_code = 'import time,pathlib; time.sleep(1.5); pathlib.Path("escaped").touch()'
            command = 'import subprocess,time,sys; subprocess.Popen([sys.executable,"-c",'+repr(child_code)+']); time.sleep(30)'
            with self.assertRaisesRegex(PreparationError,'preparation_timeout'):
                run_offline([sys.executable,'-c',command],scratch=root,timeout=.5)
            time.sleep(1.2)
            self.assertFalse((root/'escaped').exists())
            self.assertTrue(source.is_file())

    def test_hocr_admission_preserves_names_grades_and_question_marks_only_in_supported_regions(self):
        from lxml import etree
        from climbing_ingest_worker.cleanup_ocr_plugin import restrict_hocr
        region={'boundingBox':{'x':0,'y':0,'width':.5,'height':.5},'admittedText':'São João 6a+ ?'}
        words=['São','João','6a+','?','ROCK']
        root=etree.XML('<html><body>'+''.join(f'<span class="ocrx_word" title="bbox {i*10} 5 {i*10+8} 15">{word}</span>' for i,word in enumerate(words))+'<span class="ocrx_word" title="bbox 60 70 80 80">João</span></body></html>')
        result=restrict_hocr(etree.ElementTree(root),[region],100,100)
        self.assertEqual([''.join(w.itertext()) for w in result.xpath('//*[contains(@class,"ocrx_word")]')],words[:-1])

    def test_hocr_is_built_directly_from_accepted_positioned_words(self):
        from climbing_ingest_worker.cleanup_ocr_plugin import positioned_hocr
        region={'regionId':'route-1','role':'text','boundingBox':{'x':.1,'y':.2,'width':.5,'height':.2},
            'admittedText':'São João 6b+ ?','admissionBasis':'ocr_variant_agreement','hypotheses':[{
              'hypothesisId':'accepted','text':'São João 6b+ ?','imageWidth':500,'imageHeight':200,
              'preprocessing':{'rotation':0,'deskewDegrees':0},'words':[
                {'text':'São','confidence':92,'pixelBox':[0,0,80,50]},
                {'text':'João','confidence':91,'pixelBox':[90,0,100,50]},
                {'text':'6b+','confidence':89,'pixelBox':[210,0,70,50]},
                {'text':'?','confidence':75,'pixelBox':[300,0,20,50]}]}]}
        hocr,excluded=positioned_hocr([region],1000,800,(300,300))
        self.assertIn('São',hocr);self.assertIn('João',hocr);self.assertIn('6b+',hocr);self.assertIn('>?</span>',hocr)
        self.assertIn('bbox 100 160 180 200',hocr);self.assertIn('scan_res 300 300',hocr);self.assertEqual(excluded,[])

    def test_native_text_is_not_duplicated_in_invisible_layer(self):
        from climbing_ingest_worker.cleanup_ocr_plugin import positioned_words
        region={'role':'text','boundingBox':{'x':0,'y':0,'width':1,'height':1},'admittedText':'Native text',
          'admissionBasis':'native_text_agreement','hypotheses':[]}
        self.assertEqual(positioned_words([region],100,100),([],[]))


@unittest.skipUnless(os.environ.get('CAPTURE_TEST_DATABASE_URL'), 'requires isolated capture database')
class CaptureDatabaseTests(unittest.TestCase):
    pdf = PdfCleanupTests.pdf
    def setUp(self):
        import psycopg
        from psycopg.rows import dict_row
        class Database:
            def connect(self):
                return psycopg.connect(os.environ['CAPTURE_TEST_DATABASE_URL'],row_factory=dict_row)
        self.db=Database()
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory()))

    def capture(self,source,media='application/pdf'):
        import uuid
        capture=str(uuid.uuid4())
        target=self.root/'captures'/capture/'received'
        digest=file_sha256(source)
        publish(source,target,digest)
        with self.db.connect() as conn:
            conn.execute('INSERT INTO source_captures(id,filename,media_type,input_sha256,size_bytes,received_path) VALUES(%s,%s,%s,%s,%s,%s)',
                [capture,source.name,media,digest,source.stat().st_size,str(target)])
            job=conn.execute('INSERT INTO capture_preparation_jobs(capture_id,attempt,recipe_version) VALUES(%s,1,%s) RETURNING id',[capture,RECIPE]).fetchone()
        return capture,str(job['id']),target

    def test_promotion_deduplicates_sources_and_keeps_every_capture(self):
        source=self.pdf(self.root)
        captures=[self.capture(source) for _ in range(2)]
        for _,job,_ in captures:process_preparation(self.db,job,self.root)
        with self.db.connect() as conn:
            rows=conn.execute('SELECT * FROM source_captures WHERE id=ANY(%s::uuid[])',[[c[0] for c in captures]]).fetchall()
            self.assertEqual({r['state'] for r in rows},{'promoted'})
            self.assertEqual(len({r['source_document_id'] for r in rows}),1)
            self.assertEqual({r['deletion_state'] for r in rows},{'retained'})
            self.assertEqual(conn.execute('SELECT count(*) n FROM ingestion_runs WHERE source_document_id=%s',[rows[0]['source_document_id']]).fetchone()['n'],1)
        self.assertTrue(all(c[2].is_file() for c in captures))

    def test_duplicate_capture_restores_missing_original_and_requeues_failed_ingestion(self):
        from psycopg.types.json import Jsonb
        fixture=os.environ.get('CAPTURE_TEST_PDF')
        source=self.root/'source.pdf' if fixture else self.pdf(self.root)
        if fixture:
            source.write_bytes(Path(fixture).read_bytes())
        digest=file_sha256(source)
        original=self.root/'originals'/f'{digest}-legacy.pdf'
        with self.db.connect() as conn:
            document_id=conn.execute("""INSERT INTO source_documents(original_filename,media_type,sha256,storage_path,
                source_rights,status,source_kind,metadata) VALUES (%s,'application/pdf',%s,%s,'personal_use','failed',
                'file_upload',%s) RETURNING id""",[source.name,digest,str(original),Jsonb({'sizeBytes':source.stat().st_size})]).fetchone()['id']
            conn.execute("INSERT INTO ingestion_runs(source_document_id,status,service_class) VALUES (%s,'failed','foreground')",[document_id])
        second_capture,second_job,_=self.capture(source)
        process_preparation(self.db,second_job,self.root)
        with self.db.connect() as conn:
            second=conn.execute('SELECT state,source_document_id FROM source_captures WHERE id=%s',[second_capture]).fetchone()
            jobs=conn.execute('SELECT status FROM ingestion_runs WHERE source_document_id=%s ORDER BY created_at,id',[document_id]).fetchall()
            document=conn.execute('SELECT status FROM source_documents WHERE id=%s',[document_id]).fetchone()
        self.assertEqual(second['state'],'promoted')
        self.assertEqual(second['source_document_id'],document_id)
        self.assertEqual([row['status'] for row in jobs],['failed','queued'])
        self.assertEqual(document['status'],'queued')
        self.assertEqual(file_sha256(original),file_sha256(source))

    def test_crash_after_promotion_replays_input_deletion_without_deleting_source(self):
        from psycopg.types.json import Jsonb
        source=self.pdf(self.root,hidden=True)
        capture,job,received=self.capture(source)
        with self.db.connect() as conn:
            conn.execute("INSERT INTO processing_checkpoints(resource_type,resource_id,phase,state,evidence) VALUES('capture',%s,'cleaning_existing_ocr','completed',%s)",
                [capture,Jsonb({'inputSha256':file_sha256(source),'recipeVersion':RECIPE,'completedPages':1,'regionSet':{'regions':[]}})])
        with patch('climbing_ingest_worker.capture_preparation.delete_replaced_inputs',side_effect=RuntimeError('simulated crash')):
            with self.assertRaisesRegex(RuntimeError,'simulated crash'):process_preparation(self.db,job,self.root)
        self.assertTrue(received.is_file())
        delete_replaced_inputs(self.db,self.root)
        delete_replaced_inputs(self.db,self.root)
        self.assertFalse(received.exists())
        with self.db.connect() as conn:
            row=conn.execute('SELECT c.*,d.storage_path,d.sha256,d.metadata FROM source_captures c JOIN source_documents d ON d.id=c.source_document_id WHERE c.id=%s',[capture]).fetchone()
        self.assertEqual(row['state'],'promoted');self.assertEqual(row['deletion_state'],'deleted')
        self.assertNotIn('originalDeletedAt',row['metadata'])
        self.assertEqual(file_sha256(Path(row['storage_path'])),row['sha256'])

    def test_invalid_pdf_keeps_only_usable_input_and_never_creates_source(self):
        source=self.root/'broken.pdf';source.write_bytes(b'%PDF-1.7\nbroken')
        capture,job,received=self.capture(source)
        with self.assertRaises(PreparationError):process_preparation(self.db,job,self.root)
        with self.db.connect() as conn:row=conn.execute('SELECT * FROM source_captures WHERE id=%s',[capture]).fetchone()
        self.assertEqual(row['state'],'failed');self.assertIsNone(row['source_document_id'])
        self.assertTrue(received.is_file())

    def test_legacy_tool_failure_gets_one_diagnostic_retry_with_durable_error_evidence(self):
        from climbing_ingest_worker.capture_preparation import next_preparation
        from climbing_ingest_worker.capture_cleanup import OFFLINE_FAILURE_DIAGNOSTICS_VERSION
        source=self.pdf(self.root);capture,job,received=self.capture(source)
        with self.db.connect() as conn:
            conn.execute("UPDATE source_captures SET state='failed' WHERE id=%s",[capture])
            conn.execute("UPDATE capture_preparation_jobs SET state='failed',error_code='preparation_tool_failed',completed_at=now() WHERE id=%s",[job])
        self.assertEqual(next_preparation(self.db),job)
        diagnostic={'version':OFFLINE_FAILURE_DIAGNOSTICS_VERSION,'exitCode':6,
                    'logs':{'converter.log':'final converter failure'}}
        with patch('climbing_ingest_worker.capture_preparation.run_offline',
                   side_effect=PreparationError('preparation_tool_failed',diagnostics=diagnostic)):
            with self.assertRaises(PreparationError):process_preparation(self.db,job,self.root)
        with self.db.connect() as conn:
            evidence=conn.execute("SELECT evidence FROM processing_checkpoints WHERE resource_id=%s AND phase='preparation_failure' AND state='failed'",[capture]).fetchone()['evidence']
            self.assertEqual(evidence['diagnostics'],diagnostic)
            self.assertEqual(evidence['jobId'],job)
            self.assertEqual(evidence['inputSha256'],file_sha256(received))
            self.assertEqual(conn.execute('SELECT state FROM source_captures WHERE id=%s',[capture]).fetchone()['state'],'failed')
        self.assertIsNone(next_preparation(self.db))
        self.assertTrue(received.is_file())

    def test_cancellation_before_promotion_keeps_input_and_cannot_enqueue_parsing(self):
        source=self.pdf(self.root);capture,job,received=self.capture(source)
        def cancelled_publish(source,target,digest):
            publish(source,target,digest)
            with self.db.connect() as conn:
                conn.execute("UPDATE capture_preparation_jobs SET state='cancelled',lease_token=NULL WHERE id=%s",[job])
                conn.execute("UPDATE source_captures SET state='cancelled' WHERE id=%s",[capture])
        with patch('climbing_ingest_worker.capture_preparation.publish',side_effect=cancelled_publish):
            with self.assertRaisesRegex(PreparationError,'capture_lease_lost'):
                process_preparation(self.db,job,self.root)
        with self.db.connect() as conn:row=conn.execute('SELECT * FROM source_captures WHERE id=%s',[capture]).fetchone()
        self.assertEqual(row['state'],'cancelled');self.assertIsNone(row['source_document_id'])
        self.assertEqual(row['deletion_state'],'retained');self.assertTrue(received.is_file())

    def test_docx_converts_offline_and_retains_original(self):
        from climbing_ingest_worker.capture_formats import DOCX
        source=self.root/'topo.docx'
        with zipfile.ZipFile(source,'w') as archive:
            archive.writestr('[Content_Types].xml','<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>')
            archive.writestr('_rels/.rels','<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>')
            archive.writestr('word/document.xml','<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>São João 6a+ ?</w:t></w:r></w:p></w:body></w:document>')
        capture,job,received=self.capture(source,DOCX)
        process_preparation(self.db,job,self.root)
        with self.db.connect() as conn:
            row=conn.execute('SELECT c.deletion_state,d.media_type,r.conversion FROM source_captures c JOIN source_documents d ON d.id=c.source_document_id JOIN source_cleanup_receipts r ON r.capture_id=c.id WHERE c.id=%s',[capture]).fetchone()
        self.assertEqual(row['media_type'],'application/pdf')
        self.assertEqual(row['conversion']['network'],'disabled')
        self.assertEqual(row['deletion_state'],'retained');self.assertTrue(received.is_file())


if __name__=='__main__':unittest.main()
