"""Synthetic signed PDF cells, local broker journal, and a stub native provider."""
from contextlib import closing
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from rockingest_engine import guide_proposal_broker as broker
from rockingest_guide_observer import pdf_name_review, pdf_name_vision as vision, proposal_protocol as protocol, proposals, supervision
import test_guide_pdf_name_review as source_fixture
import test_guide_proposal_broker as broker_fixture


class PDFNameVision(unittest.TestCase):
    def setUp(self):
        self.source = source_fixture.PDFNameReview()
        self.source.setUp()
        self.addCleanup(self.source.doCleanups)
        self.broker = broker_fixture.ProposalBroker()
        self.broker.setUp()
        self.addCleanup(self.broker.doCleanups)
        self.db = self.source.sqlite
        self.source.ingest_sidecar()
        edition = source_fixture.fixtures.EDITION
        row = dict(proposals.pdf_name_scopes(self.db,edition).fetchone())
        row['capture_snapshot'] = row['complete_snapshot']
        self.audit_row = row
        packets = proposals.capture_rows(self.db,row,(pdf_name_review.KIND,))
        self.items = {p['number']:p for p in packets}
        self.calls = []
        self.expected_canaries = []
        self.response = {'attachmentRole':vision.NAME,'decision':'propose','name':'Puerta Clara','reason':'complete_print'}
        self.fail_negative = False
        self.alter_after_call = False
        self.enterContext(patch.object(broker,'Feed',return_value=self.source.feed))
        control = Path(self.source.temp)/'control'
        supervision.init(control)
        self.control = control
        runtime = supervision.Runtime(control,Path(self.source.temp)/'broker-status',mode='read-only')
        self.enterContext(patch.object(broker.app.state,'runtime',runtime,create=True))
        fixture = broker.pdf_name_canary_fixture
        def canary(nonce,partial):
            raw,expected=fixture(nonce,partial)
            self.expected_canaries.append(expected)
            return raw,expected
        self.enterContext(patch.object(broker,'pdf_name_canary_fixture',side_effect=canary))
        self.enterContext(patch.object(broker,'native',side_effect=self.native))
        self.install_audit(self.items['A'],'unverified','pdf_name_same_raster_engine_agreement',100)
        self.install_audit(self.items['B'],'match','same_raster_and_retained_name',101)
        self.install_audit(self.items['C'],'unverified','pdf_name_raster_row_label_unverified',102)
        with self.db:
            proposals.choose_pdf_name_targets(self.db,103,edition,'pdf-blind-test',8)
        self.worker_row = proposals.fair_target(self.db,103,edition)
        self.case = json.loads(self.worker_row['case_json'])
        self.refs,reason = proposals.selection(self.db,self.worker_row,self.case)
        self.assertIsNone(reason)
        self.assertEqual(self.case['number'],'A')
        self.assertEqual(len(self.refs),4)

    def install_audit(self,item,state,reason,now):
        _,receipts,_ = pdf_name_review.read_refs(self.db,self.source.feed,self.audit_row,item)
        with self.db:
            pdf_name_review.record(self.db,self.audit_row,item,protocol.digest([item['key'],now]),{
                'state':state,'reason':reason,'textOrigin':item['textOrigin'],'readReceipts':receipts,
                'rasterName':item['name']},now)

    def native(self,route,prompt,schema,images,config,identifier):
        self.assertEqual(route['access'],'subscription')
        self.assertEqual(schema,vision.SCHEMA)
        self.assertEqual(len(images),1)
        self.assertEqual(images[0][0],'image/png')
        if prompt==vision.CANARY_PROMPT:
            expected=self.expected_canaries.pop(0)
            self.calls.append('canary_'+expected['decision'])
            if expected['decision']=='abstain' and self.fail_negative:
                expected=self.response
            return protocol.canonical(expected).decode(),{'output_tokens':10}
        self.assertTrue(prompt.startswith(vision.PROMPT))
        self.assertNotIn('PuertaClara',prompt)
        self.assertNotIn('España',prompt)
        self.assertNotIn('Boulder 14',prompt)
        self.calls.append('proposal')
        if self.alter_after_call:
            self.source.inventory_current=False
        return protocol.canonical(self.response).decode(),{'output_tokens':11}

    def commission(self):
        config=self.broker.config
        route=broker.commissioned(config,broker.time())[0]
        with closing(broker.db_state(config)) as db:
            return broker.pdf_name_canary(db,config,'commissioning',route,False)

    def post(self,case=None,refs=None,**extra):
        return self.broker.post({'contract':protocol.CONTRACT,'case':case or self.case,
                                 'evidence':refs or self.refs,**extra})

    def test_scoped_worker_and_http_native_proposal_is_never_an_owner_offer(self):
        self.assertIsNone(proposals.fair_target(self.db,103))
        self.assertEqual(self.db.execute('SELECT count(*) FROM proposal_targets').fetchone()[0],1)
        self.assertEqual(self.post().json()['error'],'proposal_pdf_name_vision_uncommissioned')
        self.assertEqual(self.calls,[])
        self.commission()
        route=broker.commissioned(self.broker.config,broker.time())[0]
        with closing(broker.db_state(self.broker.config)) as state:
            self.assertEqual({r['route'] for r in state.execute('SELECT route FROM canaries')},
                             {broker.profile_route(route,pdf_vision=True)['route']})
        with self.broker.loopback_worker_broker() as http:
            status=proposals.run_one(self.db,http,104,30,pdf_edition=self.case['editionId'])
        self.assertEqual(status,vision.PENDING)
        received=json.loads(self.db.execute('SELECT record FROM proposal_results').fetchone()[0])
        self.assertEqual(received['output']['name'],'Puerta Clara')
        self.assertEqual(received['checks']['independentComparison'],'pending')
        self.assertFalse(received['checks']['reviewedLiteral'])
        self.assertNotIn('markedOffer',received)
        self.assertEqual(received['checks']['sourceProof']['nameBox'],self.case['sourceLocation']['cellBox'])
        self.assertEqual(received['checks']['sourceProof']['pageId'],self.case['sourceLocation']['pageId'])
        self.assertEqual(len(received['evidence']),4)
        self.assertEqual(self.post().json()['status'],vision.PENDING)
        self.assertEqual(self.calls,['canary_propose','canary_abstain','proposal'])
        self.assertEqual(self.db.execute('SELECT count(*) FROM review_findings').fetchone()[0],0)

    def test_negative_canary_and_pause_cannot_discharge_a_proposal(self):
        self.fail_negative=True
        with self.assertRaisesRegex(broker.Refusal,'canary_failed'):
            self.commission()
        self.assertEqual(self.post().json()['error'],'proposal_pdf_name_vision_uncommissioned')
        (self.control/supervision.PAUSE).touch()
        self.assertEqual(self.post().json()['error'],'proposal_broker_paused')
        self.assertEqual(self.calls,['canary_propose','canary_abstain'])

    def test_worker_defers_uncommissioned_route_without_consuming_an_attempt(self):
        with self.broker.loopback_worker_broker() as http:
            self.assertEqual(proposals.run_one(self.db,http,104,30,pdf_edition=self.case['editionId']),
                             'proposal_pdf_name_vision_uncommissioned')
            self.assertEqual(self.db.execute('SELECT runs,next_at FROM proposal_targets').fetchone()[:],(0,164))
            self.assertEqual(self.calls,[])
            self.commission()
            self.assertEqual(proposals.run_one(self.db,http,165,30,pdf_edition=self.case['editionId']),vision.PENDING)
        receipts=[json.loads(row[0]) for row in self.db.execute('SELECT record FROM proposal_results ORDER BY rowid')]
        self.assertEqual([receipt['status'] for receipt in receipts],[protocol.DEFERRED,vision.PENDING])
        self.assertEqual(self.calls,['canary_propose','canary_abstain','proposal'])

    def test_mispaired_box_and_mixed_snapshot_fail_before_native(self):
        self.commission()
        shifted={**self.case,'sourceLocation':{**self.case['sourceLocation']}}
        box=shifted['sourceLocation']['cellBox'].copy()
        box[0]+=.001
        shifted['sourceLocation']['cellBox']=box
        self.assertEqual(self.post(case=shifted).json()['status'],vision.UNAVAILABLE)
        refs=[{**r,'snapshot':'f'*64} if n==0 else r for n,r in enumerate(self.refs)]
        self.assertEqual(self.post(refs=refs).status_code,400)
        self.assertEqual(self.calls,['canary_propose','canary_abstain'])

    def test_disappearing_signed_source_after_provider_discards_output_without_retry(self):
        self.commission()
        self.alter_after_call=True
        result=self.post().json()
        self.assertEqual(result['status'],'evidence_changed_before_audit')
        self.assertIsNone(result['output'])
        self.assertEqual(self.post().json()['status'],'evidence_changed_before_replay')
        self.assertEqual(self.calls,['canary_propose','canary_abstain','proposal'])

    def test_unknown_output_has_no_freeform_rejection_and_no_retry(self):
        self.commission()
        self.response={**self.response,'name':'https://bad.invalid','inventedField':'do not retain this'}
        result=self.post().json()
        self.assertEqual(result['status'],vision.INVALID)
        self.assertIsNone(result['output'])
        self.assertNotIn('do not retain',json.dumps(result))
        self.assertEqual(self.post(retryOf=result['provider']['attemptId']).status_code,400)
        self.assertEqual(self.calls,['canary_propose','canary_abstain','proposal'])

    def test_valid_native_abstention_and_daily_budget(self):
        self.commission()
        self.broker.config['dailyAttempts']=2
        refused=self.post().json()
        self.assertEqual(refused['status'],protocol.DEFERRED)
        self.assertEqual(refused['reason'],protocol.BUDGET_REASON)
        self.assertEqual(self.calls,['canary_propose','canary_abstain'])
        self.broker.config['dailyAttempts']=10
        self.response={'attachmentRole':vision.NAME,'decision':'abstain','name':None,'reason':'unreadable'}
        # The protected daily deferral remains until the route becomes eligible
        # again, even if a study operator raises a local limit in the meantime.
        self.assertEqual(self.post().json()['status'],protocol.DEFERRED)
        now=refused['nextEligibleAt']+1
        with patch.object(broker,'time',return_value=now):
            self.assertEqual(self.post().json()['status'],vision.ABSTAINED)
        self.assertEqual(self.calls,['canary_propose','canary_abstain','proposal'])

    def test_paid_identity_is_physical_crop_scope_not_current_audit_label(self):
        changed={**self.case,'inventoryId':source_fixture.fixtures.OLD,
                 'holdCode':'raster_name_disagreement','sourceLocation':{**self.case['sourceLocation'],'accountingKey':'d'*64}}
        self.assertEqual(protocol.proposal_key(changed,()),protocol.proposal_key(self.case,self.refs))

    def test_newest_audit_or_moved_capture_cannot_admit_an_old_request(self):
        self.install_audit(self.items['A'],'match','same_raster_and_retained_name',105)
        refs,reason=proposals.selection(self.db,self.worker_row,self.case)
        self.assertFalse(refs)
        self.assertEqual(reason,'pdf_name_vision_audit_not_current')
        self.assertEqual(self.calls,[])


if __name__=='__main__':
    unittest.main()
