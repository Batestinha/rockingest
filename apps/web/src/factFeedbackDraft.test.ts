import {expect,test} from 'vitest';
import type {FactWorkspace} from '@topomare/rockingest-core';
import {refreshFeedbackDraft} from './factFeedbackDraft.js';
const original={runId:'r',columns:[{letter:'a',field:'$subject'},{letter:'b',field:'name'}],subjects:[
  {key:'first',name:'First',rowNumber:1,facts:[{key:'first/name',field:'name',value:'First',ready:true,decision:'pending',factSha256:'one',citation:{evidenceSha256:'one'}}]},
  {key:'second',name:'Second',rowNumber:2,facts:[{key:'second/name',field:'name',value:'Second',ready:true,decision:'pending',factSha256:'two',citation:{evidenceSha256:'two'}}]}
]} as unknown as FactWorkspace;
test('explicit draft refresh preserves row/cell meanings after renumbering and drops changed selected values',()=>{
  const next=structuredClone(original);next.subjects.reverse();next.subjects.forEach((row,i)=>row.rowNumber=i+1);
  next.subjects[0]!.facts[0]!.factSha256='changed';
  const result=refreshFeedbackDraft(original,next,'Compare @1 with @2b and @1a; email@2b stays literal.',['first/name','second/name']);
  expect(result).toEqual({prompt:'Compare @2 with @1b and @2a; email@2b stays literal.',keys:['first/name']});
});
test('missing references and new source versions leave a draft unmodified',()=>{
  const next=structuredClone(original);next.subjects.pop();
  expect(()=>refreshFeedbackDraft(original,next,'Compare @2b',[])).toThrow('no longer available');
  expect(()=>refreshFeedbackDraft(original,{...next,runId:'new'},'Compare @1',[])).toThrow('source version changed');
});
