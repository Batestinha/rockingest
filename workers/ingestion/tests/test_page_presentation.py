import json
import os
from uuid import uuid4
from urllib.parse import urlsplit
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from climbing_ingest_worker.page_presentation import native_samples,summarize,dominant_rotation


def pdf_bytes(matrix: str, font_size: float = 12) -> bytes:
    content=f'BT /F1 {font_size} Tf {matrix} Tm (Readable source evidence has more than twenty letters) Tj ET'.encode()
    objects=[b'<< /Type /Catalog /Pages 2 0 R >>',b'<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
        b'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 600] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>',
        b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>',b'<< /Length '+str(len(content)).encode()+b' >>\nstream\n'+content+b'\nendstream']
    output=b'%PDF-1.4\n';offsets=[0]
    for index,obj in enumerate(objects,1):offsets.append(len(output));output+=str(index).encode()+b' 0 obj\n'+obj+b'\nendobj\n'
    start=len(output);output+=b'xref\n0 6\n0000000000 65535 f \n'+b''.join(f'{offset:010d} 00000 n \n'.encode() for offset in offsets[1:])
    return output+f'trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n{start}\n%%EOF'.encode()


class PresentationTest(unittest.TestCase):
    def test_native_pdf_quarter_turns_use_character_direction_not_page_rotation_flag(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'source.pdf'
            for angle,matrix in [(0,'1 0 0 1 60 100'),(90,'0 1 -1 0 300 50'),(180,'-1 0 0 -1 550 300'),(270,'0 -1 1 0 300 550')]:
                path.write_bytes(pdf_bytes(matrix));before=path.read_bytes()
                result=summarize(native_samples(path,1,1200,1200),[])
                self.assertEqual(result['rotation'],angle)
                self.assertAlmostEqual(result['textHeight'],24,places=2)
                self.assertEqual(path.read_bytes(),before)

    def test_font_size_includes_embedded_text_matrix_scaling(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'source.pdf';path.write_bytes(pdf_bytes('0 8 -8 0 300 50',font_size=1))
            result=summarize(native_samples(path,1,1200,1200),[])
            self.assertEqual(result['rotation'],90);self.assertAlmostEqual(result['textHeight'],16,places=2)

    def test_mixed_or_short_orientation_never_guesses(self):
        self.assertIsNone(dominant_rotation([{'rotation':90}]*10))
        self.assertIsNone(dominant_rotation([{'rotation':90}]*30+[{'rotation':0}]*30))
        self.assertEqual(dominant_rotation([{'rotation':90}]*90+[{'rotation':0}]*10),90)

    def test_selected_regions_have_their_own_reading_direction_and_size(self):
        samples=[{'rotation':0,'textHeight':10,'box':{'x':.1,'y':.1,'width':.01,'height':.01}}]*30+[
            {'rotation':90,'textHeight':20,'box':{'x':.5,'y':.5,'width':.01,'height':.01}}]*30
        result=summarize(samples,[{'boundingBox':{'x':.05,'y':.05,'width':.2,'height':.2}},{'boundingBox':{'x':.45,'y':.45,'width':.2,'height':.2}}])
        self.assertIsNone(result['rotation']);self.assertEqual([r['rotation'] for r in result['regions']],[0,90])
        self.assertEqual([r['textHeight'] for r in result['regions']],[10,20])


@unittest.skipUnless(os.environ.get('PRESENTATION_TEST_DATABASE_URL'), 'isolated PostgreSQL required')
class PresentationJobTest(unittest.TestCase):
    def _exercise_native_worker_quantum(self, *, expire=False, pause=False):
        from PIL import Image
        from climbing_ingest_worker.db import Database
        from climbing_ingest_worker.evidence import file_sha256
        from climbing_ingest_worker.main import run_loop
        url=os.environ['PRESENTATION_TEST_DATABASE_URL']
        self.assertEqual(urlsplit(url).path,'/rockingest_unattended_final')
        self.assertEqual(os.environ.get('TOPO_QA_DISPOSABLE'),'1')
        class RuntimeDatabase(Database):
            def connect(self):
                conn=super().connect();conn.execute('SET ROLE climbing_runtime');return conn
        admin=Database(url);runtime=RuntimeDatabase(url)
        with tempfile.TemporaryDirectory() as directory:
            storage=Path(directory);pages=[]
            for number in range(3):
                source=storage/f'source-{number}.pdf';image=storage/f'page-{number}.png'
                source.write_bytes(pdf_bytes('1 0 0 1 60 100')+b'\n% fixture '+str(uuid4()).encode())
                Image.new('RGB',(1200,1200),'white').save(image)
                document,run,page=[str(uuid4()) for _ in range(3)];pages.append(page)
                with admin.connect() as conn:
                    conn.execute("INSERT INTO source_documents(id,original_filename,media_type,sha256,storage_path,status) VALUES(%s,'Presentation quantum fixture.pdf','application/pdf',%s,%s,'processing')",[document,file_sha256(source),str(source)])
                    conn.execute("INSERT INTO ingestion_runs(id,source_document_id,status,page_count,next_page_number) VALUES(%s,%s,'queued',2,2)",[run,document])
                    conn.execute("INSERT INTO source_pages(id,source_document_id,ingestion_run_id,page_number,image_storage_path,text_content,width,height) VALUES(%s,%s,%s,1,%s,'Immutable source text',1200,1200)",[page,document,run,str(image)])
            config=SimpleNamespace(database_url=url,run_once=True,work_class='background',
                work_job='rockingest-evidence',work_quantum_seconds=120,poll_interval_seconds=.1,storage_dir=storage)
            def completed():
                with admin.connect() as conn:
                    return conn.execute("SELECT count(*) AS n FROM source_page_presentation_jobs WHERE source_page_id=ANY(%s::uuid[]) AND state='succeeded'",[pages]).fetchone()['n']
            with (patch('climbing_ingest_worker.main.get_config',return_value=config),
                  patch('climbing_ingest_worker.main.Database',return_value=runtime),
                  patch('climbing_ingest_worker.main.automation_pause_reason',side_effect=[None,'host_pressure'] if pause else None,return_value=None),
                  patch('climbing_ingest_worker.main.emit_result') as emitted):
                if expire:
                    with patch('climbing_ingest_worker.main.time') as clock:
                        clock.monotonic.side_effect=[0,121]
                        run_loop()
                else:
                    run_loop()
                self.assertEqual(completed(),1 if expire or pause else 3)
                emitted.assert_called_once_with(*(('progressed','evidence_presentation_checkpoint') if expire else
                    ('deferred','host_pressure') if pause else ('completed','evidence_presentation')))
            if expire or pause:
                with (patch('climbing_ingest_worker.main.get_config',return_value=config),
                      patch('climbing_ingest_worker.main.Database',return_value=runtime),
                      patch('climbing_ingest_worker.main.automation_pause_reason',return_value=None)):
                    run_loop()
                self.assertEqual(completed(),3)
            with admin.connect() as conn:
                rows=conn.execute("SELECT attempt_count FROM source_page_presentation_jobs WHERE source_page_id=ANY(%s::uuid[])",[pages]).fetchall()
                self.assertEqual([row['attempt_count'] for row in rows],[1,1,1])

    def test_native_worker_uses_remaining_quantum_for_saved_pages(self):
        self._exercise_native_worker_quantum()

    def test_native_worker_yields_at_quantum_and_resumes_without_duplicate_results(self):
        self._exercise_native_worker_quantum(expire=True)

    def test_native_worker_rechecks_pressure_between_presented_pages(self):
        self._exercise_native_worker_quantum(pause=True)

    def test_checkpointed_extraction_presentation_recovers_and_preserves_original_evidence(self):
        from PIL import Image
        from climbing_ingest_worker.db import Database
        from climbing_ingest_worker.evidence import file_sha256
        from climbing_ingest_worker.page_presentation import next_presentation,process_presentation,VERSION
        url=os.environ['PRESENTATION_TEST_DATABASE_URL']
        self.assertEqual(urlsplit(url).path,'/rockingest_unattended_final')
        self.assertEqual(os.environ.get('TOPO_QA_DISPOSABLE'),'1')
        class RuntimeDatabase(Database):
            def connect(self):
                conn=super().connect();conn.execute('SET ROLE climbing_runtime');return conn
        admin=Database(url);runtime=RuntimeDatabase(url)
        with tempfile.TemporaryDirectory() as directory:
            storage=Path(directory);source=storage/'source.pdf';image=storage/'page.png'
            source.write_bytes(pdf_bytes('0 1 -1 0 300 50')+b'\n% fixture '+str(uuid4()).encode())
            Image.new('RGB',(1200,1200),'white').save(image)
            document,run,page,bad_page=[str(uuid4()) for _ in range(4)]
            source_hash=file_sha256(source);image_hash=file_sha256(image)
            with admin.connect() as conn:
                conn.execute("INSERT INTO source_documents(id,original_filename,media_type,sha256,storage_path,status) VALUES(%s,'Presentation fixture.pdf','application/pdf',%s,%s,'processed')",[document,source_hash,str(source)])
                # A native extraction quantum saved page 1 and yielded. Evidence
                # preparation must continue while the next extraction turn waits.
                conn.execute("INSERT INTO ingestion_runs(id,source_document_id,status,page_count,next_page_number) VALUES(%s,%s,'queued',3,2)",[run,document])
                conn.execute("INSERT INTO source_pages(id,source_document_id,ingestion_run_id,page_number,image_storage_path,text_content,width,height) VALUES(%s,%s,%s,1,%s,'Immutable source text',1200,1200)",[page,document,run,str(image)])
                before=conn.execute('SELECT rockingest_review_input_sha256(%s) AS hash',[page]).fetchone()['hash']
            job=next_presentation(runtime)
            self.assertIsNotNone(job);self.assertEqual(next_presentation(runtime),job)
            with runtime.connect() as conn:
                self.assertEqual(conn.execute('SELECT count(*) AS n FROM source_page_presentation_jobs WHERE source_page_id=%s',[page]).fetchone()['n'],1)
                conn.execute("UPDATE source_page_presentation_jobs SET state='running',attempt_count=1,lease_expires_at=now()-interval '1 second' WHERE id=%s",[job])
            next_presentation(runtime)
            with runtime.connect() as conn:
                recovered=conn.execute('SELECT state,error_code,attempt_count FROM source_page_presentation_jobs WHERE id=%s',[job]).fetchone()
                self.assertEqual(recovered,{'state':'queued','error_code':'presentation_interrupted','attempt_count':1})
                conn.execute('UPDATE source_page_presentation_jobs SET available_at=now() WHERE id=%s',[job])
            process_presentation(runtime,job,storage_dir=storage)
            process_presentation(runtime,job,storage_dir=storage)
            with runtime.connect() as conn:
                result=conn.execute('SELECT j.state,j.attempt_count,a.payload FROM source_page_presentation_jobs j LEFT JOIN extraction_artifacts a ON a.id=j.artifact_id WHERE j.id=%s',[job]).fetchone()
                self.assertEqual(result['state'],'succeeded');self.assertEqual(result['attempt_count'],2)
                self.assertEqual(result['payload']['presentation']['rotation'],90)
                self.assertEqual(result['payload']['pageImageSha256'],image_hash)
                self.assertEqual(conn.execute('SELECT rockingest_review_input_sha256(%s) AS hash',[page]).fetchone()['hash'],before)
            self.assertEqual(file_sha256(source),source_hash);self.assertEqual(file_sha256(image),image_hash)
            with self.assertRaisesRegex(Exception,'terminal results are immutable'):
                with runtime.connect() as conn:conn.execute("UPDATE source_page_presentation_jobs SET state='queued' WHERE id=%s",[job])
            with self.assertRaises(Exception):
                with admin.connect() as conn:
                    conn.execute('SET ROLE climbing_api')
                    conn.execute('INSERT INTO source_page_presentation_jobs(source_page_id,source_sha256,recipe_version) VALUES(%s,%s,%s)',[page,'b'*64,VERSION])
            # An unsafe/missing image stays bounded and never becomes a result.
            with admin.connect() as conn:
                conn.execute("INSERT INTO source_pages(id,source_document_id,ingestion_run_id,page_number,image_storage_path,width,height) VALUES(%s,%s,%s,2,'/outside-storage/page.png',1200,1200)",[bad_page,document,run])
            bad_job=next_presentation(runtime)
            for attempt in range(3):
                with runtime.connect() as conn:conn.execute('UPDATE source_page_presentation_jobs SET available_at=now() WHERE id=%s',[bad_job])
                process_presentation(runtime,bad_job,storage_dir=storage)
            with runtime.connect() as conn:
                failed=conn.execute('SELECT state,attempt_count,artifact_id FROM source_page_presentation_jobs WHERE id=%s',[bad_job]).fetchone()
                self.assertEqual(failed,{'state':'failed','attempt_count':3,'artifact_id':None})
                self.assertEqual(conn.execute('SELECT text_content FROM source_pages WHERE id=%s',[page]).fetchone()['text_content'],'Immutable source text')
            self.assertIsNone(next_presentation(runtime))


if __name__=='__main__':unittest.main()

