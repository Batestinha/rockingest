"""Synthetic source evidence; isolated database and shared assembler, no provider calls."""
import copy
import inspect
import io
import json
import os
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from queue import Queue
from unittest.mock import patch

import httpx
import psycopg
from PIL import Image
from psycopg.types.json import Jsonb

from rockingest_engine import climb_assembly as assembly, climb_assessment as assessment, climb_assets as assets
from rockingest_engine import climb_readiness as readiness, fact_revisions, blobs
from rockingest_engine import climb_reporting
from rockingest_engine import climb_topos
from rockingest_engine import knowledge
from rockingest_engine.db import connect, uid, digest, add_unit, foreground_unit
import test_engine as fixtures
import test_reviewed_delivery as reviewed


class ClimbDeliveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        url=os.environ.get('ENGINE_DATABASE_URL','')
        if url!='postgres://postgres@127.0.0.1/rockingest_test':
            raise unittest.SkipTest('Requires the isolated producer database')
        bundle=os.environ.get('ROCKINGEST_ASSEMBLY_TEST_BUNDLE')
        cls.bundle=patch.object(assembly,'BUNDLE',Path(bundle) if bundle else
                               Path(__file__).parents[2]/'packages/climb-assembly/dist/assembler.mjs')
        cls.bundle.start()
        # These synthetic climbs carry no sector access (parking, approach). The sector access
        # gate is covered on its own by SectorAccessGateTests and the test below that lifts it.
        cls.access_gate=patch('rockingest_engine.climb_preparation.access_gate')
        cls.access_gate.start()
        fixtures.PersistenceTests.setUpClass.__func__(cls)
        with connect() as db:
            cls.dbos_floor=db.execute('SELECT coalesce(max(created_at),0) AS t FROM dbos.workflow_status').fetchone()['t']

    @classmethod
    def tearDownClass(cls):
        ClimbDeliveryTests.forget_workflows.__func__(cls)  # also when another module borrows this teardown
        fixtures.PersistenceTests.tearDownClass.__func__(cls)
        cls.access_gate.stop()
        cls.bundle.stop()

    @classmethod
    def forget_workflows(cls):
        """Remove every DBOS workflow these tests created (2026-11-20, sidecar-e7): with one shared test database, ~100
        queued deliveries, assessments and units were left behind, and a later module's DBOS dequeued them mid-test
        (test_source_map_adoption's read-only preview saw dbos.workflow_status change). Nothing here dequeues
        (listen_queues([])), so nothing ran them; their rows in every DBOS table keyed by workflow go too."""
        if not hasattr(cls,'dbos_floor'):return
        with connect() as db:
            created=[r['workflow_uuid'] for r in db.execute(
                'SELECT workflow_uuid FROM dbos.workflow_status WHERE created_at>%s',(cls.dbos_floor,))]
            if not created:return
            for table in [r['table_name'] for r in db.execute('''SELECT table_name FROM information_schema.columns
                    WHERE table_schema='dbos' AND column_name='workflow_uuid' AND table_name<>'workflow_status' ''')]:
                db.execute(f'DELETE FROM dbos."{table}" WHERE workflow_uuid=ANY(%s)',(created,))
            db.execute('DELETE FROM dbos.workflow_status WHERE workflow_uuid=ANY(%s)',(created,))

    def fixture(self,base=None,*,named=True,located=True,cite=None):
        f={**base,'subject':uid()} if base else reviewed.RevisionTests.fixture(self)
        citation={'sourceDocumentId':f['version'],'pageId':f['page'],'pageNumber':1,'sourceText':'Synthetic named climb',
                  'imageUrl':None,'locator':{},'evidenceSha256':f['sha']}
        with connect() as db:
            if base:
                db.execute('INSERT INTO source_subject_identities(id,source_id) VALUES(%s,%s)',(f['subject'],f['source']))
                f['observation']=fact_revisions.observation_id(db,f['source'],f['subject'],'name')
            db.execute("INSERT INTO entities(key,version_id,kind,name,source_label,identity_path,citation) VALUES(%s,%s,'problem','Synthetic climb','','[]',%s)",
                (f['subject'],f['version'],Jsonb(citation)))
            db.execute('INSERT INTO source_entity_bindings(entity_key,source_subject_id) VALUES(%s,%s)',(f['subject'],f['subject']))
        f['fact']=self.add_fact(f,'name' if named else 'subject_kind','Synthetic climb' if named else 'problem')
        if located:self.add_fact(f,'location_description','Synthetic source places this problem in the western coastal sector')
        rock={**f,'subject':uid(),'subject_kind':'boulder','observation':uid()}
        with connect() as db:
            db.execute('INSERT INTO source_subject_identities(id,source_id) VALUES(%s,%s)',(rock['subject'],f['source']))
            db.execute("INSERT INTO entities(key,version_id,kind,name,source_label,identity_path,citation) VALUES(%s,%s,'boulder','','','[]',%s)",(rock['subject'],f['version'],Jsonb(citation)))
            db.execute('INSERT INTO source_entity_bindings(entity_key,source_subject_id) VALUES(%s,%s)',(rock['subject'],rock['subject']))
        self.add_fact(rock,'subject_kind','boulder')
        if located:self.add_fact(rock,'location_description','Synthetic source places this rock in the western coastal sector')
        parent=None
        for kind in ('region','area','sector'):
            if base:
                parent=f[kind]
                continue
            context={**f,'subject':uid(),'subject_kind':kind,'observation':uid()}
            with connect() as db:
                db.execute('INSERT INTO source_subject_identities(id,source_id) VALUES(%s,%s)',(context['subject'],f['source']))
                db.execute("INSERT INTO entities(key,version_id,kind,name,source_label,identity_path,citation) VALUES(%s,%s,%s,'Synthetic container','','[]',%s)",
                    (context['subject'],f['version'],kind,Jsonb(citation)))
                db.execute('INSERT INTO source_entity_bindings(entity_key,source_subject_id) VALUES(%s,%s)',(context['subject'],context['subject']))
            self.add_fact(context,'subject_kind',kind)
            if parent:self.add_fact(context,'subject_relation',{'schemaVersion':1,'contract':'source.subject-relation.v1','relation':'parent','targetSourceSubjectId':parent})
            f[kind]=parent=context['subject']
        self.add_fact(rock,'subject_relation',{'schemaVersion':1,'contract':'source.subject-relation.v1','relation':'parent','targetSourceSubjectId':f['sector']})
        if located:
            # This fixture now explicitly positions its physical rock. Container
            # coordinates remain absent; text-only whereabouts cannot admit it.
            position=copy.deepcopy(reviewed.FIXTURES['observation'])
            position['subject'].update(sourceSubjectId=rock['subject'],kind='boulder',parentSourceSubjectId=f['sector'])
            position['role']='subject_position'
            self.add_fact(rock,'spatial_observation',position)
        self.add_fact(f,'subject_relation',{'schemaVersion':1,'contract':'source.subject-relation.v1','relation':'parent','targetSourceSubjectId':rock['subject']},cite=cite)
        f['rock']=rock['subject']
        return f

    def test_operator_rebuild_hold_has_no_invented_user_or_fact_approval(self):
        from rockingest_engine.source_rebuild import change
        f=self.fixture();request_id=uid();reason='Explicit operator source rebuild'
        with connect() as db:
            before=db.execute('SELECT count(*) n FROM decisions').fetchone()['n']
            self.assertEqual(change(db,'hold',f['source'],request_id,None,reason),{'held':True,'replay':False})
            self.assertEqual(change(db,'hold',f['source'],request_id,None,reason),{'held':True,'replay':True})
            self.assertEqual(change(db,'release',f['source'],request_id,None,reason),{'held':False,'replay':False})
            self.assertEqual(change(db,'release',f['source'],request_id,None,reason),{'held':False,'replay':True})
            hold=db.execute('SELECT actor_id,released_at FROM climb_source_rebuilds WHERE id=%s',(request_id,)).fetchone()
            self.assertIsNone(hold['actor_id']);self.assertIsNotNone(hold['released_at'])
            audit=db.execute("SELECT actor_id,details FROM audit WHERE action='rocksuite.rebuild.hold' AND details->>'requestId'=%s",(request_id,)).fetchone()
            self.assertIsNone(audit['actor_id']);self.assertEqual(audit['details']['actorKind'],'operator')
            self.assertEqual(db.execute('SELECT count(*) n FROM decisions').fetchone()['n'],before)

    def test_cleanup_follows_source_family_order_not_assembly_enqueue_order(self):
        fixtures.save_settings(self,{'configuration':{},'revision':1})
        oldest=self.fixture();newer=self.fixture();linked=self.fixture()
        with connect() as db:
            db.execute('UPDATE settings SET paused=false WHERE id=1')
            db.execute("UPDATE sources SET created_at='2000-01-01',auto_publish=true WHERE id=%s",(oldest['source'],))
            db.execute("UPDATE sources SET created_at='2001-01-01',auto_publish=true WHERE id=%s",(newer['source'],))
            db.execute("UPDATE sources SET created_at='2002-01-01',parent_id=%s,auto_publish=true WHERE id=%s",(oldest['source'],linked['source']))
            # The newer source happened to assemble first; the linked file
            # keeps its older source family's priority, as native review does.
            add_unit(db,newer['version'],'climb_topo_cleanup','source-order-newer',{'source':'newer'})
            add_unit(db,linked['version'],'climb_topo_cleanup','source-order-linked',{'source':'linked'})
        seen=[]
        def observe(data,*args):
            from rockingest_engine.topo_repair import RepairYielded
            seen.append(data['source']);raise RepairYielded()
        with patch.object(climb_topos,'clean',observe):
            climb_topos.work('unused-test-model',time.monotonic()+5)
        self.assertEqual(seen,['linked'])
        with connect() as db:
            # These deliberately unfinished synthetic jobs have no image data.
            db.execute("DELETE FROM units WHERE version_id=ANY(%s::uuid[]) AND kind='climb_topo_cleanup'",([newer['version'],linked['version']],))

    def test_a_source_whose_cleanups_no_requirement_needs_does_not_stop_the_lane(self):
        # 2026-11-20 12:49: the lane picked the oldest source's cleanup, preparation() admitted none of that source's
        # (no current requirement needed them) and the run ended, every 5 min: no source's photos were cleaned.
        fixtures.save_settings(self,{'configuration':{},'revision':1})
        oldest=self.fixture();newer=self.fixture()
        with connect() as db:
            db.execute('UPDATE settings SET paused=false WHERE id=1')
            db.execute("UPDATE sources SET created_at='2000-01-01',auto_publish=true,climb_workflow='requirements-v1' WHERE id=%s",(oldest['source'],))
            db.execute("UPDATE sources SET created_at='2001-01-01',auto_publish=true WHERE id=%s",(newer['source'],))
            add_unit(db,oldest['version'],'climb_topo_cleanup','unneeded-oldest',{'source':'oldest','assetId':uid()})
            add_unit(db,newer['version'],'climb_topo_cleanup','needed-newer',{'source':'newer','assetId':uid()})
        seen=[]
        def observe(data,*args):
            from rockingest_engine.topo_repair import RepairYielded
            seen.append(data['source']);raise RepairYielded()
        try:
            with patch.object(climb_topos,'clean',observe):
                climb_topos.work('unused-test-model',time.monotonic()+5)
            self.assertEqual(seen,['newer'],'the next source family goes on')
            # Even if preparation() admits nothing in a version the boundary let through, the lane passes it.
            from rockingest_engine import climb_work_order
            real=climb_work_order.preparation;seen.clear()
            def skeptical(db,first,kinds):
                return None if str(first['version_id']) in db_versions else real(db,first,kinds)
            with connect() as db:
                db.execute("UPDATE sources SET climb_workflow='legacy' WHERE id=%s",(oldest['source'],))
            db_versions={str(oldest['version'])}
            with patch.object(climb_topos,'clean',observe),patch.object(climb_work_order,'preparation',skeptical):
                climb_topos.work('unused-test-model',time.monotonic()+5)
            self.assertEqual(seen,['newer'])
        finally:
            with connect() as db:
                db.execute("DELETE FROM units WHERE version_id=ANY(%s::uuid[]) AND kind='climb_topo_cleanup'",([oldest['version'],newer['version']],))

    def test_cleanup_finishes_a_photos_correction_before_its_next_neighbour(self):
        fixtures.save_settings(self,{'configuration':{},'revision':1})
        f=self.fixture();root='photo-first-'+uid();asset=uid();seen=[]
        with connect() as db:
            db.execute('UPDATE settings SET paused=false WHERE id=1')
            db.execute('UPDATE sources SET auto_publish=true WHERE id=%s',(f['source'],))
            first=add_unit(db,f['version'],'climb_topo_cleanup',root,{'photo':'first','assetId':asset})
            db.execute("UPDATE units SET receipt='{}',completed_at=now() WHERE id=%s",(first,))
            add_unit(db,f['version'],'climb_topo_cleanup','photo-neighbour-'+uid(),{'photo':'neighbour','assetId':uid()})
            add_unit(db,f['version'],'climb_topo_cleanup','photo-correction-'+uid(),{'photo':'first-correction','assetId':asset,'cleanupRootKey':root})
        def observe(data,*args):
            from rockingest_engine.topo_repair import RepairYielded
            seen.append(data['photo']);raise RepairYielded()
        with patch.object(climb_topos,'host_busy',return_value=None), patch.object(climb_topos,'clean',observe):
            climb_topos.work('unused-test-model',time.monotonic()+5)
        self.assertEqual(seen,['first-correction'])
        with connect() as db:db.execute("DELETE FROM units WHERE version_id=%s AND kind='climb_topo_cleanup'",(f['version'],))

    def test_cleanup_lock_survives_slow_work_without_an_idle_transaction(self):
        fixtures.save_settings(self,{'configuration':{},'revision':1})
        f=self.fixture();asset=uid();key='cleanup-lock-regression'
        data={'assetId':asset,'originalSha256':f['sha'],'imageBlob':f['sha'],
              'subjectIds':[f['subject']],'sourcePages':[1],'lines':[]}
        with connect() as db:
            db.execute('UPDATE settings SET paused=false WHERE id=1')
            db.execute('UPDATE sources SET auto_publish=true WHERE id=%s',(f['source'],))
            identifier=add_unit(db,f['version'],'climb_topo_cleanup',key,data)
        calls=0
        @contextmanager
        def short_idle_lock():
            nonlocal calls
            first=calls==0;calls+=1
            with connect() as db:
                if first:
                    db.execute("SET idle_in_transaction_session_timeout='100ms'");db.commit()
                try:yield db
                finally:
                    if first and not db.closed and not db.broken:
                        db.rollback();db.autocommit=True
                        db.execute("SET idle_in_transaction_session_timeout='60s'")
        def slow_cleanup(*args):
            time.sleep(.3)
            with connect() as observer:
                held=observer.execute("SELECT pg_try_advisory_lock(hashtextextended('climb-topo-cleanup',0)) held").fetchone()['held']
                self.assertFalse(held,'Slow cleanup lost its lock to the idle-transaction timeout')
            return {'imageBlob':f['sha'],'imageSha256':f['sha'],'width':10,'height':10,
                    'lines':[],'attempted':False,'maskOutcome':'NO_DRAWN_LINES'}
        with patch.object(climb_topos,'connect',short_idle_lock),patch.object(climb_topos,'clean',slow_cleanup):
            climb_topos.work('unused-test-model',time.monotonic()+5)
        with connect() as db:
            self.assertIsNotNone(db.execute('SELECT receipt FROM units WHERE id=%s',(identifier,)).fetchone()['receipt'])
            self.assertIsNotNone(db.execute("SELECT id FROM units WHERE version_id=%s AND kind='climb_topo_verify' AND input_key=%s",(f['version'],key)).fetchone())

    def add_fact(self,f,field,value,*,cite=None):
        # cite: the document and page a fact was read from when it is not the fixture's own page (an attachment's).
        document,page=(cite['version'],cite['page']) if cite else (f['version'],f['page'])
        citation={'sourceDocumentId':document,'pageId':page,'pageNumber':1,'sourceText':'Synthetic named climb',
                  'imageUrl':None,'locator':{},'evidenceSha256':f['sha']}
        with connect() as db:
            fact_id=uid()
            db.execute('''INSERT INTO facts(id,version_id,page_id,unit_id,subject_key,subject_kind,subject_name,field,value,citation,
                fact_sha256,evidence_sha256,ready,recipe) VALUES(%s,%s,%s,%s,%s,%s,'Synthetic climb',%s,%s,%s,%s,%s,true,'synthetic')''',
                (fact_id,f['version'],page,f['unit'],f['subject'],f.get('subject_kind','problem'),field,Jsonb(value),Jsonb(citation),digest(fact_id),f['sha']))
            observation=f['observation'] if field=='name' else fact_revisions.observation_id(db,f['source'],f['subject'],field+':'+fact_id)
            fact_revisions.materialize(db,db.execute('SELECT * FROM facts WHERE id=%s',(fact_id,)).fetchone(),subject_id=f['subject'],observation=observation)
            fact=db.execute('SELECT * FROM facts WHERE id=%s',(fact_id,)).fetchone()
        prepared,auth=reviewed.RevisionTests.prepare(self,f,fact)
        reviewed.RevisionTests.commit(self,f,prepared,auth)
        return fact

    def test_topo_rejection_queues_bounded_image_repair_and_needs_new_verification(self):
        from rockingest_engine import topo_cleanup_recovery as recovery
        f=self.fixture();asset=uid();root=climb_topos.key(asset,[])
        image=io.BytesIO();Image.new('RGB',(200,200),'gray').save(image,'PNG')
        blob=blobs.put(image.getvalue())
        data={'assetId':asset,'originalSha256':blob,'imageBlob':blob,
              'subjectIds':[f['subject']],'sourcePages':[1],'lines':[]}
        cleaned={'imageBlob':blob,'imageSha256':blob,'width':200,'height':200,
                 'lines':[],'attempted':True,'maskOutcome':'INK_REMOVED'}
        region={'reason':'White endpoint number remains','points':[
            {'x':.4,'y':.4},{'x':.43,'y':.4},{'x':.43,'y':.43},{'x':.4,'y':.43}]}
        verdict={'outcome':'UNRESOLVED','reason':'Visible endpoint label remains',
                 'linesRegistered':True,'rockPhotograph':True,'remainingInk':[region]}
        values=[{'assetId':asset,'kind':'PHOTO','subjectId':f['subject'],
                 'sourcePages':[1],'photographEstablished':True,'drawings':[]}]
        with connect() as db:
            cleanup=add_unit(db,f['version'],'climb_topo_cleanup',root,data)
            db.execute('UPDATE units SET receipt=%s WHERE id=%s',(Jsonb(cleaned),cleanup))
            verify=add_unit(db,f['version'],'climb_topo_verify',root,
                            {**data,'cleanupId':cleanup,'result':cleaned,'images':[blob,blob]})
            unit=db.execute('SELECT * FROM units WHERE id=%s',(verify,)).fetchone()
            with patch('rockingest_engine.climb_recovery.recheck_photo',side_effect=AssertionError('Ink is not a source interpretation failure')):
                climb_topos.commit(db,unit,verdict)
                climb_topos.commit(db,unit,verdict)
            self.assertEqual(climb_topos.prepared(db,f['version'],values),{})
            retries=db.execute("SELECT * FROM units WHERE version_id=%s AND kind='climb_topo_cleanup' AND input_key=%s",
                               (f['version'],recovery.repair_key(root,1))).fetchall()
            self.assertEqual(len(retries),1);retry=retries[0]
            self.assertEqual(retry['input']['imageBlob'],blob)
            self.assertEqual(retry['input']['previousVerificationId'],str(verify))
            db.execute('UPDATE units SET receipt=%s WHERE id=%s',(Jsonb(cleaned),retry['id']))
            checked=add_unit(db,f['version'],'climb_topo_verify',retry['input_key'],
                            {**retry['input'],'cleanupId':str(retry['id']),'result':cleaned,'images':[blob,blob]})
            self.assertEqual(climb_topos.prepared(db,f['version'],values),{},'Cleanup completion is not acceptance')
            next_unit=db.execute('SELECT * FROM units WHERE id=%s',(checked,)).fetchone()
            climb_topos.commit(db,next_unit,{**verdict,'outcome':'CLEANED','reason':'All ink removed; rock and lines retained','remainingInk':[]})
            prepared=climb_topos.prepared(db,f['version'],values)[asset]
            self.assertEqual(prepared['preparation']['verificationId'],str(checked))
            self.assertEqual(prepared['preparation']['originalSha256'],blob)

    def test_pending_topo_rounds_wake_nothing_and_verified_preparation_wakes_once(self):
        from rockingest_engine import climb_requirements as requirements, workflows

        f = self.fixture()
        encoded = io.BytesIO()
        Image.new('RGB', (200, 200), 'gray').save(encoded, 'PNG')
        blob = blobs.put(encoded.getvalue())
        first, second, mismatched, obsolete, retired = [uid() for _ in range(5)]
        work_ids = [first, second, mismatched, obsolete, retired]
        lines = [{'subjectId': f['subject'], 'points': [{'x': .2, 'y': .3}, {'x': .4, 'y': .5}]}]
        another = {**lines[0], 'points': [{'x': .4, 'y': .5}, {'x': .6, 'y': .7}]}
        data = {'originalSha256': blob, 'imageBlob': blob, 'sourcePages': [1],
                'subjectIds': [f['subject']], 'lines': [*lines, another]}
        cleaned = {'imageBlob': blob, 'imageSha256': blob, 'width': 200, 'height': 200,
                   'lines': data['lines'], 'attempted': True, 'maskOutcome': 'INK_REMOVED'}
        unresolved = {'outcome': 'UNRESOLVED', 'reason': 'Verification still pending',
                      'linesRegistered': True, 'rockPhotograph': True, 'remainingInk': []}
        with connect() as db:
            db.execute("UPDATE sources SET climb_workflow='requirements-v1' WHERE id=%s", (f['source'],))
            data['assetId'] = assets.remember(db, f['version'], {'imageSha256': blob, 'width': 200, 'height': 200}, blob)
            for work, state in zip(work_ids, ('waiting', 'waiting', 'waiting', 'waiting', 'withdrawn')):
                db.execute('''INSERT INTO climb_work(id,source_id,version_id,subject_id,state,generation,queued_generation,completed_generation)
                    VALUES(%s,%s,%s,%s,%s,2,2,2)''', (work, f['source'], f['version'], uid(), state))
            shared = requirements.require(db, f['version'], 'photo:'+data['assetId'], 'photo-preparation',
                {'assetId': data['assetId'], 'lines': lines, 'displayPolicy': climb_topos.DISPLAY_POLICY})
            also = requirements.require(db, f['version'], 'photo:'+data['assetId'], 'photo-preparation',
                {'assetId': data['assetId'], 'lines': [another], 'displayPolicy': climb_topos.DISPLAY_POLICY})
            other = requirements.require(db, f['version'], 'photo:'+data['assetId'], 'photo-preparation',
                {'assetId': data['assetId'], 'lines': [{**another, 'label': 'different'}],
                 'displayPolicy': climb_topos.DISPLAY_POLICY})
            requirements.attach(db, first, 2, [shared, also])
            requirements.attach(db, second, 2, [shared])
            requirements.attach(db, mismatched, 2, [other])
            requirements.attach(db, obsolete, 1, [shared])
            requirements.attach(db, obsolete, 2, [other])
            requirements.attach(db, retired, 2, [shared])

        def generations():
            with connect() as db:
                values = db.execute('SELECT id,generation FROM climb_work WHERE id=ANY(%s::uuid[])', (work_ids,)).fetchall()
                return {str(row['id']): row['generation'] for row in values}

        for number in range(4):
            with connect() as db:
                key = 'photo-wake-'+str(number)
                cleanup = add_unit(db, f['version'], 'climb_topo_cleanup', key, data)
                db.execute('UPDATE units SET receipt=%s WHERE id=%s', (Jsonb(cleaned), cleanup))
                verify = add_unit(db, f['version'], 'climb_topo_verify', key,
                                  {**data, 'cleanupId': cleanup, 'result': cleaned, 'images': [blob, blob]})
                unit = db.execute('SELECT * FROM units WHERE id=%s', (verify,)).fetchone()
                result = {**unresolved, 'outcome': 'CLEANED'} if number == 3 else unresolved
                climb_topos.commit(db, unit, result)
            with patch.object(workflows, 'schedule_next') as schedule:
                workflows.advance_source_once(f['version'], cleanup)
                workflows.advance_source_once(f['version'], verify)
                self.assertEqual(schedule.call_count, 2)
            if number < 3:
                self.assertEqual(generations(), dict.fromkeys(work_ids, 2))
                with connect() as db:
                    self.assertEqual(db.execute('SELECT state FROM climb_requirements WHERE id=%s',
                                                (shared['id'],)).fetchone()['state'], 'pending')
        expected = {**dict.fromkeys(work_ids, 2), first: 3, second: 3}
        self.assertEqual(generations(), expected)
        with connect() as db:
            receipt = db.execute('SELECT receipt FROM units WHERE id=%s', (verify,)).fetchone()['receipt']
            settled = db.execute('SELECT state,receipt FROM climb_requirements WHERE id=%s', (shared['id'],)).fetchone()
            self.assertEqual(settled, {'state': 'verified', 'receipt': {'preparation': receipt['preparation']}})
            self.assertEqual(db.execute('SELECT state FROM climb_requirements WHERE id=%s',
                                        (other['id'],)).fetchone()['state'], 'pending')
            climb_topos.wake_prepared(db, unit, receipt)
        self.assertEqual(generations(), expected)

    def test_photo_requirement_attachment_and_verifier_serialize_both_commit_orders(self):
        from rockingest_engine import climb_requirements as requirements, workflows

        for verifier_first in (False, True):
            with self.subTest(verifier_first=verifier_first):
                f=self.fixture()
                work=uid()
                encoded=io.BytesIO()
                Image.new('RGB',(12,12),'gray').save(encoded,'PNG')
                blob=blobs.put(encoded.getvalue())
                line={'points':[{'x':.2,'y':.3},{'x':.4,'y':.5}]}
                lines=[{**line,'subjectId':f['subject']}]
                with connect() as db:
                    db.execute("UPDATE sources SET climb_workflow='requirements-v1' WHERE id=%s",(f['source'],))
                    db.execute('''INSERT INTO climb_work(id,source_id,version_id,subject_id,state,generation,queued_generation,completed_generation)
                        VALUES(%s,%s,%s,%s,'waiting',2,2,2)''',(work,f['source'],f['version'],f['subject']))
                    asset=assets.remember(db,f['version'],{'imageSha256':blob,'width':12,'height':12},blob)
                    originals={'assetId':asset,'originalSha256':blob,'imageBlob':blob,'sourcePages':[1],
                        'subjectIds':[f['subject']],'lines':lines}
                    cleanup=add_unit(db,f['version'],'climb_topo_cleanup','photo-fence',originals)
                    cleaned={'imageBlob':blob,'imageSha256':blob,'width':12,'height':12,
                        'lines':lines,'attempted':False,'maskOutcome':'NONE'}
                    db.execute('UPDATE units SET receipt=%s WHERE id=%s',(Jsonb(cleaned),cleanup))
                    verifier=add_unit(db,f['version'],'climb_topo_verify','photo-fence',
                        {**originals,'cleanupId':cleanup,'result':cleaned,'images':[blob]})
                values=[{'kind':'PHOTO','assetId':asset,'subjectId':f['subject'],'sourcePages':[1],
                         'drawings':[line],'photographEstablished':True}]
                job={'id':work,'generation':2}

                def plan(db):
                    assets.bind_requirements(db,f['version'],job,values)

                def verify(db):
                    unit=workflows.lock_work_unit(db,verifier)
                    climb_topos.commit(db,unit,{'outcome':'ALREADY_CLEAN','reason':'Synthetic clean original',
                        'linesRegistered':True,'rockPhotograph':True,'remainingInk':[]})

                first, second=(verify,plan) if verifier_first else (plan,verify)
                backend=Queue()

                def follower():
                    with connect() as db:
                        db.execute("SET LOCAL lock_timeout='5s'")
                        backend.put(db.info.backend_pid)
                        second(db)

                with ThreadPoolExecutor(max_workers=1) as executor, connect() as db:
                    first(db)
                    future=executor.submit(follower)
                    try:
                        pid=backend.get(timeout=3)
                        until=time.monotonic()+3
                        while time.monotonic()<until:
                            blocked=db.execute('SELECT %s=ANY(pg_blocking_pids(%s)) AS blocked',
                                (db.info.backend_pid,pid)).fetchone()['blocked']
                            if blocked or future.done():
                                break
                            time.sleep(.01)
                        self.assertTrue(blocked,'the second transaction must wait on the same version row')
                    finally:
                        db.commit()
                    future.result(timeout=5)
                with connect() as db:
                    proof=db.execute("SELECT receipt FROM units WHERE id=%s",(verifier,)).fetchone()['receipt']['preparation']
                    req=requirements.require(db,f['version'],'photo:'+asset,'photo-preparation',
                        {'assetId':asset,'lines':lines,'displayPolicy':climb_topos.DISPLAY_POLICY})
                    self.assertEqual(req['state'],'verified')
                    self.assertEqual(req['receipt'],{'preparation':proof})
                    generation=db.execute('SELECT generation FROM climb_work WHERE id=%s',(work,)).fetchone()['generation']
                    self.assertEqual(generation,2 if verifier_first else 3)

    def test_final_omission_question_admission_uses_current_evidence_and_normal_queue(self):
        from rockingest_engine import climb_execution, climb_release, climb_requirements
        from rockingest_engine.db import enqueue

        fixtures.save_settings(self, {'configuration': {}, 'revision': 1})
        f = self.fixture()
        self.assertIn('final_question', dict(climb_execution.stages()))
        dispatch = dict(climb_execution.stages())['final_question']
        with connect() as db, db.transaction(force_rollback=True):
            db.execute("UPDATE sources SET climb_workflow='requirements-v1' WHERE id=%s", (f['source'],))
            work, subject = uid(), uid()
            db.execute("""INSERT INTO climb_work(id,source_id,version_id,subject_id,state,generation,queued_generation,
                          completed_generation,blocker) VALUES(%s,%s,%s,%s,'blocked',3,3,2,'["pending_work:name"]')""",
                       (work, f['source'], f['version'], subject))
            ordinary = add_unit(db, f['version'], 'climb_assess', 'ordinary', {})
            ordinary_workflow = f'unit:{ordinary}:0'
            db.execute('UPDATE units SET workflow_id=%s WHERE id=%s', (ordinary_workflow, ordinary))
            enqueue(db, 'unit', ordinary_workflow, [ordinary, 0], queue='inference', priority=9)
            floor = add_unit(db, f['version'], 'climb_assess', 'existing-fairness-floor', {})
            floor_workflow = f'unit:{floor}:0'
            db.execute('UPDATE units SET workflow_id=%s WHERE id=%s', (floor_workflow, floor))
            enqueue(db, 'unit', floor_workflow, [floor, 0], queue='inference', priority=4)
            unit = add_unit(db, f['version'], 'climb_verify_absence', 'last-name-question', {'elements': ['name']})
            req = climb_requirements.require(db, f['version'], subject, 'omission:name', {'element': 'name'}, work_ids=[unit])
            climb_requirements.attach(db, work, 2, [req])
            # An already populated cache must not authorize stale work or bypass a hold.
            with patch.dict(climb_release._cache, {'at': None, 'tiers': {}}):
                self.assertEqual(climb_release.release_priority(db, unit), climb_release.ONE_ANSWER_PRIORITY)
            with patch.object(climb_release, '_current', return_value={'one_answer_climbs': [work]}):
                for gated, args in [
                    ('UPDATE settings SET paused=true WHERE id=1', ()),
                    ('UPDATE sources SET climb_rollout_subjects=ARRAY[]::uuid[] WHERE id=%s', (f['source'],)),
                    ('UPDATE versions SET current=false WHERE id=%s', (f['version'],)),
                    ("UPDATE units SET error_code='operator_held:review' WHERE id=%s", (unit,)),
                    ("UPDATE units SET retry_at=now()+interval '1 hour' WHERE id=%s", (unit,)),
                    ("UPDATE climb_work SET blocker='[\"operator_held:location\"]' WHERE id=%s", (work,)),
                    ("UPDATE climb_work SET completed_generation=3 WHERE id=%s", (work,)),
                    ("INSERT INTO climb_source_rebuilds(id,source_id,reason) VALUES(%s,%s,'test hold')", (uid(), f['source'])),
                ]:
                    with self.subTest(gate=gated), db.transaction(force_rollback=True):
                        db.execute(gated, args)
                        self.assertIsNone(dispatch(db))
                other = climb_requirements.require(db, f['version'], subject, 'photo-preparation', {'assetId': uid()})
                with db.transaction(force_rollback=True):
                    climb_requirements.attach(db, work, 2, [other])
                    self.assertIsNone(dispatch(db))
                with db.transaction(force_rollback=True):
                    sibling = add_unit(db, f['version'], 'climb_assess', 'unanswered-sibling', {})
                    db.execute('UPDATE climb_requirements SET work_ids=array_append(work_ids,%s::uuid) WHERE id=%s',
                               (sibling, req['id']))
                    self.assertIsNone(dispatch(db))
                with db.transaction(force_rollback=True):
                    db.execute("""UPDATE units SET attempt=1,error_code='inference_account_wait',
                               eligible_at=now()-interval '3 minutes' WHERE id=%s""", (unit,))
                    self.assertIsNone(dispatch(db))
                    db.execute("""INSERT INTO provider_admissions(work_id,attempt,unit_attempt_at_request,task,
                        needs_vision,quality_first,route_offset,state,wait_code)
                        VALUES(%s,0,0,'topo_verification',true,false,0,'waiting','inference_account_wait')""", (unit,))
                    with db.transaction(force_rollback=True):
                        db.execute('UPDATE units SET eligible_at=now() WHERE id=%s', (unit,))
                        self.assertIsNone(dispatch(db))
                    self.assertEqual(dispatch(db), f'unit:{unit}:1')
                    self.assertIsNone(dispatch(db))
                with db.transaction(force_rollback=True):
                    self.check_final_quota_reentry(db, unit, dispatch)
                self.assertEqual(dispatch(db), f'unit:{unit}:0')
                self.assertIsNone(dispatch(db))
            rows = db.execute("""SELECT workflow_uuid,priority,status FROM dbos.workflow_status
                    WHERE workflow_uuid=ANY(%s) ORDER BY priority""", ([ordinary_workflow, floor_workflow, f'unit:{unit}:0'],)).fetchall()
            self.assertEqual([(r['priority'], r['status']) for r in rows],
                             [(3, 'ENQUEUED'), (4, 'ENQUEUED'), (9, 'ENQUEUED')])
            self.assertEqual(db.execute('SELECT input,receipt FROM units WHERE id=%s', (unit,)).fetchone(),
                             {'input': {'elements': ['name']}, 'receipt': None})
            self.assertEqual(db.execute('SELECT state,receipt FROM climb_requirements WHERE id=%s', (req['id'],)).fetchone(),
                             {'state': 'pending', 'receipt': None})
            self.assertEqual(db.execute("SELECT count(*) n FROM audit WHERE resource_id=%s AND action='rocksuite.final_question_enqueued'",
                                        (work,)).fetchone()['n'], 1)

    def test_final_photo_review_admission_binds_current_lines_and_completed_cleanup(self):
        from rockingest_engine import climb_release, climb_requirements, climb_topo_review, source_inference_order
        from rockingest_engine.db import enqueue

        fixtures.save_settings(self, {'configuration': {}, 'revision': 1})
        f = self.fixture()
        with connect() as db, db.transaction(force_rollback=True):
            db.execute("UPDATE sources SET climb_workflow='requirements-v1' WHERE id=%s", (f['source'],))
            db.execute('UPDATE settings SET paused=false WHERE id=1')
            work, subject = uid(), uid()
            image = io.BytesIO()
            Image.new('RGB', (100, 100), '#' + work[:6]).save(image, 'PNG')
            sha = blobs.put(image.getvalue())
            asset = assets.asset_id(sha)
            lines = [{'subjectId': subject, 'label': '15', 'points': [{'x': 0.2, 'y': 0.3}, {'x': 0.5, 'y': 0.7}]}]
            root = climb_topos.key(asset, lines)
            db.execute('''INSERT INTO climb_work(id,source_id,version_id,subject_id,state,generation,
                queued_generation,completed_generation,blocker)
                VALUES(%s,%s,%s,%s,'blocked',3,3,2,%s)''',
                (work, f['source'], f['version'], subject, Jsonb(['unfinished_media:' + subject])))
            db.execute('''INSERT INTO climb_media_assets(asset_id,version_id,sha256,mime_type,width,height,image_blob)
                VALUES(%s,%s,%s,'image/png',100,100,%s)''', (asset, f['version'], sha, sha))
            cleaned = {'attempted': True, 'maskOutcome': 'INK_REMOVED', 'imageBlob': sha, 'imageSha256': sha,
                       'width': 100, 'height': 100, 'lines': lines}
            cleanup = add_unit(db, f['version'], 'climb_topo_cleanup', root,
                               {'assetId': asset, 'lines': lines, 'originalSha256': sha, 'imageBlob': sha})
            db.execute('UPDATE units SET receipt=%s,completed_at=now() WHERE id=%s', (Jsonb(cleaned), cleanup))
            review = add_unit(db, f['version'], 'climb_topo_verify', root,
                              climb_topo_review.input_for({'assetId': asset, 'lines': lines,
                                  'originalSha256': sha, 'imageBlob': sha, 'sourcePages': [1], 'cleanupId': cleanup, 'result': cleaned,
                                  'images': [sha, sha]}, root))
            requirement = climb_requirements.require(db, f['version'], 'photo:' + asset,
                'photo-preparation', {'assetId': asset, 'lines': lines,
                                      'displayPolicy': climb_topos.DISPLAY_POLICY})
            climb_requirements.attach(db, work, 2, [requirement])
            ordinary = add_unit(db, f['version'], 'climb_assess', 'other-queued-question', {})
            ordinary_workflow = f'unit:{ordinary}:0'
            db.execute('UPDATE units SET workflow_id=%s WHERE id=%s', (ordinary_workflow, ordinary))
            enqueue(db, 'unit', ordinary_workflow, [ordinary, 0], queue='inference', priority=9)
            self.assertIsNone(db.execute('SELECT 1 FROM dbos.workflow_status WHERE workflow_uuid=%s',
                                         (f'complete-climb:{work}:3',)).fetchone())
            with patch.dict(climb_release._cache, {'at': None}):
                fresh = climb_release._current(db)
                self.assertIn(work, fresh['photo_climbs'])
                self.assertNotIn('None', fresh['tiers'])
            self.assertEqual([str(r['work_id']) for r in db.execute(climb_release.FINAL_PHOTO_SQL,
                               ([work],)).fetchall()], [work])
            with db.transaction(force_rollback=True):
                omission_work, omission_subject = uid(), uid()
                db.execute('''INSERT INTO climb_work(id,source_id,version_id,subject_id,state,generation,
                    queued_generation,completed_generation,blocker)
                    VALUES(%s,%s,%s,%s,'blocked',3,3,2,'["pending_work:name"]')''',
                    (omission_work, f['source'], f['version'], omission_subject))
                omission = add_unit(db, f['version'], 'climb_verify_absence', 'higher-priority-omission',
                                    {'elements': ['name']})
                needed = climb_requirements.require(db, f['version'], omission_subject,
                    'omission:name', {'element': 'name'}, work_ids=[omission])
                climb_requirements.attach(db, omission_work, 2, [needed])
                with patch.object(climb_release, '_current', return_value={
                        'one_answer_climbs': [omission_work], 'photo_climbs': [work]}):
                    self.assertEqual(climb_release.dispatch_final_question(db), f'unit:{omission}:0')
                self.assertIsNone(db.execute('SELECT workflow_id FROM units WHERE id=%s', (review,)).fetchone()['workflow_id'])
            with patch.object(climb_release, '_current', return_value={
                    'one_answer_climbs': [], 'photo_climbs': [work]}):
                for statement, args in [
                    ("UPDATE units SET receipt='{}'::jsonb WHERE id=%s", (review,)),
                    ("UPDATE units SET receipt=NULL WHERE id=%s", (cleanup,)),
                    ("UPDATE units SET input=jsonb_set(input,'{lines}','[]'::jsonb) WHERE id=%s", (review,)),
                    ("UPDATE units SET eligible_at=now()+interval '1 hour' WHERE id=%s", (review,)),
                    ("UPDATE climb_work SET blocker='[\"operator_held:photo\"]' WHERE id=%s", (work,)),
                    ("UPDATE versions SET current=false WHERE id=%s", (f['version'],)),
                    ("UPDATE sources SET retired_at=now() WHERE id=%s", (f['source'],)),
                    ("UPDATE sources SET climb_rollout_subjects=ARRAY[]::uuid[] WHERE id=%s", (f['source'],)),
                    ("INSERT INTO climb_source_rebuilds(id,source_id,reason) VALUES(%s,%s,'test hold')", (uid(), f['source'])),
                ]:
                    with self.subTest(gate=statement), db.transaction(force_rollback=True):
                        db.execute(statement, args)
                        self.assertIsNone(climb_release.dispatch_final_question(db))
                with db.transaction(force_rollback=True):
                    other = climb_requirements.require(db, f['version'], subject,
                        'omission:grade', {'element': 'grade'})
                    climb_requirements.attach(db, work, 2, [other])
                    self.assertIsNone(climb_release.dispatch_final_question(db))
                with db.transaction(force_rollback=True):
                    ink = add_unit(db, f['version'], 'climb_topo_verify',
                        climb_topo_review.step_key(root, 'ink'),
                        {**climb_topo_review.input_for({'assetId': asset, 'lines': lines,
                            'originalSha256': sha, 'cleanupId': cleanup, 'result': cleaned}, root),
                         'topoVerification': {'policy': climb_topo_review.POLICY,
                             'stage': 'ink', 'rootKey': root, 'baseKey': root}})
                    self.assertNotEqual(ink, review)
                    self.assertIsNone(climb_release.dispatch_final_question(db))
                with db.transaction(force_rollback=True):
                    db.execute("""UPDATE units SET attempt=1,error_code='inference_account_wait',
                        eligible_at=now()-interval '3 minutes' WHERE id=%s""", (review,))
                    self.assertIsNone(climb_release.dispatch_final_question(db))
                    db.execute("""INSERT INTO provider_admissions(work_id,attempt,unit_attempt_at_request,task,
                        needs_vision,quality_first,route_offset,state,wait_code)
                        VALUES(%s,0,0,'topo_verification',true,false,0,'waiting','inference_account_wait')""", (review,))
                    with db.transaction(force_rollback=True):
                        db.execute('UPDATE units SET eligible_at=now() WHERE id=%s', (review,))
                        self.assertIsNone(climb_release.dispatch_final_question(db))
                    with db.transaction(force_rollback=True):
                        db.execute("UPDATE units SET error_code='topo_verification_unresolved' WHERE id=%s", (review,))
                        self.assertIsNone(climb_release.dispatch_final_question(db))
                    self.assertIsNone(climb_release.dispatch_final_question(db),
                                      'a clean-topo review does not take the delivery seat')
                    unit = db.execute('SELECT * FROM units WHERE id=%s', (review,)).fetchone()
                    self.assertIsNone(unit['workflow_id'])
                    with db.transaction(force_rollback=True):
                        db.execute("UPDATE climb_work SET blocker='[\"operator_held:photo\"]' WHERE id=%s",(work,))
                        self.assertFalse(source_inference_order.admitted_at_dispatch(db,unit))
                    with db.transaction(force_rollback=True):
                        db.execute('DELETE FROM audit WHERE resource_id=%s AND action=%s',(review,climb_release.PHOTO_ADMITTED))
                        self.assertFalse(source_inference_order.admitted_at_dispatch(db,unit))
                self.assertIsNone(climb_release.dispatch_final_question(db))
            rows = db.execute('SELECT workflow_uuid,priority FROM dbos.workflow_status WHERE workflow_uuid=ANY(%s) ORDER BY priority',
                              ([ordinary_workflow, f'unit:{review}:0'],)).fetchall()
            self.assertEqual([r['priority'] for r in rows], [9])

            self.assertEqual(db.execute('SELECT state,receipt FROM climb_requirements WHERE id=%s',
                                        (requirement['id'],)).fetchone(), {'state': 'pending', 'receipt': None})

            # The same reviewed source trace can become the only way to deliver
            # a line. The staged original is already present in this generation.
            climb_requirements.attach(db, work, 2, [requirement], blocking=False)
            climb_id = uid()
            db.execute('UPDATE climb_work SET blocker=%s,climb_id=%s WHERE id=%s',
                       (Jsonb(['pending_work:line']), climb_id, work))
            lines_owed = [climb_requirements.require(db, f['version'], climb_id, 'omission:line',
                         {'question': 'line', 'slice': page}) for page in ('sector listing', 'route detail')]
            climb_requirements.attach(db, work, 2, lines_owed)
            staged = climb_requirements.require(db, f['version'], 'asset:' + asset, 'media-staging', {'assetId': asset})
            climb_requirements.attach(db, work, 2, [staged])
            with patch.dict(climb_release._cache, {'at': None}):
                self.assertIsNone(climb_release.dispatch_final_question(db))
            climb_requirements.finish(db, staged['id'], 'verified', receipt={'assetId': asset})
            db.execute('UPDATE climb_media_assets SET receipt=%s WHERE asset_id=%s', (Jsonb({'sha256': sha}), asset))
            with patch.dict(climb_release._cache, {'at': None}):
                self.assertIn(work, climb_release._current(db)['line_climbs'])
                bound = db.execute(climb_release.LINE_PHOTO_SQL + ' AND w.id=%s', (work,)).fetchall()
                self.assertEqual([row['line_id'] for row in bound], [min(r['id'] for r in lines_owed)])
                for sql, args in [
                    ('UPDATE climb_work SET subject_id=%s WHERE id=%s', (uid(), work)),
                    ('UPDATE units SET receipt=NULL WHERE id=%s', (cleanup,)),
                    ("UPDATE units SET eligible_at=now()+interval '1 hour' WHERE id=%s", (review,)),
                    ("UPDATE units SET input=jsonb_set(input,'{lines}','[]') WHERE id=%s", (review,)),
                    ("INSERT INTO climb_source_rebuilds(id,source_id,reason) VALUES(%s,%s,'test')", (uid(), f['source'])),
                ]:
                    with self.subTest(photo_gate=sql), db.transaction(force_rollback=True):
                        db.execute(sql, args)
                        self.assertIsNone(climb_release.dispatch_final_question(db))
                for resource, kind in ((climb_id, 'omission:name'), (uid(), 'omission:line')):
                    with self.subTest(other=kind), db.transaction(force_rollback=True):
                        other = climb_requirements.require(db, f['version'], resource, kind, {'element': kind})
                        climb_requirements.attach(db, work, 2, [other])
                        self.assertIsNone(climb_release.dispatch_final_question(db))
                with db.transaction(force_rollback=True):
                    from rockingest_engine import fairness_budget
                    fairness_budget.record(db, climb_release.LINE_PHOTO_FLOOR, {'id': review, 'kind': 'climb_topo_verify'})
                    self.assertIsNone(climb_release.dispatch_final_question(db))
                with db.transaction(force_rollback=True):
                    db.execute("UPDATE sources SET auto_publish=true WHERE id=%s", (f['source'],))
                    db.execute("DELETE FROM units WHERE id=%s", (review,))
                    db.execute("UPDATE units SET receipt=NULL,completed_at=NULL WHERE id=%s", (cleanup,))
                    with db.transaction(force_rollback=True):
                        db.execute("UPDATE climb_media_assets SET receipt='{}' WHERE asset_id=%s", (asset,))
                        self.assertIsNone(climb_release.final_line_cleanup(db))
                    self.assertEqual(str(climb_release.final_line_cleanup(db)['id']), str(cleanup))
                    self.assertEqual(db.execute("SELECT count(*) n FROM climb_requirements WHERE id=ANY(%s)"
                        " AND state='pending' AND receipt IS NULL", ([r['id'] for r in lines_owed],)).fetchone()['n'], 2)
                with db.transaction(force_rollback=True):
                    self.check_final_line_repair(db, review, work, requirement['id'])
                self.assertEqual(climb_release.dispatch_final_question(db), f'unit:{review}:0')
                dispatched = db.execute('SELECT * FROM units WHERE id=%s', (review,)).fetchone()
                self.assertTrue(source_inference_order.admitted_at_dispatch(db, dispatched))
                db.execute('UPDATE climb_work SET blocker=%s WHERE id=%s', (Jsonb(['operator_held:line']), work))
                self.assertFalse(source_inference_order.admitted_at_dispatch(db, dispatched))
                db.execute('UPDATE climb_work SET blocker=%s WHERE id=%s', (Jsonb(['pending_work:line']), work))
                ticket = f'complete-climb:{work}:3'
                enqueue(db, 'complete_climb', ticket, [work, 3], queue='climbs', priority=100)
                from rockingest_engine import line_recovery_schedule
                line_recovery_schedule.reassess(db)
                self.assertEqual(db.execute('SELECT priority FROM dbos.workflow_status WHERE workflow_uuid=%s', (ticket,)).fetchone()['priority'], 100)
                proof = {'outcome': 'CLEANED', 'verificationId': str(review)}
                climb_requirements.finish(db, requirement['id'], 'verified', receipt={'preparation': proof})
                line_recovery_schedule.reassess(db)
                self.assertEqual(db.execute('SELECT priority FROM dbos.workflow_status WHERE workflow_uuid=%s', (ticket,)).fetchone()['priority'], 100)
                db.execute('UPDATE units SET completed_at=now(),receipt=%s WHERE id=%s',
                           (Jsonb({'outcome': 'CLEANED', 'preparation': proof}), review))
                with db.transaction(force_rollback=True), patch.dict(climb_release._cache, {'at': None}):
                    # The ordinary verifier can settle a neighbour's requirement
                    # even though that neighbour never took a priority photo turn.
                    from rockingest_engine import fairness_budget
                    db.execute("DELETE FROM audit WHERE resource_id=%s AND action=%s AND details->>'unitId'=%s",
                               (fairness_budget.RESOURCE, fairness_budget.PICK, str(review)))
                    db.execute("UPDATE climb_work SET state='pending' WHERE id=%s", (work,))
                    with db.transaction(force_rollback=True):
                        db.execute("UPDATE units SET input=jsonb_set(input,'{lines}','[]') WHERE id=%s", (review,))
                        line_recovery_schedule.reassess(db)
                        self.assertEqual(db.execute('SELECT priority FROM dbos.workflow_status WHERE workflow_uuid=%s',
                                                    (ticket,)).fetchone()['priority'], 100)
                    with db.transaction(force_rollback=True):
                        db.execute("UPDATE climb_work SET generation=4,queued_generation=2 WHERE id=%s", (work,))
                        line_recovery_schedule.reassess(db)
                        idle = db.execute('SELECT priority FROM dbos.workflow_status WHERE workflow_uuid=%s',
                                          (f'complete-climb:{work}:4',)).fetchone()
                        self.assertIsNotNone(idle)
                        self.assertEqual(idle['priority'], -1)
                    line_recovery_schedule.reassess(db)
                    self.assertEqual(db.execute('SELECT priority FROM dbos.workflow_status WHERE workflow_uuid=%s',
                                                (ticket,)).fetchone()['priority'], -1)
                line_recovery_schedule.reassess(db)
                self.assertEqual(db.execute('SELECT priority FROM dbos.workflow_status WHERE workflow_uuid=%s', (ticket,)).fetchone()['priority'], -1)


    def test_ink_repairs_share_turns_between_sources_and_photographs(self):
        from rockingest_engine import climb_release, climb_requirements, fairness_budget

        new_source, served_source = self.fixture(), self.fixture()
        with connect() as db, db.transaction(force_rollback=True):
            db.execute("UPDATE sources SET climb_workflow='requirements-v1' WHERE id=ANY(%s::uuid[])",
                       ([new_source['source'], served_source['source']],))
            db.execute("""INSERT INTO climb_work(id,source_id,version_id,subject_id,state)
                          VALUES(%s,%s,%s,%s,'imported')""", (uid(), served_source['source'], served_source['version'], uid()))

            def waiting_photo(source):
                work, subject, asset = uid(), uid(), uid()
                lines = [{'subjectId': subject, 'label': '1', 'points': [{'x': .1, 'y': .1}, {'x': .3, 'y': .4}]}]
                db.execute("""INSERT INTO climb_work(id,source_id,version_id,subject_id,state,generation,
                    completed_generation,queued_generation,blocker) VALUES(%s,%s,%s,%s,'blocked',2,2,2,'["pending_work:line"]')""",
                    (work, source['source'], source['version'], subject))
                version=source['version']
                line=climb_requirements.require(db,version,subject,'omission:line',{'climbId':subject})
                photo=climb_requirements.require(db,version,'photo:'+asset,'photo-preparation',
                    {'assetId':asset,'lines':lines,'displayPolicy':climb_topos.DISPLAY_POLICY})
                staged=climb_requirements.require(db,version,'asset:'+asset,'media-staging',{'assetId':asset})
                climb_requirements.attach(db,work,2,[photo],blocking=False)
                climb_requirements.attach(db,work,2,[line,staged])
                climb_requirements.finish(db,staged['id'],'verified',receipt={'assetId':asset})
                unit=add_unit(db,version,'climb_topo_verify','fair-ink:'+asset,
                              {'assetId':asset,'lines':lines,'topoVerification':{'stage':'ink_regions'}})
                return work, str(photo['id']), unit

            new, older, newer = waiting_photo(new_source), waiting_photo(served_source), waiting_photo(served_source)
            works=[new[0], older[0], newer[0]]

            def picked(photo, minutes):
                work, requirement, unit=photo
                db.execute("""INSERT INTO audit(resource_id,action,details,created_at)
                    VALUES(%s,%s,%s,now()-make_interval(mins=>%s))""",
                    (fairness_budget.RESOURCE, fairness_budget.PICK, Jsonb({'floor':climb_release.LINE_PHOTO_FLOOR,
                     'workId':work,'requirementId':requirement,'unitId':unit}), minutes))

            # Exercise the real shortlist and its ordering. Binding and admission of the
            # selected native unit are exercised by the independent whole-chain test.
            with patch.object(climb_release,'_photo_candidate',side_effect=lambda db,item,*args,**kwargs: str(item['work_id'])):
                def next_work(scope):
                    return climb_release._next_photo(db,scope,{},cleanup=False)
                with db.transaction(force_rollback=True):
                    initial = waiting_photo(served_source)
                    db.execute("""UPDATE units SET input=jsonb_set(input,'{topoVerification,stage}','"review"')
                        WHERE id=%s""", (initial[2],))
                    scope = [older[0], initial[0]]
                    self.assertEqual(next_work(scope), older[0], 'a fresh review waits behind the active crop')
                    db.execute("UPDATE units SET eligible_at=now()-interval '2 days' WHERE id=%s", (initial[2],))
                    self.assertEqual(next_work(scope), initial[0], 'an untried whole photo can take a crop turn')
                    with db.transaction(force_rollback=True):
                        db.execute("""UPDATE units SET input=jsonb_set(input,'{topoVerification,stage}','"ink_join"')
                            WHERE id=%s""", (older[2],))
                        self.assertEqual(next_work(scope), older[0], 'finish the joined review first')
                    picked(initial, 50)
                    self.assertEqual(next_work(scope), older[0], 'crop turns resume after an initial review')
                    db.execute("""UPDATE audit SET created_at=now()-interval '65 minutes' WHERE resource_id=%s AND action=%s
                        AND details->>'unitId'=%s""", (fairness_budget.RESOURCE, fairness_budget.PICK, str(initial[2])))
                    self.assertEqual(next_work(scope), initial[0])
                picked(older,240)
                picked(newer,200)
                picked(new,45)
                self.assertEqual(next_work(works),older[0])
                picked(older,40)
                self.assertEqual(next_work(works),new[0])
                picked(new,35)
                self.assertEqual(next_work(works),newer[0])
                self.assertEqual(next_work([new[0]]),new[0])
                db.execute("""UPDATE units SET input=jsonb_set(input,'{topoVerification,stage}','"review"')
                    || jsonb_build_object('previousVerificationId',%s::text) WHERE id=%s""",(uid(),new[2]))
                self.assertEqual(next_work(works),new[0])

    def check_final_line_repair(self, db, review_id, work, requirement):
        from rockingest_engine import climb_release, climb_topo_review, topo_ink_regions
        from rockingest_engine.db import enqueue

        def unit(identifier):
            return db.execute('SELECT * FROM units WHERE id=%s', (identifier,)).fetchone()

        def admission(step, *, ordinary=False):
            workflow = f"unit:{step['id']}:{step['attempt']}"
            with db.transaction(force_rollback=True):
                if ordinary:
                    db.execute('UPDATE units SET workflow_id=%s WHERE id=%s', (workflow, step['id']))
                    enqueue(db, 'unit', workflow, [str(step['id']), step['attempt']], queue='inference', priority=9)
                self.assertEqual(climb_release.dispatch_final_question(db), workflow)
                self.assertEqual(db.execute('SELECT priority FROM dbos.workflow_status WHERE workflow_uuid=%s',
                                           (workflow,)).fetchone()['priority'], climb_release.ONE_ANSWER_PRIORITY)
                self.assertTrue(climb_release.photo_admitted(db, unit(step['id'])))
                self.assertIsNone(climb_release.dispatch_final_question(db))

        review = unit(review_id)
        verdict = {'outcome': 'UNRESOLVED', 'reason': 'Printed ink remains', 'linesRegistered': True,
                   'rockPhotograph': True, 'provider': {'attemptId': uid()}}
        climb_topos.commit(db, review, verdict)
        plan = unit(unit(review_id)['receipt']['localizationId'])
        with db.transaction(force_rollback=True):
            db.execute("UPDATE units SET receipt=receipt-'localizationId' WHERE id=%s", (review_id,))
            self.assertIsNone(climb_release.dispatch_final_question(db))
        admission(plan)
        climb_topos.commit(db, plan, {'reason': 'Printed label', 'regions': [
            {'left': .1, 'top': .1, 'right': .18, 'bottom': .18, 'reason': 'Ink'}], 'provider': {}})
        parts = unit(plan['id'])['receipt']['parts']
        self.assertEqual(len(parts), 1)
        part = unit(parts[0])
        admission(part, ordinary=True)
        with db.transaction(force_rollback=True):
            from rockingest_engine.db import audit
            db.execute("UPDATE units SET attempt=attempt+1,error_code='topo_ink_region_reask' WHERE id=%s",
                       (part['id'],))
            self.assertIsNone(climb_release.dispatch_final_question(db))
            audit(db, None, topo_ink_regions.REJECTED, part['id'], {'attempt': part['attempt'], 'round': 1})
            admission(unit(part['id']))
        climb_topos.commit(db, part, {'reason': 'Label stroke', 'remainingInk': [{'reason': 'Ink',
            'points': [{'x': .1, 'y': .1}, {'x': .4, 'y': .1}, {'x': .4, 'y': .4}, {'x': .1, 'y': .4}]}],
            'provider': {}})
        join = db.execute("SELECT * FROM units WHERE version_id=%s AND kind='climb_topo_verify' AND input_key=%s",
                          (review['version_id'], topo_ink_regions.keys(review['input_key'])[1])).fetchone()
        admission(join)
        climb_topos.commit(db, join, topo_ink_regions.combine(db, join))
        self.assertEqual(unit(join['id'])['receipt']['repairStatus'], 'queued')
        self.assertEqual(db.execute('SELECT state FROM climb_requirements WHERE id=%s',
                                    (requirement,)).fetchone()['state'], 'pending')
        self.assertIsNone(climb_release.dispatch_final_question(db))
        db.execute('UPDATE sources s SET auto_publish=true FROM versions v WHERE v.id=%s AND v.source_id=s.id',
                   (review['version_id'],))
        with db.transaction(force_rollback=True):
            db.execute("UPDATE climb_work SET blocker='[\"operator_held:line\"]' WHERE id=%s", (work,))
            self.assertIsNone(climb_release.final_line_cleanup(db))
        correction = climb_release.final_line_cleanup(db)
        self.assertEqual(correction['input']['previousVerificationId'], str(join['id']))
        # The CPU result can only feed a fresh, independent whole-image review.
        cleaned = review['input']['result']
        data = {**correction['input'], 'result': cleaned, 'cleanupId': str(correction['id']),
                'images': [correction['input']['imageBlob'], cleaned['imageBlob']]}
        db.execute('UPDATE units SET receipt=%s,completed_at=now() WHERE id=%s', (Jsonb(cleaned), correction['id']))
        fresh = unit(add_unit(db, review['version_id'], 'climb_topo_verify', correction['input_key'],
            climb_topo_review.input_for(data, correction['input']['cleanupRootKey'], correction['input_key'])))
        admission(fresh)
        self.assertIsNone(climb_release.final_line_cleanup(db))
        self.assertEqual(db.execute('SELECT state FROM climb_requirements WHERE id=%s',
                                    (requirement,)).fetchone()['state'], 'pending')
        climb_topos.commit(db, fresh, {**verdict, 'outcome': 'CLEANED', 'reason': 'Label removed'})
        proof = unit(fresh['id'])['receipt']['preparation']
        self.assertEqual(proof['verificationId'], str(fresh['id']))
        self.assertEqual(proof['cleanupId'], str(correction['id']))

    def check_final_quota_reentry(self, db, unit, dispatch):
        blocked, alternate = uid(), uid()
        options=[{'provider':provider,'accessType':'subscription','model':'fixture'} for provider in ('anthropic','xai')]
        accounts=[{'id':identifier,'provider':choice['provider'],'access_type':'subscription',
                   'enabled':True,'credential_file':'/fixture/unused'} for identifier,choice in zip((blocked,alternate),options)]
        settings={'connections':accounts,'routing':{'tasks':{
            'topo_verification':{'primary':options[0],'fallbacks':options[1:]}}}}
        db.execute('UPDATE settings SET configuration=%s WHERE id=1',(Jsonb(settings),))
        db.execute("UPDATE units SET attempt=2,error_code='subscription_rate_limited',eligible_at=now()-interval '3 minutes' WHERE id=%s",(unit,))
        db.execute("""INSERT INTO provider_admissions(work_id,attempt,unit_attempt_at_request,task,needs_vision,
            quality_first,route_offset,connection_id,state,finished_at)
            VALUES(%s,1,1,'topo_verification',true,false,0,%s,'finished',now())""",(unit,blocked))
        self.assertIsNone(dispatch(db), 'a finished admission without the exact failed call is not quota proof')
        db.execute("""INSERT INTO agent_attempts(id,unit_id,attempt,task,connection_id,provider,model,settings_revision,
            reasoning_settings,prompt_sha256,state,error_code,finished_at)
            VALUES(%s,%s,0,'topo_verification',%s,'anthropic','fixture',1,'{}',%s,
                'failed','subscription_rate_limited',now())""",(uid(),unit,blocked,'a'*64))
        self.assertIsNone(dispatch(db), 'an old failed attempt does not reopen this work')
        db.execute('UPDATE agent_attempts SET attempt=1 WHERE unit_id=%s',(unit,))
        db.execute("""INSERT INTO cooldowns(key,until_at,reason) VALUES
            (%s,now()+interval '1 hour','subscription_rate_limited'),
            (%s,now()+interval '1 hour','subscription_rate_limited')""",('provider:'+blocked,'provider:'+alternate))
        self.assertIsNone(dispatch(db), 'all routes cooled, keep the priority seat open')
        db.execute('DELETE FROM cooldowns WHERE key=%s',('provider:'+alternate,))
        with db.transaction(force_rollback=True):
            db.execute("UPDATE units SET retry_at=now()-interval '2 seconds' WHERE id=%s",(unit,))
            self.assertIsNone(dispatch(db), 'ordinary retry has not released the request')
        with db.transaction(force_rollback=True):
            db.execute('UPDATE provider_admissions SET unit_attempt_at_request=0 WHERE work_id=%s',(unit,))
            self.assertIsNone(dispatch(db), 'provider admission must match the prior unit attempt')
        self.assertEqual(dispatch(db),f'unit:{unit}:2')
        self.assertIsNone(dispatch(db), 'only one queued priority seat')
        self.assertIsNotNone(db.execute('SELECT 1 FROM cooldowns WHERE key=%s AND until_at>now()',
                                        ('provider:'+blocked,)).fetchone())

    def test_old_trace_failure_retries_technical_cleanup_before_reopening_source_evidence(self):
        from rockingest_engine import topo_cleanup_recovery as recovery
        f=self.fixture();root='old-trace-'+uid()
        original={'assetId':uid(),'imageBlob':f['sha'],'originalSha256':f['sha'],'subjectIds':[f['subject']],
                  'sourcePages':[1],'lines':[]}
        cleaned={'imageBlob':f['sha'],'height':400,'width':600,'lines':[],'attempted':True,'maskOutcome':'INK_REMOVED'}
        verdict={'outcome':'UNRESOLVED','reason':'Recovered line shortcuts the printed bend',
                 'linesRegistered':False,'rockPhotograph':True,'remainingInk':[]}
        with connect() as db:
            cleanup=add_unit(db,f['version'],'climb_topo_cleanup',root,original)
            db.execute('UPDATE units SET receipt=%s WHERE id=%s',(Jsonb(cleaned),cleanup))
            verify=add_unit(db,f['version'],'climb_topo_verify',root,
                            {**original,'cleanupId':str(cleanup),'result':cleaned,'images':[f['sha'],f['sha']]})
            unit=db.execute('SELECT * FROM units WHERE id=%s',(verify,)).fetchone()
            with patch('rockingest_engine.climb_recovery.recheck_photo') as recheck:
                climb_topos.commit(db,unit,verdict);recheck.assert_not_called()
            saved=db.execute('SELECT receipt FROM units WHERE id=%s',(verify,)).fetchone()['receipt']
            self.assertNotIn('preparation',saved)
            recovery.recover_tracing(db,f['version'],root);recovery.recover_tracing(db,f['version'],root)
            retries=db.execute("SELECT input FROM units WHERE version_id=%s AND kind='climb_topo_cleanup' AND input_key=%s",
                               (f['version'],recovery.repair_key(root,1))).fetchall()
            self.assertEqual(len(retries),1);self.assertEqual(retries[0]['input']['imageBlob'],f['sha'])
            self.assertEqual(db.execute('SELECT receipt FROM units WHERE id=%s',(verify,)).fetchone()['receipt'],saved)
            # A failure after the fixed tracer still requires source review.
            from rockingest_engine.topo_repair import LINE_TRACING_RECIPE
            current={**cleaned,'lineTracingRecipe':LINE_TRACING_RECIPE}
            db.execute('UPDATE units SET receipt=%s WHERE id=%s',(Jsonb(current),cleanup))
            unit['input']={**unit['input'],'result':current}
            with patch('rockingest_engine.climb_recovery.recheck_photo') as recheck:
                climb_topos.commit(db,unit,verdict);recheck.assert_called_once()

    def test_legacy_unresolved_topo_is_reverified_once_without_overwriting_receipts(self):
        from rockingest_engine import topo_cleanup_recovery as recovery
        f=self.fixture();root='legacy-topo-'+uid()
        verdict={'outcome':'UNRESOLVED','reason':'Printed number remains',
                 'linesRegistered':True,'rockPhotograph':True}
        data={'assetId':uid(),'cleanupId':uid(),'result':{'imageBlob':f['sha']}}
        with connect() as db:
            identifier=add_unit(db,f['version'],'climb_topo_verify',root,data)
            db.execute('UPDATE units SET receipt=%s WHERE id=%s',(Jsonb(verdict),identifier))
            recovery.recover_legacy(db,f['version'],root);recovery.recover_legacy(db,f['version'],root)
            old=db.execute('SELECT receipt FROM units WHERE id=%s',(identifier,)).fetchone()
            self.assertEqual(old['receipt'],verdict)
            new=db.execute("SELECT input FROM units WHERE version_id=%s AND kind='climb_topo_verify' AND input_key=%s",
                           (f['version'],recovery.repair_key(root,'review'))).fetchall()
            self.assertEqual(len(new),1);self.assertEqual(new[0]['input']['cleanupRootKey'],root)

    def candidate(self,f,photos=()):
        with connect() as db:
            rows=assembly.approved_rows(db,f['version'])
            version=db.execute('SELECT * FROM versions WHERE id=%s',(f['version'],)).fetchone()
        owner={'sourceId':f['source'],'records':[],'boundaryRecords':[],'aliases':[],'heads':[],'imports':[]}
        raw=[{'sequence':i+1,'receivedAt':r['created_at'].isoformat(),'fact':{**r['payload'],'approval':{'kind':'fact_decision'}}} for i,r in enumerate(rows)]
        candidates=assembly.compiler('assemble',{'sourceId':f['source'],'rows':raw,'snapshot':owner,
            'settledSubjectIds':sorted({r['payload']['sourceSubjectId'] for r in rows}),'pendingMediaSubjects':[],'photos':list(photos)})
        candidate=next(c for c in candidates if c['subjectId']==f['subject'])
        candidate['evidenceRevisionIds']=sorted(str(r['revision_id']) for r in rows)
        candidate['mediaSha256']=fact_revisions.wire_digest(list(photos))
        return version,rows,owner,candidate

    def receive_pending_partial(self, db, version_id, owner):
        """Advance the isolated owner head after it verifies and accepts a waiting revision.

        Rules 5 never delivers a partial climb, so a waiting revision is always complete."""
        row = db.execute("""SELECT * FROM climb_outbox WHERE version_id=%s
            AND state IN ('pending','waiting')""", (version_id,)).fetchone()
        if row is None:
            return None
        payload = row['payload']
        details = payload['records'][0]['fields']['climb']
        self.assertNotIn('processing', details)
        with patch.object(assembly, 'snapshot', return_value=owner):
            proof = assembly.proof(db, {'schemaVersion': 1, 'contract': 'rocksuite.climb-seal.request.v1',
                'idempotencyKey': str(row['id']), 'payloadSha256': row['payload_sha256']}, recent=False)
        self.assertEqual(proof['payloadSha256'], row['payload_sha256'])
        receipt = {'schemaVersion': 1, 'contract': 'rocksuite.climb-receipt.v1', 'id': uid(),
            **{k: payload[k] for k in ('idempotencyKey', 'climbId', 'revisionId', 'revision', 'operation')},
            'payloadSha256': row['payload_sha256'], 'complete': False,
            'receivedAt': '2026-11-17T00:00:00Z', 'through': str(payload['revision'])}
        assembly.accepted(db, row, receipt)
        head = {'climb_id': payload['climbId'], 'revision': payload['revision'], 'revision_id': payload['revisionId'],
                'operation': payload['operation'], 'context_ids': [r['id'] for r in payload['records'] if r['id'] != payload['climbId']]}
        owner['heads'] = [h for h in owner['heads'] if h['climb_id'] != head['climb_id']] + [head]
        return row

    def ready(self):
        f=self.fixture();version,rows,owner,candidate=self.candidate(f)
        omissions=[{'element':element,'reason':'Synthetic independently verified absence','sourceDocumentId':f['version'],
            'sourceSha256':f['sha'],'assessmentId':uid(),'evidenceSha256':f['sha']} for element in candidate['missing']]
        with connect() as db,patch.object(assessment,'omissions',return_value=omissions):
            assembly.persist_candidate(db,version,candidate,rows,owner)
            row=db.execute('SELECT * FROM climb_outbox WHERE version_id=%s',(f['version'],)).fetchone()
        self.assertIsNotNone(row)
        return f,version,owner,row

    def test_accepted_revisions_lift_a_hidden_record_above_the_owners_withdrawal(self):
        f,version,owner,row=self.ready()
        payload=row['payload']
        receipt={'schemaVersion':1,'contract':'rocksuite.climb-receipt.v1','id':uid(),
            **{k:payload[k] for k in ('idempotencyKey','climbId','revisionId','revision','operation')},
            'payloadSha256':row['payload_sha256'],'complete':True,'receivedAt':'2026-11-19T00:00:00Z','through':str(payload['revision'])}
        with connect() as db:
            assembly.accepted(db,row,receipt)
            owner['heads']=[{'climb_id':payload['climbId'],'revision':payload['revision'],'revision_id':payload['revisionId'],
                'operation':'UPSERT','context_ids':[r['id'] for r in payload['records'] if r['id']!=payload['climbId']]}]
            sent={r['id']:r['revision'] for r in payload['records'] if 'referenceRevision' not in r}
            stored={r['record_id']:r['accepted_revision'] for r in db.execute(
                'SELECT record_id,accepted_revision FROM climb_record_revisions WHERE source_id=%s',(f['source'],)).fetchall()}
            self.assertEqual({k:stored[k] for k in sent},sent)
        # The isolated owner never shows these records, as after it withdraws them.
        candidate=self.candidate(f)[3]
        omissions=[{'element':element,'reason':'Synthetic independently verified absence','sourceDocumentId':f['version'],
            'sourceSha256':f['sha'],'assessmentId':uid(),'evidenceSha256':f['sha']} for element in candidate['missing']]
        with connect() as db,patch.object(assessment,'omissions',return_value=omissions):
            assembly.persist_candidate(db,version,candidate,assembly.approved_rows(db,f['version']),owner)
            again=db.execute("SELECT * FROM climb_outbox WHERE version_id=%s AND state='pending'",(f['version'],)).fetchone()
        self.assertIsNotNone(again)
        self.assertEqual({r['id']:r['revision'] for r in again['payload']['records'] if 'referenceRevision' not in r},
                         {k:v+2 for k,v in sent.items()})

    def test_a_climb_waits_while_its_sector_has_no_established_access(self):
        from rockingest_engine import climb_preparation
        f,version,owner,row=self.ready()
        candidate=self.candidate(f)[3]
        omissions=[{'element':element,'reason':'Synthetic independently verified absence','sourceDocumentId':f['version'],
            'sourceSha256':f['sha'],'assessmentId':uid(),'evidenceSha256':f['sha']} for element in candidate['missing']]
        self.access_gate.stop()
        try:
            with connect() as db,patch.object(assessment,'omissions',return_value=omissions):
                db.execute("UPDATE climb_outbox SET state='superseded' WHERE version_id=%s",(f['version'],))
                assembly.persist_candidate(db,version,candidate,assembly.approved_rows(db,f['version']),owner)
                held=db.execute("SELECT candidate FROM climb_assemblies WHERE version_id=%s AND climb_id=%s ORDER BY created_at DESC LIMIT 1",
                                (f['version'],candidate['id'])).fetchone()['candidate']
                self.assertTrue([e for e in held['errors'] if e.startswith('sector_access_incomplete:approach,parking,parking_connection')
                                 and e.endswith(':'+candidate['access']['sectorId'])],held['errors'])
                self.assertIsNone(db.execute("SELECT 1 FROM climb_outbox WHERE version_id=%s AND state='pending'",(f['version'],)).fetchone())
        finally:
            self.access_gate.start()

    def test_reviewed_input_keeps_source_subject_and_current_approval_scope(self):
        f=self.fixture();neighbor=self.fixture(f);unrelated=self.fixture()
        with connect() as db:
            rows=assembly.approved_rows(db,f['version'])
            self.assertEqual({r['payload']['sourceSubjectId'] for r in rows},
                {f['subject'],f['rock'],neighbor['subject'],neighbor['rock'],f['sector'],f['area'],f['region']})
            self.assertNotIn(unrelated['subject'],{r['payload']['sourceSubjectId'] for r in rows})
            scoped=assembly.approved_rows(db,f['version'],[f['subject']])
            self.assertEqual(len(scoped),3)
            self.assertTrue(all(r['payload']['citation']['sourceText']=='' and r['payload']['citation']['locator']=={} for r in scoped))
            name=next(r for r in scoped if r['payload']['field']=='name')
            db.execute("UPDATE deliveries SET state='revoked' WHERE id=%s",(name['request_id'],))
            self.assertEqual({r['payload']['field'] for r in assembly.approved_rows(db,f['version'],[f['subject']])},{'location_description','subject_relation'})
            db.execute('UPDATE facts SET superseded=true WHERE id=%s',(neighbor['fact']['id'],))
            self.assertEqual({r['payload']['field'] for r in assembly.approved_rows(db,f['version'],[neighbor['subject']])},{'location_description','subject_relation'})

    def test_reviewed_input_keeps_batch_authorization_and_latest_approved_revisions(self):
        from rockingest_engine import place_positions
        f=self.fixture()
        with connect() as db:
            before=assembly.approved_rows(db,f['version'],[f['subject']])
            version=db.execute('SELECT * FROM versions WHERE id=%s',(f['version'],)).fetchone()
            facts=db.execute('SELECT * FROM facts WHERE subject_key=%s ORDER BY id',(f['subject'],)).fetchall()
            updated=[]
            for fact in facts:
                revision=db.execute('SELECT observation_id FROM source_fact_revisions WHERE id=%s',
                                    (fact['delivery_revision_id'],)).fetchone()
                fact_revisions.materialize(db,fact,subject_id=f['subject'],observation=str(revision['observation_id']),successor=True)
                updated.append(db.execute('SELECT * FROM facts WHERE id=%s',(fact['id'],)).fetchone())
            # An unapproved successor must not erase the approved predecessor.
            self.assertEqual(assembly.approved_rows(db,f['version'],[f['subject']]),before)
            request=place_positions.deliver(db,version,updated,'Synthetic batch approval')
            rows=assembly.approved_rows(db,f['version'],[f['subject']])
            self.assertEqual(len(rows),len(before))
            self.assertEqual({str(r['request_id']) for r in rows},{str(request)})
            self.assertTrue(all(r['automatic'] for r in rows))
            self.assertEqual({r['revision_id'] for r in rows},{r['delivery_revision_id'] for r in updated})
            self.assertEqual(len({r['authorization_id'] for r in rows}),1)
            db.execute("UPDATE deliveries SET state='revoked' WHERE id=%s",(request,))
            self.assertEqual(assembly.approved_rows(db,f['version'],[f['subject']]),before)

    def test_failed_source_defers_without_blocking_other_sources_or_claiming_completion(self):
        f=self.fixture();other=self.fixture()
        with connect() as db:
            for version in (f['version'],other['version']):
                assembly.request(db,version)
            generation=db.execute('SELECT generation FROM climb_assembly_requests WHERE version_id=%s',
                                  (f['version'],)).fetchone()['generation']
        step=inspect.unwrap(assembly.assemble_once)
        with patch.object(assembly,'assemble',side_effect=[psycopg.errors.QueryCanceled('synthetic timeout'),None]) as run, \
             patch.object(assembly,'enqueue') as enqueue:
            step(f['version'],generation)
            step(other['version'],1)
            self.assertEqual(run.call_count,2)
            self.assertEqual(enqueue.call_count,1)
            self.assertEqual(enqueue.call_args.args[1],'assemble_climbs')
            self.assertEqual(enqueue.call_args.args[3],[f['version'],generation])
            self.assertEqual(enqueue.call_args.kwargs,{'queue':'delivery','delay':60})
        with connect() as db:
            self.assertEqual(db.execute('SELECT completed_generation FROM climb_assembly_requests WHERE version_id=%s',
                                        (f['version'],)).fetchone()['completed_generation'],0)
            self.assertIsNone(db.execute('SELECT 1 FROM climb_outbox WHERE version_id=%s',(f['version'],)).fetchone())
            event=db.execute("SELECT details FROM audit WHERE resource_id=%s AND action='rocksuite.assembly.deferred'",
                             (f['version'],)).fetchone()
            self.assertEqual(event['details']['reason'],'QueryCanceled')
            assembly.request(db,f['version'])
        # A superseded generation must not schedule a stale retry.
        with patch.object(assembly,'assemble',side_effect=ValueError('synthetic stale failure')), \
             patch.object(assembly,'enqueue') as enqueue:
            step(f['version'],generation)
            enqueue.assert_not_called()

    def test_retained_native_checks_keep_their_original_dependency_policy(self):
        from test_interpretation_v2 import sample
        packet,graph=sample();packet['dependencyPolicy']='direct-feature-support-v1'
        with patch.object(knowledge,'DEPENDENCY_POLICY','direct-feature-support-v1'):
            original=knowledge.dependencies(graph,packet)
        self.assertEqual(knowledge.dependencies(graph,packet),original)
        changed=copy.deepcopy(graph);changed['entities'][0]['name']='A different supported name'
        self.assertNotEqual(knowledge.dependencies(changed,packet),original)
        current={**packet,'dependencyPolicy':knowledge.DEPENDENCY_POLICY}
        self.assertNotEqual(knowledge.dependencies(graph,current),original)

    def test_only_valid_climbs_enter_outbox_and_internal_fact_receipts_are_not_imports(self):
        f,version,owner,row=self.ready()
        self.assertEqual(row['payload']['contract'],'rocksuite.source-contribution.v2')
        self.assertNotIn('facts',row['payload'])
        self.assertEqual(len(row['payload']['records']),5)
        self.assertEqual({o['element'] for o in row['payload']['records'][0]['fields']['climb']['omissions']},{'photograph','line'})
        malformed={**row['payload'],'idempotencyKey':uid(),'facts':[]}
        with connect() as db:
            with self.assertRaises(ValueError):assembly.queue(db,version,malformed,owner)
            self.assertEqual(db.execute('SELECT count(*) n FROM climb_outbox WHERE source_id=%s',(f['source'],)).fetchone()['n'],1)
            self.assertEqual(db.execute('SELECT state FROM deliveries WHERE version_id=%s',(f['version'],)).fetchone()['state'],'reviewed')

    def test_retracting_a_name_does_not_withdraw_an_unnamed_located_climb(self):
        f=self.fixture();_,rows,_,_=self.candidate(f)
        for row in rows:
            if row['payload']['field']=='name':row['payload']['operation']='retract'
        self.assertEqual(assembly.retracted_climbs(rows),{})
        for row in rows:row['payload']['operation']='retract'
        self.assertEqual(set(assembly.retracted_climbs(rows)),{f['subject']})

    def test_unnamed_climbs_queue_and_climbs_without_whereabouts_wait(self):
        # Rules 5: a missing name is a verified gap; a climb still needs source-supported whereabouts.
        for named,located,expected in [(False,True,True),(True,False,False)]:
            with self.subTest(named=named,located=located):
                f=self.fixture(named=named,located=located);version,rows,owner,candidate=self.candidate(f)
                omissions=[{'element':element,'reason':'Synthetic verified absence','sourceDocumentId':f['version'],
                    'sourceSha256':f['sha'],'assessmentId':uid(),'evidenceSha256':f['sha']} for element in candidate['missing']]
                with connect() as db,patch.object(assessment,'omissions',return_value=omissions):
                    assembly.persist_candidate(db,version,candidate,rows,owner)
                    row=db.execute('SELECT payload FROM climb_outbox WHERE version_id=%s',(f['version'],)).fetchone()
                    self.assertEqual(row is not None,expected)
                    status=climb_reporting.summary(db,f['source'],f['version'])
                    self.assertIsNone(status['imported'])  # No authoritative reconciliation yet.
                    self.assertEqual(status['pendingAssembly'],0 if expected else 1,status)
                    if row:
                        climb=row['payload']['records'][0]['fields']
                        self.assertEqual(bool(climb['name']),named)
                        self.assertEqual(climb['spatial']['point'] is not None,located)
                        self.assertEqual('name' in [o['element'] for o in climb['climb']['omissions']],not named)
                        self.assertTrue(all(climb['climb'][level] for level in ('sectorId','areaId','regionId')))

    def test_unfinished_required_review_keeps_the_climb_pending_with_nothing_delivered(self):
        f=self.fixture();version,rows,owner,candidate=self.candidate(f)
        other=self.fixture(f)
        with connect() as db:
            db.execute('UPDATE facts SET ready=false WHERE id=%s',(f['fact']['id'],))
            self.assertFalse(assembly.processing_gate(db,f['version'],[f['subject']]))
            self.assertTrue(assembly.processing_gate(db,other['version'],[other['subject']]))
            assembly.persist_candidate(db,version,candidate,rows,owner)
            # Rules 5: the unfinished review keeps the climb pending; nothing is delivered meanwhile.
            self.assertIsNone(db.execute('SELECT payload FROM climb_outbox WHERE version_id=%s',(f['version'],)).fetchone())
            saved=db.execute('SELECT state,candidate FROM climb_assemblies WHERE version_id=%s',(f['version'],)).fetchone()
            self.assertEqual(saved['state'],'pending')
            self.assertIn('required_processing_pending',saved['candidate']['errors'])

    def test_rock_recovery_waits_for_the_climbs_existing_review_without_reopening_ancestors(self):
        f=self.fixture();version,rows,owner,candidate=self.candidate(f)
        candidate['errors']=['physical_rock_unresolved','unfinished_subject:'+f['subject']]
        with connect() as db,patch('rockingest_engine.climb_recovery.recheck_rock') as recheck:
            assembly.persist_candidate(db,version,candidate,rows,owner)
            recheck.assert_not_called()
            candidate['errors']=['physical_rock_unresolved','unfinished_subject:'+f['rock']]
            assembly.persist_candidate(db,version,candidate,rows,owner)
            recheck.assert_called_once()
            self.assertEqual(db.execute('SELECT count(*) n FROM climb_outbox WHERE version_id=%s',(f['version'],)).fetchone()['n'],0)

    def test_parent_conflict_requests_recovery_and_never_enters_outbox(self):
        f=self.fixture();version,rows,owner,candidate=self.candidate(f)
        candidate['errors']=['source_parent_conflict:'+f['rock'],'unfinished_subject:'+f['rock']]
        with connect() as db,patch('rockingest_engine.climb_recovery.recheck_ancestry') as recheck:
            assembly.persist_candidate(db,version,candidate,rows,owner)
            recheck.assert_called_once_with(db,version['id'],candidate,rows)
            self.assertIsNone(db.execute('SELECT 1 FROM climb_outbox WHERE version_id=%s',(f['version'],)).fetchone())
            self.assertEqual(db.execute('SELECT state FROM climb_assemblies WHERE version_id=%s',(f['version'],)).fetchone()['state'],'pending')

    def test_sealed_delivery_cannot_be_rewritten_deleted_or_truncated(self):
        _,_,_,row=self.ready()
        for sql,params in [
            ("UPDATE climb_outbox SET payload=payload||'{\"facts\":[]}' WHERE id=%s",(row['id'],)),
            ('DELETE FROM climb_outbox WHERE id=%s',(row['id'],)),
            ('TRUNCATE climb_outbox',()),
        ]:
            with self.assertRaises(psycopg.Error),connect() as db:db.execute(sql,params)
        with connect() as db:
            self.assertEqual(db.execute('SELECT payload FROM climb_outbox WHERE id=%s',(row['id'],)).fetchone()['payload'],row['payload'])

    def test_native_discovery_holds_its_page_then_readiness_is_scoped_to_each_climb(self):
        f=self.fixture();other=self.fixture(f);identifier=uid()
        with connect() as db:
            db.execute("INSERT INTO interpretation_runs(version_id,recipe,state) VALUES(%s,'synthetic','active')",(f['version'],))
            db.execute('''INSERT INTO interpretation_units(id,version_id,source_key,evidence_blob,page_ids,ordinal)
                VALUES(%s,%s,'synthetic',%s,%s,1)''',(identifier,f['version'],blobs.put(b'{}'),Jsonb([f['page']])))
            self.assertFalse(assembly.processing_gate(db,f['version'],[f['subject']]))
            packet={'targets':['image'],'anchors':[]}
            db.execute("UPDATE interpretation_units SET revision_id=%s,evidence_blob=%s WHERE id=%s",
                       (uid(),blobs.put(json.dumps(packet).encode()),identifier))
            graph={'entities':[{'id':ref,'kind':'problem','name':ref,'label':'','parentId':None,
                'evidence':['image'],'definitionEvidence':['image']} for ref in ('one','two')],
                'claims':[],'coverage':[],'features':[{'id':'photo','kind':'rock_photo','subjectIds':['one'],
                    'anchorId':'image','relatedFeatures':[]}]}
            checks={'entity:one':'accepted','feature:photo':'accepted','coverage:image':'accepted','entity:two':'pending'}
            with patch('rockingest_engine.interpretation.graph_for',return_value=graph), \
                 patch('rockingest_engine.interpretation.check_status',return_value=({},checks)), \
                 patch('rockingest_engine.interpretation_publish.projected_identities',return_value={'one':{'key':f['subject']},'two':{'key':other['subject']}}):
                self.assertTrue(assembly.processing_gate(db,f['version'],[f['subject']]))
                self.assertFalse(assembly.processing_gate(db,f['version'],[other['subject']]))
                checks['feature:photo']='pending'
                self.assertFalse(assembly.processing_gate(db,f['version'],[f['subject']]))

    def test_context_reference_holds_its_child_without_reopening_the_shared_parent(self):
        parent=self.fixture();child=self.fixture(parent);identifier=uid()
        packet={'targets':['image'],'anchors':[],'definitionPolicy':knowledge.DEFINITION_POLICY}
        graph={'entities':[
            {'id':'area','kind':'area','name':'Shared area','label':'','parentId':None,
             'evidence':['context'],'definitionEvidence':['context']},
            {'id':'child','kind':'problem','name':'Current climb','label':'','parentId':'area',
             'evidence':['image'],'definitionEvidence':['image']}],
            'claims':[],'coverage':[],'features':[{'id':'photo','kind':'rock_photo','subjectIds':['child'],
                'anchorId':'image','relatedFeatures':[]}]}
        checks={'entity:area':'pending','entity:child':'accepted','feature:photo':'accepted','coverage:image':'accepted'}
        with connect() as db:
            db.execute("INSERT INTO interpretation_runs(version_id,recipe,state) VALUES(%s,'synthetic','active')",(parent['version'],))
            db.execute('''INSERT INTO interpretation_units(id,version_id,source_key,evidence_blob,page_ids,ordinal,revision_id)
                VALUES(%s,%s,'synthetic:context',%s,%s,1,%s)''',
                (identifier,parent['version'],blobs.put(json.dumps(packet).encode()),Jsonb([parent['page']]),uid()))
            with patch('rockingest_engine.interpretation.graph_for',return_value=graph), \
                 patch('rockingest_engine.interpretation.check_status',return_value=({},checks)), \
                 patch('rockingest_engine.interpretation_publish.projected_identities',return_value={
                     'area':{'key':parent['subject']},'child':{'key':child['subject']}}):
                def ready(subject):return assembly.processing_gate(db,parent['version'],[subject])
                self.assertTrue(ready(parent['subject']))
                self.assertFalse(ready(child['subject']),'The child still needs its own verified parent closure')
                checks['entity:area']='accepted'
                self.assertTrue(ready(child['subject']))
                checks['feature:photo']='pending'
                self.assertFalse(ready(child['subject']))
                self.assertTrue(ready(parent['subject']))
                # Actual new parent observations still reopen the parent.
                graph['claims'].append({'id':'where','subjectId':'area','field':'whereabouts','evidence':['image'],
                                        'targetId':None,'featureId':None})
                self.assertFalse(ready(parent['subject']))
                graph['claims'].clear();graph['entities'][0]['definitionEvidence']=['image']
                checks['entity:area']='pending'
                self.assertFalse(ready(parent['subject']))

    def test_photo_crop_and_both_lines_bind_to_the_exact_rendered_bytes(self):
        f=self.fixture();output=io.BytesIO()
        Image.new('RGB',(101,79),(120,130,140)).save(output,'PNG')
        original=blobs.put(output.getvalue())
        with connect() as db:
            db.execute('UPDATE pages SET image_blob=%s WHERE id=%s',(original,f['page']))
        common={'imageSha256':original,'meaning':'Synthetic original rock photograph'}
        self.add_fact(f,'rock_photo',{**common,'geometry':{'type':'box','points':[{'x':.13,'y':.17},{'x':.83,'y':.91}]}})
        for label in ('first','second'):
            self.add_fact(f,'topo_line',{**common,'label':label,'geometry':{'type':'polyline','points':[{'x':.25,'y':.4},{'x':.7,'y':.8}]}})
        with connect() as db:
            attachments=assets.attachments(db,f['version'],True)
            self.assertEqual(len(attachments),1)
            attached=attachments[0];self.assertNotIn('unavailable',attached)
            self.assertEqual(len(attached['drawings']),2)
            asset=db.execute('SELECT * FROM climb_media_assets WHERE asset_id=%s',(attached['assetId'],)).fetchone()
            with Image.open(io.BytesIO(blobs.read(asset['image_blob']))) as photo:
                self.assertEqual(photo.size,(71,59));self.assertEqual(photo.format,'JPEG')
            for line in attached['drawings']:
                self.assertEqual(line['photoId'],attached['assetId']);self.assertEqual(line['photoSha256'],asset['sha256'])
                self.assertAlmostEqual(line['points'][0]['x'],(.25*101-13)/71)
                self.assertAlmostEqual(line['points'][0]['y'],(.4*79-13)/59)
            # The bytes still need a receiver receipt before a climb can promise them.
            self.assertEqual(assets.photos(db,f['version']),([],[f['subject']]))
            self.assertEqual(assets.attachments(db,f['version'],True),attachments)

    def test_pdf_panel_crop_uses_exact_raster_and_keeps_ambiguous_trace_fallback(self):
        import pypdfium2
        from rockingest_engine.capture import render_page

        pdf_buffer = io.BytesIO()
        with pypdfium2.PdfDocument.new() as document:
            page = document.new_page(100, 100)
            for width, height, left, bottom, color in [(60, 40, 10, 50, 'green'), (60, 30, 10, 10, 'blue')]:
                encoded = io.BytesIO()
                with Image.new('RGB', (360, 240), color) as image:
                    image.save(encoded, 'JPEG')
                obj = pypdfium2.PdfImage.new(document)
                obj.load_jpeg(io.BytesIO(encoded.getvalue()))
                obj.set_matrix(pypdfium2.PdfMatrix(width, 0, 0, height, left, bottom))
                page.insert_obj(obj)
            page.gen_content()
            document.save(pdf_buffer)
            page.close()
        original_pdf = pdf_buffer.getvalue()
        pdf = blobs.put(original_pdf)
        original_page = render_page(pdf, 'application/pdf', 1, recognize_text=False)['image_blob']
        raw = blobs.read(original_page)
        f = self.fixture()
        with connect() as db:
            db.execute('UPDATE pages SET image_blob=%s WHERE id=%s', (original_page, f['page']))
        for label, points in [('first', [(0.2, 0.2), (0.3, 0.4), (0.4, 0.53)]),
                              ('second', [(0.3, 0.2), (0.35, 0.4), (0.45, 0.53)]),
                              ('ambiguous', [(0.2, 0.3), (0.2, 0.8)])]:
            self.add_fact(f, 'topo_line', {'imageSha256': original_page, 'meaning': 'Original printed topo',
                'label': label, 'geometry': {'type': 'polyline', 'points': [{'x': x, 'y': y} for x, y in points]}})

        with connect() as db:
            # Older persisted whole-page associations remain eligible until the PDF plan succeeds.
            before = assets.attachments(db, f['version'], True)
            self.assertEqual(len(before), 1)
            db.execute("UPDATE versions SET original_blob=%s,media_type='application/pdf' WHERE id=%s", (pdf, f['version']))
            self.assertEqual(assets.attachments(db, f['version']), before)
            assets.plan(db, f['version'])
            with patch.object(assets.panels, 'detect', side_effect=AssertionError('persisted crop opened the PDF again')):
                values = assets.attachments(db, f['version'])
                self.assertEqual(assets.attachments(db, f['version'], True), values)
            self.assertEqual(len(values), 2)
            crop = next(value for value in values if 'originalPage' in value)
            fallback = next(value for value in values if 'originalPage' not in value)
            self.assertEqual([line['label'] for line in fallback['drawings']], ['ambiguous'])
            self.assertEqual(fallback['assetId'], before[0]['assetId'])
            self.assertEqual({line['label'] for line in crop['drawings']}, {'first', 'second'})
            asset = db.execute('SELECT * FROM climb_media_assets WHERE asset_id=%s', (crop['assetId'],)).fetchone()
            with Image.open(io.BytesIO(raw)) as frame, Image.open(io.BytesIO(blobs.read(asset['image_blob']))) as rendered:
                self.assertEqual(frame.size, (200, 200))
                self.assertEqual(rendered.size, (120, 87))
            for line in crop['drawings']:
                self.assertEqual(line['photoId'], crop['assetId'])
                self.assertEqual(line['photoSha256'], asset['sha256'])
                self.assertAlmostEqual(line['points'][-1]['y'], (106-20)/87)
            self.assertEqual(blobs.read(original_page), raw)
            self.assertEqual(blobs.read(pdf), original_pdf)
            self.assertEqual(assets.photos(db, f['version']), ([], [f['subject']]))
            # Independent classification still precedes cleanup and delivery.
            db.execute("UPDATE units SET receipt=%s WHERE version_id=%s AND kind='climb_photo_check' AND input_key=%s",
                       (Jsonb({'photograph': True}), f['version'], crop['assetId']))
            assets.plan(db, f['version'])
            units = db.execute("SELECT input FROM units WHERE version_id=%s AND kind='climb_topo_cleanup'",
                               (f['version'],)).fetchall()
            self.assertEqual(len(units), 1)
            self.assertEqual(units[0]['input']['originalSha256'], asset['sha256'])
            self.assertEqual({line['label'] for line in units[0]['input']['lines']}, {'first', 'second'})

    def attachment(self,f,image=None):
        """One of the source's own linked documents, adopted as its attachment, settled with one page."""
        from rockingest_engine import source_attachments
        child,attachment,page=uid(),uid(),uid()
        original=image or blobs.put(b'SYNTHETIC attachment topo only')
        with connect() as db:
            db.execute("INSERT INTO sources(id,identity,kind,display_name,scope,parent_id) VALUES(%s,%s,'file','SYNTHETIC topos',%s,%s)",
                       (child,child,source_attachments.SCOPE,f['source'] if f else None))
            db.execute("""INSERT INTO versions(id,source_id,number,current,sha256,original_blob,media_type,capture_closed,complete_at)
                VALUES(%s,%s,1,true,%s,%s,'image/png',true,now())""",(attachment,child,original,original))
            unit=add_unit(db,attachment,'page','1',{})
            db.execute("UPDATE units SET receipt='{}',completed_at=now() WHERE id=%s",(unit,))
            db.execute("""INSERT INTO pages(id,version_id,unit_id,number,title,text,blob,sha256,image_blob)
                VALUES(%s,%s,%s,1,'SYNTHETIC topos','',%s,%s,%s)""",(page,attachment,unit,original,original,image))
        return {'source':child,'version':attachment,'page':page}

    def test_a_photo_and_its_line_on_an_attachment_page_bind_to_that_image(self):
        # The parent reads its attachments' pages as its own (source_attachments): a photograph and its
        # line read from an attachment's page are cropped from that page's image.
        f=self.fixture();output=io.BytesIO()
        Image.new('RGB',(101,79),(120,130,140)).save(output,'PNG')
        attached=self.attachment(f,blobs.put(output.getvalue()))
        with connect() as db:
            image=db.execute('SELECT image_blob FROM pages WHERE id=%s',(attached['page'],)).fetchone()['image_blob']
        common={'imageSha256':image,'meaning':'Synthetic topo of the linked document'}
        self.add_fact(f,'rock_photo',{**common,'geometry':{'type':'box','points':[{'x':.13,'y':.17},{'x':.83,'y':.91}]}},cite=attached)
        self.add_fact(f,'topo_line',{**common,'geometry':{'type':'polyline','points':[{'x':.25,'y':.4},{'x':.7,'y':.8}]}},cite=attached)
        with connect() as db:
            media=assets.attachments(db,f['version'],True)
            self.assertEqual([m.get('errorCode') for m in media],[None],'the image is found on the attachment page')
            (photo,)=media
            self.assertEqual(len(photo['drawings']),1)
            asset=db.execute('SELECT * FROM climb_media_assets WHERE asset_id=%s',(photo['assetId'],)).fetchone()
            with Image.open(io.BytesIO(blobs.read(asset['image_blob']))) as cropped:
                self.assertEqual(cropped.size,(71,59))

    def test_a_climb_read_from_an_attachment_page_lists_it_and_waits_for_its_copy(self):
        # A fact read from an attachment page cites that document (interpretation_publish.source_citation):
        # the climb lists it among its sources, and is sent only once the owner holds a copy of it.
        attached=self.attachment(None)
        f=self.fixture(cite=attached)
        with connect() as db:
            db.execute('UPDATE sources SET parent_id=%s WHERE id=%s',(f['source'],attached['source']))
        version,rows,owner,candidate=self.candidate(f)
        self.assertIn(attached['version'],{r['payload']['citation']['sourceDocumentId'] for r in rows})
        omissions=[{'element':element,'reason':'Synthetic independently verified absence','sourceDocumentId':f['version'],
            'sourceSha256':f['sha'],'assessmentId':uid(),'evidenceSha256':f['sha']} for element in candidate['missing']]
        with connect() as db,patch.object(assessment,'omissions',return_value=omissions):
            assembly.persist_candidate(db,version,candidate,rows,owner)
            row=db.execute('SELECT * FROM climb_outbox WHERE version_id=%s',(f['version'],)).fetchone()
            db.execute('INSERT INTO source_copy_receipts(version_id,receipt) VALUES(%s,%s)',(f['version'],Jsonb({'synthetic':True})))
        self.assertIsNotNone(row)
        self.assertEqual({s['sourceDocumentId'] for s in row['payload']['sources']},{f['version'],attached['version']})
        copied=[]
        def deliver(attempt,copy,send):
            with patch.dict(os.environ,{'ROCKDB_APPROVED_DELIVERY_ORIGIN':'https://synthetic.invalid'}),patch.object(assembly,'token',return_value='synthetic'), \
                 patch.object(assembly,'owner_deliveries_paused',return_value=False),patch.object(assembly,'proof'), \
                 patch.object(assembly,'source_copy',side_effect=copy),patch.object(assembly,'send_contribution',side_effect=send), \
                 patch.object(assembly.httpx,'Client') as client:
                client.return_value.__enter__.return_value.get.return_value=httpx.Response(404,json={})
                inspect.unwrap(assembly.deliver_once)(str(row['id']),attempt)
            with connect() as db:
                return db.execute('SELECT state,error_code FROM climb_outbox WHERE id=%s',(row['id'],)).fetchone()
        # The parent's own copy is there; the attachment's is not: nothing is sent yet.
        self.assertEqual(deliver(0,lambda version:copied.append(str(version['id'])),AssertionError('sent before its copy')),
                         {'state':'waiting','error_code':'source_copy_pending'})
        self.assertEqual(copied,[attached['version']])
        with connect() as db:
            db.execute('INSERT INTO source_copy_receipts(version_id,receipt) VALUES(%s,%s)',(attached['version'],Jsonb({'synthetic':True})))
        # With both copies held, the climb is sent.
        self.assertEqual(deliver(1,AssertionError('copied again'),RuntimeError('synthetic_sent')),
                         {'state':'waiting','error_code':'synthetic_sent'})

    def test_guide_map_preserves_full_page_and_cropped_figure_as_distinct_media(self):
        f=self.fixture();crop=[.1,.2,.6,.5]
        full={'imageSha256':'1'*64,'width':100,'height':100}
        cropped={'imageSha256':'2'*64,'width':60,'height':50}
        payload={'sourceId':f['source'],'sourceSubjectId':f['subject'],'maps':[
            {'mapId':uid(),'page':1,'citation':'Synthetic sector map','crop':crop,'full':full,'cropped':cropped}]}
        with connect() as db:
            db.execute('''INSERT INTO source_maps(id,version_id,subject_key,revision,content_sha256,payload,images)
                VALUES(%s,%s,%s,1,%s,%s,%s)''',(uid(),f['version'],f['subject'],digest(payload),Jsonb(payload),
                Jsonb([{'full':'1'*64,'cropped':'2'*64}])))
            media=assets.attachments(db,f['version'])
        self.assertEqual(len(media),2)
        page,figure=media
        self.assertEqual(page['source']['role'],'PAGE');self.assertIsNone(page['source']['crop'])
        self.assertEqual(figure['source']['role'],'FIGURE');self.assertEqual(figure['source']['crop'],crop)
        self.assertNotEqual(page['assetId'],figure['assetId'])
        self.assertEqual(page['subjectId'],figure['subjectId'])
        self.assertEqual(page['source']['mapId'],figure['source']['mapId'])

    def test_line_selects_its_photograph_when_a_page_has_two_photographs(self):
        f=self.fixture();output=io.BytesIO()
        Image.new('RGB',(100,100),(50,80,100)).save(output,'PNG');original=blobs.put(output.getvalue())
        with connect() as db:db.execute('UPDATE pages SET image_blob=%s WHERE id=%s',(original,f['page']))
        common={'imageSha256':original,'meaning':'Two rock photographs on one page'}
        for corners in [[{'x':.1,'y':.1},{'x':.4,'y':.8}],[{'x':.5,'y':.1},{'x':.9,'y':.9}]]:
            self.add_fact(f,'rock_photo',{**common,'geometry':{'type':'box','points':corners}})
        self.add_fact(f,'topo_line',{**common,'geometry':{'type':'polyline','points':[{'x':.6,'y':.4},{'x':.8,'y':.7}]}})
        with connect() as db:
            attached=assets.attachments(db,f['version'],True)
            self.assertEqual(len(attached),2)
            self.assertTrue(all(not photo.get('unavailable') for photo in attached))
            line_photo=next(photo for photo in attached if photo['drawings'])
            self.assertAlmostEqual(line_photo['drawings'][0]['points'][0]['x'],.25)
            asset=db.execute('SELECT width,height FROM climb_media_assets WHERE asset_id=%s',(line_photo['assetId'],)).fetchone()
            self.assertEqual((asset['width'],asset['height']),(40,80))

    def test_line_uses_its_physical_rocks_photo_and_never_a_sector_photo(self):
        photo={'revisionId':uid(),'sourceSubjectId':'rock','field':'rock_photo','value':{'imageSha256':'page',
            'geometry':{'type':'box','points':[{'x':.2,'y':.1},{'x':.8,'y':.9}]}}}
        line={'sourceSubjectId':'climb','field':'topo_line','value':{'imageSha256':'page',
            'geometry':{'type':'polyline','points':[{'x':.3,'y':.4},{'x':.7,'y':.8}]}}}
        self.assertEqual(assets.associated_photo(line,[photo],{'climb':'rock'},{'rock':'boulder'}),photo)
        self.assertEqual(assets.associated_photo(line,[photo],{'climb':'rock'},{'rock':'sector'}),photo)

    def test_absence_requires_closed_capture_and_every_independent_verification(self):
        with patch.object(reviewed, 'add_unit', foreground_unit):
            f = self.fixture()
        version, _, _, candidate = self.candidate(f)
        candidate['_foreground'] = True
        identifier = uid()
        with connect() as db:
            self.assertIsNone(assessment.omissions(db,{**version,'capture_closed':False},candidate,identifier))
            self.assertIsNone(db.execute("SELECT 1 FROM units WHERE version_id=%s AND kind='climb_assess'",(f['version'],)).fetchone())
            outstanding = {}
            self.assertIsNone(assessment.omissions(db,version,candidate,identifier,outstanding=outstanding))
            self.assertEqual(outstanding['line'], 'Line assessment is waiting for its photograph')
            units=db.execute("SELECT * FROM units WHERE version_id=%s AND kind='climb_assess' ORDER BY id",(f['version'],)).fetchall()
            # A line is never asked while its photograph is missing: it follows from that verdict.
            asked=[e for e in candidate['missing'] if not (e=='line' and 'photograph' in candidate['missing'])]
            self.assertEqual(sorted(u['input']['elements'][0] for u in units),sorted(asked))
            for unit in units:
                result={'assessments':[{'element':element,'status':'ABSENT','reason':'Synthetic original does not supply this element','pageIds':[f['page']]} for element in unit['input']['elements']]}
                assessment.commit(db,unit,result,dispatch=False)
                self.assertIsNone(assessment.omissions(db,version,candidate,identifier))
                verify=db.execute("SELECT * FROM units WHERE version_id=%s AND kind='climb_verify_absence' AND input_key=%s",(f['version'],unit['input_key'])).fetchone()
                assessment.commit(db,verify,result,dispatch=False)
            settled={item['element']:item for item in assessment.omissions(db,version,candidate,identifier)}
            self.assertEqual(set(settled),{'photograph','line'})
            self.assertTrue(settled['line']['reason'].startswith('Derived'),'a derived line is never shown as its own verdict')
            self.assertEqual(settled['line']['assessmentId'],settled['photograph']['assessmentId'])
            # The seal re-reads the same proofs without planning anything.
            self.assertEqual(assessment.omissions(db,version,candidate,identifier,plan=False),
                             sorted(settled.values(),key=lambda r:r['element']))

    def test_current_name_absence_clears_only_its_retained_recovery_stall(self):
        from rockingest_engine import climb_requirements as requirements, original_signals

        f = self.fixture(named=False)
        version, _, _, candidate = self.candidate(f)
        candidate['missing'] = ['name']
        unrelated = 'recovery_stalled:location'
        candidate['errors'] = [unrelated]
        candidate['pendingWork'] = [{'element': 'location', 'reason': 'recovery_stalled:unplanned'}]
        with connect() as db:
            self.assertIsNone(assessment.omissions(db, version, copy.deepcopy(candidate)))
            assessed = db.execute("SELECT * FROM units WHERE version_id=%s AND kind='climb_assess'",
                                  (f['version'],)).fetchone()
            req = db.execute("SELECT id FROM climb_requirements WHERE version_id=%s AND kind='omission:name'",
                             (f['version'],)).fetchone()
            db.execute("UPDATE climb_requirements SET reason='recovery_stalled:ran_not_reassessed' WHERE id=%s",
                       (req['id'],))
            answer = {'assessments': [{'element': 'name', 'status': 'ABSENT',
                       'reason': 'The source prints a number only', 'pageIds': [f['page']]}]}
            assessment.commit(db, assessed, answer)
            verify = db.execute("SELECT * FROM units WHERE version_id=%s AND kind='climb_verify_absence'",
                                (f['version'],)).fetchone()
            assessment.commit(db, verify, answer)
            receipt = db.execute('SELECT receipt FROM units WHERE id=%s', (verify['id'],)).fetchone()['receipt']

            def requirement_state():
                return db.execute('SELECT state,reason,receipt FROM climb_requirements WHERE id=%s',
                                  (req['id'],)).fetchone()

            for field in ('dependencySha256', 'evidenceSha256'):
                with self.subTest(field=field), db.transaction(force_rollback=True):
                    db.execute('UPDATE units SET receipt=%s WHERE id=%s',
                               (Jsonb({**receipt, field: 'f' * 64}), verify['id']))
                    blocked = copy.deepcopy(candidate)
                    self.assertIsNone(assessment.omissions(db, version, blocked))
                    self.assertIn('recovery_stalled:name', blocked['errors'])
                    self.assertEqual(requirement_state()['state'], 'pending')

            with patch.object(original_signals, 'absence_blockers', return_value=['original_name_signal:p1']):
                blocked = copy.deepcopy(candidate)
                self.assertIsNone(assessment.omissions(db, version, blocked))
                self.assertIn('original_name_signal:p1', blocked['errors'])
                self.assertIn('recovery_stalled:name', blocked['errors'])
                self.assertEqual(requirement_state()['state'], 'pending')

            for _ in range(2):
                current = copy.deepcopy(candidate)
                proof = assessment.omissions(db, version, current)
                self.assertEqual(current['errors'], [unrelated])
                self.assertEqual(current['pendingWork'], candidate['pendingWork'])
                self.assertEqual(proof[0]['assessmentId'], str(verify['id']))
                self.assertEqual(assessment.omissions(db, version, copy.deepcopy(candidate), plan=False), proof)
                self.assertEqual(requirement_state(), {'state': 'absent', 'reason': None, 'receipt': {
                    'verificationId': str(verify['id']), 'evidenceSha256': receipt['evidenceSha256'],
                    'assessment': receipt['assessments'][0]}})

    def test_partial_omission_proofs_clear_only_verified_work_in_status_and_never_partially_seal(self):
        with patch.object(reviewed, 'add_unit', foreground_unit):
            f = self.fixture(named=False)
        photo = uid()
        photos = [{'subjectId': f['subject'], 'drawing': None, 'media': {
            'id': photo, 'assetId': photo, 'kind': 'PHOTO', 'status': 'READY', 'provider': 'CATALOG',
            'sha256': f['sha'], 'byteSize': 100, 'mimeType': 'image/jpeg', 'revision': 1, 'problemIds': [],
            'preparation': {'schemaVersion': 1, 'owner': 'ROCKINGEST', 'recipe': 'topo-cleanup-v1',
                'sourceId': f['source'], 'sourceDocumentId': f['version'], 'sourcePages': [1],
                'originalSha256': f['sha'], 'outputSha256': f['sha'], 'lineMatchingSha256': f['sha'],
                'cleanupId': uid(), 'verificationId': uid(), 'outcome': 'ALREADY_CLEAN',
                'reason': 'Fixture photograph has no drawn lines'}}}]
        version, rows, owner, original = self.candidate(f, photos)
        original['_foreground'] = True
        self.assertEqual(set(original['missing']), {'name', 'line'})

        map_ids = {r['id'] for r in original['records'] if r['fields']['kind'] in ('SECTOR', 'AREA', 'REGION')
                   and not r['fields']['generated']}
        self.assertTrue(map_ids)
        map_errors = ['container_map_assessment_pending:' + identifier for identifier in map_ids]
        with connect() as db:
            def outbox():
                return db.execute('SELECT * FROM climb_outbox WHERE version_id=%s', (f['version'],)).fetchall()

            def stage(*expected, source_version=version, maps_pending=False):
                candidate = copy.deepcopy(original)
                assembly.persist_candidate(db, source_version, candidate, rows, owner, schedule_delivery=False)
                wanted = sorted([*('pending_work:' + element for element in expected), *(map_errors if maps_pending else [])])
                self.assertEqual(candidate['errors'], wanted, candidate.get('assemblyFailure'))
                if expected:
                    self.assertEqual(candidate['records'][0]['fields']['climb']['omissions'], [])
                    self.assertEqual(outbox(), [])
                    issue, = climb_reporting.summary(db, f['source'], f['version'])['issues']
                    self.assertEqual(issue['reasons'], wanted)
                    self.assertEqual({r['element'] for r in candidate['pendingWork']}, set(expected))
                return candidate

            def unit(kind, element):
                return db.execute('SELECT * FROM units WHERE version_id=%s AND kind=%s AND input->\'elements\'=%s',
                                  (f['version'], kind, Jsonb([element]))).fetchone()

            def absent(element):
                return {'assessments': [{'element': element, 'status': 'ABSENT',
                        'reason': 'The complete synthetic original does not supply this element', 'pageIds': [f['page']]}]}

            first = stage('name', 'line', maps_pending=True)
            map_assess = db.execute("""SELECT * FROM units WHERE version_id=%s AND kind='climb_assess'
                AND input->'elements'='["guidebook_map"]'::jsonb""",(f['version'],)).fetchall()
            self.assertEqual({u['input']['climb']['id'] for u in map_assess}, map_ids)
            for u in map_assess:
                assessment.commit(db, u, absent('guidebook_map'), dispatch=False)
                check = db.execute("""SELECT * FROM units WHERE version_id=%s AND kind='climb_verify_absence'
                    AND input_key=%s""",(f['version'],u['input_key'])).fetchone()
                assessment.commit(db, check, absent('guidebook_map'), dispatch=False)
            name = absent('name')
            assessment.commit(db, unit('climb_assess', 'name'), name, dispatch=False)
            proposal = stage('name', 'line')
            verify = unit('climb_verify_absence', 'name')
            assessment.commit(db, verify, name, dispatch=False)
            receipt = unit('climb_verify_absence', 'name')['receipt']
            stage('line')
            self.assertEqual({r['reason'] for r in first['pendingWork']}, {'Source absence assessment is pending'})
            self.assertIn('Independent source absence verification is pending',
                          [r['reason'] for r in proposal['pendingWork'] if r['element'] == 'name'])
            opened = stage('name', 'line', source_version={**version, 'capture_closed': False}, maps_pending=True)
            self.assertEqual({r['reason'] for r in opened['pendingWork']}, {'Source capture is still open'})
            with db.transaction(force_rollback=True):
                db.execute('UPDATE units SET receipt=%s WHERE id=%s',
                           (Jsonb({**receipt, 'evidenceSha256': 'f' * 64}), verify['id']))
                stale = stage('name', 'line')
                self.assertIn('Independent verification does not match the current originals',
                              [r['reason'] for r in stale['pendingWork'] if r['element'] == 'name'])
            stage('line')
            line = absent('line')
            assessment.commit(db, unit('climb_assess', 'line'), line, dispatch=False)
            assessment.commit(db, unit('climb_verify_absence', 'line'), line, dispatch=False)
            stage()
            stage()
            envelope, = outbox()
            self.assertEqual(envelope['state'], 'pending')
            omissions = envelope['payload']['records'][0]['fields']['climb']['omissions']
            self.assertEqual({r['element'] for r in omissions}, {'name', 'line'})
            self.assertIn(str(verify['id']), {r['assessmentId'] for r in omissions})
            with patch.object(assets, 'photos', return_value=(photos, [])):
                self.receive_pending_partial(db, f['version'], owner)
            accepted, = outbox()
            self.assertEqual(accepted['state'], 'delivered')

    def test_foreground_shared_photo_creates_and_verifies_only_durable_units(self):
        from rockingest_engine import climb_omission_evidence

        with patch.object(reviewed, 'add_unit', foreground_unit):
            f = self.fixture()
        version, _, _, candidate = self.candidate(f)
        candidate['_foreground'] = True
        member = f['subject']
        elements = list(climb_omission_evidence.SHARED_PHOTO_ELEMENTS)
        with connect() as db:
            page = db.execute('SELECT * FROM pages WHERE id=%s', (f['page'],)).fetchone()
            group = {'shared': {'id': uid(), 'climbId': member, 'name': 'Fixture sector',
                      'climbs': [{'id': member}], 'subjects': {member: [member]}},
                     'subjectIds': [member], 'pages': [page], 'own': [f['page']]}

            def settle():
                return assessment.shared_photo_omissions(db, version, candidate, group, elements)

            self.assertEqual(settle(), ([], set(elements), set()))
            answer = {'assessments': [{'climbId': member, 'element': element, 'status': 'ABSENT',
                      'reason': 'No matching photograph or line is present', 'where': '',
                      'pageIds': [f['page']]} for element in elements]}
            identifiers = {}
            for kind in ('climb_assess', 'climb_verify_absence'):
                u, = db.execute('SELECT * FROM units WHERE version_id=%s AND kind=%s',
                                (f['version'], kind)).fetchall()
                identifiers[kind] = str(u['id'])
                assessment.commit(db, u, answer, dispatch=False)
            for _ in range(2):
                proofs, waiting, fallback = settle()
                self.assertEqual((waiting, fallback), (set(), set()))
                self.assertEqual({p['element'] for p in proofs}, set(elements))
                self.assertEqual({p['assessmentId'] for p in proofs}, {identifiers['climb_verify_absence']})
            observed = {'assessments': [
                ({**a, 'status': 'PRESENT', 'where': 'Numbered image on original page'} if a['element']=='line' else a)
                for a in answer['assessments']]}
            with db.transaction(force_rollback=True), patch.object(assessment, 'recover_missing') as recovery:
                assessment.commit(db, u, observed, dispatch=False)
                _, waiting, _ = settle()
                self.assertIn('line', waiting)
                recovery.assert_not_called()

    def test_unbound_name_originals_do_not_erase_the_independent_line_question(self):
        from rockingest_engine import climb_omission_evidence

        with patch.object(reviewed, 'add_unit', foreground_unit):
            f = self.fixture(named=False)
        version, _, _, candidate = self.candidate(f)
        # Only an ancestor's context is available. It can scope a line
        # assessment but does not attribute a name reading to this climb.
        self.add_fact({**f, 'subject': f['sector'], 'subject_kind': 'sector'},
                      'source_description', 'The original describes climbing lines in this sector')
        candidate.update(missing=['name', 'line'], dependencies=[f['sector']], _foreground=True)
        with connect() as db:
            questions = climb_omission_evidence.questions(db, version, candidate)
            self.assertEqual(len(questions), 1)
            question, = questions
            self.assertEqual(question['elements'], ['line'])
            self.assertEqual(question['subjectIds'], [f['sector']])
            outstanding = {}
            self.assertIsNone(assessment.omissions(db, version, candidate, outstanding=outstanding))
            self.assertEqual(outstanding, {'name': 'Source originals are not bound to this element',
                                          'line': 'Source absence assessment is pending'})

    def test_present_or_unresolved_evidence_never_becomes_an_omission(self):
        f=self.fixture();version,rows,owner,candidate=self.candidate(f);identifier=uid()
        with connect() as db:
            assessment.omissions(db,version,candidate,identifier)
            unit=db.execute("SELECT * FROM units WHERE version_id=%s AND kind='climb_assess'",(f['version'],)).fetchone()
            result={'assessments':[{'element':element,'status':'UNRESOLVED','reason':'Synthetic evidence is unreadable','pageIds':[f['page']]} for element in unit['input']['elements']]}
            assessment.commit(db,unit,result)
            self.assertIsNone(assessment.omissions(db,version,candidate,identifier))

    def test_lost_acknowledgement_is_reconciled_before_freshness_checks(self):
        f,version,owner,row=self.ready();payload=row['payload']
        receipt={'schemaVersion':1,'contract':'rocksuite.climb-receipt.v1','id':uid(),
            **{key:payload[key] for key in ('idempotencyKey','climbId','revisionId','revision','operation')},
            'payloadSha256':row['payload_sha256'],'complete':False,'receivedAt':'2026-11-14T00:00:00Z','through':'1'}
        with patch.dict(os.environ,{'ROCKDB_APPROVED_DELIVERY_ORIGIN':'https://synthetic.invalid'}),patch.object(assembly,'token',return_value='synthetic'), \
                patch.object(assembly,'owner_deliveries_paused',return_value=False),patch.object(assembly,'proof',side_effect=AssertionError('Must reconcile first')), \
                patch.object(assembly.httpx,'Client') as client:
            client.return_value.__enter__.return_value.get.return_value=httpx.Response(200,json=receipt)
            inspect.unwrap(assembly.deliver_once)(str(row['id']),0)
        with connect() as db:
            self.assertEqual(db.execute('SELECT state FROM climb_outbox WHERE id=%s',(row['id'],)).fetchone()['state'],'delivered')
            self.assertEqual(db.execute('SELECT count(*) n FROM climb_outbox WHERE version_id=%s',(f['version'],)).fetchone()['n'],1)

    def test_owner_changes_supersede_the_sealed_revision_before_any_post(self):
        f,version,owner,row=self.ready();compile_original=assembly.compiler
        def changed(operation,value,raw=None):
            if operation=='validateGraph':raise ValueError('climb_assembly_failed')
            return compile_original(operation,value,raw)
        with patch.dict(os.environ,{'ROCKDB_APPROVED_DELIVERY_ORIGIN':'https://synthetic.invalid'}),patch.object(assembly,'token',return_value='synthetic'), \
             patch.object(assembly,'owner_deliveries_paused',return_value=False),patch.object(assembly,'snapshot',return_value=owner), \
             patch.object(assembly,'compiler',side_effect=changed),patch.object(assembly.httpx,'Client') as client:
            client.return_value.__enter__.return_value.get.return_value=httpx.Response(404,json={})
            inspect.unwrap(assembly.deliver_once)(str(row['id']),0)
            client.return_value.__enter__.return_value.post.assert_not_called()
        with connect() as db:
            self.assertEqual(db.execute('SELECT state,error_code FROM climb_outbox WHERE id=%s',(row['id'],)).fetchone(),
                {'state':'superseded','error_code':'climb_owner_changed'})

    def test_ready_again_after_supersession_keeps_old_envelopes_and_one_active_attempt(self):
        f,version,owner,row=self.ready()
        with connect() as db:
            candidate=db.execute('SELECT candidate FROM climb_assemblies WHERE id=%s',(row['assembly_id'],)).fetchone()['candidate']
            rows=assembly.approved_rows(db,f['version'])
        omissions=row['payload']['records'][0]['fields']['climb']['omissions']
        originals=[]
        with connect() as db,patch.object(assessment,'omissions',return_value=omissions):
            for _ in range(2):
                db.execute("UPDATE climb_outbox SET state='superseded',error_code='climb_evidence_changed' WHERE id=%s",(row['id'],))
                originals.append(db.execute('SELECT * FROM climb_outbox WHERE id=%s',(row['id'],)).fetchone())
                assembly.persist_candidate(db,version,copy.deepcopy(candidate),rows,owner)
                fresh=db.execute("SELECT * FROM climb_outbox WHERE version_id=%s AND state='pending'",(f['version'],)).fetchall()
                self.assertEqual(len(fresh),1)
                current=fresh[0]
                self.assertNotEqual(current['id'],row['id'])
                self.assertNotEqual(current['payload']['revisionId'],row['payload']['revisionId'])
                self.assertEqual(current['revision'],1,'Supersession does not advance the owner revision')
                self.assertEqual(current['payload']['records'],row['payload']['records'])
                self.assertIsNone(current['receipt'])
                assembly.persist_candidate(db,version,copy.deepcopy(candidate),rows,owner)
                self.assertEqual(db.execute('SELECT count(*) n FROM climb_outbox WHERE version_id=%s',(f['version'],)).fetchone()['n'],len(originals)+1)
                for original in originals:
                    self.assertEqual(db.execute('SELECT * FROM climb_outbox WHERE id=%s',(original['id'],)).fetchone(),original)
                row=current
        # A replacement still cannot pass with newly stale source evidence.
        self.add_fact(f,'location_description','Additional independently approved whereabouts evidence')
        with connect() as db,patch.object(assessment,'omissions',return_value=omissions):
            db.execute("UPDATE climb_outbox SET state='superseded',error_code='climb_evidence_changed' WHERE id=%s",(row['id'],))
            assembly.persist_candidate(db,version,copy.deepcopy(candidate),rows,owner)
            self.assertIsNone(db.execute("SELECT 1 FROM climb_outbox WHERE version_id=%s AND state<>'superseded'",(f['version'],)).fetchone())
            stale=db.execute('SELECT state,candidate FROM climb_assemblies WHERE id=%s',(row['assembly_id'],)).fetchone()
            self.assertEqual(stale['state'],'pending')
            self.assertIn('climb_evidence_changed',stale['candidate']['errors'])

    def test_stale_media_records_the_failed_proof_gate_without_posting_or_accepting(self):
        from rockingest_engine import climb_work as work
        f,version,owner,row=self.ready()
        with patch.dict(os.environ,{'ROCKDB_APPROVED_DELIVERY_ORIGIN':'https://synthetic.invalid'}), \
             patch.object(assembly,'token',return_value='synthetic'), \
             patch.object(assembly,'owner_deliveries_paused',return_value=False), \
             patch.object(assembly,'snapshot',return_value=owner), \
             patch.object(work,'media',return_value=([{'subjectId':f['subject'],'changed':True}],[])), \
             patch.object(assembly.httpx,'Client') as client:
            client.return_value.__enter__.return_value.get.return_value=httpx.Response(404,json={})
            inspect.unwrap(assembly.deliver_once)(str(row['id']),0)
            client.return_value.__enter__.return_value.post.assert_not_called()
        with connect() as db:
            current=db.execute('SELECT state,error_code,receipt,payload,payload_sha256 FROM climb_outbox WHERE id=%s',(row['id'],)).fetchone()
            self.assertEqual(current,{'state':'superseded','error_code':'climb_evidence_changed','receipt':None,
                'payload':row['payload'],'payload_sha256':row['payload_sha256']})
            event=db.execute("SELECT details FROM audit WHERE resource_id=%s AND action='rocksuite.climb_delivery.superseded'",(row['id'],)).fetchone()
            self.assertIsNotNone(event)
            self.assertEqual(event['details'],{'reason':'climb_evidence_changed','check':'media'})

    def test_a_superseded_revision_commits_even_when_the_source_request_row_is_busy(self):
        # Cabo da Roca 2026-11-15: waiting for the source's shared assembly request row inside the
        # outcome's transaction timed out, rolled the supersession back and left no next attempt.
        from rockingest_engine import climb_work as work
        f,version,owner,row=self.ready();compile_original=assembly.compiler
        with connect() as db:
            work.discover(db,f['version'])
            db.execute('UPDATE climb_work SET climb_id=%s WHERE subject_id=%s',(row['climb_id'],f['subject']))
            before=db.execute('SELECT generation FROM climb_work WHERE subject_id=%s',(f['subject'],)).fetchone()['generation']
        def changed(operation,value,raw=None):
            if operation=='validateGraph':raise ValueError('climb_assembly_failed')
            return compile_original(operation,value,raw)
        busy=psycopg.errors.QueryCanceled('canceling statement due to statement timeout')
        with patch.dict(os.environ,{'ROCKDB_APPROVED_DELIVERY_ORIGIN':'https://synthetic.invalid'}),patch.object(assembly,'token',return_value='synthetic'), \
             patch.object(assembly,'owner_deliveries_paused',return_value=False),patch.object(assembly,'snapshot',return_value=owner), \
             patch.object(assembly,'compiler',side_effect=changed),patch.object(assembly,'request',side_effect=busy), \
             patch.object(assembly.httpx,'Client') as client,self.assertLogs(assembly.__name__,'WARNING'):
            client.return_value.__enter__.return_value.get.return_value=httpx.Response(404,json={})
            inspect.unwrap(assembly.deliver_once)(str(row['id']),0)
        with connect() as db:
            self.assertEqual(db.execute('SELECT state FROM climb_outbox WHERE id=%s',(row['id'],)).fetchone()['state'],'superseded')
            self.assertEqual(db.execute('SELECT generation FROM climb_work WHERE subject_id=%s',(f['subject'],)).fetchone()['generation'],
                             before+1,'the climb is woken without the shared row')

    def test_older_scheduled_deliveries_never_hide_a_stranded_one(self):
        from rockingest_engine import climb_execution as execution
        from rockingest_engine.db import enqueue
        f,version,owner,row=self.ready()
        with connect() as db:
            db.execute("UPDATE climb_outbox SET state='waiting',attempt=6,created_at=now()-interval '1 hour' WHERE id=%s",(row['id'],))
            db.execute("UPDATE dbos.workflow_status SET status='ERROR' WHERE workflow_uuid=%s",('deliver-climb:'+str(row['id'])+':0',))
            scheduled=[]
            for n in range(64):
                clone=uid();scheduled.append(clone)
                db.execute('''INSERT INTO climb_outbox(id,assembly_id,source_id,version_id,climb_id,revision,payload,payload_sha256,created_at)
                    SELECT %s,assembly_id,source_id,version_id,climb_id,revision,jsonb_set(payload,'{idempotencyKey}',to_jsonb(%s::text)),
                    payload_sha256,now()-interval '2 hours'-%s*interval '1 second' FROM climb_outbox WHERE id=%s''',(clone,clone,n,row['id']))
                enqueue(db,'deliver_climb','deliver-climb:'+clone+':0',[clone,0],queue=execution.DELIVERY)
            resumed=[]
            # This disposable database may also hold other tests' stranded rows;
            # each pass resumes up to 64 of them, and resumed rows leave the bound.
            for _ in range(10):
                batch=assembly.resume_deliveries(db);resumed+=batch
                if str(row['id']) in batch or not batch:break
            self.assertIn(str(row['id']),resumed,'64 older, scheduled deliveries do not hide it')
            self.assertFalse(set(scheduled)&set(resumed),'a scheduled delivery is left alone')
            db.rollback()

    def test_a_waiting_delivery_without_a_scheduled_attempt_is_resumed_once(self):
        f,version,owner,row=self.ready();key='deliver-climb:'+str(row['id'])+':0'
        with connect() as db:
            self.assertNotIn(str(row['id']),assembly.resume_deliveries(db),'a scheduled delivery is left alone')
            # Its last attempt ended without scheduling another (the failure handling could not commit).
            db.execute("UPDATE climb_outbox SET state='waiting',attempt=6,error_code='climb_processing_pending' WHERE id=%s",(row['id'],))
            db.execute("UPDATE dbos.workflow_status SET status='ERROR' WHERE workflow_uuid=%s",(key,))
            self.assertNotIn(str(row['id']),assembly.resume_deliveries(db),'a recent delivery is still being handled')
            db.execute("UPDATE climb_outbox SET created_at=now()-interval '1 hour' WHERE id=%s",(row['id'],))
            self.assertIn(str(row['id']),assembly.resume_deliveries(db))
            resumed=db.execute("SELECT queue_name,status FROM dbos.workflow_status WHERE workflow_uuid LIKE %s",
                               ('deliver-climb:'+str(row['id'])+':6:resumed:%',)).fetchall()
            self.assertEqual(resumed,[{'queue_name':'climb-delivery','status':'ENQUEUED'}])
            self.assertNotIn(str(row['id']),assembly.resume_deliveries(db),'resumed once')
            self.assertTrue(db.execute("SELECT 1 FROM audit WHERE action='rocksuite.climb_delivery.resumed' AND details->'deliveries' ? %s",
                                       (str(row['id']),)).fetchone())
            db.rollback()

    def test_bad_branch_does_not_roll_back_an_independent_climb_in_the_same_source(self):
        f=self.fixture();other=self.fixture(f)
        version,rows,owner,candidate=self.candidate(other);persist=assembly.persist_candidate
        def one_branch(db,version,candidate,rows,owner):
            if candidate['subjectId']==f['subject']:raise ValueError('synthetic_bad_branch')
            return persist(db,version,candidate,rows,owner)
        def omissions(db,version,candidate,identifier):
            return [{'element':element,'reason':'Synthetic independently verified absence','sourceDocumentId':f['version'],
                'sourceSha256':f['sha'],'assessmentId':uid(),'evidenceSha256':f['sha']} for element in candidate['missing']]
        with connect() as db:
            generation=db.execute('SELECT generation FROM climb_assembly_requests WHERE version_id=%s',(f['version'],)).fetchone()['generation']
        with patch.object(assembly,'snapshot',return_value=owner),patch.object(assembly,'persist_candidate',side_effect=one_branch), \
             patch.object(assessment,'omissions',side_effect=omissions):
            inspect.unwrap(assembly.assemble_once)(f['version'],generation)
        with connect() as db:
            self.assertEqual(db.execute('SELECT count(*) n FROM climb_outbox WHERE version_id=%s',(f['version'],)).fetchone()['n'],1)
            failed=db.execute('SELECT state FROM climb_assemblies WHERE version_id=%s AND subject_id=%s',(f['version'],f['subject'])).fetchone()
            self.assertEqual(failed['state'],'failed')
            self.assertEqual(db.execute('SELECT state FROM climb_assemblies WHERE version_id=%s AND subject_id=%s',(f['version'],other['subject'])).fetchone()['state'],'ready')

    def test_unrelated_source_progress_does_not_abort_valid_climb_assembly(self):
        f=self.fixture();other=self.fixture(f)
        _,_,owner,_=self.candidate(other);compile_original=assembly.compiler;persist_original=assembly.persist_candidate
        def source_progress():
            with connect() as db: assembly.request(db,f['version'])
        def compile_and_progress(operation,value,raw=None):
            result=compile_original(operation,value,raw)
            if operation=='assemble': source_progress()
            return result
        def persist_and_progress(db,version,candidate,rows,snapshot):
            result=persist_original(db,version,candidate,rows,snapshot)
            assembly.request(db,f['version'])
            return result
        def omissions(db,version,candidate,identifier):
            return [{'element':element,'reason':'Synthetic independently verified absence',
                     'sourceDocumentId':f['version'],'sourceSha256':f['sha'],
                     'assessmentId':uid(),'evidenceSha256':f['sha']} for element in candidate['missing']]
        with connect() as db:
            generation=db.execute('SELECT generation FROM climb_assembly_requests WHERE version_id=%s',(f['version'],)).fetchone()['generation']
        with patch.object(assembly,'snapshot',return_value=owner),patch.object(assembly,'compiler',side_effect=compile_and_progress), \
             patch.object(assembly,'persist_candidate',side_effect=persist_and_progress),patch.object(assessment,'omissions',side_effect=omissions):
            assembly.assemble(f['version'],generation)
        with connect() as db:
            rows=db.execute('SELECT climb_id FROM climb_outbox WHERE version_id=%s',(f['version'],)).fetchall()
            self.assertEqual(len(rows),2,'An unrelated image/review completion must not require the whole source to become quiet')
            request=db.execute('SELECT generation,completed_generation FROM climb_assembly_requests WHERE version_id=%s',(f['version'],)).fetchone()
            self.assertGreater(request['generation'],generation)
            self.assertEqual(request['completed_generation'],generation,'The newer request must still be processed')

    def test_changed_climb_evidence_stays_pending_until_its_own_fresh_assembly(self):
        f=self.fixture();version,rows,owner,candidate=self.candidate(f)
        self.add_fact(f,'location_description','Additional independently approved whereabouts evidence')
        omissions=[{'element':element,'reason':'Synthetic independently verified absence',
            'sourceDocumentId':f['version'],'sourceSha256':f['sha'],'assessmentId':uid(),
            'evidenceSha256':f['sha']} for element in candidate['missing']]
        with connect() as db,patch.object(assessment,'omissions',return_value=omissions):
            assembly.persist_candidate(db,version,candidate,rows,owner)
            self.assertEqual(db.execute('SELECT count(*) n FROM climb_outbox WHERE version_id=%s',(f['version'],)).fetchone()['n'],0)
            stale=db.execute('SELECT state,candidate FROM climb_assemblies WHERE version_id=%s',(f['version'],)).fetchone()
            self.assertEqual(stale['state'],'pending')
            self.assertIn('climb_evidence_changed',stale['candidate']['errors'])

    def test_queued_assembly_consumes_current_progress_without_waiting_for_a_quiet_source(self):
        f=self.fixture();_,_,owner,_=self.candidate(f)
        with connect() as db:
            queued=db.execute('SELECT generation FROM climb_assembly_requests WHERE version_id=%s',(f['version'],)).fetchone()['generation']
        # Real newly approved evidence lands while this assembly waits behind
        # another source. It must appear in the delivered revision.
        self.add_fact(f,'description','Fresh independently approved source description')
        with connect() as db:
            current=db.execute('SELECT generation FROM climb_assembly_requests WHERE version_id=%s',(f['version'],)).fetchone()['generation']
            self.assertGreater(current,queued)
        def omissions(db,version,candidate,identifier):
            return [{'element':element,'reason':'Synthetic independently verified absence',
                'sourceDocumentId':f['version'],'sourceSha256':f['sha'],
                'assessmentId':uid(),'evidenceSha256':f['sha']} for element in candidate['missing']]
        with patch.object(assembly,'snapshot',return_value=owner),patch.object(assessment,'omissions',side_effect=omissions):
            assembly.assemble(f['version'],queued)
        with connect() as db:
            deliveries=db.execute('SELECT payload FROM climb_outbox WHERE version_id=%s',(f['version'],)).fetchall()
            self.assertEqual(len(deliveries),1,'An older queued request must assemble current evidence')
            record=deliveries[0]['payload']['records'][0]['fields']
            self.assertEqual(record['description'],'Fresh independently approved source description')
            self.assertEqual(db.execute('SELECT completed_generation FROM climb_assembly_requests WHERE version_id=%s',(f['version'],)).fetchone()['completed_generation'],current)
        # Already covered queued requests do no further source/media work.
        with patch.object(assembly,'approved_rows',side_effect=AssertionError('Already assembled')):
            assembly.assemble(f['version'],current)
            assembly.assemble(f['version'],queued)

    def test_receipt_cannot_acknowledge_different_bytes(self):
        f,version,owner,row=self.ready();payload=row['payload']
        receipt={'schemaVersion':1,'contract':'rocksuite.climb-receipt.v1','id':uid(),
            **{key:payload[key] for key in ('idempotencyKey','climbId','revisionId','revision','operation')},
            'payloadSha256':'0'*64,'complete':False,'receivedAt':'2026-11-14T00:00:00Z','through':'1'}
        with connect() as db:
            with self.assertRaisesRegex(RuntimeError,'climb_receipt_mismatch'):assembly.accepted(db,row,receipt)
            self.assertEqual(db.execute('SELECT state FROM climb_outbox WHERE id=%s',(row['id'],)).fetchone()['state'],'pending')

    def test_pending_media_is_not_reported_as_absent(self):
        f=self.fixture()
        with connect() as db,patch.object(assets,'attachments',return_value=[{'subjectId':f['subject'],'unavailable':True}]):
            self.assertEqual(assets.photos(db,f['version']),([],[f['subject']]))


if __name__=='__main__':unittest.main()


class PdfPanelPlacementTests(unittest.TestCase):
    def trace(self, ys):
        return [{'x': .4, 'y': y} for y in ys]

    def test_growth_stops_at_the_neighbor_and_preserves_every_point(self):
        panels = [(0.1, 0.2, 0.8, 0.6), (0.1, 0.64, 0.8, 0.9)]
        self.assertEqual(assets.panels.crop(self.trace((.3, .4, .639)), panels, (1000, 1000)),
                         (100, 200, 800, 640))
        self.assertIsNone(assets.panels.crop(self.trace((.3, .4, .65)), panels, (1000, 1000)))

    def test_never_grows_an_unshared_half_tie_or_beyond_the_cap(self):
        panels = [(0.1, 0.2, 0.8, 0.4), (0.1, 0.7, 0.8, 0.9)]
        self.assertIsNone(assets.panels.crop(self.trace((.3, .8)), panels, (1000, 1000)))
        self.assertIsNone(assets.panels.crop(self.trace((.25, .3, .5)), panels, (1000, 1000)))
        self.assertIsNone(assets.panels.crop(self.trace((.25, .3)), [(0, 0, 1, 1)], (1000, 1000)))


class RecordRevisionTests(unittest.TestCase):
    """Contribution revisions against the owner's rules: never below the owner's, never equal with other contents."""
    KEY='rocksuite:source:record'

    def owner(self,revision,withdrawn):
        return {'contributions':[{'key':self.KEY,'revision':revision,'withdrawn':withdrawn},
                                 {'key':'climbing_ingest:source:legacy','revision':268064,'withdrawn':True}]}

    def test_a_hidden_withdrawn_record_returns_above_the_owners_withdrawal(self):
        # Cabo, 2026-11-19: accepted at 2, withdrawn by the owner at 3, then left out of the snapshot.
        prior={'revision':2,'content_sha256':'same','accepted_revision':2}
        self.assertEqual(assembly.record_revision(prior,None,self.KEY,'same'),4)
        self.assertEqual(assembly.record_revision(prior,None,self.KEY,'changed'),4)
        # Sent once at 4, the next assembly keeps 4 instead of climbing again.
        self.assertEqual(assembly.record_revision({**prior,'revision':4},None,self.KEY,'same'),4)
        self.assertEqual(assembly.record_revision({**prior,'revision':4},None,self.KEY,'changed'),5)

    def test_a_visible_withdrawn_record_is_raised_once(self):
        prior={'revision':2,'content_sha256':'same','accepted_revision':2}
        self.assertEqual(assembly.record_revision(prior,self.owner(3,True),self.KEY,'same'),4)
        self.assertEqual(assembly.record_revision({**prior,'revision':4},self.owner(3,True),self.KEY,'same'),4)
        self.assertEqual(assembly.record_revision({**prior,'revision':4},self.owner(3,True),self.KEY,'changed'),5)

    def test_live_and_new_records_keep_their_revisions(self):
        prior={'revision':5,'content_sha256':'same','accepted_revision':5}
        self.assertEqual(assembly.record_revision(prior,self.owner(5,False),self.KEY,'same'),5)
        self.assertEqual(assembly.record_revision(prior,self.owner(5,False),self.KEY,'changed'),6)
        # The owner is ahead (another assembly of a shared record was accepted): never send below it.
        self.assertEqual(assembly.record_revision(prior,self.owner(7,False),self.KEY,'changed'),8)
        self.assertEqual(assembly.record_revision(None,None,self.KEY,'new'),1)
        self.assertEqual(assembly.record_revision(None,self.owner(3,True),self.KEY,'new'),4)
        # Assembled but never accepted: nothing on the owner side to rise above.
        self.assertEqual(assembly.record_revision({'revision':3,'content_sha256':'same','accepted_revision':None},None,self.KEY,'same'),3)


class SectorAccessGateTests(unittest.TestCase):
    """Access belongs to the sector; a climb leaves only once it is established."""
    def gate(self,missing,outside=False,outline=True):
        from rockingest_engine.climb_preparation import access_gate
        sector={'id':'s','fields':{'kind':'SECTOR','spatial':{'footprint':{'type':'Polygon','coordinates':[]} if outline else None}}}
        candidate={'errors':[],'records':[sector],'access':{'sectorId':'s','complete':not missing,'missing':missing},
                   **({'accessOutsideCoverage':True} if outside else {})}
        access_gate(candidate)
        return candidate['errors']

    def test_a_sector_without_an_outline_needs_no_border_arrival(self):
        # No Cabo da Roca sector has an outline: parking, approach and their connection are still required.
        self.assertEqual(self.gate(['sector_border'],outline=False),[])
        self.assertEqual(self.gate(['parking','parking_connection','sector_border'],outline=False),
                         ['sector_access_incomplete:parking,parking_connection:s'])

    def test_established_access_lets_the_climb_go(self):
        self.assertEqual(self.gate([]),[])

    def test_an_unplaced_parking_holds_every_climb_of_the_sector(self):
        # Praia da Ursa, 2026-11-19: both parkings unplaced, so no approach could start at one.
        self.assertEqual(self.gate(['parking','parking_connection','sector_border']),
                         ['sector_access_incomplete:parking,parking_connection,sector_border:s'])
        self.assertEqual(self.gate(['approach','parking','parking_connection','sector_border']),
                         ['sector_access_incomplete:approach,parking,parking_connection,sector_border:s'])

    def test_written_directions_suffice_only_outside_routing_coverage(self):
        self.assertEqual(self.gate(['parking_connection','sector_border']),['sector_access_incomplete:parking_connection,sector_border:s'])
        self.assertEqual(self.gate(['parking_connection','sector_border'],outside=True),[])
        self.assertEqual(self.gate(['parking','parking_connection'],outside=True),['sector_access_incomplete:parking:s'])


class CompilerFailureTests(unittest.TestCase):
    """No database: the assembler's refusal keeps its stable code and its reason."""

    def test_the_code_stays_stable_and_the_reason_is_kept(self):
        error = assembly.CompilerFailure('climb_assembly_failed', 'Error: One identified RockSuite Climb is required')
        self.assertIsInstance(error, ValueError)
        self.assertEqual(str(error), 'climb_assembly_failed')
        self.assertIn('One identified RockSuite Climb', error.detail)

    def test_long_output_keeps_the_message_and_the_end_within_the_bound(self):
        stderr = ('Error: first line names the rule\n' + 'x' * 10000 + '\nlast frame').encode()
        detail = assembly.failure_detail(stderr, 1)
        self.assertLessEqual(len(detail), assembly.DETAIL_BYTES + 3)
        self.assertTrue(detail.startswith('Error: first line names the rule'))
        self.assertTrue(detail.endswith('last frame'))

    def test_silent_failures_still_say_what_happened(self):
        self.assertEqual(assembly.failure_detail(b'', 137), 'exit 137')
        self.assertEqual(assembly.failure_detail(None, 0), 'assembler output exceeded its bound')

    def test_a_real_assembler_refusal_carries_its_reason(self):
        if not assembly.BUNDLE.exists():
            self.skipTest('assembler bundle not built')
        with self.assertRaises(assembly.CompilerFailure) as caught:
            assembly.compiler('validate', {'schemaVersion': 2})
        self.assertEqual(str(caught.exception), 'invalid_rocksuite_climb')
        self.assertTrue(caught.exception.detail)
