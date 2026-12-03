from datetime import datetime
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

import httpx
import psycopg
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from rockingest_engine import source_imports
from rockingest_engine import source_appearances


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
                     patch.object(source_imports,'connect',self.connect)):
            stub.start()
            self.addCleanup(stub.stop)
        self.source,self.version=uuid4(),uuid4()
        with self.connect() as db:
            db.execute('''CREATE TABLE sources(id uuid PRIMARY KEY, retired_at timestamptz);
                CREATE TABLE versions(id uuid PRIMARY KEY,source_id uuid,sha256 text,current boolean,media_type text default 'application/pdf');
                CREATE TABLE units(id uuid PRIMARY KEY,version_id uuid,kind text,input_key text,input jsonb);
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

    def test_same_pixels_stay_blocked_and_a_released_reader_wakes_them_once(self):
        with patch.object(source_imports,'reader_revision',return_value='old'),self.connect() as db:
            old=source_imports.submit_current(db,self.source)
        self.assertTrue(source_imports.once(lambda job:('blocked',{'reason':'ambiguous_junction'})))
        with patch.object(source_imports,'reader_revision',return_value='old'),self.connect() as db:
            self.assertEqual(source_imports.submit_current(db,self.source),old)
            source_imports.admit_reader_update(db)
        self.assertFalse(source_imports.once(lambda job:self.fail('unchanged reading ran again')))
        with patch.object(source_imports,'reader_revision',return_value='new'),self.connect() as db:
            source_imports.admit_reader_update(db)
            source_imports.admit_reader_update(db)
        self.assertTrue(source_imports.once(lambda job:('completed',{'reader':job['input']['reader']})))
        self.assertFalse(source_imports.once())
        with self.connect() as db:
            rows=db.execute("SELECT state,attempts FROM source_import_runs ORDER BY state").fetchall()
            self.assertEqual([(r['state'],r['attempts']) for r in rows],[('completed',1),('superseded',1)])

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
            self.assertEqual(db.execute("SELECT version_id FROM source_import_runs WHERE state='ready'").fetchall(),
                             [{'version_id':self.version}])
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
            html='<html lang="en"><body><h1>Sector</h1><a href="/wall">Wall</a><p>Printed source</p><img src="/wall.jpg" alt="Wall"></body></html>'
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

    def test_variant_without_its_own_line_requires_a_current_receiver_absence(self):
        uid=uuid4()
        cid=str(uuid4())
        section='numbered PDF'
        entry={'place':'Rock A','number':'4','name':'Variant','climbId':cid,'appearances':[],'namedVariant':True}
        with self.connect() as db:
            db.execute('''CREATE TABLE climb_outbox(version_id uuid,climb_id text,payload_sha256 text,revision int,state text,receipt jsonb);
                CREATE TABLE climb_requirements(version_id uuid,resource_key text,input jsonb,receipt jsonb,kind text,state text,updated_at timestamptz);
                CREATE TABLE climb_reconciliation(source_id uuid,publication_observation jsonb)''')
            db.execute('INSERT INTO units VALUES (%s,%s,%s,%s,%s)',(uid,self.version,'source_entry_inventory','key',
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
        with patch.object(source_imports,'reader_revision',return_value='old'),self.connect() as db:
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
        with patch.object(source_imports,'reader_revision',return_value='old'),self.connect() as db:
            row=db.execute('SELECT state,outcome FROM source_import_runs WHERE id=%s',(recovered,)).fetchone()
            self.assertEqual(row,{'state':'completed','outcome':{'readerStatus':'delivered','artifacts':{'run.json':'b'*64}}})
            first_basis=source_imports.submit(db,self.version,'website:sector')
        self.assertTrue(source_imports.once(lambda job:('blocked',{'reason':'missing_first_input'})))
        with patch.object(source_imports,'reader_revision',return_value='new'),self.connect() as db:
            other_basis=source_imports.submit(db,self.version,'website:sector')
            self.assertNotEqual(first_basis,other_basis)
            self.assertIsNone(db.execute('SELECT outcome FROM source_import_runs WHERE id=%s',(other_basis,)).fetchone()['outcome'])
        with patch.object(source_imports,'reader_revision',return_value='old'),self.connect() as db:
            self.assertEqual(source_imports.submit(db,self.version,'website:sector'),first_basis)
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
