"""Ordinary pending reference no-op proof controls; no simulated owner acceptance."""
from copy import deepcopy
from types import SimpleNamespace
import unittest
from rockingest_engine import climb_assembly as assembly, website_pending_stability as stability
from rockingest_engine.climb_approach_routing import LEGACY_TRACE_RECIPE, TRACE_RECIPE
from rockingest_engine.fact_revisions import wire_digest
from test_climb_pdf_resume import record_state,uid


class Rows:
    def __init__(self,ledger,units):
        self.ledger=ledger;self.units=units
    def execute(self,sql,params):
        if 'climb_record_revisions' in sql:
            return SimpleNamespace(fetchall=lambda:[r for r in self.ledger if r['record_id'] in params[1]])
        if 'FROM units' in sql:
            result=next((item for item in self.units if item['id']==params[0] and item['version_id']==str(params[1]) and not item.get('error_code')),None)
            return SimpleNamespace(fetchone=lambda:result)
        raise AssertionError(sql)


def content(record):return {k:v for k,v in record.items() if k!='revision'}


class PendingContext(unittest.TestCase):
    def fixture(self):
        source,edition,climb,region,path,subject,old,new = [uid() for _ in range(8)]
        ver={'source_id':source,'id':edition,'sha256':'a'*64}
        def rec(identifier,kind,**fields):
            return {'id':identifier,'fields':{'kind':kind,'stage':'ACTIVE','name':kind,'parentId':None,
                 'media':[],'sources':[{'sourceId':source,'subjectId':subject}],'establishment':[],
                 'characteristics':[],**fields},'aliases':[],'evidenceIds':[subject],'revision':1}
        comparison={'mode':'TRACE','outcome':'ALIGNED','proofSha256':'b'*64}
        records=[rec(climb,'ROUTE',climb={'omissions':[],'processing':[{'element':'location','status':'PENDING'}]}),
                 rec(region,'REGION'),rec(path,'PATH_SEGMENT',traceComparisons=[comparison])]
        states=[record_state(source,r) for r in records]
        head={'climb_id':climb,'context_ids':[region,path],'operation':'UPSERT','revision':'1','revision_id':uid()}
        owner={'sourceId':source,'heads':[head],'records':states,'aliases':[],
            'boundaryRecords':[deepcopy(states[1]['record'])]}
        data={'operation':'trace','sourceId':source,'section':{'uncertain':False}}
        result={'comparison':comparison,'outcome':'ALIGNED','sections':[{'x':1}]}
        units=[]
        for identifier,recipe in ((old,LEGACY_TRACE_RECIPE),(new,TRACE_RECIPE)):
            pin=wire_digest([recipe,data]);record={'id':identifier,'version_id':edition,'input_key':pin,'input':deepcopy(data),
                 'receipt':{'dependencySha256':pin,'proofBlob':'b'*64,'recipe':recipe,'result':deepcopy(result),
                            'resultSha256':wire_digest(result)}}
            if identifier==new:record['input'].update(comparisonRecipe=recipe,retainedProof={'unitId':old,'proofBlob':'b'*64})
            units.append(record)
        def witness(unit):
            return {'assessmentId':unit['id'],'dependencySha256':unit['input_key'],'resultSha256':unit['receipt']['resultSha256']}
        old_reader={'assessments':[{'statement':{'element':'location','status':'PENDING'},'originals':['sealed']}]}
        past={'id':climb,'subjectId':subject,'records':[content(r) for r in records],
            'dependencySha256':'c'*64,'readerDelivery':old_reader,'traceReceipts':[witness(units[0])],
            'retireLegacyContext':[]}
        current=deepcopy(past);current['records'][1]=assembly.context_reference(owner['boundaryRecords'][0])
        current['traceReceipts']=[witness(units[1])]
        approvals=[{'requestId':uid()}];sources=[{'sourceDocumentId':edition,'sha256':'a'*64}]
        payload={'sourceId':source,'sourceDocumentId':edition,'sourceSha256':'a'*64,'climbId':climb,
            'approvals':approvals,'sources':sources,'revision':1,'revisionId':head['revision_id'],'idempotencyKey':uid(),
            'records':records,'assembly':{'rulesVersion':9,'dependencySha256':'c'*64,'assessmentIds':[old]},
            'releaseContextIds':[],'retireLegacyContext':[],'operation':'UPSERT'}
        auth={k:payload[k] for k in ('idempotencyKey','climbId','operation','revisionId','revision')}
        auth.update(complete=False,payloadSha256=wire_digest(payload))
        ledger=[{'record_id':r['id'],'revision':1,'accepted_revision':1,'content_sha256':wire_digest(content(r))} for r in records]
        return dict(db=Rows(ledger,units),version=ver,candidate=current,owner=owner,head=head,
            delivered={'payload':payload,'receipt':auth,'payload_sha256':auth['payloadSha256'],'version_id':edition,'candidate':past},
            approvals=approvals,sources=sources,assessments=[new],fresh=deepcopy(owner))
    def run_proof(self,case):
        fields={k:v for k,v in case.items() if k!='fresh'}
        return stability.unchanged_pending_context(**fields,refresh_owner=lambda:case['fresh'])
    def test_exact_context_and_same_issued_trace_upgrade(self):
        c=self.fixture();self.assertEqual(self.run_proof(c),[c['candidate']['records'][1]['id']])
    def test_already_referenced_has_same_strict_pending_noop_check(self):
        c=self.fixture();current=c['candidate']['records'][1]
        c['delivered']['payload']['records'][1]={**current,'revision':current['referenceRevision']}
        c['delivered']['candidate']['records'][1]=deepcopy(current)
        digest=wire_digest(c['delivered']['payload'])
        c['delivered']['payload_sha256']=c['delivered']['receipt']['payloadSha256']=digest
        self.assertEqual(self.run_proof(c),[])
        c['fresh']['heads'][0]['revision_id']=uid()
        self.assertIsNone(self.run_proof(c))
    def test_owner_or_source_or_field_or_proof_change_is_not_reused(self):
        def change_prior_ownership(c):c['fresh']['records'][1]['contributions'][0]['withdrawn']=True
        negatives={
            'active head changed':lambda c:c['fresh']['heads'][0].update(revision_id=uid()),
            'record reference head':lambda c:c['fresh']['boundaryRecords'][0].update(revision=2),
            'source withdrew':change_prior_ownership,
            'contribution value':lambda c:c['fresh']['records'][1]['contributions'][0]['fields'].update(name='new'),
            'candidate field':lambda c:c['candidate']['records'][0]['fields'].update(name='new'),
            'reference content':lambda c:c['candidate']['records'][1]['fields'].update(name='new'),
            'new line':lambda c:c['candidate']['records'][0]['fields']['climb'].update(drawings=[{'line':'new'}]),
            'pending changed':lambda c:c['candidate']['readerDelivery']['assessments'][0]['statement'].update(status='COMPLETE'),
            'source edition':lambda c:c['version'].update(id=uid()),
            'prior receipt':lambda c:c['delivered']['receipt'].update(payloadSha256='f'*64),
            'accepted ledger':lambda c:c['db'].ledger[1].update(accepted_revision=0),
            'assessment missing':lambda c:c['db'].units.pop(),
            'proof elsewhere':lambda c:c['db'].units[1]['input']['retainedProof'].update(unitId=uid()),
            'wrong recipe':lambda c:c['db'].units[1]['receipt'].update(recipe=LEGACY_TRACE_RECIPE),
            'changed result':lambda c:c['db'].units[1]['receipt']['result'].update(outcome='DISAGREES'),
            'other new assessment':lambda c:c['assessments'].append(uid()),
            'release':lambda c:c['candidate'].update(retireLegacyContext=[uid()]),
            'fresh unavailable':lambda c:c.update(fresh=None),
        }
        for name,change in negatives.items():
            with self.subTest(name=name):
                c=self.fixture();change(c);self.assertIsNone(self.run_proof(c))

    def test_retained_actual_trace_upgrade_and_owner_context(self):
        import json,os
        from pathlib import Path
        fixture=os.environ.get('ROCKINGEST_G1_PENDING_CONTEXT_PROOF')
        if not fixture:self.skipTest('Requires separately exported actual G1 before/after and proof units')
        root=Path(fixture)
        before=json.loads((root/'all16-before.json').read_bytes())
        after=json.loads((root/'all16-after.json').read_bytes())
        export=json.loads((root/'assessment-units-04003d4f-cd177f8c.json').read_bytes())
        old,new=export
        for unit in export:unit['input_key']=unit['receipt']['dependencySha256']
        def candidate(unit):
            return {'traceReceipts':[{'assessmentId':unit['id'],'dependencySha256':unit['input_key'],
                'resultSha256':unit['receipt']['resultSha256']}]}
        db=Rows([],export)
        prior=before['producer']['outbox'][0]['payload']
        current=after['producer']['outbox'][1]['payload']
        version={'id':prior['sourceDocumentId']}
        self.assertTrue(stability.equivalent_trace_upgrade(db,version,prior['assembly']['assessmentIds'],
            current['assembly']['assessmentIds'],candidate(old),candidate(new)))
        for record in current['records']:
            if 'referenceRevision' in record:
                self.assertTrue(stability.owner_reference_is_current(content(record),before['owner']['body']))
                self.assertTrue(stability.owner_reference_is_current(content(record),after['owner']['body']))
        # If the current signed comparison were different, even the same
        # underlying source and original retained proof could not be reused.
        db.units[1]['receipt']['result']['outcome']='DISAGREES'
        self.assertFalse(stability.equivalent_trace_upgrade(db,version,prior['assembly']['assessmentIds'],
            current['assembly']['assessmentIds'],candidate(old),candidate(new)))

    def test_real_two_receipts_and_assembly_evidence_full_context_gate(self):
        import json,os
        from pathlib import Path
        path=os.environ.get('ROCKINGEST_G1_PENDING_CONTEXT_PROOF')
        if not path:self.skipTest('requires independent actual owner/producer assembly and accepted revision export')
        path=Path(path);before=json.loads((path/'all16-before.json').read_bytes());after=json.loads((path/'all16-after.json').read_bytes())
        rows=json.loads((path/'parent-two-source-assemblies.json').read_bytes())
        units=json.loads((path/'assessment-units-04003d4f-cd177f8c.json').read_bytes())
        for unit in units:unit['input_key']=unit['receipt']['dependencySha256']
        first,second=after['producer']['outbox']
        old,new=rows['assemblies']
        def candidate(row,envelope):
            payload=envelope['payload']
            self.assertEqual((row['outbox_id'],row['receipt_id']), (envelope['id'],envelope['receipt']['id']))
            self.assertEqual(row['dependency_sha256'],payload['assembly']['dependencySha256'])
            # The candidate record shape is guaranteed by the normal queue:
            # the sealed prior records strip revision only, bound by assembly.
            return {'id':payload['climbId'],'subjectId':row['subject_id'],'records':[content(r) for r in payload['records']],
                'dependencySha256':row['dependency_sha256'],'readerDelivery':row['reader_delivery'],
                'traceReceipts':row['trace_receipts'] or [],'approachRouting':row['approach_routing'] or [],
                'accessOmissions':row['access_omissions'] or [],'retireLegacyContext':payload['retireLegacyContext']}
        previous,current=candidate(old,first),candidate(new,second)
        prior=first['payload']; owner=before['owner']['body']; latest=after['owner']['body']
        version={'id':prior['sourceDocumentId'],'source_id':prior['sourceId'],'sha256':prior['sourceSha256']}
        args=dict(db=Rows(rows['climbRecordRevisions'],units),version=version,candidate=current,owner=owner,head=owner['heads'][0],
                delivered={**first,'version_id':version['id'],'candidate':previous},approvals=prior['approvals'],sources=prior['sources'],
                assessments=second['payload']['assembly']['assessmentIds'],fresh=owner)
        expected=sorted(r['id'] for r in second['payload']['records'] if 'referenceRevision' in r)
        self.assertEqual(self.run_proof(args),expected)
        # Current actual live head is already revision two. Historical no-op
        # cannot be retroactively used on it or claim the second receipt did not exist.
        args['fresh']=latest;self.assertIsNone(self.run_proof(args))
        args.update(owner=latest,head=latest['heads'][0],fresh=latest,
                    delivered={**second,'version_id':version['id'],'candidate':current})
        self.assertEqual(self.run_proof(args),[])
