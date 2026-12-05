"""Terminal rule refusal is a durable, exact-seal observation—not an approval."""
import gzip
import inspect
import json
import os
from pathlib import Path
import unittest
from contextlib import nullcontext
from copy import deepcopy
from unittest.mock import patch
import httpx
from rockingest_engine import climb_assembly as assembly, owner_delivery_refusal as owner
import foreground_delivery as foreground
from test_owner_refusal_provenance import envelope, DB, Result, DELIVERY, EDITION, CLIMB, ASSEMBLY

BODY={'error':'climb_rules_refused','reason':'documentary_photos_disabled','message':'private body never logged'}

class RuleDB(DB):
    def execute(self,sql,args=()):
        if "SELECT details->>'detail'" in sql:
            return Result([{'detail':event['detail']} for ident,action,event in reversed(self.events)
                           if ident==args[0] and action=='rocksuite.climb_delivery.superseded'])
        if 'ORDER BY climb_id,revision' in sql and 'state IN (' in sql:
            return Result([self.row] if self.row['state'] in ('pending','waiting') else [])
        if 'UPDATE climb_outbox SET' in sql and 'payload_sha256=%s' in sql and 'RETURNING id' in sql:
            self.queries.append((sql,args))
            if args[1:3]!=(self.row['id'],self.row['payload_sha256']) or self.row['state'] not in ('pending','waiting') or self.row.get('receipt'):
                return Result([])
            self.row['error_code']=args[0]
            if "state='superseded'" in sql:self.row['state']='superseded'
            if "state='waiting'" in sql.split('WHERE')[0]:self.row['state']='waiting'
            return Result([{'id':self.row['id']}])
        return super().execute(sql,args)

class Refusal(unittest.TestCase):
    def test_exact_rule_and_unknown_reason(self):
        row=envelope();w=owner.rule(422,BODY,row)
        self.assertEqual(w['reason'],'documentary_photos_disabled')
        self.assertEqual(w['ownerError'],'climb_rules_refused')
        self.assertEqual(owner.checked_witness(row,w),w)
        self.assertNotIn('private body',json.dumps(w))
        self.assertEqual(assembly.refusal_code(BODY),'documentary_photos_disabled')
        self.assertIsNone(owner.rule(503,BODY,row))
        self.assertIsNone(owner.rule(422,BODY,{**row,'payload_sha256':'0'*64}))
        self.assertIsNone(owner.checked_witness(row,{**w,'editionId':'00000000-0000-4000-8000-000000000001'}))
        self.assertEqual(owner.rule(422,{**BODY,'reason':'privateSecret'},row)['reason'],'climb_rules_refused')
        self.assertIsNone(owner.rule(422,{**BODY,'reason':'unverified_readings_disabled'},row))
        self.assertTrue(assembly.terminal_refusal(422,BODY))

    def foreground(self,statuses):
        row=envelope();db=RuleDB(row)
        with patch.dict(os.environ,{'ROCKDB_APPROVED_DELIVERY_ORIGIN':'https://owner.invalid'}),           patch.object(foreground,'connect',side_effect=lambda:nullcontext(db)),           patch.object(foreground,'owner_deliveries_paused',return_value=False),           patch.object(foreground,'token',return_value='synthetic'),           patch.object(foreground,'producer_seals',side_effect=nullcontext),           patch.object(foreground.httpx,'Client') as factory,           patch.object(assembly,'compiler'),patch.object(assembly,'verify_before_post'),           patch.object(assembly,'send_contribution',return_value=httpx.Response(422,json=BODY)) as sent,           patch.object(owner,'audit',side_effect=db.append),           patch.object(assembly,'accepted',side_effect=lambda _d,r,receipt:r.update(state='delivered',receipt=receipt)) as accepted:
            client=factory.return_value.__enter__.return_value
            client.get.side_effect=[httpx.Response(v,json={'receipt':'existing'} if v==200 else {}) for v in statuses]
            first=foreground.deliver(EDITION,current={CLIMB:ASSEMBLY})
            second=foreground.deliver(EDITION,current={CLIMB:ASSEMBLY})
            return row,db,first,second,sent.call_count,accepted.call_count

    def test_foreground_422_holds_once(self):
        row,db,a,b,posts,accepted=self.foreground([404,404])
        self.assertEqual((posts,accepted),(1,0))
        self.assertEqual(row['state'],'superseded')
        self.assertEqual(a['refusals'][0]['ownerRefusal']['reason'],'documentary_photos_disabled')
        self.assertEqual(b['pending'],0)
        self.assertEqual(len(db.events),2)
        self.assertEqual(owner.retained(db,DELIVERY),a['refusals'][0]['ownerRefusal'])
        self.assertEqual(assembly.owner_refusal(db,DELIVERY),'documentary_photos_disabled')

    def test_refusal_then_receipt_unknown_never_reposts(self):
        row,db,a,b,posts,accepted=self.foreground([404,503,404])
        self.assertEqual((posts,accepted),(1,0))
        self.assertEqual(a['refusals'][0]['retryOn'],'receipt_recovery_only')
        self.assertEqual(row['state'],'superseded')
        self.assertEqual(b['posts'],0)
        self.assertEqual(len(db.events),2)

    def test_refusal_then_concurrent_receipt_recovers(self):
        row,db,a,b,posts,accepted=self.foreground([404,200])
        self.assertEqual((posts,accepted),(1,1))
        self.assertEqual(row['state'],'delivered')
        self.assertFalse(db.events)
        self.assertFalse(a['refusals'])

    def test_terminal_rule_actual_worker(self):
        row=envelope();row['payload']['sources']=[{'sourceDocumentId':EDITION}];row['payload_sha256']=assembly.wire_digest(row['payload']);db=RuleDB(row)
        with patch.dict(os.environ,{'ROCKDB_APPROVED_DELIVERY_ORIGIN':'https://owner.invalid'}),           patch.object(assembly,'connect',side_effect=lambda:nullcontext(db)),           patch.object(assembly,'owner_deliveries_paused',return_value=False),patch.object(assembly,'owner_pacing_wait',return_value=0),           patch.object(assembly,'token',return_value='synthetic'),patch.object(assembly,'compiler'),patch.object(assembly,'verify_before_post'),           patch.object(assembly.httpx,'Client') as factory,           patch.object(assembly,'send_contribution',return_value=httpx.Response(422,json=BODY)) as sent,           patch.object(assembly,'retraction_row',return_value=False),patch.object(assembly,'wake'),patch.object(owner,'audit',side_effect=db.append):
            client=factory.return_value.__enter__.return_value;client.get.return_value=httpx.Response(404)
            inspect.unwrap(assembly.deliver_once)(DELIVERY,0)
            inspect.unwrap(assembly.deliver_once)(DELIVERY,1)
            sent.assert_called_once();self.assertEqual(client.get.call_count,2)
        self.assertEqual(row['state'],'superseded');self.assertEqual(len(db.events),2)

    def test_worker_uses_existing_receipt_only_mark_never_posts(self):
        row=envelope();db=RuleDB(row)
        w=owner.rule(422,BODY,row)
        with patch.object(owner,'audit',side_effect=db.append):
            self.assertTrue(owner.retain_pending_rule(db,row,w))
        with patch.dict(os.environ,{'ROCKDB_APPROVED_DELIVERY_ORIGIN':'https://owner.invalid'}), \
          patch.object(assembly,'connect',side_effect=lambda:nullcontext(db)), \
          patch.object(assembly,'owner_deliveries_paused',return_value=False),patch.object(assembly,'owner_pacing_wait',return_value=0), \
          patch.object(assembly,'token',return_value='synthetic'),patch.object(assembly,'compiler'), \
          patch.object(assembly.httpx,'Client') as factory,patch.object(assembly,'send_contribution') as sent, \
          patch.object(assembly,'retraction_row',return_value=False),patch.object(assembly,'wake'),patch.object(owner,'audit',side_effect=db.append):
            factory.return_value.__enter__.return_value.get.return_value=httpx.Response(404)
            inspect.unwrap(assembly.deliver_once)(DELIVERY,0)
            sent.assert_not_called()
        self.assertEqual(row['state'],'superseded');self.assertEqual(len(db.events),2)

    def test_documentary_held_body_released_only_after_fresh_true_capability(self):
        from rockingest_engine import reader_delivery_capabilities as caps
        from rockingest_engine import owner_documentary_recovery as recovery
        row=envelope()
        row['payload']['records'][0]['fields']['media']=[{'documentaryPhoto':{'evidenceId':'authentic fixture'}}]
        row['payload_sha256']=assembly.wire_digest(row['payload']);db=RuleDB(row)
        with patch.dict(os.environ,{'ROCKDB_APPROVED_DELIVERY_ORIGIN':'https://owner.invalid'}), \
          patch.object(foreground,'connect',side_effect=lambda:nullcontext(db)), \
          patch.object(foreground,'owner_deliveries_paused',return_value=False),patch.object(foreground,'token',return_value='synthetic'), \
          patch.object(foreground,'producer_seals',side_effect=nullcontext),patch.object(foreground.httpx,'Client') as factory, \
          patch.object(assembly,'compiler'),patch.object(assembly,'verify_before_post') as verify, \
          patch.object(assembly,'send_contribution',side_effect=[httpx.Response(422,json=BODY),httpx.Response(200,json={'receipt':'accepted'})]) as sent, \
          patch.object(caps,'documentary_state',side_effect=['disabled','unavailable','enabled']) as state, \
          patch.object(recovery,'admit') as admitted,patch.object(owner,'audit',side_effect=db.append), \
          patch.object(assembly,'accepted',side_effect=lambda _d,r,receipt:r.update(state='delivered',receipt=receipt)):
            client=factory.return_value.__enter__.return_value
            client.get.side_effect=[httpx.Response(404),httpx.Response(404),httpx.Response(404),httpx.Response(404),
                 httpx.Response(404),httpx.Response(200,json={'receipt':'accepted'})]
            a=foreground.deliver(EDITION,current={CLIMB:ASSEMBLY})
            self.assertEqual(row['state'],'waiting');self.assertEqual(row['error_code'],owner.DOCUMENTARY_HELD)
            self.assertEqual(a['refusals'][0]['retryOn'],'owner_capability_change');admitted.assert_called_once()
            for status in ('disabled','unavailable'):
                b=foreground.deliver(EDITION,current={CLIMB:ASSEMBLY})
                self.assertEqual(b['refusals'][0]['capabilityStatus'],status)
                self.assertEqual(b['posts'],0);self.assertEqual(sent.call_count,1)
            c=foreground.deliver(EDITION,current={CLIMB:ASSEMBLY})
            self.assertEqual(c['posts'],1);self.assertEqual(row['state'],'delivered');self.assertEqual(sent.call_count,2)
            self.assertEqual(verify.call_count,2);self.assertEqual(state.call_count,3)
            self.assertEqual(sent.call_args_list[0].args[-2:],sent.call_args_list[1].args[-2:])
            self.assertEqual(len(db.events),1)
    def test_explicit_feature_wire_rejects_legacy_and_bad_negotiation(self):
        from rockingest_engine.reader_delivery_capabilities import documentary_state,DOCUMENTARY_CONTRACT,DOCUMENTARY_PATH
        for payload,status,result in [
            ({'contract':DOCUMENTARY_CONTRACT,'documentaryPhotos':True},200,'enabled'),
            ({'contract':DOCUMENTARY_CONTRACT,'documentaryPhotos':False},200,'disabled'),
            ({'contract':DOCUMENTARY_CONTRACT,'documentaryPhotos':1},200,'unavailable'),
            ({'contract':DOCUMENTARY_CONTRACT,'documentaryPhotos':True,'guess':True},200,'unavailable'),
            ({'contract':'rocksuite.climb-delivery-capabilities.v1','pendingSourceLines':True},200,'unavailable'),
            ({},404,'unavailable')]:
            def handler(req):
                self.assertEqual(req.url.path,DOCUMENTARY_PATH);self.assertEqual(req.headers['cache-control'],'no-store')
                return httpx.Response(status,json=payload)
            with httpx.Client(transport=httpx.MockTransport(handler)) as client:
                self.assertEqual(documentary_state(client,'https://owner.invalid',{'authorization':'Bearer a'}),result)
    @unittest.skipUnless(os.environ.get('W39_ENVELOPES'),'independent exact private W39 export not present')
    def test_actual_four_immutable_seals(self):
        from hashlib import sha256
        path=Path(os.environ['W39_ENVELOPES'])
        self.assertEqual(sha256(path.read_bytes()).hexdigest(),'bc06c737f7c0f00c45188431c2fc3ea040b158951ce59db81089c9331b79f9a1')
        rows=json.loads(gzip.decompress(path.read_bytes()))
        expected={'671d3033-ecd4-5580-8140-bd2996b028c9','35f424b9-9bcf-5b1d-bd04-8cfa11ec17a5','26c4d932-aaf5-57e5-a4ce-52a898949f60','ae163517-6367-59ff-8efd-75d9c6e691d9'}
        actual=set()
        for raw in rows:
            p=raw['payload']
            has_documentary=any(m.get('documentaryPhoto') for r in p['records'] for m in r['fields']['media'])
            if not has_documentary:continue
            row={**raw,'source_id':p['sourceId'],'version_id':p['sourceDocumentId']}
            w=owner.rule(422,BODY,row)
            self.assertIsNotNone(w);self.assertEqual(owner.checked_witness(row,w),w)
            actual.add(raw['id'])
        self.assertEqual(actual,expected)
