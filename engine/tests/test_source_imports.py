from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime
import hashlib
import io
import json
import os
from pathlib import Path
import socket
from shutil import which
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest
from unittest.mock import patch
from uuid import uuid4
from zipfile import ZipFile

import httpx
import psycopg
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from rockingest_engine import source_imports
from rockingest_engine import source_appearances


def single_page_pdf(width=200):
    import pypdfium2
    content = io.BytesIO()
    with pypdfium2.PdfDocument.new() as pdf:
        pdf.new_page(width, 300).close()
        pdf.save(content)
    return content.getvalue()


class SubmittedPDFCaptureTests(unittest.TestCase):
    def test_bad_bytes_unsupported_redirects_and_transient_errors_are_actionable(self):
        from rockingest_engine import capture
        url='https://publisher.test/guide.pdf'
        opaque='https://publisher.test/download'
        cases=(
            (url, lambda request:httpx.Response(200,headers={'content-type':'application/pdf'},text='<html>Error</html>'),
             'selected_pdf_changed_type','blocked'),
            (url, lambda request:httpx.Response(200,content=b'%PDF-1.7\ntruncated PDF'),
             'invalid_pdf_document','blocked'),
            (url, lambda request:httpx.Response(302,headers={'location':'file:///not-an-http-redirect'}),
             'invalid_source_url','blocked'),
            (opaque, lambda request:httpx.Response(302,headers={'location':'/image.png'}) if request.url.path=='/download'
             else httpx.Response(200,headers={'content-type':'image/png'},content=b'\x89PNG\r\n\x1a\n'),
             'download_unsupported_type','blocked'),
            (url, lambda request:httpx.Response(206,content=b'%PDF-1.7'),
             'incomplete_source_response','blocked'),
            (url, lambda request:httpx.Response(503), 'website_http_503','waiting'),
        )
        with TemporaryDirectory() as work,patch.dict(os.environ,ENGINE_EVIDENCE_DIR=work):
            for address,handler,reason,state in cases:
                with (self.subTest(reason=reason),httpx.Client(transport=httpx.MockTransport(handler)) as client,
                      self.assertRaisesRegex(capture.CaptureError,reason) as observed):
                    capture.fetch(address,submitted_page=True,client=client,validate=capture.normalized_url)
                self.assertEqual(source_imports.failure(observed.exception)[0],state)
            self.assertFalse((Path(work)/'sha256').exists())

    def test_submitted_pdf_revalidates_the_public_address_after_redirect(self):
        from rockingest_engine import capture
        requested='https://publisher.test/guide.pdf'
        requests=[]
        def publisher(request):
            requests.append(str(request.url))
            return httpx.Response(302,headers={'location':'https://internal.test/guide.pdf'})
        def addresses(host, *_, **options):
            address='93.184.216.34' if host=='publisher.test' else '127.0.0.1'
            return [(socket.AF_INET,socket.SOCK_STREAM,6,'',(address,443))]
        with (httpx.Client(transport=httpx.MockTransport(publisher)) as client,
              patch.object(capture.socket,'getaddrinfo',side_effect=addresses),
              self.assertRaisesRegex(capture.CaptureError,'source_address_not_public')):
            capture.fetch(requested,submitted_page=True,client=client)
        self.assertEqual(requests,[requested])

    def test_declared_and_streamed_pdf_size_violations_report_the_public_limit(self):
        from rockingest_engine import capture
        data=single_page_pdf()
        class NoBody(httpx.SyncByteStream):
            def __iter__(self):
                raise AssertionError('oversized declared body was read')

        class PDFBytes(httpx.SyncByteStream):
            def __iter__(self):
                yield data

        limit=len(data)-1
        with (TemporaryDirectory() as work,patch.dict(os.environ,ENGINE_EVIDENCE_DIR=work),
              patch.object(capture,'MAX_DOWNLOAD',limit)):
            for stream,headers in ((NoBody(),{'content-length':str(len(data))}), (PDFBytes(),{})):
                with (httpx.Client(transport=httpx.MockTransport(
                      lambda request:httpx.Response(200,stream=stream,headers=headers))) as client,
                      self.assertRaisesRegex(capture.CaptureError,'source_response_too_large') as observed):
                    capture.fetch('https://publisher.test/guide.pdf',submitted_page=True,client=client,
                                  validate=capture.normalized_url)
                self.assertEqual(source_imports.failure(observed.exception)[1]['limitBytes'],limit)
            self.assertFalse((Path(work)/'sha256').exists())


@unittest.skipUnless(os.environ.get('ENGINE_DATABASE_URL') or os.environ.get('ROCKINGEST_RECOVERY_TEST_DB_FILE'),
                     'isolated PostgreSQL required')
class SourceRecoveryTests(unittest.TestCase):
    def setUp(self):
        test_file=os.environ.get('ROCKINGEST_RECOVERY_TEST_DB_FILE')
        url=Path(test_file).read_text().strip() if test_file else os.environ['ENGINE_DATABASE_URL']
        schema='test_import_'+uuid4().hex
        admin=psycopg.connect(url,autocommit=True)
        admin.execute('CREATE SCHEMA '+schema)
        self.addCleanup(admin.close)
        self.addCleanup(admin.execute,'DROP SCHEMA '+schema+' CASCADE')
        isolated=make_conninfo(url,options='-c search_path='+schema+' -c rockingest.qualification=foreground')
        self.connect=lambda:psycopg.connect(isolated,row_factory=dict_row)
        for stub in (patch.dict(os.environ,ROCKINGEST_DETERMINISTIC_IMPORTS='qualification'),
                     patch.object(source_imports,'WORKER_LOCK',schema),
                     patch.object(source_imports,'database_url',return_value=isolated),
                     patch.object(source_imports,'connect',self.connect),
                     patch.object(source_imports,'reader_revision',return_value='build')):
            stub.start()
            self.addCleanup(stub.stop)
        self.source,self.version=uuid4(),uuid4()
        with self.connect() as db:
            db.execute('''CREATE TABLE sources(id uuid PRIMARY KEY, retired_at timestamptz);
                CREATE TABLE versions(id uuid PRIMARY KEY,source_id uuid,sha256 text,current boolean,media_type text default 'application/pdf');
                CREATE TABLE units(id uuid PRIMARY KEY,version_id uuid,kind text,input_key text,input jsonb,completed_at timestamptz);
                CREATE TABLE settings(id integer PRIMARY KEY,paused boolean);
                CREATE TABLE engine_schema(version integer PRIMARY KEY);''')
            db.execute(Path(source_imports.__file__).with_name('migration_076.sql').read_text())
            db.execute('INSERT INTO sources VALUES(%s,NULL)',(self.source,))
            db.execute("INSERT INTO versions VALUES(%s,%s,'source',true)",(self.version,self.source))
            db.execute('INSERT INTO settings VALUES(1,false)')

    def test_absence_uses_the_receivers_image_identity_and_current_proof(self):
        from rockingest_engine import climb_publication
        cid, inventory, absence = str(uuid4()), uuid4(), uuid4()
        evidence={'number':'9','subjectId':'subject','originalSha256':'publisher-jpeg','receiverOriginalSha256':'receiver-jpeg'}
        recorded={'publishedRevisionId':'render','publishedSha256':'png'}
        views=[{'number':'9','traceRequirementId':'other','cleanPhoto':{'verificationId':'prep'}},
               {'number':'9','originalSha256':'publisher-jpeg','visibility':'absent','visibilityRequirementId':str(absence),
                'visibilityEvidence':evidence}]
        item={'subjectId':'subject','climbId':cid,'appearances':views,'assemblyErrors':[]}
        section={'section':'trial','entries':[item],'unresolved':[]}
        rec={'id':cid,'climb':{'drawings':[{'photoSha256':'good-clean'}]},'media':[
            {'sha256':'good-clean','imageView':{'role':'CLEANED','originalSha256':'other-original'}},
            {'sha256':'bad-clean','imageView':{'role':'CLEANED','originalSha256':'receiver-jpeg'}},
            {'sha256':'png','versionId':'render','publication':{'photoSha256':'good-clean','expectedClimbIds':[cid],
             'routes':[{'climbId':cid,'labelDrawn':True}]}}]}
        owner={'sourceId':str(self.source),'records':[{'record':rec}],'imports':[{'id':cid,'complete':True}]}
        with self.connect() as db:
            db.execute('''CREATE TABLE climb_outbox(version_id uuid,climb_id text,payload_sha256 text,revision int,state text,receipt jsonb);
                CREATE TABLE climb_reconciliation(source_id uuid PRIMARY KEY,publication_observation jsonb);
                CREATE TABLE climb_requirements(id uuid,version_id uuid,kind text,state text,input jsonb,receipt jsonb,
                                                 resource_key text,updated_at timestamptz DEFAULT now())''')
            db.execute("INSERT INTO units(id,version_id,input) VALUES(%s,%s,%s)",(inventory,self.version,Jsonb(section)))
            db.execute("INSERT INTO source_import_sections(version_id,section,inventory_id) VALUES(%s,'trial',%s)",(self.version,inventory))
            db.execute("INSERT INTO climb_outbox VALUES(%s,%s,'payload',1,'delivered',%s)",(self.version,cid,Jsonb({'payloadSha256':'payload'})))
            db.execute("""INSERT INTO climb_requirements(id,version_id,kind,state,input,receipt,resource_key) VALUES
                       (%s,%s,'source_appearance_publication','verified',%s,%s,'other'),
                       (%s,%s,'source_appearance_visibility','absent',%s,%s,'absent-view')""",
                       (uuid4(),self.version,Jsonb({'preparation':'prep','payloadSha256':'payload'}),Jsonb(recorded),
                        absence,self.version,Jsonb(evidence),Jsonb(evidence)))
            def grade():
                observed=climb_publication.observation(db,{'id':self.version,'sha256':'source','source_id':self.source},owner)
                db.execute('''INSERT INTO climb_reconciliation VALUES(%s,%s) ON CONFLICT(source_id) DO UPDATE
                              SET publication_observation=excluded.publication_observation''',(self.source,Jsonb(observed)))
                return source_appearances.report(db,self.source)['allViewsChecked']
            self.assertEqual(grade(),1)
            rec['climb']['drawings'].append({'photoSha256':'bad-clean'})
            self.assertEqual(grade(),0)
            rec['climb']['drawings'].pop()
            db.execute("UPDATE climb_requirements SET state='blocked' WHERE id=%s",(absence,))
            self.assertEqual(grade(),0)

    def test_same_pixels_stay_blocked_across_an_unapproved_reader_release(self):
        with self.connect() as db:
            old=source_imports.submit_current(db,self.source)
        self.assertTrue(source_imports.once(lambda job:('blocked',{'reason':'ambiguous_junction'})))
        with self.connect() as db:
            self.assertEqual(source_imports.submit_current(db,self.source),old)
            source_imports.admit_reader_update(db)
        self.assertFalse(source_imports.once(lambda job:self.fail('unchanged reading ran again')))
        with patch.object(source_imports,'reader_revision',return_value='new'),self.connect() as db:
            self.assertEqual(source_imports.admit_reader_update(db),[])
            self.assertEqual(source_imports.admit_reader_update(db),[])
            self.assertEqual(source_imports.submit_current(db,self.source),old)
            self.assertFalse(source_imports.once())
        with self.connect() as db:
            rows=db.execute("SELECT state,attempts FROM source_import_runs ORDER BY state").fetchall()
            self.assertEqual([(r['state'],r['attempts']) for r in rows],[('blocked',1)])

    def test_pdf_reader_release_leaves_blocked_website_sectors_parked(self):
        website,version=uuid4(),uuid4()
        revisions={'application/pdf':'pdf-old','application/zip':'unchanged-web'}
        with patch.object(source_imports,'reader_revision',side_effect=revisions.__getitem__),self.connect() as db:
            db.execute('INSERT INTO sources VALUES(%s,NULL)',(website,))
            db.execute("INSERT INTO versions VALUES(%s,%s,'web',true,'application/zip')",(version,website))
            source_imports.submit_current(db,self.source)
            source_imports.submit_current(db,website)
            sector=source_imports.submit(db,version,'website:sector')
            db.execute("UPDATE source_import_runs SET state='blocked',due_at=NULL,attempts=1")
            revisions['application/pdf']='pdf-new'
            source_imports.admit_reader_update(db)
            source_imports.admit_reader_update(db)
            self.assertEqual(db.execute("SELECT version_id FROM source_import_runs WHERE state='ready'").fetchall(),[])
            self.assertEqual(db.execute("SELECT state,attempts FROM source_import_runs WHERE id=%s",(sector,)).fetchone(),
                             {'state':'blocked','attempts':1})
            self.assertEqual(db.execute('SELECT count(*) n FROM source_import_runs WHERE version_id=%s',(version,)).fetchone()['n'],2)

    def test_new_url_seals_real_html_and_resumes_a_missing_original(self):
        from collections import Counter
        import io,json,tempfile
        from zipfile import ZipFile
        from PIL import Image
        from rockingest_engine import blobs,source_web_capture as capture
        with self.connect() as db:
            db.execute('''ALTER TABLE units ADD COLUMN receipt jsonb, ADD COLUMN completed_at timestamptz,
                          ADD UNIQUE(version_id,kind,input_key);
                ALTER TABLE versions ADD COLUMN original_blob text, ADD COLUMN capture_closed boolean''')
            self.pdf_choice_tables(db)
            db.execute('UPDATE versions SET sha256=NULL')
        root='https://publisher.test/'
        photo=root+'wall.jpg'
        urls=Counter()
        data=io.BytesIO()
        Image.new('RGB',(20,20),(90,100,110)).save(data,format='JPEG')
        def fetch(url,**options):
            urls[url]+=1
            if url==photo:
                return {'url':url,'skipped':'non_html_download'} if urls[url]==1 else {'url':url,'data':data.getvalue()}
            html=('<html lang="en"><body><h1>Sector</h1><a href="/wall">Wall</a><a href="/guide.pdf">PDF guide</a>'
                  '<p>Printed source</p><img src="/wall.jpg" alt="Wall"></body></html>')
            return {'url':url,'data':html.encode()}
        row=dict(id=self.version,source_id=self.source,kind='web',url=root,scope='website')
        with tempfile.TemporaryDirectory() as work, patch.dict(os.environ,ENGINE_EVIDENCE_DIR=work), \
                patch.object(capture,'connect',self.connect),patch.object(capture.capture,'fetch',side_effect=fetch), \
                patch.object(capture.web_documents,'discover',return_value={'links':[root],'discoveryRecords':[]}), \
                patch.object(source_imports,'reader_revision',return_value='build'):
            self.assertEqual(capture.seal(row)[0],'blocked')
            state,out=capture.seal(row)
            self.assertEqual(state,'completed')
            with ZipFile(blobs.path(out['sealedOriginalSha256'])) as archive:
                manifest=json.loads(archive.read('manifest.json'))
                self.assertEqual({d['url'] for d in manifest['documents']},{root,root+'wall'})
                picture,=[o for o in manifest['originals'] if o['image']]
                self.assertEqual(archive.read('sha256/'+picture['image']),data.getvalue())
            self.assertEqual(urls,Counter({root:1,root+'wall':1,photo:2}))
        with self.connect() as db:
            row,=db.execute('SELECT url,label,decision,child_id FROM discovered_pdfs').fetchall()
            self.assertEqual(row,{'url':root+'guide.pdf','label':'PDF guide','decision':'pending','child_id':None})
            self.assertEqual({row['page_url'] for row in db.execute('SELECT page_url FROM pdf_referrers')},{root,root+'wall'})

    def pdf_choice_tables(self, db):
        db.execute("""CREATE TABLE discovered_pdfs(id uuid PRIMARY KEY,source_id uuid,url text,label text,
                      decision text DEFAULT 'pending',child_id uuid,UNIQUE(source_id,url));
            CREATE TABLE pdf_referrers(pdf_id uuid,version_id uuid,page_url text,label text,
                                       PRIMARY KEY(pdf_id,version_id,page_url,label));""")

    @contextmanager
    def web_intake(self, handler, *, progress=False):
        from fastapi.testclient import TestClient
        from rockingest_engine import api, capture, operation_modes, source_readers, source_web_capture
        with self.connect() as db:
            db.execute('''DELETE FROM versions;
                DELETE FROM sources;
                ALTER TABLE sources ADD COLUMN identity text UNIQUE, ADD COLUMN kind text,
                    ADD COLUMN display_name text, ADD COLUMN url text, ADD COLUMN scope text DEFAULT 'page', ADD COLUMN actor_id uuid,
                    ADD COLUMN monitor_minutes integer, ADD COLUMN parent_id uuid, ADD COLUMN origin_url text,
                    ADD COLUMN created_at timestamptz DEFAULT now(), ADD COLUMN url_aliases jsonb DEFAULT '[]',
                    ADD COLUMN climb_workflow text, ADD COLUMN structure_policy text, ADD COLUMN next_check_at timestamptz;
                ALTER TABLE versions ADD COLUMN number integer, ADD COLUMN original_blob text,
                    ADD COLUMN capture_closed boolean DEFAULT false, ADD COLUMN web_recipe text,
                    ADD COLUMN captured_at timestamptz DEFAULT now(),
                    ALTER COLUMN current SET DEFAULT true;
                ALTER TABLE units ADD COLUMN receipt jsonb,
                    ADD UNIQUE(version_id,kind,input_key);
                CREATE TABLE audit(actor_id uuid,action text,resource_id uuid,details jsonb);''')
            if progress:
                db.execute('''CREATE TABLE climb_outbox(version_id uuid,climb_id text,payload_sha256 text,
                               revision int,state text,receipt jsonb);
                    CREATE TABLE climb_reconciliation(source_id uuid PRIMARY KEY,publication_observation jsonb);
                    CREATE TABLE climb_requirements(version_id uuid,kind text,state text,input jsonb,receipt jsonb,
                                                     resource_key text,updated_at timestamptz);''')
            self.pdf_choice_tables(db)
        fetch = capture.fetch
        with TemporaryDirectory() as work, httpx.Client(transport=httpx.MockTransport(handler)) as publisher:
            path = Path(work)/'engine-token'
            path.write_text('local-test-token')
            with (patch.dict(os.environ,ENGINE_EVIDENCE_DIR=work,ENGINE_TOKEN_FILE=str(path)),
                  patch.object(api,'connect',self.connect),patch.object(source_readers,'connect',self.connect),
                  patch.object(source_web_capture,'connect',self.connect),
                  patch.object(operation_modes,'current',return_value='automatic'),
                  patch.object(source_imports,'reader_revision',side_effect=lambda media: str(media)),
                  patch.object(capture,'fetch',side_effect=lambda url,**flags:fetch(
                      url,client=publisher,validate=capture.normalized_url,**flags)),
                  TestClient(api.app,headers={'x-engine-token':'local-test-token','x-engine-actor':str(uuid4())}) as client):
                yield client

    def assert_numbered_pdf(self, client, source, requested, final, payload):
        from rockingest_engine import blobs
        with self.connect() as db:
            version,=db.execute('''SELECT id,original_blob,sha256,media_type,capture_closed,web_recipe
                FROM versions WHERE source_id=%s AND current''',(source['id'],)).fetchall()
            unit,=db.execute('SELECT receipt FROM units WHERE version_id=%s AND kind=%s',
                             (version['id'],'deterministic_document')).fetchall()
            jobs=db.execute('SELECT state,input FROM source_import_runs WHERE version_id=%s',(version['id'],)).fetchall()
        sha=hashlib.sha256(payload).hexdigest()
        self.assertEqual((version['original_blob'],version['sha256'],version['media_type'],version['capture_closed'],
                          version['web_recipe']),(sha,sha,'application/pdf',True,None))
        self.assertEqual(blobs.read(sha),payload)
        self.assertEqual(unit['receipt']['pdfCapture'],{'requestedUrl':requested,'finalUrl':final,'sha256':sha,
                         'sizeBytes':len(payload),'pages':1})
        numbered=[job for job in jobs if job['input']['step']=='numbered_pdf']
        self.assertEqual([(job['state'],job['input']['sha256']) for job in numbered],[('ready',sha)])
        editions=client.get(f"/sources/{source['id']}/editions").json()['items']
        self.assertEqual([(item['id'],item['hasOriginal']) for item in editions],[(str(version['id']),True)])
        original=client.get(f"/sources/{source['id']}/editions/{version['id']}/original")
        self.assertEqual((original.status_code,original.content),(200,payload))
        return version['id']

    def test_identical_url_registration_reports_its_waiting_reader_after_an_upgrade(self):
        body={'startUrl':'https://publisher.test/'}
        with self.web_intake(lambda request:self.fail('Registration must not fetch the publisher'),progress=True) as client:
            response=client.post('/web-sources',json=body)
            self.assertEqual(response.status_code,200,response.text)
            before=response.json()['webSource']
            with self.connect() as db:
                [job]=db.execute('SELECT id,input,state,attempts FROM source_import_runs').fetchall()
            with patch.object(source_imports,'reader_revision',return_value='later-release'):
                repeat=client.post('/web-sources',json=body)
                self.assertEqual(repeat.json()['webSource'],before)
                progress=client.get(f"/sources/{before['id']}/import-progress")
                self.assertEqual(progress.status_code,200,progress.text)
                [paused]=progress.json()['readerCompatibility']
                self.assertEqual((paused['id'],paused['reason']),(str(job['id']),'compatible_reader_not_installed'))
                other=client.post('/web-sources',json={'startUrl':'https://new-publisher.test/'})
                self.assertEqual(other.status_code,200,other.text)
            with self.connect() as db:
                self.assertEqual(db.execute('SELECT id,input,state,attempts FROM source_import_runs WHERE id=%s',
                                            (job['id'],)).fetchone(),job)
                self.assertEqual(db.execute('SELECT count(*) n FROM source_import_runs').fetchone()['n'],2)

    def historical_website(self, db, root, *, sha, kind='web', url=None, scope='page',
                           media='application/zip', closed=True, parent=None, origin=None, retired=False,
                           identity=None, alias=None):
        source, version = uuid4(), uuid4()
        db.execute("""INSERT INTO sources(id,identity,kind,display_name,url,scope,actor_id,parent_id,origin_url,
                                        monitor_minutes,next_check_at,retired_at,url_aliases)
                   VALUES(%s,%s,%s,'Historical website',%s,%s,%s,%s,%s,47,
                          '2030-01-01',CASE WHEN %s THEN now() END,%s)""",
                   (source, identity or f'web:{root}:website', kind, url, scope, uuid4(), parent, origin, retired,
                    Jsonb([alias] if alias else [])))
        db.execute("""INSERT INTO versions(id,source_id,number,sha256,original_blob,media_type,capture_closed)
                   VALUES(%s,%s,1,%s,%s,%s,%s)""", (version, source, sha, sha, media, closed))
        return source, version

    def historical_archive(self, root):
        from rockingest_engine import blobs, web_inventory

        payload = io.BytesIO()
        html = b'<html lang="en"><title>Historical website</title><p>Archived climbing guide</p></html>'
        original = hashlib.sha256(html).hexdigest()
        with ZipFile(payload, 'w') as archive:
            archive.writestr('manifest.json', json.dumps({'recipe':web_inventory.RECIPE, 'documents':[
                {'url':root, 'language':'en', 'originalSha256':original}
            ]}))
            archive.writestr('sha256/'+original, html)
        return blobs.put(payload.getvalue())

    def test_exact_historical_website_root_repeat_preserves_the_sealed_edition(self):
        from rockingest_engine import blobs

        root = 'https://cabodaroca.pt/'
        requested = 'https://www.cabodaroca.pt/'
        with self.web_intake(lambda request: self.fail(f'unexpected capture: {request.url}'), progress=True) as client:
            sha = self.historical_archive(root)
            with self.connect() as db:
                source, version = self.historical_website(db, root, sha=sha)
                other, _ = self.historical_website(db, 'https://another-publisher.test/', sha=sha)
                db.execute('CREATE TABLE source_copy_receipts(version_id uuid PRIMARY KEY, receipt jsonb)')
                archive_receipt = {'sourceDocumentId':str(version), 'sha256':sha, 'sizeBytes':blobs.path(sha).stat().st_size}
                db.execute('INSERT INTO source_copy_receipts VALUES(%s,%s)', (version,Jsonb(archive_receipt)))
                owner_receipt = Jsonb({'id':str(uuid4()), 'climbId':'historic-climb', 'payloadSha256':'f'*64})
                db.execute("INSERT INTO climb_outbox VALUES(%s,'historic-climb',%s,1,'delivered',%s)",
                           (version, 'f'*64, owner_receipt))
                before = db.execute('SELECT * FROM sources WHERE id=%s', (source,)).fetchone()
                edition = db.execute('SELECT * FROM versions WHERE id=%s', (version,)).fetchone()
                history = db.execute('SELECT * FROM climb_outbox').fetchone()
                self.assertEqual((before['identity'], before['scope'], before['url']),
                                 ('web:https://cabodaroca.pt/:website', 'page', None))

            body = {'startUrl':requested,'crawlConfig':{'scope':'website'}, 'sourceRights':'Publisher permission',
                    'checkIntervalMinutes':75, 'displayName':'Different submitted label'}
            first = client.post('/web-sources', json=body)
            self.assertEqual(first.status_code, 200, first.text)
            accepted = first.json()['webSource']
            self.assertEqual((accepted['id'], accepted['startUrl'], accepted['normalizedUrl'], accepted['crawlConfig']['scope']),
                             (str(source), root, root, 'website'))
            self.assertEqual(accepted['sourceRights'], body['sourceRights'])
            with self.connect() as db:
                initial = db.execute('SELECT * FROM source_import_runs').fetchone()
            body['startUrl'] = root
            self.assertEqual(client.post('/web-sources', json=body).json(), first.json())
            with self.connect() as db:
                self.assertEqual(db.execute('SELECT * FROM sources WHERE id=%s',(source,)).fetchone(),
                                 {**before, 'url':root, 'scope':'website'})
                self.assertEqual(db.execute('SELECT * FROM versions WHERE id=%s',(version,)).fetchone(), edition)
                self.assertEqual(db.execute('SELECT receipt FROM source_copy_receipts WHERE version_id=%s',(version,)).fetchone(),
                                 {'receipt':archive_receipt})
                self.assertEqual(db.execute('SELECT * FROM climb_outbox').fetchone(), history)
                self.assertEqual(db.execute('SELECT id FROM versions WHERE source_id=%s',(source,)).fetchall(), [{'id':version}])
                self.assertEqual(db.execute('SELECT * FROM source_import_runs').fetchall(), [initial])
                self.assertEqual((initial['version_id'],initial['input']['sha256']), (version,sha))
                self.assertEqual(db.execute('SELECT url,scope FROM sources WHERE id=%s',(other,)).fetchone(),
                                 {'url':None,'scope':'page'})
                self.assertEqual(db.execute('SELECT count(*) AS n FROM audit').fetchone()['n'], 0)
            self.assertEqual(hashlib.sha256(blobs.read(sha)).hexdigest(), sha)

    def test_concurrent_historical_root_posts_converge_without_crossing_publisher_identities(self):
        from fastapi.testclient import TestClient
        from rockingest_engine import api

        roots = ['https://first-publisher.test/', 'https://second-publisher.test/']
        with self.web_intake(lambda request: self.fail(f'unexpected capture: {request.url}')) as client:
            with self.connect() as db:
                fixtures = {root:self.historical_website(db, root, sha=self.historical_archive(root)) for root in roots}
            ready = Barrier(len(roots)*2, timeout=5)

            @contextmanager
            def overlapping_connections():
                with self.connect() as db:
                    ready.wait()
                    yield db

            def post(root):
                requested = root.replace('://', '://www.')
                reply = TestClient(api.app, headers=client.headers).post('/web-sources', json={'startUrl':requested})
                self.assertEqual(reply.status_code, 200, reply.text)
                source = reply.json()['webSource']
                self.assertEqual((source['id'], source['startUrl'], source['normalizedUrl'],source['crawlConfig']['scope']),
                                 (str(fixtures[root][0]), root,root,'website'))

            with patch.object(api,'connect',overlapping_connections), ThreadPoolExecutor(max_workers=4) as threads:
                list(threads.map(post, roots*2))
            with self.connect() as db:
                self.assertEqual({row['version_id'] for row in db.execute('SELECT version_id FROM source_import_runs')},
                                 {version for _,version in fixtures.values()})
                self.assertEqual(db.execute('SELECT count(*) AS n FROM source_import_runs').fetchone()['n'], 2)
                self.assertEqual({row['url'] for row in db.execute("SELECT url FROM sources WHERE scope='website'")},
                                 set(roots))

    def test_historical_root_correction_declines_subpages_pdf_attachments_aliases_and_conflicts(self):
        from rockingest_engine import intake

        with self.web_intake(lambda request: self.fail(f'unexpected capture: {request.url}')) as client:
            with self.connect() as db:
                sha = self.historical_archive('https://fixture-publisher.test/')
                parent,_ = self.historical_website(db,'https://parent.test/',sha=sha)
                cases = {
                    'conflicting-kind': {'kind':'file'},
                    'registered-subpage': {'url':'https://registered-subpage.test/sector'},
                    'opaque-pdf': {'media':'application/pdf'},
                    'unclosed-archive': {'closed':False},
                    'retired': {'retired':True},
                    'attachment': {'scope':'attachment','parent':parent,'origin':'https://parent.test/sector'},
                    'attached-page': {'parent':parent},
                    'origin-bound-page': {'origin':'https://parent.test/sector'},
                    'alias': {},
                    'different-identity': {},
                    'invalid-archive-digest': {},
                    'submitted-website-path': {},
                    'stored-alias': {'alias':'https://stored-alias.test/sector'},
                }
                seeded = {}
                for name, changes in cases.items():
                    root = f'https://{name}.test/' + ('sector' if name=='submitted-website-path' else '')
                    source,version = self.historical_website(db,root,sha=sha,**changes)
                    if name=='alias':
                        db.execute("INSERT INTO units(id,version_id,kind,input_key,input) VALUES(%s,%s,%s,'alias',%s)",
                                   (uuid4(),version,intake.WEBSITE_ALIAS,Jsonb({'canonicalSourceId':str(parent)})))
                    if name=='different-identity':
                        self.historical_website(db,root,sha=sha,url=root,scope='website',identity='prior-root')
                    if name=='invalid-archive-digest':
                        db.execute('UPDATE versions SET original_blob=%s WHERE id=%s',('d'*64,version))
                    seeded[name] = (root,source,db.execute('SELECT * FROM sources WHERE id=%s',(source,)).fetchone())
            for name,(root,source,before) in seeded.items():
                with self.subTest(case=name):
                    reply = client.post('/web-sources', json={'startUrl':root})
                    self.assertEqual(reply.status_code, 200, reply.text)
                    self.assertEqual(reply.json()['webSource']['id'], str(source))
                    with self.connect() as db:
                        self.assertEqual(db.execute('SELECT * FROM sources WHERE id=%s',(source,)).fetchone(), before)

    def test_explicit_pdf_url_with_default_scope_queues_a_numbered_pdf_once(self):
        from rockingest_engine import source_web_capture
        url='https://publisher.test/guide.pdf'
        alternate='https://publisher.test/download?format=pdf'
        payload=single_page_pdf()
        requests=[]
        def publisher(request):
            requests.append(str(request.url))
            return httpx.Response(200,headers={'content-type':'application/pdf'},content=payload)
        with (self.web_intake(publisher) as client,
              patch.object(source_web_capture.web_documents,'discover',side_effect=AssertionError('unexpected crawl'))):
            sources={address:client.post('/web-sources',json={'startUrl':address}).json()['webSource']
                     for address in (url,alternate)}
            for address,source in sources.items():
                self.assertEqual((source['startUrl'],source['crawlConfig']['scope']),(address,'page'))
            for _ in range(4):
                self.assertTrue(source_imports.once())
            for address,source in sources.items():
                self.assert_numbered_pdf(client,source,address,address,payload)
            for _ in sources:
                self.assertTrue(source_imports.once(lambda job:('completed',{})))
            duplicate=client.post('/web-sources',json={'startUrl':url,'crawlConfig':{'scope':'page'}})
            self.assertEqual(duplicate.json()['webSource']['id'],sources[url]['id'])
            self.assertFalse(source_imports.once(lambda job:self.fail('same intake scheduled again')))
        self.assertCountEqual(requests,[url,alternate])

    def test_page_scoped_opaque_url_follows_pdf_redirect_without_crawling(self):
        from rockingest_engine import source_web_capture
        requested='https://publisher.test/issue/latest'
        final='https://publisher.test/archive/retrieval'
        payload=single_page_pdf()
        requests=[]
        def publisher(request):
            requests.append(str(request.url))
            if str(request.url)==requested:
                return httpx.Response(302,headers={'location':'/archive/retrieval'})
            return httpx.Response(200,headers={'content-type':'application/octet-stream'},content=payload)
        with self.web_intake(publisher) as client:
            reply=client.post('/web-sources',json={'startUrl':requested,'crawlConfig':{'scope':'page'}})
            self.assertEqual(reply.status_code,200)
            self.assertTrue(source_imports.once())
            self.assertTrue(source_imports.once())
            source=reply.json()['webSource']
            version=self.assert_numbered_pdf(client,source,requested,final,payload)
            replay={'id':version,'source_id':source['id'],'kind':'web','scope':'page','url':requested}
            self.assertEqual(source_web_capture.seal(replay)[0],'completed')
            self.assert_numbered_pdf(client,source,requested,final,payload)
        self.assertEqual(requests,[requested,final])

    def test_default_opaque_pdf_submissions_keep_distinct_exact_identities(self):
        from rockingest_engine import source_web_capture
        root='https://publisher.test/'
        targets={root+'download?id=north':'https://archive.test/item/12',
                 root+'download?id=south':'https://archive.test/item/45'}
        payload=single_page_pdf()
        requests=[]

        def publisher(request):
            url=str(request.url)
            requests.append(url)
            if url in targets:
                return httpx.Response(302,headers={'location':targets[url]})
            self.assertIn(url,targets.values())
            return httpx.Response(200,headers={'content-type':'application/octet-stream'},content=payload)

        with (self.web_intake(publisher) as client,
              patch.object(source_web_capture.web_documents,'discover',side_effect=AssertionError('unexpected crawl'))):
            sources={url:client.post('/web-sources',json={'startUrl':url}).json()['webSource'] for url in targets}
            self.assertEqual(requests,[])
            self.assertEqual([source['startUrl'] for source in sources.values()],list(targets))
            self.assertEqual(len({source['id'] for source in sources.values()}),2)
            for _ in range(4):
                self.assertTrue(source_imports.once())
            for requested,final in targets.items():
                source=sources[requested]
                self.assert_numbered_pdf(client,source,requested,final,payload)
                self.assertTrue(source_imports.once(lambda job:('completed',{})))
                repeat=client.post('/web-sources',json={'startUrl':requested}).json()['webSource']
                self.assertEqual((repeat['id'],repeat['startUrl'],repeat['crawlConfig']['scope']),
                                 (source['id'],requested,'page'))
            self.assertFalse(source_imports.once(lambda job:self.fail('same intake scheduled again')))
        self.assertCountEqual(requests,[*targets,*targets.values()])

    def test_default_opaque_transient_hold_retries_the_exact_url(self):
        from rockingest_engine import source_web_capture
        requested='https://publisher.test/download?id=climbing'
        payload=single_page_pdf()
        requests=[]

        def publisher(request):
            requests.append(str(request.url))
            return httpx.Response(503) if len(requests)==1 else httpx.Response(200,content=payload)

        with (self.web_intake(publisher) as client,
              patch.object(source_web_capture.web_documents,'discover',side_effect=AssertionError('unexpected crawl'))):
            reply=client.post('/web-sources',json={'startUrl':requested})
            self.assertEqual(reply.status_code,200)
            source=reply.json()['webSource']
            self.assertEqual(requests,[])
            self.assertTrue(source_imports.once())
            with self.connect() as db:
                job=db.execute('SELECT id,state,outcome FROM source_import_runs').fetchone()
                self.assertEqual(job['state'],'waiting',job['outcome'])
                self.assertEqual(job['outcome']['reason'],'website_http_503')
                self.assertEqual(job['outcome']['phase'],'classify_submitted_url')
                self.assertEqual(job['outcome']['submittedCapture'],{'requestedUrl':requested})
                self.assertEqual(db.execute('SELECT url FROM sources').fetchone()['url'],requested)
                self.assertIsNone(db.execute('SELECT original_blob FROM versions').fetchone()['original_blob'])
                db.execute('UPDATE source_import_runs SET due_at=now() WHERE id=%s',(job['id'],))
            self.assertTrue(source_imports.once())
            self.assertTrue(source_imports.once())
            self.assert_numbered_pdf(client,source,requested,requested,payload)
        self.assertEqual(requests,[requested,requested])

    def test_default_opaque_non_guide_response_holds_without_crawling(self):
        from rockingest_engine import source_web_capture
        root='https://publisher.test/'
        unsupported=root+'attachment?id=image'
        external=root+'redirect?id=unrelated'
        destination='https://external.test/unrelated'
        requests=[]

        def publisher(request):
            url=str(request.url)
            requests.append(url)
            if url==unsupported:
                return httpx.Response(200,headers={'content-type':'image/png'},content=b'\x89PNG\r\n\x1a\n')
            if url==external:
                return httpx.Response(302,headers={'location':destination})
            self.assertEqual(url,destination)
            return httpx.Response(200,headers={'content-type':'text/html'},text='<html><h1>Another publisher</h1></html>')

        with (self.web_intake(publisher) as client,
              patch.object(source_web_capture.web_documents,'discover',side_effect=AssertionError('unexpected crawl'))):
            for url in (unsupported,external):
                self.assertEqual(client.post('/web-sources',json={'startUrl':url}).status_code,200)
            for _ in range(2):
                self.assertTrue(source_imports.once())
            with self.connect() as db:
                rows={row['url']:row for row in db.execute('''SELECT s.url,v.original_blob,j.state,j.outcome
                    FROM source_import_runs j JOIN versions v ON v.id=j.version_id JOIN sources s ON s.id=v.source_id''')}
            self.assertEqual(set(rows),{unsupported,external})
            for row in rows.values():
                self.assertIsNone(row['original_blob'])
                self.assertEqual(row['state'],'blocked')
                self.assertEqual(row['outcome']['submittedCapture']['requestedUrl'],row['url'])
            self.assertEqual(rows[unsupported]['outcome']['reason'],'download_unsupported_type')
            redirected=rows[external]['outcome']
            self.assertEqual(redirected['reason'],'submitted_website_redirect_out_of_scope')
            self.assertEqual(redirected['submittedCapture']['finalUrl'],destination)
        self.assertCountEqual(requests,[unsupported,external,destination])

    def test_website_html_promotes_to_root_and_reuses_submission_bytes(self):
        from zipfile import ZipFile
        from rockingest_engine import blobs, source_web_capture
        root='https://publisher.test/'
        requested=root+'start?lang=en'
        second=root+'about'
        guide=root+'linked.pdf'
        requests=[]
        page='<html lang="en"><h1>Routes</h1><a href="/about">About</a><a href="/linked.pdf">Linked guide</a></html>'

        def publisher(request):
            url=str(request.url)
            requests.append(url)
            if url==requested:
                return httpx.Response(302,headers={'location':root})
            self.assertIn(url,(root,second))
            return httpx.Response(200,headers={'content-type':'text/html'},text=page)

        with (self.web_intake(publisher,progress=True) as client,
              patch.object(source_web_capture.web_documents,'discover',
                           return_value={'links':[root,requested],'discoveryRecords':[]})):
            intake=client.post('/web-sources',json={'startUrl':requested}).json()['webSource']
            self.assertEqual(intake['startUrl'],requested)
            self.assertEqual(requests,[])
            self.assertTrue(source_imports.once())
            with self.connect() as db:
                edition=db.execute('SELECT id,original_blob,media_type FROM versions').fetchone()
                choice,=db.execute('SELECT url,decision FROM discovered_pdfs').fetchall()
            self.assertEqual(edition['media_type'],'application/zip')
            self.assertEqual(choice,{'url':guide,'decision':'pending'})
            with ZipFile(blobs.path(edition['original_blob'])) as archive:
                manifest=json.loads(archive.read('manifest.json'))
                self.assertEqual([document['url'] for document in manifest['documents']],[root,second])
                submission,=manifest['submittedPages']
                self.assertEqual((submission['requestedUrl'],submission['finalUrl']),(requested,root))
                self.assertEqual(archive.read('sha256/'+submission['sha256']),page.encode())
            for url in (root,requested):
                repeat=client.post('/web-sources',json={'startUrl':url}).json()['webSource']
                self.assertEqual((repeat['id'],repeat['startUrl']),(intake['id'],root))

            other=client.post('/web-sources',json={'startUrl':second}).json()['webSource']
            self.assertNotEqual(other['id'],intake['id'])
            self.assertTrue(source_imports.once())
            self.assertTrue(source_imports.once())
            with self.connect() as db:
                self.assertEqual(db.execute('SELECT original_blob FROM versions WHERE id=%s',
                                            (edition['id'],)).fetchone()['original_blob'],edition['original_blob'])
            report=client.get(f"/sources/{other['id']}/import-progress").json()
            self.assertEqual((report['canonicalSourceId'],report['versionId']),(intake['id'],str(edition['id'])))
            repeat=client.post('/web-sources',json={'startUrl':second}).json()['webSource']
            self.assertEqual(repeat['id'],intake['id'])
        self.assertEqual(requests,[requested,root,second,second])

    def test_existing_website_keeps_new_and_changed_html_submissions_as_pages(self):
        from zipfile import ZipFile
        from rockingest_engine import blobs, source_web_capture
        root='https://publisher.test/'
        known=root+'path/about'
        unlinked=root+'guide/sector'
        linked_pdf=root+'climbing.pdf'
        old_page='<html lang="en"><h1>About the old home</h1></html>'
        pages={url:f'''<html lang="en"><h1>{heading}</h1><a href="/climbing.pdf">Download guide</a>
            <table><thead><tr><th>#</th><th>Sub Sector</th><th>Route Name</th><th>Grade</th></tr></thead>
            <tbody><tr><td>1</td><td>Wall</td><td>Traverse</td><td>6a</td></tr></tbody></table></html>'''
            for url,heading in ((known,'Bouldering guide'),(unlinked,'Backcountry guide'))}
        requests=[]

        def publisher(request):
            url=str(request.url)
            requests.append(url)
            if url==root:
                body='<html lang="en"><h1>Home</h1><a href="/path/about">About</a></html>'
            elif url==known and requests.count(known)==1:
                body=old_page
            else:
                body=pages[url]
            return httpx.Response(200,headers={'content-type':'text/html'},text=body)

        with (self.web_intake(publisher) as client,
              patch.object(source_web_capture.web_documents,'discover',
                           return_value={'links':[root],'discoveryRecords':[]})):
            parent=client.post('/web-sources',json={'startUrl':root}).json()['webSource']
            self.assertTrue(source_imports.once())
            self.assertTrue(source_imports.once())
            with self.connect() as db:
                before=db.execute('SELECT id,original_blob FROM versions').fetchone()
            children={url:client.post('/web-sources',json={'startUrl':url}).json()['webSource'] for url in pages}
            for _ in range(4):
                self.assertTrue(source_imports.once())
            with self.connect() as db:
                after=db.execute('SELECT id,original_blob FROM versions WHERE source_id=%s AND current',
                                 (parent['id'],)).fetchone()
                records={row['url']:row for row in db.execute('''SELECT s.id,s.url,s.scope,s.parent_id,v.original_blob,v.id AS edition
                    FROM versions v JOIN sources s ON s.id=v.source_id WHERE v.current AND s.retired_at IS NULL''')}
                choices={str(row['source_id']):(row['url'],row['decision']) for row in db.execute(
                    'SELECT source_id,url,decision FROM discovered_pdfs')}
                readers={str(row['version_id']):row['step'] for row in db.execute("""SELECT version_id,input->>'step' AS step
                    FROM source_import_runs WHERE input->>'step' LIKE 'website:%%'""")}
            self.assertEqual(before,after)
            self.assertEqual(set(records),{root,known,unlinked})
            for url,child in children.items():
                record=records[url]
                self.assertEqual((str(record['id']),record['scope'],str(record['parent_id'])),
                                 (child['id'],'page',parent['id']))
                self.assertEqual(choices[child['id']],(linked_pdf,'pending'))
                self.assertEqual(readers[str(record['edition'])],'website:'+url)
                with ZipFile(blobs.path(record['original_blob'])) as archive:
                    manifest=json.loads(archive.read('manifest.json'))
                    self.assertEqual([document['url'] for document in manifest['documents']],[url])
                    submission,=manifest['submittedPages']
                    self.assertEqual(archive.read('sha256/'+submission['sha256']),pages[url].encode())
                repeat=client.post('/web-sources',json={'startUrl':url}).json()['webSource']
                self.assertEqual(repeat['id'],child['id'])
        self.assertCountEqual(requests,[root,known,known,unlinked])

    def test_default_opaque_coalesces_with_explicit_page_without_a_second_fetch(self):
        from rockingest_engine import source_web_capture
        requested='https://publisher.test/download?id=guide'
        payload=single_page_pdf()
        requests=[]

        def publisher(request):
            requests.append(str(request.url))
            return httpx.Response(200,content=payload)

        with (self.web_intake(publisher) as client,
              patch.object(source_web_capture.web_documents,'discover',side_effect=AssertionError('unexpected crawl'))):
            explicit=client.post('/web-sources',json={'startUrl':requested,'crawlConfig':{'scope':'page'}}).json()['webSource']
            opaque=client.post('/web-sources',json={'startUrl':requested}).json()['webSource']
            self.assertNotEqual(explicit['id'],opaque['id'])
            for _ in range(3):
                self.assertTrue(source_imports.once())
            self.assert_numbered_pdf(client,explicit,requested,requested,payload)
            repeat=client.post('/web-sources',json={'startUrl':requested}).json()['webSource']
            self.assertEqual(repeat['id'],explicit['id'])
            with self.connect() as db:
                alias=db.execute("""SELECT j.state,j.outcome FROM source_import_runs j
                    JOIN versions v ON v.id=j.version_id WHERE v.source_id=%s""",(opaque['id'],)).fetchone()
                self.assertEqual((alias['state'],alias['outcome']['canonicalSourceId']),('completed',explicit['id']))
        self.assertEqual(requests,[requested])

    def assert_conflicting_web_observations(self, *, canonical_sealed):
        from rockingest_engine import source_web_capture
        requested='https://publisher.test/download?id=rotating'
        submitted,canonical=single_page_pdf(),single_page_pdf(width=260)
        submitted_sha,canonical_sha=(hashlib.sha256(data).hexdigest() for data in (submitted,canonical))
        requests=[]

        def publisher(request):
            requests.append(str(request.url))
            return httpx.Response(200,content=submitted if len(requests)==1 else canonical)

        with (self.web_intake(publisher,progress=True) as client,
              patch.object(source_web_capture.web_documents,'discover',side_effect=AssertionError('unexpected crawl'))):
            pending=client.post('/web-sources',json={'startUrl':requested}).json()['webSource']
            with (patch.object(source_web_capture,'bind_submission',side_effect=SystemExit),
                  self.assertRaises(SystemExit)):
                source_imports.once()
            page=client.post('/web-sources',json={'startUrl':requested,'crawlConfig':{'scope':'page'}}).json()['webSource']
            with self.connect() as db:
                page_edition=db.execute('''SELECT v.*,s.kind,s.scope,s.url FROM versions v JOIN sources s ON s.id=v.source_id
                                            WHERE s.id=%s''',(page['id'],)).fetchone()
            # Let the competing explicit page record its observation before the original worker resumes.
            if canonical_sealed:
                self.assertEqual(source_web_capture.seal(page_edition)[0],'completed')
            else:
                with (patch.object(source_web_capture,'seal_pdf',side_effect=SystemExit),
                      self.assertRaises(SystemExit)):
                    source_web_capture.seal(page_edition)

            self.assertTrue(source_imports.once())
            report=client.get(f"/sources/{pending['id']}/import-progress").json()
            job,=report['runs']
            self.assertEqual(job['state'],'blocked')
            proof=job['outcome']
            self.assertEqual(proof['reason'],'submitted_source_edition_conflict')
            self.assertEqual(proof['canonicalSourceId'],page['id'])
            self.assertEqual((proof['submittedCapture']['sha256'],proof['existingSha256']),
                             (submitted_sha,canonical_sha))
            self.assertEqual(proof['submittedCapture']['requestedUrl'],requested)
            self.assertNotIn('canonicalSourceId',report)
            repeated=client.post('/web-sources',json={'startUrl':requested}).json()['webSource']
            self.assertEqual(repeated['id'],pending['id'])
            with self.connect() as db:
                rows={str(row['source_id']):row for row in db.execute('''SELECT v.source_id,v.original_blob,s.retired_at
                    FROM versions v JOIN sources s ON s.id=v.source_id''')}
            self.assertIsNone(rows[pending['id']]['retired_at'])
            self.assertIsNone(rows[pending['id']]['original_blob'])
            self.assertEqual(rows[page['id']]['original_blob'],canonical_sha if canonical_sealed else None)
        self.assertEqual(requests,[requested,requested])

    def test_default_opaque_conflict_with_later_sealed_page_keeps_original_handle(self):
        self.assert_conflicting_web_observations(canonical_sealed=True)

    def test_default_opaque_conflict_with_later_unsealed_page_receipt(self):
        self.assert_conflicting_web_observations(canonical_sealed=False)

    def test_explicit_html_page_preserves_the_page_and_its_pending_pdf_choice(self):
        from zipfile import ZipFile
        from rockingest_engine import blobs
        requested='https://publisher.test/routes'
        choice='https://publisher.test/guide.pdf'
        requests=[]
        def publisher(request):
            requests.append(str(request.url))
            return httpx.Response(200,headers={'content-type':'text/html'},
                                  text='<html lang="en"><h1>Routes</h1><a href="/guide.pdf">PDF guide</a></html>')
        with self.web_intake(publisher) as client:
            reply=client.post('/web-sources',json={'startUrl':requested,'crawlConfig':{'scope':'page'}})
            self.assertEqual(reply.json()['webSource']['startUrl'],requested)
            self.assertTrue(source_imports.once())
            with self.connect() as db:
                edition=db.execute('SELECT id,original_blob,media_type FROM versions').fetchone()
                pending,=db.execute('SELECT url,decision FROM discovered_pdfs').fetchall()
            self.assertEqual(edition['media_type'],'application/zip')
            self.assertEqual(pending,{'url':choice,'decision':'pending'})
            with ZipFile(blobs.path(edition['original_blob'])) as archive:
                manifest=json.loads(archive.read('manifest.json'))
                self.assertEqual([document['url'] for document in manifest['documents']],[requested])
            self.assertEqual(client.get(
                f"/sources/{reply.json()['webSource']['id']}/editions/{edition['id']}/original").status_code,404)
            website=client.post('/web-sources',json={'startUrl':requested}).json()['webSource']
            self.assertEqual((website['startUrl'],website['crawlConfig']['scope']),(requested,'website'))
            self.assertNotEqual(website['id'],reply.json()['webSource']['id'])
        self.assertEqual(requests,[requested])

    def test_cold_website_seals_a_publisher_map_after_a_transient_fault_and_schedules_once(self):
        from collections import Counter
        from zipfile import ZipFile
        from rockingest_engine import blobs, source_web_capture, website_map_capture
        from test_website_map_capture import kml, link, EARTH, MAP_ID
        root='https://publisher.test/'
        primary=root+'ravina-do-abrigo'
        english=root+'en/shelter-ravine'
        requested=website_map_capture.download_url(MAP_ID)
        final='https://download.example.test/sector.kml'
        payload=kml()
        requests=Counter()
        def publisher(request):
            url=str(request.url)
            requests[url]+=1
            if url==requested:
                return (httpx.Response(503) if requests[url]==1 else httpx.Response(302,headers={'Location':final}))
            if url==final:
                return httpx.Response(200,headers={'content-type':'application/vnd.google-earth.kml+xml'},content=payload)
            if url==root:
                return httpx.Response(200,headers={'content-type':'text/html'},text=f'<html><a href="{primary}">Ravina do Abrigo</a></html>')
            locale='pt' if url==primary else 'en'
            return httpx.Response(200,headers={'content-type':'text/html'},text=f'''<html lang="{locale}"><head>
                <link rel="alternate" hreflang="x-default" href="{primary}">
                <link rel="alternate" hreflang="en" href="{english}">
                </head><body><h1>Ravina do Abrigo</h1>{link()}{EARTH}
                <table><thead><tr><th>#</th><th>Sub Sector</th><th>Route Name</th><th>Grade</th></tr></thead>
                <tbody><tr><td>1</td><td>Face A</td><td>Traverse</td><td>6a</td></tr></tbody></table>
                </body></html>''')
        with (self.web_intake(publisher) as client,
              patch.object(source_web_capture.web_documents,'discover',return_value={'links':[root],'discoveryRecords':[]})):
            reply=client.post('/web-sources',json={'startUrl':root})
            self.assertEqual(reply.status_code,200)
            source=reply.json()['webSource']
            self.assertTrue(source_imports.once())
            with self.connect() as db:
                self.assertIsNone(db.execute('SELECT original_blob FROM versions').fetchone()['original_blob'])
                job=db.execute("SELECT id,state,outcome FROM source_import_runs").fetchone()
                self.assertEqual(job['state'],'waiting',job['outcome'])
                self.assertEqual(job['outcome']['linkedMapHold']['reason'],'website_http_503')
                self.assertEqual(job['outcome']['linkedMapHold']['sectorPage'],primary)
                db.execute("UPDATE source_import_runs SET due_at=now() WHERE id=%s",(job['id'],))
            self.assertTrue(source_imports.once())
            self.assertTrue(source_imports.once())
            with self.connect() as db:
                version=db.execute('SELECT id,original_blob FROM versions').fetchone()
                [sector]=db.execute("SELECT input FROM source_import_runs WHERE input->>'step' LIKE 'website:%%'").fetchall()
                [unit]=db.execute("SELECT receipt FROM units WHERE kind='deterministic_linked_map'").fetchall()
            self.assertEqual(sector['input']['section'],primary)
            proof=sector['input']['linkedMapCapture']
            raw_sha=hashlib.sha256(payload).hexdigest()
            self.assertEqual((proof['sha256'],proof['capturedSourceVersionId']),(raw_sha,str(version['id'])))
            self.assertEqual((unit['receipt']['downloadUrl'],unit['receipt']['finalUrl']),(requested,final))
            with ZipFile(blobs.path(version['original_blob'])) as archive:
                self.assertEqual(archive.read('sha256/'+raw_sha),payload)
            with ZipFile(blobs.path(sector['input']['linkedMap'])) as archive:
                self.assertEqual(archive.read('sha256/'+raw_sha),payload)
                self.assertEqual(json.loads(archive.read('manifest.json'))['sourceArchiveSha256'],version['original_blob'])
            posted_again=client.post('/web-sources',json={'startUrl':root}).json()['webSource']
            self.assertEqual(posted_again['id'],source['id'])
            with self.connect() as db:
                self.assertEqual(db.execute("SELECT count(*) AS n FROM source_import_runs WHERE input->>'step' LIKE 'website:%%'").fetchone()['n'],1)
        self.assertEqual(requests,Counter({root:1,primary:1,english:1,requested:2,final:1}))

    def test_variant_without_its_own_line_requires_a_current_receiver_absence(self):
        uid=uuid4()
        cid=str(uuid4())
        section='numbered PDF'
        entry={'place':'Rock A','number':'4','name':'Variant','climbId':cid,'appearances':[],'namedVariant':True}
        with self.connect() as db:
            db.execute('''CREATE TABLE climb_outbox(version_id uuid,climb_id text,payload_sha256 text,revision int,state text,receipt jsonb);
                CREATE TABLE climb_requirements(version_id uuid,resource_key text,input jsonb,receipt jsonb,kind text,state text,updated_at timestamptz);
                CREATE TABLE climb_reconciliation(source_id uuid,publication_observation jsonb)''')
            db.execute('INSERT INTO units(id,version_id,kind,input_key,input) VALUES (%s,%s,%s,%s,%s)',(uid,self.version,'source_entry_inventory','key',
                       Jsonb({'section':section,'entries':[entry],'unresolved':[]})))
            db.execute('INSERT INTO source_import_sections(version_id,section,inventory_id) VALUES(%s,%s,%s)',(self.version,section,uid))
            db.execute('INSERT INTO climb_outbox VALUES(%s,%s,%s,1,%s,%s)',(self.version,cid,'payload','delivered',Jsonb({'payloadSha256':'payload'})))
            def progress():
                return source_appearances.report(db,self.source)['allViewsChecked']
            self.assertEqual(progress(),0)
            observation={'sourceVersion':str(self.version),'verifiedOmissions':{cid:{'element':'line','reason':'source has no separate line'}}}
            db.execute('INSERT INTO climb_reconciliation VALUES(%s,%s)',(self.source,Jsonb(observation)))
            self.assertEqual(progress(),1)
            db.execute('UPDATE climb_reconciliation SET publication_observation=%s',(Jsonb({**observation,'sourceVersion':str(uuid4())}),))
            self.assertEqual(progress(),0)

    def test_qualifying_one_section_leaves_other_readers_pending(self):
        chosen='https://publisher.test/walls/first'
        other='https://publisher.test/walls/second'
        with patch.object(source_imports,'reader_revision',return_value='build'),self.connect() as db:
            source_imports.submit_current(db,self.source)
            held=source_imports.submit(db,self.version,'website:'+other,section=other)
            source_imports.submit(db,self.version,'website:'+chosen,section=chosen)
            source_imports.submit(db,self.version,'publication:'+chosen,section=chosen)
        seen=[]
        def finish(job):
            seen.append(job['input']['step'])
            return 'completed',{}
        with patch.dict(os.environ,ROCKINGEST_QUALIFICATION_SECTION=chosen):
            while source_imports.once(finish):
                pass
        self.assertEqual(seen[0],'discover')
        self.assertEqual(set(seen),{'discover','website:'+chosen,'publication:'+chosen})
        with self.connect() as db:
            row=db.execute('SELECT state,attempts FROM source_import_runs WHERE id=%s',(held,)).fetchone()
            self.assertEqual((row['state'],row['attempts']),('ready',0))
        self.assertTrue(source_imports.once(finish))
        self.assertEqual(seen[-1],'website:'+other)

    def test_numbered_pdf_upload_resumes_one_lost_ack_without_revising_the_prefix(self):
        from test_climb_pdf_resume import uploaded_restart_case
        uploaded_restart_case(self)

    @unittest.skipUnless(which('tesseract'),'local Tesseract required')
    def test_numbered_pdf_map_ocr_recovers_after_an_ambiguous_owner_ack(self):
        from test_climb_pdf_resume import uploaded_restart_case
        uploaded_restart_case(self,fault='map_ocr_timeout')

    @unittest.skipUnless(which('tesseract'),'local Tesseract required')
    def test_numbered_pdf_map_ocr_exhaustion_keeps_the_same_edition_and_receipts(self):
        from test_climb_pdf_resume import uploaded_restart_case
        uploaded_restart_case(self,fault='exhausted_map_ocr_timeout')

    @unittest.skipUnless(which('node'),'local Node assembler fixture required')
    def test_numbered_pdf_assembler_timeout_retries_after_receipt_lookup_is_certain(self):
        from test_climb_pdf_resume import uploaded_restart_case
        uploaded_restart_case(self,fault='assembler_timeout')

    @unittest.skipUnless(which('node'),'local Node assembler fixture required')
    def test_numbered_pdf_assembler_timeout_exhausts_with_a_durable_hold(self):
        from test_climb_pdf_resume import uploaded_restart_case
        uploaded_restart_case(self,fault='exhausted_timeout')

    def test_numbered_pdf_reader_update_preserves_the_previous_terminal_timeout(self):
        from test_climb_pdf_resume import uploaded_restart_case
        uploaded_restart_case(self,fault='legacy_terminal')

    def test_interruption_resumes_the_same_job_and_transient_failures_are_bounded(self):
        with patch.object(source_imports,'reader_revision',return_value='build'),self.connect() as db:
            job_id=source_imports.submit_current(db,self.source)
        with self.connect() as other_worker:
            other_worker.execute('SELECT pg_advisory_xact_lock(hashtext(%s))',(source_imports.WORKER_LOCK,))
            self.assertFalse(source_imports.once())
        def interrupted(job):
            raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            source_imports.once(interrupted)
        def disconnected(job):
            self.assertEqual(str(job['id']),str(job_id))
            raise httpx.ConnectError('receiver offline')
        for attempt in range(2,source_imports.MAX_ATTEMPTS+1):
            with self.assertLogs(source_imports.__name__):
                self.assertTrue(source_imports.once(disconnected))
            with self.connect() as db:
                row=db.execute('SELECT state,attempts,outcome,due_at>now() AS delayed FROM source_import_runs').fetchone()
                self.assertEqual(row['attempts'],attempt)
                self.assertEqual(row['outcome']['retryOn'],'service_recovery')
                if attempt<source_imports.MAX_ATTEMPTS:
                    self.assertTrue(row['delayed'])
                    self.assertFalse(source_imports.once(disconnected))
                    db.execute('UPDATE source_import_runs SET due_at=now()')
                else:
                    self.assertTrue(row['outcome']['retryBudgetExhausted'])
        self.assertFalse(source_imports.once(disconnected))

    def test_first_failure_survives_later_failures_in_import_progress(self):
        from rockingest_engine import blobs

        with patch.object(source_imports,'reader_revision',return_value='build'),self.connect() as db:
            job_id=source_imports.submit(db,self.version,'numbered_pdf')
            db.execute('''CREATE TABLE climb_outbox(version_id uuid,climb_id text,payload_sha256 text,revision int,state text,receipt jsonb);
                CREATE TABLE climb_reconciliation(source_id uuid PRIMARY KEY,publication_observation jsonb);
                CREATE TABLE climb_requirements(version_id uuid,kind text,state text,input jsonb,receipt jsonb,
                                                 resource_key text,updated_at timestamptz);''')
        with TemporaryDirectory() as evidence,patch.dict(os.environ,ENGINE_EVIDENCE_DIR=evidence):
            reports=[b'{"phase":"deliver sealed climbs and reconcile receipts"}',b'{"phase":"receiver baseline"}']
            first_sha,last_sha=[blobs.put(report) for report in reports]
            early={'reason':{'phase':'deliver sealed climbs and reconcile receipts','type':'RuntimeError',
                             'reason':'climb_identity_unavailable','detail':'http_500','responseBody':'private source data'},
                   'retryOn':'service_recovery','disconnectedPeer':'ROCKDB_APPROVED_DELIVERY_ORIGIN',
                   'artifacts':{'run.json':first_sha,'source-reading.json':'a'*64}}
            late={'reason':{'phase':'receiver baseline','type':'OwnerUnavailable',
                            'reason':'owner_snapshot_unavailable','detail':'http_503'},
                  'retryOn':'service_recovery','disconnectedPeer':'ROCKDB_APPROVED_DELIVERY_ORIGIN',
                  'artifacts':{'run.json':last_sha}}
            for attempt in range(1,source_imports.MAX_ATTEMPTS+1):
                current=early if attempt==1 else late
                self.assertTrue(source_imports.once(lambda job:('waiting',current)))
                if attempt<source_imports.MAX_ATTEMPTS:
                    self.assertFalse(source_imports.once(lambda job:self.fail('retry ran before its backoff')))
                    with self.connect() as db:
                        db.execute('UPDATE source_import_runs SET due_at=now() WHERE id=%s',(job_id,))
            with self.connect() as db:
                status,=source_appearances.report(db,self.source,self.version,limit=0)['runs']
            outcome=status['outcome']
            self.assertEqual((status['state'],status['attempts']),('blocked',source_imports.MAX_ATTEMPTS))
            self.assertTrue(outcome['retryBudgetExhausted'])
            self.assertEqual(outcome['reason'],late['reason'])
            self.assertEqual(outcome['artifacts'],{'run.json':last_sha})
            self.assertIsInstance(outcome.get('firstFailure'),dict)
            first,last=outcome['firstFailure'],outcome['latestFailure']
            first_observed_at=datetime.fromisoformat(first.pop('observedAt'))
            last_observed_at=datetime.fromisoformat(last.pop('observedAt'))
            self.assertLessEqual(first_observed_at,last_observed_at)
            self.assertEqual(first,{'attempt':1,'phase':'deliver sealed climbs and reconcile receipts',
                'type':'RuntimeError','reason':'climb_identity_unavailable','detail':'http_500','runArtifactSha256':first_sha,
                'disconnectedPeer':'ROCKDB_APPROVED_DELIVERY_ORIGIN'})
            self.assertEqual(last,{'attempt':source_imports.MAX_ATTEMPTS,'phase':'receiver baseline',
                'type':'OwnerUnavailable','reason':'owner_snapshot_unavailable','detail':'http_503','runArtifactSha256':last_sha,
                'disconnectedPeer':'ROCKDB_APPROVED_DELIVERY_ORIGIN'})
            self.assertEqual(blobs.read(first['runArtifactSha256']),reports[0])

    def test_publication_and_progressing_waits_are_not_failures(self):
        with patch.object(source_imports,'reader_revision',return_value='build'),self.connect() as db:
            job_id=source_imports.submit(db,self.version,'pdf_publication')
        polling={'reason':'receiver_publication_pending','retryOn':'publication_change','advanced':False,
                 'etag':'W/"123"','deadlineUnix':1000}
        for _ in range(source_imports.MAX_ATTEMPTS+1):
            self.assertTrue(source_imports.once(lambda job:('waiting',polling)))
            with self.connect() as db:
                row=db.execute('SELECT state,outcome FROM source_import_runs WHERE id=%s',(job_id,)).fetchone()
                self.assertEqual(row,{'state':'waiting','outcome':polling})
                db.execute('UPDATE source_import_runs SET due_at=now() WHERE id=%s',(job_id,))
        advancing={'reason':'archive_copy_advancing','retryOn':'service_recovery','advanced':True}
        self.assertTrue(source_imports.once(lambda job:('waiting',advancing)))
        with self.connect() as db:
            row=db.execute('SELECT state,attempts,outcome FROM source_import_runs WHERE id=%s',(job_id,)).fetchone()
            self.assertEqual(row,{'state':'waiting','attempts':0,'outcome':advancing})
            db.execute('UPDATE source_import_runs SET due_at=now() WHERE id=%s',(job_id,))
        comparison={'reason':'publication_comparison_required','retryOn':'publication_comparison'}
        self.assertTrue(source_imports.once(lambda job:('blocked',comparison)))
        with self.connect() as db:
            row=db.execute('SELECT state,outcome FROM source_import_runs WHERE id=%s',(job_id,)).fetchone()
        self.assertEqual(row,{'state':'blocked','outcome':comparison})

    def test_recovered_import_clears_failure_and_reopened_basis_starts_clean(self):
        with self.connect() as db:
            recovered=source_imports.submit(db,self.version,'numbered_pdf')
        outage={'reason':'owner_snapshot_unavailable','retryOn':'service_recovery',
                'disconnectedPeer':'ROCKDB_APPROVED_DELIVERY_ORIGIN'}
        self.assertTrue(source_imports.once(lambda job:('blocked',outage)))
        with self.connect() as db:
            db.execute('UPDATE source_import_runs SET due_at=now() WHERE id=%s',(recovered,))
        with patch.object(source_imports,'transport_restored',return_value=True):
            self.assertTrue(source_imports.once(lambda job:self.fail('transport probe invoked the reader')))
        self.assertTrue(source_imports.once(lambda job:('waiting',{'reason':'archive_copy_advancing','advanced':True})))
        with self.connect() as db:
            db.execute('UPDATE source_import_runs SET due_at=now() WHERE id=%s',(recovered,))

        def finish(job):
            self.assertEqual(job['outcome']['reason'],'archive_copy_advancing')
            self.assertEqual(job['outcome']['firstFailure']['reason'],'owner_snapshot_unavailable')
            self.assertEqual(job['outcome']['firstFailure'],job['outcome']['latestFailure'])
            return 'completed',{'readerStatus':'delivered','artifacts':{'run.json':'b'*64}}

        self.assertTrue(source_imports.once(finish))
        with self.connect() as db:
            row=db.execute('SELECT state,outcome FROM source_import_runs WHERE id=%s',(recovered,)).fetchone()
            self.assertEqual(row,{'state':'completed','outcome':{'readerStatus':'delivered','artifacts':{'run.json':'b'*64}}})
            first_basis=source_imports.submit(db,self.version,'website:sector',gallery='original')
        self.assertTrue(source_imports.once(lambda job:('blocked',{'reason':'missing_first_input'})))
        with patch.object(source_imports,'reader_revision',return_value='new'),self.connect() as db:
            self.assertEqual(source_imports.submit(db,self.version,'website:sector',gallery='original'),first_basis)
            other_basis=source_imports.submit(db,self.version,'website:sector',gallery='new-companion')
            self.assertNotEqual(first_basis,other_basis)
            self.assertIsNone(db.execute('SELECT outcome FROM source_import_runs WHERE id=%s',(other_basis,)).fetchone()['outcome'])
        with self.connect() as db:
            self.assertEqual(source_imports.submit(db,self.version,'website:sector',gallery='original'),first_basis)
        self.assertTrue(source_imports.once(lambda job:('blocked',{'reason':'new_failure_episode'})))
        with self.connect() as db:
            row=db.execute('SELECT outcome FROM source_import_runs WHERE id=%s',(first_basis,)).fetchone()
        self.assertEqual(row['outcome']['firstFailure']['reason'],'new_failure_episode')
        self.assertEqual(row['outcome']['firstFailure'],row['outcome']['latestFailure'])

    def test_worker_exits_preserve_first_failure(self):
        with patch.object(source_imports,'reader_revision',return_value='build'),self.connect() as db:
            job_id=source_imports.submit(db,self.version,'numbered_pdf')
        def interrupted(job):
            raise KeyboardInterrupt
        for _ in range(source_imports.MAX_ATTEMPTS):
            with self.assertRaises(KeyboardInterrupt):
                source_imports.once(interrupted)
        self.assertTrue(source_imports.once(lambda job:self.fail('worker retried beyond its exit budget')))
        with self.connect() as db:
            row=db.execute('SELECT state,attempts,due_at,outcome FROM source_import_runs WHERE id=%s',(job_id,)).fetchone()
        self.assertEqual((row['state'],row['attempts'],row['due_at']),('blocked',source_imports.MAX_ATTEMPTS,None))
        self.assertEqual(row['outcome']['reason'],'worker_exited_repeatedly')
        self.assertTrue(row['outcome']['retryBudgetExhausted'])
        first,last=row['outcome']['firstFailure'],row['outcome']['latestFailure']
        self.assertEqual((first['attempt'],first['reason']),(1,'worker_exited'))
        self.assertEqual((last['attempt'],last['reason']),(source_imports.MAX_ATTEMPTS,'worker_exited_repeatedly'))
        self.assertNotIn('runArtifactSha256',first)
        self.assertFalse(source_imports.once(interrupted))

    def test_one_large_website_does_not_run_every_sector_ahead_of_another_source(self):
        source,edition=uuid4(),uuid4()
        observed=[]
        def finish(job):
            observed.append(job['version_id'])
            return 'completed',{}
        with patch.object(source_imports,'reader_revision',return_value='build'),self.connect() as db:
            source_imports.submit(db,self.version,'sector1')
            source_imports.submit(db,self.version,'sector2')
        self.assertTrue(source_imports.once(finish))
        with patch.object(source_imports,'reader_revision',return_value='build'),self.connect() as db:
            db.execute('INSERT INTO sources VALUES(%s,NULL)',(source,))
            db.execute("INSERT INTO versions VALUES(%s,%s,'pdf',true)",(edition,source))
            source_imports.submit(db,edition,'numbered_pdf')
        self.assertTrue(source_imports.once(finish))
        self.assertTrue(source_imports.once(finish))
        self.assertEqual(observed,[self.version,edition,self.version])

    def test_parked_transport_runs_only_a_probe_until_the_connection_returns(self):
        with patch.object(source_imports,'reader_revision',return_value='build'),self.connect() as db:
            job_id=source_imports.submit_current(db,self.source)
            db.execute("""UPDATE source_import_runs SET state='blocked',due_at=now(),attempts=4,
                outcome='{"reason":"connection refused","disconnectedPeer":"ROCKDB_APPROVED_DELIVERY_ORIGIN"}'
                WHERE id=%s""",(job_id,))
        def unexpected(job):
            self.fail('Parked source was reread during a transport probe')
        with patch.object(source_imports,'transport_restored',return_value=False) as probe:
            self.assertTrue(source_imports.once(unexpected))
            self.assertFalse(source_imports.once(unexpected))
            probe.assert_called_once_with('ROCKDB_APPROVED_DELIVERY_ORIGIN',self.source)
        with self.connect() as db:
            db.execute('UPDATE source_import_runs SET due_at=now() WHERE id=%s',(job_id,))
        with patch.object(source_imports,'transport_restored',return_value=True):
            self.assertTrue(source_imports.once(unexpected))
        self.assertTrue(source_imports.once(lambda job:('completed',{})))
        self.assertFalse(source_imports.once(unexpected))

    def test_gateway_internal_error_checks_the_owner_before_resuming_the_reader(self):
        error=RuntimeError('climb_identity_unavailable')
        error.detail='http_500'
        state,outcome=source_imports.failure(error)
        self.assertEqual((state,outcome['disconnectedPeer']),('waiting','ROCKDB_APPROVED_DELIVERY_ORIGIN'))
        calls=[]
        def responder(request):
            calls.append((request.method,request.url.path))
            return httpx.Response(500 if len(calls)==1 else 200)
        real_client=httpx.Client
        with patch.dict(os.environ,ROCKDB_APPROVED_DELIVERY_ORIGIN='https://owner.test'), \
                patch('rockingest_engine.delivery.token',return_value='test-token'), \
                patch.object(source_imports.httpx,'Client',side_effect=lambda **kw:real_client(transport=httpx.MockTransport(responder),**kw)):
            self.assertFalse(source_imports.transport_restored(outcome['disconnectedPeer'],self.source))
            self.assertTrue(source_imports.transport_restored(outcome['disconnectedPeer'],self.source))
        self.assertEqual(calls,[('GET','/v1/climbing/sources/'+str(self.source)+'/assembly-snapshot')]*2)
