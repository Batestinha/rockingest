"""Offline exercises of the ordinary website recovery and progress paths."""
import json
from contextlib import ExitStack, nullcontext
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import UUID

import httpx

import foreground_delivery
import foreground_website_rows
from rockingest_engine import climb_assembly, source_appearances, source_imports, source_readers, website_photo_stability


EDITION = str(UUID(int=20))
SOURCE = str(UUID(int=21))
SUBJECT = 'abcdef01-2345-6789-8abc-def012345678'
CLIMB = str(UUID(int=23))
DELIVERY = str(UUID(int=24))
REVISION = str(UUID(int=25))
OTHER_SUBJECT = str(UUID(int=26))
INVENTORY = str(UUID(int=40))
SECTION = 'https://example.test/sector'
ORIGINAL = 'a'*64
VERSION = {'id':EDITION,'source_id':SOURCE,'sha256':ORIGINAL}


def sealed_body():
    return {'sourceDocumentId':EDITION,'sourceId':SOURCE,'sourceSha256':ORIGINAL,'climbId':CLIMB,
            'idempotencyKey':DELIVERY,'revisionId':REVISION,'revision':1,'operation':'UPSERT',
            'records':[]}


def read_result(rows=()):
    cursor = Mock()
    cursor.fetchall.return_value = rows
    cursor.fetchone.return_value = rows[0] if rows else None
    cursor.rowcount = 1
    return cursor


class PendingDeliveryDatabase:
    def __init__(self):
        body = sealed_body()
        self.row = {'id':DELIVERY,'climb_id':CLIMB,'payload':body,'payload_sha256':climb_assembly.wire_digest(body),
                    'source_id':SOURCE,'version_id':EDITION,'assembly_id':str(UUID(int=30))}
        self.receipt = None
        self.receipt_writes = 0

    def execute(self, query, args=()):
        if 'FROM source_import_sections' in query:
            assert args == (SOURCE,ORIGINAL,None,'',9,EDITION,SECTION)
            assert "lower(entry->>'subjectId')=a.subject_id::text" in query
            return read_result([{'climb_id':CLIMB,'revision_id':REVISION,'inventory_id':INVENTORY}]
                               if self.receipt is None else [])
        if 'FOR UPDATE' in query:
            assert args == (DELIVERY,self.row['payload_sha256'])
            return read_result([{'id':DELIVERY}] if self.receipt is None else [])
        if 'FROM climb_outbox' in query:
            assert args == (EDITION,[CLIMB],[CLIMB])
            return read_result([self.row])
        if 'UPDATE climb_outbox SET error_code' in query:
            assert args[1:3]==(DELIVERY,self.row['payload_sha256'])
            self.row['error_code'] = args[0]
            return read_result()
        if 'UPDATE climb_outbox' in query:
            assert args[1]==DELIVERY
            self.receipt = args[0].obj
            self.receipt_writes += 1
            return read_result()
        if 'UPDATE climb_work' in query or 'SELECT subject_id FROM climb_assemblies' in query:
            return read_result()
        raise AssertionError(query)


class ReceiptResumeTests(TestCase):
    def exercise(self, operation):
        db = PendingDeliveryDatabase()
        events = []
        expected = {key:db.row['payload'][key] for key in ('idempotencyKey','revisionId','climbId','revision','operation')}
        expected.update(payloadSha256=db.row['payload_sha256'],complete=False)
        frozen = json.dumps(db.row['payload'],sort_keys=True)
        client = Mock()

        def request(url,params,headers):
            events.append((url,params,headers))
            assert url.endswith(f'/{DELIVERY}/receipt')
            assert params=={'payloadSha256':db.row['payload_sha256']} and headers['authorization']=='Bearer fixture'
            if operation=='missing':
                return httpx.Response(404)
            return httpx.Response(200,json=expected if operation=='match' else {**expected,'revisionId':OTHER_SUBJECT})

        client.get.side_effect = request
        for_race = operation=='concurrent'
        if for_race:
            def concurrent_reply(url, params, headers):
                db.receipt = expected
                events.append((url,params,headers))
                return httpx.Response(200,json=expected)
            client.get.side_effect = concurrent_reply
        with (patch.object(foreground_delivery,'connect',side_effect=lambda:nullcontext(db)),
              patch.object(foreground_delivery,'owner_deliveries_paused',return_value=False),
              patch.object(foreground_delivery,'producer_seals') as seals,
              patch.object(foreground_delivery,'token',return_value='fixture'),
              patch.object(foreground_delivery.httpx,'Client',return_value=nullcontext(client)),
              patch.dict(foreground_delivery.os.environ,{'ROCKDB_APPROVED_DELIVERY_ORIGIN':'https://owner.test'}),
              patch.object(climb_assembly,'compiler'),
              patch('rockingest_engine.climb_assets.acknowledge_maps'),
              patch('rockingest_engine.climb_retraction.is_retraction',return_value=False),
              patch('rockingest_engine.source_imports.enabled',return_value=False),
              patch.object(climb_assembly,'send_contribution') as send):
            outcome = foreground_delivery.recover_website_receipts(VERSION,SECTION)
            seals.assert_not_called()
            if operation=='wrong':
                client.get.side_effect = None
                client.get.return_value = httpx.Response(404)
                retained = foreground_delivery.deliver(EDITION,climb_id=CLIMB)
                self.assertEqual(retained['refusals'][0]['code'],'climb_receipt_mismatch')
            if operation=='match':
                self.assertEqual(foreground_delivery.recover_website_receipts(VERSION,SECTION),
                                 {'receipts':[],'refusals':[]})
            send.assert_not_called()
        self.assertEqual(len(events),1)
        self.assertEqual(db.receipt_writes, int(operation=='match'))
        self.assertEqual(json.dumps(db.row['payload'],sort_keys=True),frozen)
        return outcome,db.receipt,expected

    def test_exact_owner_ack_recovers_pending_envelope_once(self):
        outcome,receipt,expected = self.exercise('match')
        self.assertEqual(receipt,expected)
        self.assertEqual(outcome,{'receipts':[{'id':DELIVERY,'payloadSha256':expected['payloadSha256'],'climbId':CLIMB}],
                                  'refusals':[]})

    def test_wrong_ack_holds_and_404_leaves_normal_sending_available(self):
        mismatch,recorded,_ = self.exercise('wrong')
        self.assertIsNone(recorded)
        self.assertEqual(mismatch['refusals'][0]['code'],'climb_receipt_mismatch')
        missing,recorded,_ = self.exercise('missing')
        self.assertIsNone(recorded)
        self.assertEqual(missing,{'receipts':[],'refusals':[]})

    def test_concurrent_ack_is_not_applied_twice(self):
        outcome,receipt,expected = self.exercise('concurrent')
        self.assertEqual(receipt,expected)
        self.assertEqual(outcome,{'receipts':[],'refusals':[]})

    def test_definitive_missing_receipt_sends_the_existing_body_when_current(self):
        db = PendingDeliveryDatabase()
        body = deepcopy(db.row['payload'])
        expected = {key:body[key] for key in ('idempotencyKey','revisionId','climbId','revision','operation')}
        expected.update(payloadSha256=db.row['payload_sha256'],complete=False)
        client = Mock()
        client.get.side_effect = [httpx.Response(404),httpx.Response(404),httpx.Response(200,json=expected)]
        with (patch.object(foreground_delivery,'connect',side_effect=lambda:nullcontext(db)),
              patch.object(foreground_delivery,'owner_deliveries_paused',return_value=False),
              patch.object(foreground_delivery,'producer_seals',return_value=nullcontext()),
              patch.object(foreground_delivery,'token',return_value='fixture'),
              patch.object(foreground_delivery.httpx,'Client',return_value=nullcontext(client)),
              patch.dict(foreground_delivery.os.environ,{'ROCKDB_APPROVED_DELIVERY_ORIGIN':'https://owner.test'}),
              patch.object(climb_assembly,'compiler'),
              patch.object(climb_assembly,'verify_before_post') as verify,
              patch('rockingest_engine.climb_assets.acknowledge_maps'),
              patch('rockingest_engine.climb_retraction.is_retraction',return_value=False),
              patch('rockingest_engine.source_imports.enabled',return_value=False),
              patch.object(climb_assembly,'send_contribution',return_value=httpx.Response(200,json=expected)) as send):
            outcome = foreground_delivery.recover_website_receipts(VERSION,SECTION)
            self.assertEqual(outcome,{'receipts':[],'refusals':[]})
            result = foreground_delivery.deliver(EDITION,climb_id=CLIMB,current={CLIMB:db.row['assembly_id']})
            self.assertEqual(result['posts'],1)
            verify.assert_called_once_with(db,db.row)
            send.assert_called_once_with(client,'https://owner.test',{'authorization':'Bearer fixture'},
                                         body,expected['payloadSha256'])
        self.assertEqual(db.row['payload'],body)
        self.assertEqual(db.receipt,expected)

    def test_progress_joins_bound_subject_before_stage_three(self):
        entries = [{'subjectId':SUBJECT.upper(),'appearances':[],'number':'1','place':'Wall','name':'A'},
                   {'subjectId':OTHER_SUBJECT,'appearances':[],'number':'2','place':'Wall','name':'B'},
                   {'appearances':[],'number':'3','place':'Wall','name':'C'}]
        section = {'input':{'section':SECTION,'entries':entries,'stage':2,'unresolved':[]},'updated_at':None}
        db = Mock()
        db.execute.side_effect = [read_result([{'id':EDITION,'sha256':ORIGINAL}]),read_result([section]),
            [{'subject_id':UUID(SUBJECT),'climb_id':CLIMB}],
            [{'climb_id':CLIMB,'payload_sha256':'p','revision':1}],[],
            read_result(),read_result()]
        progress = source_appearances.report(db,SOURCE,EDITION,section=SECTION)
        self.assertEqual([r['climbId'] for r in progress['entries']],[CLIMB,None,None])
        self.assertEqual(progress['entries'][0]['ownerReceipt'],{'payloadSha256':'p','revision':1})
        self.assertEqual(progress['received'],1)
        statement,params = db.execute.call_args_list[2].args
        self.assertIn('HAVING count(DISTINCT climb_id)=1',statement)
        self.assertEqual(params,(EDITION,sorted([SUBJECT,OTHER_SUBJECT])))
        self.assertNotIn('climbId',entries[0])


class RetainedPreparationTests(TestCase):
    def proof(self, lines):
        return {'subjectIds':[SUBJECT,OTHER_SUBJECT],'lines':lines,'result':{'lines':lines}}, {'lines':lines}

    def test_exact_own_geometry_and_known_unattached_photo(self):
        own = {'subjectId':SUBJECT,'points':[[0.2,0.8],[0.2,0.2]]}
        sibling = {'subjectId':OTHER_SUBJECT,'points':[[0.4,0.9],[0.4,0.3]]}
        old = {'assetId':'file','sha256':'picture','preparation':{'cleanupId':'a','verificationId':'b'}}
        new = {**old,'preparation':{'cleanupId':'x','verificationId':'y'}}
        for original,current,drawn,same in (
                ([own],[own,sibling],True,True),
                ([],[sibling],False,True),
                ([],[sibling],True,False),
                ([],[own,sibling],False,False),
                ([own],[sibling],True,False)):
            with self.subTest(original=original,current=current,drawn=drawn), patch.object(
                    website_photo_stability,'photo_proof',side_effect=[self.proof(original),self.proof(current)]):
                self.assertEqual(website_photo_stability.equivalent_media(None,VERSION,SUBJECT,old,new,drawn=drawn),same)

    def test_incomplete_authenticated_receipt_retains_preparation_but_new_processing_revises(self):
        old = {'assetId':'file','sha256':'picture','preparation':{'cleanupId':'a','verificationId':'b'}}
        new = {**old,'preparation':{'cleanupId':'x','verificationId':'y'}}
        record = {'id':CLIMB,'fields':{'media':[old]}}
        prior = {**sealed_body(),'assembly':{'rulesVersion':6,'assessmentIds':[]},'records':[{**record,'revision':1}],
                 'approvals':[],'sources':[]}
        checksum = climb_assembly.wire_digest(prior)
        receipt = {**{key:prior[key] for key in ('climbId','idempotencyKey','revisionId','revision','operation')},
                   'payloadSha256':checksum,'complete':False}
        delivered = {'payload':prior,'payload_sha256':checksum,'receipt':receipt,'version_id':EDITION}
        head = {'climb_id':CLIMB,'revision_id':REVISION,'revision':1,'operation':'UPSERT','context_ids':[]}
        owner = {'records':[{'record':{'id':CLIMB},'contributions':[{'key':f'rocksuite:{SOURCE}:{CLIMB}',
                 'revision':1,'withdrawn':False,'fields':record['fields']}]}]}
        candidate = {'id':CLIMB,'subjectId':SUBJECT,'records':[{**record,'fields':{'media':[new]}}],'retireLegacyContext':[]}
        db = Mock()
        db.execute.return_value = read_result([{'record_id':CLIMB,'accepted_revision':1,'revision':1,
                                                'content_sha256':climb_assembly.wire_digest(record)}])
        def witness():
            return website_photo_stability.retained_records(db,VERSION,candidate,owner,head,delivered,[],[],set())
        with (patch.object(website_photo_stability,'equivalent_media',return_value=True),
              patch('rockingest_engine.climb_preparation.assessment_ids',return_value=[])):
            self.assertEqual(witness(),[{'assetId':'file','from':'y','verificationId':'b'}])
            changed = deepcopy(candidate['records'])
            changed[0]['fields']['climb'] = {'processing':[{'status':'PENDING'}]}
            candidate['records']=changed
            self.assertIsNone(witness())
            candidate['records']=[{**record,'fields':{'media':[new]}}]
            receipt['revisionId']=OTHER_SUBJECT
            self.assertIsNone(witness())


class ScheduledRecoveryTests(TestCase):
    def test_registered_job_restarts_past_eight_unresolved_heads_before_photo_work(self):
        class PhotoPhaseReached(BaseException):
            pass

        rows = {}
        for number in range(1,10):
            climb_id = str(UUID(int=100+number))
            delivery_id = UUID(int=200+number)
            revision = str(UUID(int=300+number))
            body = {**sealed_body(),'climbId':climb_id,'idempotencyKey':str(delivery_id),'revisionId':revision}
            rows[climb_id] = {'climb_id':climb_id,'id':delivery_id,'payload':body,'source_id':SOURCE,
                              'version_id':EDITION,'assembly_id':str(UUID(int=400+number)),
                              'payload_sha256':climb_assembly.wire_digest(body)}
        earlier,last = list(rows)[:-1],list(rows)[-1]
        accepted = rows[last]
        receipt = {key:accepted['payload'][key] for key in ('idempotencyKey','revisionId','climbId','revision','operation')}
        receipt.update(payloadSha256=accepted['payload_sha256'],complete=False)
        version = {**VERSION,'media_type':'application/zip','capture_closed':True}
        job = {'id':str(UUID(int=50)),'version_id':EDITION,'state':'ready','attempts':0,'basis':'fixture','outcome':None,
               'input':{'reader':'reader','step':'website:'+SECTION,'section':SECTION,'sha256':ORIGINAL,'overviews':[]}}
        observed_gets = []
        attempted_cursors = []
        receipt_writes = []
        nested_db = Mock()

        def db_query(query,params=()):
            if 'SELECT j.*' in query:
                return read_result([deepcopy(job)])
            if "SET state='running'" in query:
                job.update(state='running',attempts=job['attempts']+1)
                return read_result()
            if 'SET state=%s,outcome=%s' in query:
                state,outcome,advanced,*_ = params
                job.update(state=state,outcome=json.loads(json.dumps(outcome.obj)))
                if advanced:
                    job['attempts'] = 0
                return read_result()
            if 'SELECT id,sha256,source_id,media_type FROM versions' in query or 'SELECT v.*,s.kind' in query:
                return read_result([version])
            if 'FROM source_import_runs' in query and 'version_id=%s AND input' in query:
                self.assertEqual(params[2].obj,{key:value for key,value in job['input'].items() if key!='reader'})
                return read_result([{'id':job['id']}])
            if 'pg_advisory_xact_lock' in query or 'source_sector_capture_component' in query:
                return read_result()
            if 'FROM source_copy_receipts' in query:
                return read_result([{'receipt':{}}])
            if 'LEFT JOIN LATERAL' in query:
                source,orig,inventory,cursor,limit,edition,section = params
                self.assertEqual((source,orig,limit,edition,section),(SOURCE,ORIGINAL,9,EDITION,SECTION))
                self.assertIn('o.climb_id COLLATE "C">',query)
                attempted_cursors.append(cursor)
                available = [climb for climb in rows if (inventory!=INVENTORY or climb>cursor)
                             and not (climb==last and receipt_writes)]
                records=[{'inventory_id':INVENTORY,'climb_id':climb,
                          'revision_id':None if climb in earlier[:4] else rows[climb]['payload']['revisionId']}
                          for climb in available[:limit]]
                return read_result(records)
            if 'FOR UPDATE' in query:
                return read_result([{'id':accepted['id']}] if not receipt_writes else [])
            if 'FROM climb_outbox WHERE version_id=' in query:
                return read_result([rows[climb] for climb in params[1]])
            if 'UPDATE climb_outbox SET state' in query:
                receipt_writes.append(params[0].obj)
                return read_result()
            if 'UPDATE climb_work' in query or 'SELECT subject_id' in query:
                return read_result()
            raise AssertionError(query)

        nested_db.execute.side_effect = db_query
        catalog = Mock()
        def lookup(url,params,headers):
            self.assertEqual(headers,{'authorization':'Bearer fixture'})
            observed_gets.append(url)
            if url.endswith(str(accepted['id'])+'/receipt'):
                self.assertEqual(params,{'payloadSha256':accepted['payload_sha256']})
                return httpx.Response(200,json=receipt)
            return httpx.Response(404)
        catalog.get.side_effect = lookup
        lock = Mock()
        lock.execute.return_value = read_result([{'owned':True}])
        def stop_before_photos(_):
            self.assertEqual(receipt_writes,[receipt])
            raise PhotoPhaseReached

        with TemporaryDirectory(prefix='website-receipt-pages-') as scratch, ExitStack() as stack:
            for fixture in (
                patch.object(source_imports.psycopg,'connect',return_value=lock),
                patch.object(source_imports,'database_url',return_value='offline'),
                patch.object(source_imports,'check_lane'),
                patch.object(source_imports,'installed_readers',return_value=('reader','reader')),
                patch.object(source_imports,'approval_settings',return_value=(False,None,None)),
                patch.object(source_imports,'reader_revision',return_value='reader'),
                patch.object(source_imports,'connect',side_effect=lambda:nullcontext(nested_db)),
                patch.object(source_readers,'connect',side_effect=lambda:nullcontext(nested_db)),
                patch.object(source_readers.operation_modes,'current',return_value='automatic'),
                patch.object(source_readers.blobs,'root',return_value=Path(scratch)),
                patch.object(source_readers.blobs,'path',return_value=Path(scratch)/'archive'),
                patch.object(foreground_website_rows,'version_record',return_value=version),
                patch.object(foreground_delivery,'connect',side_effect=lambda:nullcontext(nested_db)),
                patch.object(foreground_delivery,'owner_deliveries_paused',return_value=False),
                patch.object(foreground_delivery,'token',return_value='fixture'),
                patch.object(foreground_delivery.httpx,'Client',return_value=nullcontext(catalog)),
                patch.dict(foreground_delivery.os.environ,{'ROCKDB_APPROVED_DELIVERY_ORIGIN':'https://owner.test'}),
                patch.object(climb_assembly,'compiler'),
                patch('rockingest_engine.climb_assets.acknowledge_maps'),
                patch('rockingest_engine.climb_retraction.is_retraction',return_value=False),
                patch.object(source_imports,'enabled',return_value=False),
            ):
                stack.enter_context(fixture)
            photos = stack.enter_context(patch.object(foreground_website_rows,'ZipFile',side_effect=stop_before_photos))
            seals = stack.enter_context(patch.object(foreground_delivery,'producer_seals'))
            send = stack.enter_context(patch.object(climb_assembly,'send_contribution'))
            self.assertTrue(source_imports.once())
            self.assertEqual(len(observed_gets),4)
            self.assertEqual(job['state'],'waiting')
            self.assertEqual(job['attempts'],0)
            self.assertEqual(job['outcome']['receiptRecovery'],{'inventoryId':INVENTORY,'afterClimbId':earlier[-1]})
            after_page = deepcopy(job)
            self.assertEqual(source_imports.submit(nested_db,EDITION,'website:'+SECTION,section=SECTION,overviews=[]),job['id'])
            self.assertEqual(job,after_page)
            photos.assert_not_called()
            self.assertEqual(receipt_writes,[])
            with self.assertRaises(PhotoPhaseReached):
                # The durable database outcome is reread in this next invocation.
                # Stop at the photo boundary to exercise scheduling without doing image work.
                source_imports.once()
            self.assertEqual(attempted_cursors,['',earlier[-1]])
            self.assertEqual(len(observed_gets),5)
            self.assertEqual(receipt_writes,[receipt])
            self.assertTrue(photos.called)
            send.assert_not_called()
            seals.assert_not_called()
