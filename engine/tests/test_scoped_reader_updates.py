"""Ordinary import admission under a separately pinned sector approval."""
from contextlib import contextmanager, closing
from copy import deepcopy
from hashlib import sha256
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
import unittest
from unittest.mock import patch
from uuid import uuid4

import psycopg
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from rockingest_engine import scoped_reader_updates as scoped, source_imports
from rockingest_engine.db import canonical, digest


OLD='a'*64
NEW='b'*64
PDF='c'*64
ORIGINAL='d'*64
BASE_COMMIT='e'*40
CANDIDATE_COMMIT='f'*40
SECTOR='https://publisher.test/wall/first'
OTHER='https://publisher.test/wall/second'


def trusted_file(scope,*,start=None,end=None):
    gate_scope=scope['scope']
    identity={k:scope[k] for k in ('sourceId','editionId','originalSha256','section','format')}
    trust={'contract':scoped.GATE,'checkerId':'independent-checker','runnerId':'recording-peer',
           'sectors':[{'id':gate_scope,**identity}]}
    encoded=canonical(trust).decode()
    accounting={'scopes':[gate_scope],'accounting':{'sections':[{'section':scope['section']}]}}
    gate={'contract':scoped.GATE,'decision':'passed','checkerId':trust['checkerId'],'runnerId':trust['runnerId'],
          'baseline':BASE_COMMIT,'candidate':CANDIDATE_COMMIT,'failures':[],'missingEvidence':[],
          'trustSha256':sha256(encoded.encode()).hexdigest(),
          'sourceAccounting':[{**{k:identity[k] for k in ('sourceId','editionId')},
                               'baseline':[accounting],'candidate':[accounting]}],
          'git':{'baselineTree':'1'*40,'candidateTree':'2'*40,
                 'files':[{'path':'scripts/qualification/website_printed_grades.py'}]},
          'targets':scope['targets']}
    now=int(time())
    return {'contract':scoped.CONTRACT,'gate':gate,'gateSha256':digest(gate),'gateTrustJson':encoded,
            'checkerId':trust['checkerId'],'runnerId':trust['runnerId'],'scopes':[scope],
            'notBefore':start if start is not None else now-30,'expiresAt':end if end is not None else now+600}


def observed_scope(db,source,version,original,section,job,old=OLD,new=NEW,format_name='website'):
    inventory_id=uuid4()
    inventory={'section':section,'entries':[{'place':'Spur','number':'4','name':'Moon',
                 'assemblyErrors':['physical_rock_unresolved'],'appearances':[]}],'unresolved':[]}
    db.execute("""INSERT INTO units(id,version_id,kind,input) VALUES(%s,%s,'source_entry_inventory',%s)""",
               (inventory_id,version,Jsonb(inventory)))
    db.execute('INSERT INTO source_import_sections(version_id,section,inventory_id) VALUES(%s,%s,%s)',
               (version,section,inventory_id))
    basis=db.execute('SELECT basis FROM source_import_runs WHERE id=%s',(job,)).fetchone()['basis']
    seek={'scope':'candidate-sector','row':['Spur','4',None],'view':None,'holdCode':'physical_rock_unresolved',
          'beforeSha256':'3'*64,'afterSha256':'4'*64}
    return {'scope':'candidate-sector','sourceId':str(source),'editionId':str(version),'section':section,
            'format':format_name,'originalSha256':original,'baselineJobId':str(job),'baselineBasis':basis,
            'baselineReader':old,'candidateReader':new,'inventoryId':str(inventory_id),
            'inventorySha256':digest(inventory),'targets':[seek]}


@contextmanager
def install(scratch,bundle,*,pin=None,freeze='0',installed=CANDIDATE_COMMIT):
    file=Path(scratch)/'approval.json'
    raw=canonical(bundle)
    file.write_bytes(raw)
    with patch.dict(os.environ,{scoped.APPROVAL_FILE:str(file),scoped.APPROVAL_SHA:pin or sha256(raw).hexdigest(),
                              scoped.FROZEN:freeze,'ROCKINGEST_ENGINE_REVISION':installed}):
        yield


@unittest.skipUnless(os.environ.get('ROCKINGEST_RECOVERY_TEST_DB_FILE'),'requires a private PostgreSQL server')
class ScopedAdmissionTests(unittest.TestCase):
    def setUp(self):
        self.scratch=self.enterContext(TemporaryDirectory(prefix='scope-approval-'))
        url=Path(os.environ['ROCKINGEST_RECOVERY_TEST_DB_FILE']).read_text().strip()
        schema='test_scope_'+uuid4().hex
        admin=self.enterContext(closing(psycopg.connect(url,autocommit=True)))
        admin.execute('CREATE SCHEMA '+schema)
        self.addCleanup(admin.execute,'DROP SCHEMA '+schema+' CASCADE')
        connection=make_conninfo(url,options='-c search_path='+schema+' -c rockingest.qualification=foreground')
        self.connect=lambda:psycopg.connect(connection,row_factory=dict_row)
        self.baseline={'application/pdf':PDF,'application/zip':OLD}
        self.enterContext(patch.dict(os.environ,ROCKINGEST_DETERMINISTIC_IMPORTS='qualification'))
        for key in (scoped.APPROVAL_FILE,scoped.APPROVAL_SHA,scoped.FROZEN):
            os.environ.pop(key,None)
        self.enterContext(patch.object(source_imports,'connect',self.connect))
        self.enterContext(patch.object(source_imports,'WORKER_LOCK',schema))
        self.enterContext(patch.object(source_imports,'database_url',return_value=connection))
        self.enterContext(patch.object(source_imports,'reader_revision',side_effect=lambda media:self.baseline[media]))
        self.source,self.version,self.pdf_source,self.pdf_version,self.second_source,self.second_version=[uuid4() for _ in range(6)]
        with self.connect() as db:
            db.execute('''CREATE TABLE sources(id uuid PRIMARY KEY, retired_at timestamptz);
                CREATE TABLE versions(id uuid PRIMARY KEY,source_id uuid,sha256 text,current boolean,
                                      media_type text,original_blob text);
                CREATE TABLE units(id uuid PRIMARY KEY,version_id uuid,kind text,input_key text,input jsonb);
                CREATE TABLE settings(id integer PRIMARY KEY,paused boolean);
                CREATE TABLE engine_schema(version integer PRIMARY KEY);''')
            db.execute(Path(source_imports.__file__).with_name('migration_076.sql').read_text())
            db.execute('INSERT INTO settings VALUES(1,false)')
            for source,version,media,sha in ((self.source,self.version,'application/zip',ORIGINAL),
                    (self.second_source,self.second_version,'application/zip','0'*64),
                    (self.pdf_source,self.pdf_version,'application/pdf','9'*64)):
                db.execute('INSERT INTO sources VALUES(%s,NULL)',(source,))
                db.execute('INSERT INTO versions VALUES(%s,%s,%s,true,%s,%s)',(version,source,sha,media,sha))
            self.discovery=source_imports.submit_current(db,self.source)
            self.unrelated=source_imports.submit_current(db,self.second_source)
            self.pdf=source_imports.submit_current(db,self.pdf_source)
            self.prior=source_imports.submit(db,self.version,'website:'+SECTOR,section=SECTOR,
                                             overviews='archived-overview',linkedMap='archived-map')
            self.sibling=source_imports.submit(db,self.version,'website:'+OTHER,section=OTHER)
            db.execute("UPDATE source_import_runs SET state='completed',attempts=1,due_at=NULL WHERE id IN (%s,%s,%s)",
                       (self.discovery,self.prior,self.sibling))
            self.scope=observed_scope(db,self.source,self.version,ORIGINAL,SECTOR,self.prior)

    def jobs(self):
        with self.connect() as db:
            return db.execute('SELECT * FROM source_import_runs ORDER BY id').fetchall()

    def test_release_and_identical_intake_retain_prior_jobs_and_inflight_recovery(self):
        before=self.jobs()
        self.baseline['application/zip']=NEW
        with self.connect() as db:
            self.assertEqual(source_imports.admit_reader_update(db),[])
            self.assertEqual(source_imports.submit_current(db,self.source),self.discovery)
            self.assertEqual(source_imports.submit_current(db,self.second_source),self.unrelated)
            self.assertEqual(source_imports.submit(db,self.version,'website:'+OTHER,section=OTHER),self.sibling)
            [blocked]=source_imports.reader_compatibility(db,self.second_version)
            self.assertEqual((blocked['id'],blocked['reason']),(self.unrelated,'compatible_reader_not_installed'))
        self.assertEqual(self.jobs(),before)
        self.assertTrue(source_imports.once(lambda row:('completed',{'job':str(row['id'])})))
        self.assertFalse(source_imports.once(lambda row:self.fail('A newer website reader reached old work')))
        self.baseline['application/zip']=OLD
        self.assertTrue(source_imports.once(lambda row:('completed',{'job':str(row['id'])})))
        self.assertFalse(source_imports.once(lambda row:self.fail('A repeated upload ran existing work')))

    def test_only_approved_sector_admitted_once_and_retries_with_same_reader(self):
        self.baseline['application/zip']=NEW
        untouched={r['id']:r for r in self.jobs() if str(r['id'])!=self.prior}
        with install(self.scratch,trusted_file(self.scope)),self.connect() as db:
            [result]=source_imports.admit_reader_update(db)
            self.assertEqual(source_imports.admit_reader_update(db),[result])
            self.assertEqual(source_imports.submit_current(db,self.source),self.discovery)
        candidate=result['jobId']
        jobs=self.jobs()
        self.assertEqual({r['id']:r for r in jobs if r['id'] in untouched},untouched)
        [new]=[r for r in jobs if str(r['id'])==candidate]
        self.assertEqual((new['input']['step'],new['input']['linkedMap'],new['input']['overviews']),
                         ('website:'+SECTOR,'archived-map','archived-overview'))
        self.assertEqual(new['input']['readerApproval']['inventoryId'],self.scope['inventoryId'])
        self.assertEqual(next(r for r in jobs if str(r['id'])==self.prior)['state'],'superseded')
        with install(self.scratch,trusted_file(self.scope),freeze='1'),self.connect() as db:
            holds=source_imports.reader_compatibility(db,self.version)
            self.assertIn('reader_approval_no_longer_current',{item['reason'] for item in holds})
        # The unchanged PDF is runnable without granting any new release scope.
        self.assertTrue(source_imports.once(lambda row:('completed',{})))
        self.assertFalse(source_imports.once(lambda row:self.fail('Unarmed scoped job began')))

    def test_approval_scope_binding_drift_and_freeze_are_refused(self):
        self.baseline['application/zip']=NEW
        valid=trusted_file(self.scope)
        before=self.jobs()
        mutated=deepcopy(valid)
        mutated['scopes'][0]['section']=OTHER
        refused=deepcopy(valid)
        refused['gate']['decision']='inconclusive'
        refused['gateSha256']=digest(refused['gate'])
        missing=deepcopy(valid)
        missing['gateTrustJson']='{}'
        for permit,options in ((valid,{'pin':'9'*64}),(valid,{'freeze':'1'}),(valid,{'installed':'0'*40}),
                (mutated,{}),(refused,{}),(missing,{}),(trusted_file(self.scope,start=int(time())-30,end=int(time())-1),{})):
            with self.subTest(options=options),install(self.scratch,permit,**options),self.connect() as db:
                self.assertEqual(source_imports.admit_reader_update(db),[])
        self.assertEqual(self.jobs(),before)
        with install(self.scratch,valid),self.connect() as db:
            db.execute('UPDATE versions SET current=false WHERE id=%s',(self.version,))
            [result]=source_imports.admit_reader_update(db)
            self.assertEqual(result['reason'],'reader_approval_current_edition_differs')
        self.assertEqual(self.jobs(),before)

    def test_scoped_start_requires_current_inventory_but_begun_same_reader_survives_freeze(self):
        self.baseline['application/zip']=NEW
        valid=trusted_file(self.scope)
        with install(self.scratch,valid),self.connect() as db:
            db.execute("UPDATE source_import_runs SET state='completed',due_at=NULL WHERE id=%s",(self.pdf,))
            [result]=source_imports.admit_reader_update(db)
        candidate=result['jobId']
        original=self.scope['inventoryId']
        replacement=uuid4()
        with install(self.scratch,valid),self.connect() as db:
            db.execute("INSERT INTO units(id,version_id,kind,input) VALUES(%s,%s,'source_entry_inventory','{}')",
                       (replacement,self.version))
            db.execute("UPDATE source_import_sections SET inventory_id=%s WHERE version_id=%s",(replacement,self.version))
        with install(self.scratch,valid):
            self.assertFalse(source_imports.once(lambda row:self.fail('Stale inventory triggered a scoped run')))
        with self.connect() as db:
            db.execute("UPDATE source_import_sections SET inventory_id=%s WHERE version_id=%s",(original,self.version))
        def terminate(row):
            self.assertEqual(str(row['id']),candidate)
            raise SystemExit(137)
        with install(self.scratch,valid),self.assertRaises(SystemExit):
            source_imports.once(terminate)
        def finish(row):
            self.assertEqual((str(row['id']),row['attempts']),(candidate,1))
            return 'completed',{'unchanged':True}
        with install(self.scratch,valid,freeze='1'):
            self.assertTrue(source_imports.once(finish))
        [finished]=[r for r in self.jobs() if str(r['id'])==candidate]
        self.assertEqual((finished['state'],finished['attempts'],finished['outcome']),('completed',2,{'unchanged':True}))

    def test_new_independent_window_reuses_an_unstarted_approved_job(self):
        self.baseline['application/zip']=NEW
        permit=trusted_file(self.scope)
        with install(self.scratch,permit),self.connect() as db:
            [before]=source_imports.admit_reader_update(db)
            previous_pin=os.environ[scoped.APPROVAL_SHA]
        extended={**permit,'expiresAt':permit['expiresAt']+60}
        with install(self.scratch,extended),self.connect() as db:
            self.assertEqual(source_imports.admit_reader_update(db),[before])
            self.assertEqual(source_imports.admit_reader_update(db),[before])
        [renewed]=[r for r in self.jobs() if r['input'].get('readerApproval')]
        self.assertEqual((str(renewed['id']),renewed['attempts']),(before['jobId'],0))
        self.assertEqual(renewed['input']['readerApproval']['previousApprovalSha256'],previous_pin)

    def test_new_companion_cannot_supersede_or_bypass_a_running_reader(self):
        with self.connect() as db:
            db.execute("UPDATE source_import_runs SET state='completed',due_at=NULL WHERE id=%s",(self.pdf,))
            db.execute("UPDATE source_import_runs SET state='running',attempts=1,due_at=NULL WHERE id=%s",(self.prior,))
        self.baseline['application/zip']=NEW
        with self.connect() as db:
            next_job=source_imports.submit(db,self.version,'website:'+SECTOR,section=SECTOR,
                                           overviews='archived-overview',linkedMap='newly-attached-map')
        self.assertFalse(source_imports.once(lambda row:self.fail('New inputs cut in before earlier recovery')))
        self.baseline['application/zip']=OLD
        def finish_previous(row):
            self.assertEqual((str(row['id']),row['input']['linkedMap'],row['attempts']),
                             (self.prior,'archived-map',1))
            return 'completed',{'receipt':'previous'}
        self.assertTrue(source_imports.once(finish_previous))
        self.baseline['application/zip']=NEW
        def finish_new(row):
            self.assertEqual((str(row['id']),row['input']['linkedMap']),(next_job,'newly-attached-map'))
            return 'completed',{}
        self.assertTrue(source_imports.once(finish_new))
