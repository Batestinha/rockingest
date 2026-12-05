"""Producer public literal revision selection; no provider or owner calls."""
from contextlib import ExitStack
from copy import deepcopy
from hashlib import sha256
import json,os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi import HTTPException
from rockingest_engine import guide_marked_delivery as marked, reader_delivery as delivery
from rockingest_engine import pending_delivery, reader_delivery_capabilities, operation_modes
from rockingest_engine.db import digest
from test_guide_marked_delivery import offer, uid, TOKEN, KEY, wire

def fixture():
    o=offer();source,edition=o['sourceId'],o['editionId'];revision,subject,root=uid(92),uid(93),uid(94)
    target={'subjectId':subject,'climbId':root};version={'id':edition,'source_id':source,'sha256':o['editionSha256']}
    cfg=(TOKEN,KEY,{(source,edition,o['editionSha256'])},{tuple(o['native'][k] for k in ('provider','model','route'))},set())
    state={'record':{'id':root,'revision':1,'kind':'PROBLEM','stage':'DEVELOPMENT_ADVANCED','visibility':'PUBLIC','name':'Example','description':'','grade':{'system':'Font','value':'6A'}},'corrections':{},
           'contributions':[{'key':f'rocksuite:{source}:{root}','withdrawn':False,'fields':{'description':''},'revision':1}]}
    owner={'sourceId':source,'heads':[{'climb_id':root,'revision_id':uid(95),'revision':1,'operation':'UPSERT'}],'records':[state]}
    data={'offer':o,'target':target,'value':'A literal.','publicLiteral':marked.public_literal_head(owner,source,target)}
    assert data['publicLiteral']
    data['publicLiteral'].update(receiptId=uid(90),payloadSha256='1'*64)
    fact={'field':'description','value':data['value'],'uncertain':True,'operation':'upsert','sourceSubjectId':subject,
          'sourceVersionId':edition,'revisionId':revision,'verificationNote':wire.NOTE,
          'derivation':{'recipe':wire.RECIPE+'/normal-wire-v1'},'citation':{'locator':{'offerKey':digest(o)}}}
    candidate={'id':root,'subjectId':subject,'records':[{'id':root,'fields':{'kind':'PROBLEM','description':data['value']},'evidenceIds':[revision]}],'errors':[],'missing':[]}
    db=SimpleNamespace(execute=lambda *_:SimpleNamespace(fetchone=lambda:{'automatic':True}))
    return db,cfg,version,owner,data,fact,candidate


class Tests(unittest.TestCase):
    def gates(self,stack,cfg,data):
        stack.enter_context(patch.dict(os.environ,{marked.PUBLIC_LITERAL_OPT_IN:'1'}))
        stack.enter_context(patch.object(marked,'grant',return_value=cfg))
        stack.enter_context(patch.object(marked,'public_literal_prior_receipt',return_value={k:data['publicLiteral'][k] for k in ('receiptId','payloadSha256')}))
        stack.enter_context(patch.object(marked,'existing',return_value={'input':data}))
        stack.enter_context(patch.object(reader_delivery_capabilities,'available',return_value={'markedPublicReview'}))
        stack.enter_context(patch.object(operation_modes,'approves_doubts',return_value=True))
        stack.enter_context(patch.object(pending_delivery,'correction_pending',return_value=False))

    def test_bound_public_literal_only_before_send(self):
        db,cfg,version,owner,data,fact,candidate=fixture()
        with ExitStack() as stack:
            self.gates(stack,cfg,data)
            pending_delivery.apply(db,version,candidate,[{'payload':fact}],literal_owner=owner)
            self.assertEqual(candidate['errors'],[])
            self.assertEqual(candidate['humanReview'],'REQUIRED')
            self.assertEqual(delivery.assembly_fields(candidate),{'rulesVersion':8,'publication':'MARKED_PENDING'})
            self.assertEqual(candidate['readerDelivery']['literal'],{'offerKey':digest(data['offer']),'factRevisionId':fact['revisionId'],'priorHead':data['publicLiteral']})
            self.assertTrue(delivery.recheck(db,version,candidate,[{'payload':fact}],owner))
            changed=deepcopy(owner);changed['heads'][0]['revision_id']=uid(96)
            self.assertFalse(delivery.recheck(db,version,candidate,[{'payload':fact}],changed))
            changed=deepcopy(owner);changed['records'][0]['record']['grade']['value']='7B'
            self.assertFalse(delivery.recheck(db,version,candidate,[{'payload':fact}],changed))
            with patch.object(reader_delivery_capabilities,'available',return_value=set()):
                self.assertFalse(delivery.recheck(db,version,candidate,[{'payload':fact}],owner))
            with patch.dict(os.environ,{marked.PUBLIC_LITERAL_OPT_IN:'0'}):
                self.assertFalse(delivery.recheck(db,version,candidate,[{'payload':fact}],owner))

    def test_legacy_intent_absent_stays_hidden_and_admitted_never_falls_back(self):
        db,cfg,version,owner,data,fact,candidate=fixture()
        with ExitStack() as stack:
            self.gates(stack,cfg,data)
            with patch.object(marked,'existing',return_value={'input':{k:v for k,v in data.items() if k!='publicLiteral'}}):
                old=deepcopy(candidate)
                pending_delivery.apply(db,version,old,[{'payload':fact}],literal_owner=owner)
                self.assertEqual(old['humanReview'],'REQUIRED')
                self.assertEqual(delivery.assembly_fields(old),{'rulesVersion':6})
            with patch.dict(os.environ,{marked.PUBLIC_LITERAL_OPT_IN:'0'}):
                blocked=deepcopy(candidate)
                pending_delivery.apply(db,version,blocked,[{'payload':fact}],literal_owner=owner)
                self.assertEqual(blocked['errors'],['guide_marked_public_literal_not_ready'])
                self.assertNotIn('humanReview',blocked)

    def test_prior_verified_or_pending_or_foreign_never_eligible(self):
        db,cfg,version,owner,data,fact,candidate=fixture();target=data['target']
        changes=[lambda o:o['records'][0]['record'].update(description='Independently verified'),
                 lambda o:o['records'][0]['record'].update(review='MARKED_PENDING'),
                 lambda o:o['records'][0].update(pendingUpdate={'present':True}),
                 lambda o:o['records'][0].update(corrections={'description':{'value':''}}),
                 lambda o:o.update(sourceId=uid(200)),
                 lambda o:o['heads'][0].update(operation='WITHDRAW'),
                 lambda o:o['records'][0]['contributions'][0]['fields'].update(description='Verified')]
        for change in changes:
            x=deepcopy(owner);change(x)
            with self.subTest(change=change):
                self.assertIsNone(marked.public_literal_head(x,version['source_id'],target))

    def test_cant_publicize_actor_scoped_or_other_edition(self):
        db,cfg,version,owner,data,fact,candidate=fixture()
        with ExitStack() as stack:
            self.gates(stack,cfg,data)
            self.assertEqual(marked.public_literal_intent(db,version,data['offer'],data['target'],cfg,owner),data['publicLiteral'])
            for altered in [(TOKEN,KEY,set(),set(),{uid(20)}),(TOKEN,KEY,{(version['source_id'],uid(82),version['sha256'])},set(),set())]:
                with self.assertRaisesRegex(HTTPException,'guide_marked_public_literal_not_ready'):
                    marked.public_literal_intent(db,version,data['offer'],data['target'],altered,owner)

    def test_real_capability_gate_for_public_only_new_envelope(self):
        import httpx
        db,cfg,version,owner,data,fact,candidate=fixture()
        payload={'climbId':candidate['id'],'records':candidate['records'],
                 'assembly':{'rulesVersion':8,'publication':'MARKED_PENDING'}}
        hits=[]
        def responds(request):
            hits.append(str(request.url))
            self.assertEqual(request.method,'GET')
            self.assertEqual(request.headers['authorization'],'Bearer fixture')
            return httpx.Response(200,json={'contract':'rocksuite.climb-delivery-capabilities.v1','rulesVersion':9,
                'pendingSourceAssessments':True,'pendingSourceLines':True,'markedCliffPlacement':False,'markedPublicReview':True})
        with patch.dict(os.environ,{reader_delivery_capabilities.OPT_IN:'1'}),patch.object(reader_delivery_capabilities,'installed_rules',return_value=9),httpx.Client(transport=httpx.MockTransport(responds)) as client:
            reader_delivery_capabilities.before_send(client,'https://private.invalid',{'authorization':'Bearer fixture'},payload)
            self.assertEqual(len(hits),1)
            with patch.object(reader_delivery_capabilities,'read',return_value={'pendingSourceLines','pendingSourceAssessments'}):
                with self.assertRaisesRegex(ValueError,'reader_delivery_owner_capability_unavailable'):
                    reader_delivery_capabilities.before_send(client,'https://private.invalid',{'authorization':'Bearer fixture'},payload)

    def test_prior_receipt_exact_same_edition_and_hash(self):
        db,cfg,version,owner,data,fact,candidate=fixture();head=data['publicLiteral'];target=data['target']
        payload={'sourceId':version['source_id'],'sourceDocumentId':version['id'],'sourceSha256':version['sha256'],
                 'revision':head['revision'],'revisionId':head['revisionId'],'climbId':target['climbId'],
                 'operation':'UPSERT','idempotencyKey':uid(78)}
        from rockingest_engine.fact_revisions import wire_digest
        raw=wire_digest(payload)
        receipt={k:payload[k] for k in ('revision','revisionId','climbId','operation','idempotencyKey')}
        receipt.update(id=uid(79),contract='rocksuite.climb-receipt.v1',payloadSha256=raw)
        delivery={'id':payload['idempotencyKey'],'payload':payload,'receipt':receipt,'payload_sha256':raw}
        def conn(rows):return SimpleNamespace(execute=lambda *_:SimpleNamespace(fetchall=lambda:rows))
        self.assertEqual(marked.public_literal_prior_receipt(conn([delivery]),version,target,head),{'receiptId':uid(79),'payloadSha256':raw})
        for altered in ([],[delivery,delivery],[{**delivery,'payload':{**payload,'sourceDocumentId':uid(88)}}],
                        [{**delivery,'receipt':{**receipt,'idempotencyKey':uid(87)}}]):
            self.assertIsNone(marked.public_literal_prior_receipt(conn(altered),version,target,head))

    def test_durable_public_intent_is_admitted_only_once(self):
        db,cfg,version,owner,data,fact,candidate=fixture()
        o=data['offer'];key=digest(o);target=data['target'];saved={}
        with ExitStack() as stack:
            self.gates(stack,cfg,data)
            stack.enter_context(patch.object(marked,'allow_scope'))
            stack.enter_context(patch.object(marked,'active'))
            stack.enter_context(patch.object(marked,'edition',return_value=version))
            stack.enter_context(patch.object(marked,'inventory_subject',return_value=target))
            stack.enter_context(patch.object(marked,'proof',return_value=(data['value'],uid(97))))
            stack.enter_context(patch.object(marked,'field_state',return_value=('ready',None)))
            stack.enter_context(patch.object(marked,'existing',side_effect=lambda *_:saved or None))
            stack.enter_context(patch.object(marked.climb_assembly,'snapshot',return_value=owner))
            submit=stack.enter_context(patch.object(marked.source_imports,'submit',return_value=uid(98)))
            def remember(db,edition,kind,key,input):
                saved.update(input=input)
                return uid(99)
            stack.enter_context(patch.object(marked,'foreground_unit',side_effect=remember))
            stack.enter_context(patch.object(marked,'audit'))
            response,_=marked.admit_once(db,o,key,cfg)
            self.assertEqual(response['state'],'queued')
            self.assertEqual(saved['input']['publicLiteral'],data['publicLiteral'])
            self.assertEqual(saved['input']['offer'],o)
            with patch.object(marked,'replay',return_value={'state':'queued','replay':True}),patch.dict(os.environ,{marked.PUBLIC_LITERAL_OPT_IN:'0'}):
                result,original=marked.admit_once(db,o,key,cfg)
                self.assertTrue(result['replay'])
                self.assertEqual(original,saved['input'])
            submit.assert_called_once()

    def test_exact_source_and_mark_only(self):
        db,cfg,version,owner,data,fact,candidate=fixture()
        with ExitStack() as stack:
            self.gates(stack,cfg,data)
            possibilities=[({**fact,'sourceVersionId':uid(91)},candidate),({**fact,'value':'Other'},candidate),
                (fact,{**candidate,'missing':['line']}),(fact,{**candidate,'readerDelivery':{'line':{'dummy':True}}})]
            for literal,shape in possibilities:
                x=deepcopy(shape)
                pending_delivery.apply(db,version,x,[{'payload':literal}],literal_owner=owner)
                self.assertTrue(x['errors'])
                self.assertNotIn('literal',x.get('readerDelivery',{}))

    @unittest.skipUnless(os.environ.get('ROCKINGEST_PUBLIC_LITERAL_REHEARSAL'),'requires exact retained engineering-rehearsal owner snapshots')
    def test_actual_old_baia_owner_baseline_and_legacy_hidden_refusal(self):
        path=Path(os.environ['ROCKINGEST_PUBLIC_LITERAL_REHEARSAL'])
        def read(name,want):
            raw=(path/name).read_bytes();self.assertEqual(sha256(raw).hexdigest(),want);return json.loads(raw)
        base=read('baseline-proof.json','e17a963ba05f6d311316a688371c1b7d9e7d19321973a319c132bce69bb5df83')
        historic=read('recovered-owner-after-restart.json','b361d88ce3820124f25b50a7970256dd589ee9b9f38ffae3474be5d52bf18f66')
        target={'climbId':base['target']['climbId'],'subjectId':base['target']['subjectId']}
        def snapshot(d,revision):
            return {'sourceId':d['source'],'records':d['ownerStates'],'heads':[{'climb_id':target['climbId'],'revision_id':d['ownerHeads'][target['climbId']],'revision':revision,'operation':'UPSERT'}]}
        eligible=marked.public_literal_head(snapshot(base,1),base['source'],target)
        self.assertEqual(eligible['revisionId'],base['ownerHeads'][target['climbId']])
        self.assertIsNone(marked.public_literal_head(snapshot(historic,2),historic['source'],target))
        # Re-open the exact prior engineering PDF and genuine historic broker case.
        # This verifies source proof and the old blocked/current admission boundary;
        # it neither manufactures an offer signature nor executes a new native turn.
        from contextlib import closing
        import pypdfium2
        cases=read('standard-fixed-1-cases.json','e543250709313a54dd30dbe61fd4881c16511e5c839ff625fa5aec674ff959d4')
        item=next(row['case'] for row in cases if row['case']['field']=='pdfDescription')
        self.assertEqual(item['editionId'],base['edition'])
        original=path/'source.pdf'
        self.assertEqual(sha256(original.read_bytes()).hexdigest(),'127dcd5e1b0f32fecb2e8ccb95ac7035088853bb7576bdab1a812898dfaa52d2')
        with closing(pypdfium2.PdfDocument(str(original))) as document, closing(document[item['page']-1]) as page, closing(page.get_textpage()) as text:
            raw=text.get_text_range().encode()
        loc=item['sourceLocation']
        old_fact=historic['sidecarFacts'][0]
        self.assertEqual(marked.literal(raw,{'place':item['place'],'number':item['number'],'location':loc,'quote':old_fact['quote']},loc['captureItemKey']),old_fact['value'])
        self.assertEqual(historic['sidecarOffers'][0]['receipt']['factRevisionId'],old_fact['revision'])


if __name__=='__main__':unittest.main()
