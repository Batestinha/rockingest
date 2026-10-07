import test from 'node:test';
import assert from 'node:assert/strict';
import {classifySoak} from './source-soak.mjs';

function ready(){
 const source={runId:'run',status:'completed',expectedPages:20,pages:20,firstPage:1,lastPage:20,
  reviewedPages:20,presentedPages:20,adjudicated:true,topoState:'succeeded',topoRevisionId:'revision',nativeTopoReceipt:true,topoVerified:true,unreviewedCandidates:0};
 return {capture:{state:'promoted',deletion_state:'retained'},web:{captureStatus:'completed',checkStatus:'completed',documentId:'web-document',checkDue:false},
  sources:[{...source,kind:'file'},{...source,kind:'web'}],outstanding:{},humanDecisions:0,paused:false};
}
test('only human factual review may remain',()=>assert.equal(classifySoak(ready()).complete,true));
test('empty dispatch queues do not imply completion without received sources',()=>{
 const s=ready();s.sources=[];s.capture=null;s.web=null;assert.equal(classifySoak(s).complete,false);
});
test('historical five-page PDF cannot substitute for the requested twenty-page PDF',()=>{
 const s=ready();Object.assign(s.sources[0],{expectedPages:5,pages:5,lastPage:5,reviewedPages:5,presentedPages:5});
 assert.equal(classifySoak(s).outstanding.pdf_page_count,1);
});
test('succeeded jobs cannot cover missing current page receipts or presentations',()=>{
 const s=ready();s.sources[0].reviewedPages=19;s.sources[1].presentedPages=19;
 const result=classifySoak(s);assert.equal(result.complete,false);assert.equal(result.outstanding.missing_page_review,1);assert.equal(result.outstanding.missing_presentation,1);
});
test('failed or deferred work and dangling finalization prevent completion',()=>{
 for(const key of ['runtime_review:failed','candidate_review:rate_limited','missing_evidence','finalization','source_highlights']){
  const s=ready();s.outstanding[key]=1;assert.equal(classifySoak(s).complete,false);
 }
});
test('a successful model job with failed source verification cannot start the soak window',()=>{
 const s=ready();s.sources[1].topoVerified=false;assert.equal(classifySoak(s).complete,false);
});
test('an enabled prepared-source transfer must have its bound copy receipt',()=>{
 const s=ready();Object.assign(s.sources[0],{copyRequired:true,copyReady:false});
 assert.equal(classifySoak(s).outstanding.prepared_source_copy,1);
 s.sources[0].copyReady=true;assert.equal(classifySoak(s).complete,true);
});
test('linked documents must finish preparation and their own automated processing',()=>{
 const s=ready();s.attachments=[{state:'failed'}];
 assert.equal(classifySoak(s).outstanding.attachment_preparation,1);
 s.attachments[0].state='promoted';s.sources.push({...s.sources[0],kind:'related',status:'queued'});
 assert.equal(classifySoak(s).outstanding.ingestion,1);
 s.sources[2].status='completed';assert.equal(classifySoak(s).complete,true);
});
test('partial captures, overdue monitoring, stopped cycles and synthetic human decisions fail',()=>{
 for(const mutate of [s=>s.web.captureStatus='partial',s=>s.web.checkDue=true,s=>s.sources[0].sourceCycleState='ended',s=>s.humanDecisions=1]){
  const s=ready();mutate(s);assert.equal(classifySoak(s).complete,false);
 }
});
