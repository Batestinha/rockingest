from contextlib import contextmanager
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

from rockingest_engine import blobs, db, source_imports
from rockingest_engine import source_pdf_scan_resume as checkpoint
from test_scanned_lettered_pdf import fading_guide


@contextmanager
def archive_and_owner(original, checksum):
    retained = bytearray()

    class Peer(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def reply(self, body):
            data = json.dumps(body).encode()
            self.send_response(200)
            self.send_header('Content-type','application/json')
            self.send_header('Content-length',str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def body(self):
            return self.rfile.read(int(self.headers['content-length']))

        def do_GET(self):
            assert self.path.endswith('/assembly-snapshot')
            self.reply({'sourceId':self.path.split('/')[-2],'heads':[],'records':[],'imports':[],
                        'aliases':[],'boundaryRecords':[]})

        def do_POST(self):
            assert self.path.startswith('/v1/source-copies/')
            parts = self.path.strip('/').split('/')
            data = self.body()
            if len(parts)==3:
                request = json.loads(data)
                assert request['sha256']==checksum and request['sizeBytes']==len(original)
                self.reply({'offset':len(retained),'complete':False,'receipt':None})
            else:
                assert parts[-1]=='complete' and retained==original
                receipt = {'sourceDocumentId':parts[2],'sha256':checksum,'objectKey':'source-copies/objects/'+checksum,
                           'sizeBytes':len(retained)}
                self.reply({**receipt,'receiptSha256':db.digest(receipt)})

        def do_PUT(self):
            data = self.body()
            assert self.path.startswith('/v1/source-copies/') and int(self.path.split('/')[-1])==len(retained)
            assert self.headers['x-chunk-sha256']==sha256(data).hexdigest()
            retained.extend(data)
            self.reply({'offset':len(retained),'complete':False,'receipt':None})

    with ThreadingHTTPServer(('127.0.0.1',0),Peer) as server:
        worker = Thread(target=server.serve_forever,daemon=True)
        worker.start()
        try:
            yield f'http://127.0.0.1:{server.server_port}',retained
        finally:
            server.shutdown()
            worker.join()


WORKER = '''
import os, sys
from pathlib import Path
from rockingest_engine import db, source_imports, source_pdf_scan_resume as checkpoints
log, exit_after = sys.argv[1:]
serve = exit_after=='serve'
if serve:
    exit_after = '0'
exit_after = int(exit_after)
if bundle:=os.environ.get('ROCKINGEST_SCANNED_PDF_TEST_BUNDLE'):
    from rockingest_engine import climb_assembly
    climb_assembly.BUNDLE=Path(bundle)
actual_read,actual_seal = checkpoints.ScanSlice.read,checkpoints.ScanSlice.seal
actual_original = checkpoints.ScanSlice.verify_original
sealed=0

def verify_original(self,*args,**kwargs):
    result = actual_original(self,*args,**kwargs)
    with open(log+'-original','a') as events:
        events.write(('reused' if result[1] else 'hashed')+"\\n")
    return result

def read(self,data,operation,image,region,**options):
    def observe(*args,**kwargs):
        with open(log,'a') as events:
            events.write(db.digest([data,region,options,image.mode])+"\\n")
        return operation(*args,**kwargs)
    return actual_read(self,data,observe,image,region,**options)

def seal(self,kind,data,value):
    global sealed
    result = actual_seal(self,kind,data,value)
    if kind==checkpoints.OPTICAL:
        sealed+=1
        if exit_after and sealed==exit_after:
            os._exit(73)
    return result

checkpoints.ScanSlice.read=read
checkpoints.ScanSlice.seal=seal
checkpoints.ScanSlice.verify_original=verify_original
if serve:
    source_imports.serve()
if not source_imports.once():
    raise SystemExit(2)
'''


class ScanIdentityTests(unittest.TestCase):
    def test_exact_capture_and_reader_bindings_scope_a_page_checkpoint(self):
        scan = checkpoint.ScanSlice('source','edition','original','first-reader')
        page = {'version_id':'edition','number':2,'id':'page','blob':'text','image_blob':'pixels',
                'width':600,'height':700,'geometry':{'layers':[]}}
        captured = scan.input_for(page,'table')
        self.assertNotEqual(captured,scan.input_for({**page,'image_blob':'changed'},'table'))
        self.assertNotEqual(captured,scan.input_for({**page,'geometry':{'layers':[{}]}},'table'))
        self.assertNotEqual(captured,checkpoint.ScanSlice('source','edition','original','second-reader').input_for(page,'table'))
        with self.assertRaisesRegex(ValueError,'pdf_scan_checkpoint_edition_mismatch'):
            scan.input_for({**page,'version_id':'other'},'table')

    def test_same_size_rewrite_with_restored_mtime_cannot_reuse_source_digest(self):
        original = b'unchanged'
        scan = checkpoint.ScanSlice('source','edition',sha256(original).hexdigest(),'reader')
        with TemporaryDirectory() as scratch:
            path = Path(scratch)/'file'
            path.write_bytes(original)
            initial = path.stat()
            identity,reused = scan.verify_original(path,force=True)
            self.assertFalse(reused)
            def bound(kind,data):
                if kind==checkpoint.ORIGINAL and data==identity:
                    return {'value':{'verifiedSha256':scan.scope['originalSha256']}}
            with patch.object(scan,'restore',side_effect=bound):
                self.assertEqual(scan.verify_original(path),(identity,True))
                path.write_bytes(b'different')
                os.utime(path,ns=(initial.st_atime_ns,initial.st_mtime_ns))
                with self.assertRaisesRegex(ValueError,'supplied PDF does not match frozen digest'):
                    scan.verify_original(path)


@unittest.skipUnless(os.environ.get('ROCKINGEST_SCANNED_PDF_TEST_DSN'), 'requires an empty private PostgreSQL database')
class ScanIntakeResumeTests(unittest.TestCase):
    def test_ordinary_intake_resumes_optical_reads_after_the_worker_exits(self):
        from fastapi.testclient import TestClient
        import foreground_boulder_guide as guide
        from rockingest_engine import api, climb_assembly

        page_count = 9
        original,wanted = fading_guide(repeat=page_count)
        checksum = sha256(original).hexdigest()
        with TemporaryDirectory(prefix='pdf-scan-resume-') as scratch, archive_and_owner(original,checksum) as (origin,archived):
            work = Path(scratch)
            token = work/'token'
            token.write_text('private-scan-resume-peer')
            token.chmod(0o600)
            with patch.dict(os.environ,{
                'ENGINE_DATABASE_URL':os.environ['ROCKINGEST_SCANNED_PDF_TEST_DSN'],
                'ENGINE_DATABASE_POOL':'off','ENGINE_EVIDENCE_DIR':str(work/'objects'),
                'ROCKINGEST_DETERMINISTIC_IMPORTS':'qualification','ENGINE_TOKEN_FILE':str(token),
                'ROCKDB_SOURCE_COPY_TOKEN_FILE':str(token),'ROCKDB_APPROVED_DELIVERY_TOKEN_FILE':str(token),
                'ROCKDB_SOURCE_COPY_ORIGIN':origin,'ROCKDB_APPROVED_DELIVERY_ORIGIN':origin,
            }):
                with db.connect() as conn:
                    self.assertIsNone(conn.execute("SELECT to_regclass('engine_schema') initial").fetchone()['initial'])
                db.migrate()
                with db.connect() as conn:
                    source_imports.check_lane(conn)
                    conn.execute('''INSERT INTO settings(id,configuration,operation_mode,paused,proposal_review)
                        VALUES(1,'{}','automatic',false,false) ON CONFLICT(id) DO UPDATE
                        SET operation_mode='automatic',paused=false,proposal_review=false''')
                headers = {'x-engine-token':token.read_text(),'x-engine-actor':str(uuid4())}
                bundle = Path(os.environ.get('ROCKINGEST_SCANNED_PDF_TEST_BUNDLE',str(climb_assembly.BUNDLE)))
                with patch.object(climb_assembly,'BUNDLE',bundle), TestClient(api.app,headers=headers) as client:
                    self.exercise(client,work,original,wanted,checksum,page_count,guide)
            self.assertEqual(archived,original)

    def exercise(self, client, work, original, wanted, checksum, page_count, guide):
        manifest = {'fileName':'fading-table-resume.pdf','mediaType':'application/pdf','sizeBytes':len(original),
                    'chunkSizeBytes':8388608,'chunkSha256s':[checksum],'expectedSha256':checksum}
        def submit():
            request = client.post('/uploads',json={'requestId':str(uuid4()),'manifest':manifest}).raise_for_status().json()
            path = '/uploads/'+request['uploadId']
            client.put(path+'/chunks/0',headers={'x-upload-sha256':checksum},content=original).raise_for_status()
            return client.post(path+'/complete').raise_for_status().json()
        first = submit()
        self.assertEqual(first['verifiedSha256'],checksum)
        with db.connect() as conn:
            version, = conn.execute('SELECT id,source_id FROM versions').fetchall()
        source,edition = map(str,(version['source_id'],version['id']))
        def run(exit_after=0):
            result = subprocess.run([sys.executable,'-B','-c',WORKER,str(work/'reads'),str(exit_after)],
                                    capture_output=True,text=True,timeout=65)
            self.assertEqual(result.returncode,73 if exit_after else 0,result.stdout+result.stderr)
        def job():
            with db.connect() as conn:
                return conn.execute("SELECT state,outcome,attempts,due_at FROM source_import_runs WHERE input->>'step'='numbered_pdf'").fetchone()
        def progress():
            return client.get(f'/sources/{source}/import-progress?limit=100').raise_for_status().json()
        def counts():
            with db.connect() as conn:
                return {record['kind']:record['n'] for record in conn.execute('''SELECT kind,count(*) n FROM units
                    WHERE kind=ANY(%s) AND completed_at IS NOT NULL GROUP BY kind''',(list(checkpoint.KINDS),))}
        def wait_until_due():
            end = time.monotonic()+8
            while time.monotonic()<end:
                row = job()
                if row['due_at'].timestamp()<=time.time():
                    return
                time.sleep(.15)
            self.fail('reader progress did not advance to its next ordinary due time')
        run()  # discover
        run(exit_after=2)
        self.assertEqual(job()['state'],'running')
        self.assertEqual(counts(),{checkpoint.OPTICAL:2})
        run()
        first_slice = job()
        self.assertEqual((first_slice['state'],first_slice['outcome']['reason']),('waiting',checkpoint.PENDING))
        self.assertEqual(first_slice['attempts'],0)
        observed = progress()
        self.assertGreater(observed['identified'],0)
        self.assertLess(observed['identified'],len(wanted)*page_count)
        pending = [hold['scanReading'] for hold in observed['sections'][0]['unresolved'] if hold['code']==checkpoint.PENDING]
        self.assertEqual(pending,[first_slice['outcome']['scanReading']])
        wait_until_due()
        run(exit_after=1)
        self.assertEqual(job()['state'],'running')
        self.assertEqual(progress()['entries'],observed['entries'])
        with (work/'service.log').open('w+') as output:
            process = subprocess.Popen([sys.executable,'-B','-c',WORKER,str(work/'reads'),'serve'],
                                       stdout=output,stderr=output)
            try:
                end = time.monotonic()+70
                while time.monotonic()<end and process.poll() is None and job()['state']!='blocked':
                    time.sleep(.2)
            finally:
                if process.poll() is None:
                    process.terminate()
                    process.wait(timeout=8)
            output.seek(0)
            self.assertEqual(job()['state'],'blocked',output.read())
        final = job()
        self.assertEqual((final['state'],final['outcome']['reason']),('blocked','lettered_table_area_or_sector_unverified'))
        self.assertEqual(final['outcome']['firstFailure']['reason'],'worker_exited')
        retained = progress()
        self.assertEqual((retained['identified'],retained['received'],retained['allViewsChecked']),(len(wanted)*page_count,0,0))
        self.assertEqual(len({entry['sourceRowKey'] for entry in retained['entries']}),len(wanted)*page_count)
        self.assertTrue(all(entry['subjectId'] is None for entry in retained['entries']))
        self.assertFalse(any(hold['code']==checkpoint.PENDING for section in retained['sections'] for hold in section['unresolved']))
        final_read = json.loads(blobs.read(final['outcome']['artifacts']['source-reading.json']))
        direct = guide.read_source(SimpleNamespace(pdf=blobs.path(checksum),sha256=checksum,version_id=edition))
        self.assertEqual(db.canonical(final_read),db.canonical(direct))
        actual = [(r['rock'],r['number'],r['name'],r['grade']) for r in final_read['unassignedTableRows']]
        self.assertEqual(actual,wanted*page_count)
        self.assertFalse(any(issue.get('code')=='lettered_table_scan_budget' for issue in final_read['issues']))
        reads = (work/'reads').read_text().splitlines()
        self.assertEqual(len(reads),len(set(reads)))
        self.assertEqual(counts(),{checkpoint.OPTICAL:len(reads),checkpoint.PAGE:page_count})
        original_checks = (work/'reads-original').read_text().splitlines()
        self.assertIn('reused',original_checks)
        self.assertEqual(original_checks.count('hashed'),3)
        self.assertEqual(original_checks[-1],'hashed')
        duplicate = submit()
        self.assertEqual(duplicate['capture']['id'],first['capture']['id'])
        self.assertFalse(source_imports.once())
        self.assertEqual(progress(),retained)
        with db.connect() as conn:
            for table in ('facts','decisions','climb_outbox','agent_attempts'):
                self.assertEqual(conn.execute(f'SELECT count(*) AS n FROM {table}').fetchone()['n'],0)
