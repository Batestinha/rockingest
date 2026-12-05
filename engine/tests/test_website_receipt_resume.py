"""Offline exercises of the ordinary website recovery and progress paths."""
import json
from contextlib import nullcontext
from copy import deepcopy
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import UUID

import httpx

import foreground_delivery
from rockingest_engine import climb_assembly, source_appearances, website_photo_stability


EDITION = str(UUID(int=20))
SOURCE = str(UUID(int=21))
SUBJECT = str(UUID(int=22))
CLIMB = str(UUID(int=23))
DELIVERY = str(UUID(int=24))
REVISION = str(UUID(int=25))
OTHER_SUBJECT = str(UUID(int=26))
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

    def execute(self, query, args=()):
        if 'FROM source_import_sections' in query:
            assert args == (EDITION,SECTION,SOURCE,ORIGINAL)
            assert "entry->>'subjectId'=a.subject_id::text" in query
            return read_result([{'climb_id':CLIMB,'revision_id':REVISION}] if self.receipt is None else [])
        if 'FROM climb_outbox' in query:
            assert args == (EDITION,[CLIMB],[CLIMB])
            return read_result([self.row])
        if 'UPDATE climb_outbox' in query:
            assert args[1]==DELIVERY
            self.receipt = args[0].obj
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
            if operation=='match':
                self.assertEqual(foreground_delivery.recover_website_receipts(VERSION,SECTION),
                                 {'receipts':[],'refusals':[]})
            send.assert_not_called()
            seals.assert_not_called()
        self.assertEqual(len(events),1)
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
        entries = [{'subjectId':SUBJECT,'appearances':[],'number':'1','place':'Wall','name':'A'},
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
        self.assertEqual(params,(EDITION,[SUBJECT,OTHER_SUBJECT]))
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
