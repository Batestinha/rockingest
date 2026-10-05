import assert from 'node:assert/strict';
import test from 'node:test';
import {assignmentRoutes,disconnectAgentConnection,requiredConfigurationVerifications} from './processingSettings.js';
import type {EvidenceClient} from './evidenceReviewStore.js';

const first='aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa';
const second='bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb';
const requestId='cccccccc-cccc-4ccc-8ccc-cccccccccccc';
const assignment={provider:'openai' as const,model:'gpt-6.1-sol',reasoningEffort:'high' as const,
  capabilityTier:'balanced' as const,accountPreferences:[first,second]};
const base={requestId,expectedRevision:1,sourceDefaults:{checkIntervalMinutes:60,scope:'website' as const},
  assignments:{default:assignment,overrides:{}}};

function client(connections:Record<string,unknown>[]):EvidenceClient{
  return {query:async()=>({rows:connections,rowCount:connections.length})};
}
const connection=(id:string,capabilities:Record<string,unknown>={})=>({id,provider:'openai',enabled:true,hasCredential:true,
  health:'ready',lastErrorCode:null,lastCheckedAt:null,capabilities});

test('save preflight selects the first preferred account and deduplicates an exact configuration',async()=>{
  const input={...base,assignments:{default:assignment,overrides:{verification:{...assignment}}}};
  assert.deepEqual(await requiredConfigurationVerifications(client([connection(first),connection(second)]),input),[
    {connectionId:first,tier:'balanced',model:'gpt-6.1-sol',reasoningEffort:'high'}]);
});

test('an already verified suitable account avoids a redundant canary',async()=>{
  const verified={verifiedConfigurations:[{model:'gpt-6.1-sol',reasoningEffort:'high',verifiedAt:'2026-10-05T00:00:00Z'}]};
  assert.deepEqual(await requiredConfigurationVerifications(client([connection(first),connection(second,verified)]),base),[]);
});

test('without preferences any connected suitable account can verify the configuration',async()=>{
  const input={...base,assignments:{default:{...assignment,accountPreferences:[]},overrides:{}}};
  assert.deepEqual(await requiredConfigurationVerifications(client([connection(second)]),input),[
    {connectionId:second,tier:'balanced',model:'gpt-6.1-sol',reasoningEffort:'high'}]);
});

test('preferences reject accounts from another provider',async()=>{
  const wrong={...connection(first),provider:'anthropic'};
  await assert.rejects(requiredConfigurationVerifications(client([wrong]),base),{code:'agent_account_provider_mismatch'});
});

test('assigned routes report only explicit account preferences',()=>{
  const settings={assignments:{default:assignment,overrides:{extraction:{...assignment,accountPreferences:[second]}}}};
  assert.deepEqual(assignmentRoutes(settings,first),['default preference']);
  assert.deepEqual(assignmentRoutes(settings,second),['default preference','extraction preference']);
});

function disconnectClient(row:Record<string,unknown>,settings:any={assignments:{default:{...assignment,accountPreferences:[second]},overrides:{}}}){
  const calls:string[]=[];
  const value={query:async(sql:string)=>{calls.push(sql);
    if(sql.startsWith('SELECT enabled'))return {rows:[row],rowCount:1};
    if(sql.startsWith('SELECT assignments'))return {rows:[settings],rowCount:1};
    if(sql.startsWith('UPDATE agent_connections'))return {rows:[],rowCount:1};
    throw new Error(`Unexpected SQL: ${sql}`);
  }} as EvidenceClient;
  return {value,calls};
}

test('an explicitly preferred account cannot be disconnected',async()=>{
  const {value,calls}=disconnectClient({credential_file:'/private/credential',capabilities:{}},{
    assignments:{default:{...assignment,accountPreferences:[first]},overrides:{verification:{...assignment,accountPreferences:[first]}}}});
  let deleted=false;
  await assert.rejects(disconnectAgentConnection(value,first,async()=>{deleted=true;}),
    {statusCode:409,code:'agent_connection_assigned',details:{blockingRoutes:['default preference','task preference']}});
  assert.equal(deleted,false);assert.ok(!calls.some(sql=>sql.startsWith('UPDATE agent_connections')));
});

test('an unpreferred account can be disconnected and archived',async()=>{
  const {value,calls}=disconnectClient({credential_file:'/private/credential',capabilities:{}});let deletions=0;
  assert.deepEqual(await disconnectAgentConnection(value,first,async()=>{deletions++;}),{id:first,state:'disconnected'});
  assert.equal(deletions,1);assert.ok(calls.some(sql=>sql.startsWith('UPDATE agent_connections')));
});

test('disconnect retry is idempotent',async()=>{
  const {value,calls}=disconnectClient({credential_file:null,capabilities:{archivedAt:'2026-10-05T00:00:00Z'}});let deletions=0;
  assert.deepEqual(await disconnectAgentConnection(value,first,async()=>{deletions++;}),{id:first,state:'disconnected'});
  assert.equal(deletions,0);assert.equal(calls.length,1);
});
