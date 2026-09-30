import assert from 'node:assert/strict';
import test from 'node:test';
import {aiExtractionReviewReadiness} from './aiExtractionReview.js';
import {evidenceHash,type EvidenceClient} from './evidenceReviewStore.js';

test('a missing review or stale human resolution blocks approval and downloads',async()=>{
  const finding={id:'finding',source_page_id:'page',status:'pending',evidence_text:'Exact source text'};
  const client=(complete:boolean,validResolution:boolean)=>({query:async(sql:string)=>{
    if(sql.includes('rockingest_review_completion'))return {rows:[{value:{complete,expected:2,pages:2,reviewed:complete?2:1}}],rowCount:1};
    if(sql.includes('FROM llm_runtime_review_findings'))return {rows:[finding],rowCount:1};
    if(sql.includes('FROM document_issue_resolutions'))return {rows:[{issue_id:finding.id,
      issue_sha256:validResolution?evidenceHash(finding):'stale'}],rowCount:1};
    throw new Error('Unexpected query');
  }}) as EvidenceClient;
  assert.equal((await aiExtractionReviewReadiness(client(false,true),'run')).blockers.length,1);
  assert.equal((await aiExtractionReviewReadiness(client(true,false),'run')).blockers.length,1);
  const ready=await aiExtractionReviewReadiness(client(true,true),'run');
  assert.deepEqual(ready.blockers,[]);
  assert.match(ready.reviewSetSha256!,/^[a-f0-9]{64}$/u);
  assert.notEqual(ready.reviewSetSha256,(await aiExtractionReviewReadiness(client(true,false),'run')).reviewSetSha256);
});
