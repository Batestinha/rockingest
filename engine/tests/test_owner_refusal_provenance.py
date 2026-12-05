"""Owner 409 detail is exact sealed-envelope evidence, not an authorization."""
from contextlib import nullcontext
from copy import deepcopy
from pathlib import Path
import importlib.util
import inspect
import json
import os
import unittest
from unittest.mock import patch,Mock
from uuid import UUID

import httpx
from rockingest_engine import owner_delivery_refusal as owner, climb_assembly, guide_observer, source_appearances
from rockingest_engine.fact_revisions import wire_digest

ROOT=Path(__file__).resolve().parents[2]
SPEC=importlib.util.spec_from_file_location('foreground_delivery_provenance',ROOT/'scripts/qualification/foreground_delivery.py')
foreground=importlib.util.module_from_spec(SPEC);SPEC.loader.exec_module(foreground)


def uid(n):return str(UUID(int=n))
SOURCE,EDITION,ASSEMBLY,DELIVERY,REVISION,CLIMB,SEGMENT,CHUNK,OTHER_SEGMENT,OTHER_CHUNK=[uid(n) for n in range(1,11)]


def envelope():
    def segment(i,c):
        return {'id':i,'fields':{'kind':'PATH_SEGMENT','traceComparisons':[{'chunkId':c,
            'proofSha256':'b'*64,'graphSha256':'c'*64,'traceSha256':'d'*64,'first':0,'last':4}]}}
    payload={'idempotencyKey':DELIVERY,'sourceId':SOURCE,'sourceDocumentId':EDITION,'sourceSha256':'a'*64,
             'climbId':CLIMB,'revision':3,'revisionId':REVISION,'operation':'UPSERT','assembly':{'id':ASSEMBLY},
             'records':[segment(SEGMENT,CHUNK),segment(OTHER_SEGMENT,OTHER_CHUNK),
                        {'id':CLIMB,'fields':{'kind':'ROUTE'}}]}
    return {'id':DELIVERY,'source_id':SOURCE,'version_id':EDITION,'assembly_id':ASSEMBLY,
            'climb_id':CLIMB,'revision':3,'payload':payload,'payload_sha256':wire_digest(payload),
            'state':'pending','error_code':None}


def reply(**changes):
    return {'error':owner.APPROACH,'detail':{'sourceSystem':'ROCKINGEST','sourceId':SOURCE,
        'idempotencyKey':DELIVERY,'recordId':SEGMENT,'chunkId':CHUNK,'reason':'geometry_mismatch',**changes},
        'message':'arbitrary body must not be retained'}


def redigest(row):
    row['payload_sha256']=wire_digest(row['payload']);return row


class Result:
    def __init__(self,rows):self.rows=rows
    def fetchone(self):return self.rows[0] if self.rows else None
    def fetchall(self):return self.rows
    def __iter__(self):return iter(self.rows)


class DB:
    def __init__(self,row):self.row=row;self.events=[];self.queries=[]
    def execute(self,sql,args=()):
        self.queries.append((sql,args))
        if 'state IN (' in sql and 'ORDER BY climb_id,revision' in sql:return Result([self.row])
        if 'FOR UPDATE' in sql:return Result([{'id':self.row['id']}] if args==(self.row['id'],self.row['payload_sha256']) else [])
        if 'SELECT id,assembly_id,climb_id' in sql:
            return Result([self.row] if args[0:2]==(SOURCE,EDITION) and self.row['id'] in args[2] else [])
        if 'SELECT DISTINCT ON (resource_id)' in sql:
            latest={}
            for delivery,action,w in self.events:
                if delivery in args[0] and action==args[1]:latest[delivery]=w
            return Result([{'resource_id':d,'details':w} for d,w in latest.items()])
        if 'SELECT * FROM climb_outbox WHERE id=' in sql:return Result([self.row])
        if 'SELECT v.* FROM versions v' in sql:return Result([])
        if "UPDATE climb_outbox SET state='superseded'" in sql:
            self.row.update(state='superseded',error_code=args[0]);return Result([])
        if 'SELECT details FROM audit' in sql:
            return Result([{'details':w} for d,a,w in reversed(self.events) if d==args[0] and a==args[1]])
        raise AssertionError(sql)
    def append(self,_db,_actor,action,key,detail):self.events.append((key,action,detail))


class RefusalProvenance(unittest.TestCase):
    def test_exact_owner_response_and_owned_record_chunk_bindings(self):
        row=envelope();w=owner.approach(409,reply(),row)
        self.assertEqual(w,{'contract':owner.CONTRACT,'code':owner.APPROACH,'httpStatus':409,'reason':'geometry_mismatch',
            'sourceId':SOURCE,'editionId':EDITION,'sourceSha256':'a'*64,'deliveryId':DELIVERY,'climbId':CLIMB,
            'assemblyId':ASSEMBLY,'revision':3,'revisionId':REVISION,'payloadSha256':row['payload_sha256'],
            'recordId':SEGMENT,'chunkId':CHUNK,'proofSha256':'b'*64,'graphSha256':'c'*64,'traceSha256':'d'*64})
        self.assertEqual(owner.checked_witness(row,w),w)
        self.assertNotIn('arbitrary',json.dumps(w))
        for reason in owner.REASONS:self.assertIsNotNone(owner.approach(409,reply(reason=reason),row))
        for detail in ({'sourceId':uid(40)},{'idempotencyKey':uid(41)},{'sourceSystem':'OTHER'},
                       {'recordId':CLIMB},{'recordId':OTHER_SEGMENT},{'chunkId':OTHER_CHUNK},
                       {'chunkId':uid(99)},{'reason':'arbitrary text'}, {'reason':[]},{'recordId':'\nsecret'}):
            self.assertIsNone(owner.approach(409,reply(**detail),row),detail)
        self.assertIsNone(owner.approach(422,reply(),row))
        self.assertIsNone(owner.approach(409,reply(),{**row,'payload_sha256':'0'*64}))
        self.assertIsNone(owner.approach(409,reply(),{**row,'assembly_id':uid(55)}))
        crossed=deepcopy(row);crossed['payload']['assembly']['id']=uid(55)
        self.assertIsNone(owner.approach(409,reply(),redigest(crossed)))
        missing=deepcopy(row);del missing['payload']['assembly']
        self.assertIsNone(owner.approach(409,reply(),redigest(missing)))

        reference=deepcopy(row);reference['payload']['records'][0]['referenceRevision']=4
        self.assertIsNone(owner.approach(409,reply(),redigest(reference)))
        duplicate=deepcopy(row);duplicate['payload']['records'][0]['fields']['traceComparisons']*=2
        self.assertIsNone(owner.approach(409,reply(),redigest(duplicate)))
        self.assertIsNone(owner.checked_witness(row,{**w,'message':'must never pass'}))
        self.assertIsNone(owner.checked_witness(row,{**w,'proofSha256':'e'*64}))

    def test_missing_chunk_is_record_only_and_never_invented(self):
        body=reply(reason='receipt_unknown');del body['detail']['chunkId']
        row=envelope();self.assertIsNone(owner.approach(409,body,row))
        row['payload']['records'][0]['fields']['traceComparisons']=[]
        w=owner.approach(409,body,redigest(row))
        self.assertIsNotNone(w);self.assertNotIn('chunkId',w);self.assertNotIn('proofSha256',w)
        body['detail']['reason']='route_mismatch';self.assertIsNone(owner.approach(409,body,row))

    def deliver(self,body,status=409):
        row=envelope();db=DB(row)
        response=httpx.Response(status,json=body,request=httpx.Request('POST','https://owner.invalid'))
        with patch.dict(os.environ,{'ROCKDB_APPROVED_DELIVERY_ORIGIN':'https://owner.invalid'}), \
             patch.object(foreground,'connect',side_effect=lambda:nullcontext(db)), \
             patch.object(foreground,'owner_deliveries_paused',return_value=False), \
             patch.object(foreground,'token',return_value='synthetic'), \
             patch.object(foreground,'producer_seals',side_effect=nullcontext), \
             patch.object(foreground.httpx,'Client') as factory, \
             patch.object(climb_assembly,'compiler'),patch.object(climb_assembly,'verify_before_post'), \
             patch.object(climb_assembly,'send_contribution',return_value=response) as sent, \
             patch.object(owner,'audit',side_effect=db.append):
            client=factory.return_value.__enter__.return_value
            client.get.return_value=httpx.Response(404)
            result=foreground.deliver(EDITION,current={CLIMB:ASSEMBLY})
            repeated=foreground.deliver(EDITION,current={CLIMB:ASSEMBLY})
            self.assertEqual(sent.call_count,2)
            self.assertEqual(client.get.call_count,2)
        return row,db,result,repeated

    def test_normal_foreground_409_retained_and_replay_deduplicated_without_supersession(self):
        row,db,result,repeated=self.deliver(reply())
        witness=owner.approach(409,reply(),row)
        self.assertEqual(result,repeated)
        self.assertEqual(result['posts'],1);self.assertFalse(result['reassemble']);self.assertFalse(result['receipts'])
        self.assertEqual(result['refusals'],[{'id':DELIVERY,'climbId':CLIMB,
            'code':'owner HTTP 409 '+owner.APPROACH,'ownerRefusal':witness}])
        self.assertEqual(db.events,[(DELIVERY,owner.ACTION,witness)])
        self.assertFalse(any('UPDATE climb_outbox' in sql for sql,_ in db.queries))

    def test_normal_worker_terminal_refusal_preserves_old_transition_and_typed_audit(self):
        row=envelope();row['payload']['sources']=[{'sourceDocumentId':EDITION}];redigest(row)
        witness=owner.approach(409,reply(),row);db=DB(row)
        response=httpx.Response(409,json=reply(),request=httpx.Request('POST','https://owner.invalid'))
        with patch.dict(os.environ,{'ROCKDB_APPROVED_DELIVERY_ORIGIN':'https://owner.invalid'}), \
             patch.object(climb_assembly,'connect',side_effect=lambda:nullcontext(db)), \
             patch.object(climb_assembly,'owner_deliveries_paused',return_value=False), \
             patch.object(climb_assembly,'owner_pacing_wait',return_value=0), \
             patch.object(climb_assembly,'token',return_value='synthetic'), \
             patch.object(climb_assembly,'compiler'),patch.object(climb_assembly,'verify_before_post'), \
             patch.object(climb_assembly.httpx,'Client') as factory, \
             patch.object(climb_assembly,'send_contribution',return_value=response) as sent, \
             patch.object(climb_assembly,'retraction_row',return_value=False), \
             patch.object(climb_assembly,'wake') as wake, \
             patch.object(climb_assembly,'audit',side_effect=db.append),patch.object(owner,'audit',side_effect=db.append):
            factory.return_value.__enter__.return_value.get.return_value=httpx.Response(404)
            inspect.unwrap(climb_assembly.deliver_once)(DELIVERY,0)
            sent.assert_called_once();wake.assert_called_once()
        self.assertEqual(row['state'],'superseded');self.assertEqual(row['error_code'],'climb_rules_refused')
        self.assertEqual(db.events,[(DELIVERY,owner.ACTION,witness),
            (DELIVERY,'rocksuite.climb_delivery.superseded',{'reason':'climb_rules_refused','detail':json.dumps({'error':owner.APPROACH})})])
        self.assertEqual(owner.retained(db,DELIVERY),witness)
        self.assertNotIn('arbitrary',json.dumps(db.events))

    def test_receipt_first_does_not_create_refusal_or_post(self):
        row=envelope();db=DB(row);receipt={'receipt':'synthetic accepted'}
        with patch.dict(os.environ,{'ROCKDB_APPROVED_DELIVERY_ORIGIN':'https://owner.invalid'}), \
             patch.object(foreground,'connect',side_effect=lambda:nullcontext(db)), \
             patch.object(foreground,'owner_deliveries_paused',return_value=False), \
             patch.object(foreground,'token',return_value='synthetic'), \
             patch.object(foreground,'producer_seals',side_effect=nullcontext), \
             patch.object(foreground.httpx,'Client') as factory, \
             patch.object(climb_assembly,'send_contribution') as sent, \
             patch.object(climb_assembly,'accepted') as accepted:
            factory.return_value.__enter__.return_value.get.return_value=httpx.Response(200,json=receipt)
            outcome=foreground.deliver(EDITION,current={CLIMB:ASSEMBLY})
            sent.assert_not_called();accepted.assert_called_once()
        self.assertEqual(outcome['posts'],0);self.assertFalse(outcome['refusals'])
        self.assertEqual(outcome['receipts'][0]['id'],DELIVERY);self.assertFalse(db.events)

    def test_wrong_scope_overlimit_and_transient_never_get_typed_witness(self):
        for body,status in [(reply(sourceId=uid(88)),409),({**reply(),'message':'x'*9000},409),
                            (reply(),503),(reply(reason='unknown'),409)]:
            _,db,result,_=self.deliver(body,status)
            self.assertNotIn('ownerRefusal',result['refusals'][0]);self.assertFalse(db.events)
            self.assertEqual(result['refusals'][0].get('retryOn'), 'service_recovery' if status==503 else None)

    def test_actual_source_report_retains_prior_receipt_but_not_false_complete(self):
        row=envelope();w=owner.approach(409,reply(),row)
        entry={'place':'Synthetic','number':'4','name':'Variant','subjectId':uid(70),'climbId':CLIMB,
               'source':{'page':1},'appearances':[],'namedVariant':True,
               'deliveryAssemblyId':ASSEMBLY,'ownerDeliveryRefusals':[w]}
        class ReportDB(DB):
            revision=2
            def execute(self,sql,args=()):
                if sql.startswith('SELECT id,sha256,media_type FROM versions'):
                    return Result([{'id':EDITION,'sha256':'a'*64,'media_type':'application/pdf'}])
                if 'FROM source_import_sections' in sql:
                    return Result([{'input':{'section':'Synthetic','entries':[deepcopy(entry)],'unresolved':[]},'updated_at':None}])
                if 'SELECT DISTINCT ON (climb_id)' in sql:
                    return Result([{'climb_id':CLIMB,'revision':self.revision,'payload_sha256':'f'*64,
                                    'revision_id':REVISION,'operation':'UPSERT'}])
                if 'FROM climb_requirements' in sql:return Result([])
                if 'FROM climb_reconciliation' in sql:
                    return Result([{'publication_observation':{'sourceVersion':EDITION,
                        'verifiedOmissions':{CLIMB:{'element':'line'}}}}])
                if 'FROM source_import_runs' in sql:return Result([])
                return super().execute(sql,args)
        db=ReportDB(row);db.events.append((DELIVERY,owner.ACTION,w))
        held=source_appearances.report(db,SOURCE,EDITION,section='Synthetic')
        self.assertEqual((held['identified'],held['received'],held['allViewsChecked']),(1,1,0))
        self.assertEqual(held['entries'][0]['ownerReceipt'],{'revision':2,'payloadSha256':'f'*64})
        self.assertEqual(held['entries'][0]['ownerDeliveryRefusals'],[w])
        db.revision=3;row['state']='delivered'
        accepted=source_appearances.report(db,SOURCE,EDITION,section='Synthetic')
        self.assertEqual((accepted['received'],accepted['allViewsChecked']),(1,1))
        self.assertFalse(accepted['entries'][0]['ownerDeliveryRefusals'])

    def test_current_inventory_and_sidecar_never_relabel_other_seal_or_prior_ack(self):
        row=envelope();w=owner.approach(409,reply(),row);db=DB(row);db.events.append((DELIVERY,owner.ACTION,w))
        self.assertEqual(owner.for_assembly([{'climbId':CLIMB,'ownerRefusal':w}],CLIMB,ASSEMBLY),[w])
        self.assertFalse(owner.for_assembly([{'climbId':CLIMB,'ownerRefusal':w}],CLIMB,uid(80)))
        entry={'place':'Synthetic','number':'4','name':'Route','subjectId':uid(70),'climbId':CLIMB,
               'source':{'page':1},'appearances':[],'deliveryAssemblyId':ASSEMBLY,'ownerDeliveryRefusals':[w]}
        owner.current_entries(db,SOURCE,EDITION,'a'*64,[entry],{CLIMB:{'revision':2}})
        self.assertEqual(entry['ownerDeliveryRefusals'],[w])
        foreign={**entry,'ownerDeliveryRefusals':[{**w,'sourceId':uid(90)}]}
        owner.current_entries(db,SOURCE,EDITION,'a'*64,[entry,foreign],{})
        self.assertFalse(foreign['ownerDeliveryRefusals'])
        item,_=guide_observer.entry_item(entry,'scope')
        hold,=item['holds'];self.assertEqual(hold['kind'],'ownerDelivery');self.assertEqual(hold['code'],owner.APPROACH)
        self.assertEqual(hold['detail'],w);self.assertEqual(hold['locator'],{'page':1})
        changed=deepcopy(entry);changed['ownerDeliveryRefusals']=[{**w,'reason':'route_mismatch'}]
        owner.current_entries(db,SOURCE,EDITION,'a'*64,[changed],{})
        self.assertEqual(changed['ownerDeliveryRefusals'],[w],'unrecorded marker is not the current reason')
        # A materially changed refusal on the same immutable envelope is
        # current, while repeated identical observations preserve the ledger.
        newer=owner.approach(409,reply(reason='route_mismatch'),row)
        with patch.object(owner,'audit',side_effect=db.append):
            owner.retain(db,row,newer);owner.retain(db,row,newer)
            owner.current_entries(db,SOURCE,EDITION,'a'*64,[changed],{})
            self.assertEqual(changed['ownerDeliveryRefusals'],[newer])
            later,_=guide_observer.entry_item(changed,'scope')
            self.assertEqual(later['holds'][0]['key'],hold['key'])
            owner.retain(db,row,w)
        self.assertEqual([event[2]['reason'] for event in db.events],['geometry_mismatch','route_mismatch','geometry_mismatch'])
        for kwargs in ({'receipts':{CLIMB:{'revision':3}}},{'state':'delivered'},{'state':'superseded','error_code':'climb_evidence_changed'},
                       {'assembly':uid(80)}):
            other=deepcopy(entry); db.row={**row,'state':kwargs.get('state','pending'),'error_code':kwargs.get('error_code')}
            other['deliveryAssemblyId']=kwargs.get('assembly',ASSEMBLY)
            owner.current_entries(db,SOURCE,EDITION,'a'*64,[other],kwargs.get('receipts',{}))
            self.assertFalse(other['ownerDeliveryRefusals'])
        self.assertFalse(any('SELECT *' in sql for sql,_ in db.queries))


if __name__=='__main__':unittest.main()
