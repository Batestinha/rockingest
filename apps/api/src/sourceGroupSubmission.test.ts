import assert from "node:assert/strict";
import { createHash, randomUUID } from "node:crypto";
import test from "node:test";
import { canonicalJson } from "./rockdb-contract/canonical-json.js";
import { EvidenceReviewError } from "./evidenceReviewStore.js";
import { sealSourceGroup } from "./sourceGroupPublication.js";
import { submitSealedGroup, type SourceGroupDatabase } from "./sourceGroupSubmission.js";
import type { TopomareBrowserRequestContext } from "./topomareBrowser.js";

const current=async()=>{};

function fixture(){
  const actor={topomareUserId:randomUUID(),displayName:"Reviewer"};
  const fact={id:randomUUID(),entityType:"area",payload:{name:{value:"Bay"}},citations:["page 1"]};
  const envelope=sealSourceGroup({cycleId:randomUUID(),group:{id:fact.id,memberIds:[fact.id],parents:[]},
    facts:[fact],sourceDocumentId:randomUUID(),sourceSha256:"a".repeat(64),
    evidenceRevision:"b".repeat(64),actorUserId:actor.topomareUserId});
  const digest=createHash("sha256").update(canonicalJson(envelope)).digest("hex");
  return {actor,batch:{id:randomUUID(),actor_user_id:actor.topomareUserId,envelope,envelope_sha256:digest},digest};
}
function fakeDatabase(allowed=true){
  const attempts:Array<{state:string;receipt:unknown;errorCode:string|null}>=[];
  const operations:unknown[]=[];
  const database:SourceGroupDatabase={
    async connect(){return {release(){},async query(statement,values=[]){
      if(["BEGIN","COMMIT","ROLLBACK"].includes(statement)||statement.startsWith("SET LOCAL")||
        statement.startsWith("SELECT pg_advisory_xact_lock"))return {rows:[],rowCount:0};
      if(statement.includes("FROM source_documents"))return {rows:[{id:randomUUID()}],rowCount:1};
      if(statement.includes("FROM source_group_batches"))return {rows:allowed?[{one:1}]:[],rowCount:allowed?1:0};
      if(statement.includes("FROM source_group_attempts"))return {rows:attempts.some(item=>item.state==="succeeded")?[{one:1}]:[],rowCount:1};
      if(statement.includes("FROM evidence_review_operations"))return {rows:[],rowCount:0};
      if(statement.includes("INSERT INTO source_group_attempts")){
        attempts.push({state:String(values[3]),receipt:values[4],errorCode:values[5] as string|null});
        return {rows:[],rowCount:1};
      }
      if(statement.includes("INSERT INTO evidence_review_operations")){
        operations.push(values);return {rows:[],rowCount:1};
      }
      throw new Error(`Unexpected transaction query: ${statement}`);
    }}}
  };
  return {database,attempts,operations};
}

test("a failed send is receipted and an exact retry submits once",async()=>{
  const {actor,batch,digest}=fixture(),{database,attempts,operations}=fakeDatabase();
  const context={} as TopomareBrowserRequestContext;
  let calls=0;
  const catalog={async submit(){calls++;if(calls===1)throw new EvidenceReviewError(502,"catalog_unavailable","offline");
    return {id:randomUUID(),state:"SUBMITTED" as const,payloadSha256:digest,created:true};}};
  const first=await submitSealedGroup(batch,actor,context,catalog,database,current);
  assert.equal(first.state,"failed");assert.equal(attempts[0]?.errorCode,"catalog_unavailable");
  const second=await submitSealedGroup(batch,actor,context,catalog,database,current);
  assert.equal(second.state,"succeeded");assert.equal(attempts[1]?.state,"succeeded");
  const replay=await submitSealedGroup(batch,actor,context,catalog,database,current);
  assert.equal(replay.state,"succeeded");assert.equal(calls,2);
  assert.equal(operations.length,3);
});

test("a receipt for different bytes fails and another browser user cannot retry",async()=>{
  const {actor,batch}=fixture(),{database,attempts}=fakeDatabase();
  const catalog={async submit(){return {id:randomUUID(),state:"SUBMITTED" as const,payloadSha256:"0".repeat(64),created:true};}};
  const result=await submitSealedGroup(batch,actor,{} as TopomareBrowserRequestContext,catalog,database,current);
  assert.equal(result.state,"failed");assert.equal(attempts[0]?.errorCode,"catalog_receipt_invalid");
  await assert.rejects(()=>submitSealedGroup(batch,{...actor,topomareUserId:randomUUID()},
    {} as TopomareBrowserRequestContext,catalog,database,current),{code:"approving_user_required"});
});

test("a removed or suspended cycle cannot submit an earlier sealed group",async()=>{
  const {actor,batch}=fixture(),{database}=fakeDatabase(false);
  await assert.rejects(()=>submitSealedGroup(batch,actor,{} as TopomareBrowserRequestContext,
    {async submit(){throw new Error("must not reach RockDB");}},database,current),{code:"batch_inactive"});
});

test("changed review evidence blocks a sealed group inside the submission transaction",async()=>{
  const {actor,batch}=fixture(),{database,attempts}=fakeDatabase();
  let sent=false;
  await assert.rejects(()=>submitSealedGroup(batch,actor,{} as TopomareBrowserRequestContext,
    {async submit(){sent=true;throw new Error("must not send");}},database,
    async()=>{throw new EvidenceReviewError(409,"stale_group","Review changed");}),{code:"stale_group"});
  assert.equal(sent,false);
  assert.equal(attempts.length,0);
});
