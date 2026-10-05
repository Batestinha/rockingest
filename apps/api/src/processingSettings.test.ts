import assert from 'node:assert/strict';
import test from 'node:test';
import {assignmentRoutes,disconnectAgentConnection,requiredTierVerifications} from './processingSettings.js';
import type {EvidenceClient} from './evidenceReviewStore.js';

const first='aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa';
const second='bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb';
const legacy={connectionId:first,model:'gpt-6-luna'};
const base={requestId:'cccccccc-cccc-4ccc-8ccc-cccccccccccc',expectedRevision:1,
  sourceDefaults:{checkIntervalMinutes:60,scope:'website' as const},assignments:{default:legacy,overrides:{}},fallbacks:[],monthlyApiBudgetUsd:null};

function client(connections:Record<string,unknown>[]):EvidenceClient{
  let call=0;
  return {query:async()=>++call===1?{rows:[{assignments:{default:legacy,overrides:{}},fallbacks:[]}],rowCount:1}:
    {rows:connections,rowCount:connections.length}};
}

test('save preflight deduplicates repeated unverified account and tier pairs',async()=>{
  const input={...base,assignments:{default:legacy,overrides:{
    extraction:{connectionId:first,model:'gpt-6.1-sol',capabilityTier:'balanced' as const},
    verification:{connectionId:first,model:'gpt-6.1-sol',capabilityTier:'balanced' as const}}}};
  const required=await requiredTierVerifications(client([{id:first,provider:'openai',enabled:true,
    capabilities:{modelCatalog:{models:['gpt-6.1-sol'],fetchedAt:'2026-10-05T00:00:00Z',stale:false,errorCode:null,source:'provider_api'}}}]),input);
  assert.deepEqual(required,[{connectionId:first,tier:'balanced',model:'gpt-6.1-sol'}]);
});

test('tier and exact-model mismatches are rejected before any settings write',async()=>{
  const input={...base,assignments:{default:legacy,overrides:{extraction:{connectionId:first,model:'gpt-6.1-sol',capabilityTier:'efficient' as const}}}};
  await assert.rejects(requiredTierVerifications(client([{id:first,provider:'openai',enabled:true,capabilities:{}}]),input),
    {code:'agent_tier_model_mismatch'});
});

test('same-provider accounts remain distinct verification targets',async()=>{
  const input={...base,assignments:{default:legacy,overrides:{extraction:{connectionId:second,model:'gpt-6-luna',capabilityTier:'efficient' as const}}}};
  const required=await requiredTierVerifications(client([
    {id:first,provider:'openai',enabled:true,capabilities:{}},
    {id:second,provider:'openai',enabled:true,capabilities:{}}
  ]),input);
  assert.deepEqual(required,[{connectionId:second,tier:'efficient',model:'gpt-6-luna'}]);
});

test('assigned routes identify every disconnect blocker',()=>{
  const settings={assignments:{default:legacy,overrides:{extraction:{connectionId:second,model:'gpt-6-luna'}}},
    fallbacks:[{connectionId:second,model:'gpt-6-luna'},legacy]};
  assert.deepEqual(assignmentRoutes(settings,first),['default','fallback:2']);
  assert.deepEqual(assignmentRoutes(settings,second),['extraction','fallback:1']);
});

function disconnectClient(row:Record<string,unknown>,settings:any={assignments:{default:{connectionId:second,model:'gpt-6-luna'},overrides:{}},fallbacks:[]}){
  const calls:string[]=[];
  const value={query:async(sql:string)=>{calls.push(sql);
    if(sql.startsWith('SELECT enabled'))return {rows:[row],rowCount:1};
    if(sql.startsWith('SELECT assignments'))return {rows:[settings],rowCount:1};
    if(sql.startsWith('UPDATE agent_connections'))return {rows:[],rowCount:1};
    throw new Error(`Unexpected SQL: ${sql}`);
  }} as EvidenceClient;
  return {value,calls};
}

test('assigned disconnect returns 409 with every blocking route and retains the credential',async()=>{
  const {value,calls}=disconnectClient({credential_file:'/private/credential',capabilities:{}},{
    assignments:{default:legacy,overrides:{verification:legacy}},fallbacks:[legacy]});
  let deleted=false;
  await assert.rejects(disconnectAgentConnection(value,first,async()=>{deleted=true;}),
    {statusCode:409,code:'agent_connection_assigned',details:{blockingRoutes:['default','verification','fallback:1']}});
  assert.equal(deleted,false);assert.ok(!calls.some(sql=>sql.startsWith('UPDATE agent_connections')));
});

test('unassigned disconnect deletes its credential and archives the visible connection',async()=>{
  const {value,calls}=disconnectClient({credential_file:'/private/credential',capabilities:{}});let deletions=0;
  assert.deepEqual(await disconnectAgentConnection(value,first,async()=>{deletions++;}),{id:first,state:'disconnected'});
  assert.equal(deletions,1);assert.ok(calls.some(sql=>sql.startsWith('UPDATE agent_connections')));
});

test('disconnect retry is idempotent and does not delete a credential twice',async()=>{
  const {value,calls}=disconnectClient({credential_file:null,capabilities:{archivedAt:'2026-10-05T00:00:00Z'}});let deletions=0;
  assert.deepEqual(await disconnectAgentConnection(value,first,async()=>{deletions++;}),{id:first,state:'disconnected'});
  assert.equal(deletions,0);assert.equal(calls.length,1);
});
