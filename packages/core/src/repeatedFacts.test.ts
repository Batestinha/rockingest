import {describe,it} from "node:test";
import assert from "node:assert/strict";
import {collapseRepeatedFacts,coveredFacts} from "./repeatedFacts.js";
import type {FactWorkspace} from "./processing.js";

const page=(n:number)=>`00000000-0000-4000-8000-${String(n).padStart(12,"0")}`;
const fact=(key:string,value:unknown,pageNumber:number,decision="pending")=>({key,field:"name",value,factSha256:"a".repeat(64),
  citation:{sourceDocumentId:page(90),pageId:page(pageNumber),pageNumber,sourceText:"",imageUrl:null,locator:{},evidenceSha256:"b".repeat(64)},
  decision,approval:null,reviewerUserId:null,removed:false,verificationNote:null,uncertain:false,ready:true,reviewPageIds:[page(pageNumber)]});
const workspace=(facts:unknown[])=>({subjects:[{key:"cabo",name:"Cabo da Roca",kind:"area",section:"area",ready:true,waitingReason:null,facts}],
  pages:[3,1,2].map(n=>({id:page(n),pageNumber:n,reviewOrder:n}))}) as unknown as FactWorkspace;

describe("collapseRepeatedFacts",()=>{
  it("reviews a repeated fact once on its earliest page and decides every copy",()=>{
    const raw=workspace([fact("late","Cabo da Roca",3),fact("early","Cabo  da Roca ",1),fact("other","Cabo Raso",2)]);
    const collapsed=collapseRepeatedFacts(raw);
    const facts=collapsed.subjects[0]!.facts;
    assert.deepEqual(facts.map(item=>item.key),["early","other"]);
    assert.deepEqual(facts[0]!.repeatedFactKeys,["late"]);
    assert.deepEqual(facts[0]!.reviewPageIds,[page(1)]);
    assert.deepEqual(coveredFacts(raw,facts[0]!).map(item=>item.key),["early","late"]);
  });
  it("never merges copies with different decisions",()=>{
    const raw=workspace([fact("decided","Cabo da Roca",1,"approved"),fact("open","Cabo da Roca",2)]);
    assert.equal(collapseRepeatedFacts(raw),raw);
  });
});
