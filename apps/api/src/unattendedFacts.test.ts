import test from 'node:test';
import assert from 'node:assert/strict';
import {randomUUID} from 'node:crypto';
import {ApprovedFactsEnvelopeSchema,FactValueSchema} from '@topomare/rockingest-core';
import {sourceReviewState,subjectAnchor,factBinding,matchingTopoApproval,type BoundWorkspace} from './factWorkspace.js';
import {approvedFactPayloads} from './approvedDelivery.js';
import {evidenceHash} from './evidenceReviewStore.js';

test('review precedence shows ready sections while the rest continues processing',()=>{
  assert.equal(sourceReviewState(1,true),'ready_for_review');
  assert.equal(sourceReviewState(0,true),'processing');
  assert.equal(sourceReviewState(0,false),'approved');
});
test('printed source identity survives changed grades and capture IDs',()=>{
  const original={kind:'route',fields:{name:'Atlantic',sourceLabel:7,sectorName:'Cliff',grade:'6b'},
    page:{source_url:'https://source.test/sector'},citation:{},fallback:'old-candidate'};
  const anchor=subjectAnchor(original);
  assert.equal(subjectAnchor({...original,fields:{...original.fields,grade:'6c'},fallback:'new-candidate'}),anchor);
  assert.notEqual(subjectAnchor({...original,fields:{...original.fields,sectorName:'Different cliff'}}),anchor);
  assert.notEqual(factBinding(anchor,'grade','6b',{quote:'6b'},false),factBinding(anchor,'grade','6c',{quote:'6c'},false));
  assert.notEqual(factBinding(anchor,'grade','6b',{quote:'6b'},false),factBinding(anchor,'grade','6b',{quote:'6b'},true));
});
test('an exact record can retain the latest prior topo approval',()=>{
  const current={key:'route-1'},approved={key:'route-1',fields:{name:'Atlantic'}};
  const previous=matchingTopoApproval({approval_id:null,prior_approval_id:'approval-1',
    prior_reviewer_user_id:'actor-1',prior_approved_artifact:{records:[approved]}},current);
  assert.deepEqual(previous,{record:approved,id:'approval-1',actor:'actor-1'});
  const own={key:'route-1',fields:{name:'Atlantic revised'}};
  const directlyApproved=matchingTopoApproval({approval_id:'approval-2',reviewer_user_id:'actor-2',
    approved_artifact:{records:[own]},prior_approval_id:'approval-1',prior_reviewer_user_id:'actor-1',
    prior_approved_artifact:{records:[approved]}},current);
  assert.deepEqual(directlyApproved,{record:own,id:'approval-2',actor:'actor-2'});
  assert.equal(matchingTopoApproval({approval_id:null,prior_approval_id:'approval-1',
    prior_reviewer_user_id:'actor-1',prior_approved_artifact:{records:[approved]}},{key:'route-2'}),null);
});
test('fact values reject missing, unbounded, and non-JSON input without changing valid source data',()=>{
  for(const value of [undefined,Infinity,NaN,{bad:undefined},'x'.repeat(100001),Array(1001).fill(null)])
    assert.equal(FactValueSchema.safeParse(value).success,false);
  const value={name:'Baía do Mexilhoeiro',grade:null,safety:['EXPO!'],label:7};
  assert.deepEqual(FactValueSchema.parse(value),value);
});
test('sealed deliveries preserve original approvals and omit pending facts across bounded chunks',()=>{
  const actor=randomUUID(),originalActor=randomUUID(),document=randomUUID(),originalDocument=randomUUID();
  const hash='a'.repeat(64),approval={id:randomUUID(),actorUserId:originalActor,documentId:originalDocument,
    factSha256:hash,evidenceSha256:hash,kind:'topo_export' as const};
  const citation={sourceDocumentId:document,pageId:randomUUID(),pageNumber:1,sourceText:'7 Atlantic 6b EXPO!',imageUrl:null,locator:{},evidenceSha256:hash};
  const facts=Array.from({length:502},(_,i)=>({id:String(i),subjectKey:'subject',field:'field'+i,value:i,removed:false,
    uncertain:false,verificationNote:null,factSha256:evidenceHash({i}),citation,approval:i===501?null:approval,
    decision:i===501?'pending':'approved',ready:true}));
  const workspace={sourceId:randomUUID(),documentId:document,runId:randomUUID(),sourceSha256:hash,
    subjects:[{key:'subject',kind:'route',facts}]} as unknown as BoundWorkspace;
  const deliveries=approvedFactPayloads(workspace,actor);
  assert.deepEqual(deliveries.map(delivery=>delivery.facts.length),[500,1]);
  for(const delivery of deliveries){
    ApprovedFactsEnvelopeSchema.parse(delivery);
    assert.equal(delivery.submittedByUserId,actor);
    assert.equal(delivery.sourceDocumentId,document);
    assert.ok(delivery.facts.every(fact=>fact.approval.actorUserId===originalActor&&fact.approval.documentId===originalDocument));
    assert.ok(!delivery.facts.some(fact=>fact.field==='field501'));
  }
  assert.notEqual(deliveries[0]!.idempotencyKey,deliveries[1]!.idempotencyKey);
});
