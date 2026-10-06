import {createRoot} from 'react-dom/client';
import {App,ConfigProvider,theme} from 'antd';
import type {FactWorkspace,ReviewFact} from '@topomare/rockingest-core';
import {FactReviewScreen} from '../src/UnattendedWorkspace.js';
import {ingestApi} from '../src/api.js';
import {initializePreferences} from '../src/workspace-preferences.js';
import '../src/unattended.css';
initializePreferences({language:'en',theme:'dark'});

const id=(n:number)=>`00000000-0000-4000-8000-${String(n).padStart(12,'0')}`;
const hash='a'.repeat(64),sourceId=id(90),runId=id(91);
const image='data:image/svg+xml,'+encodeURIComponent(`<svg xmlns="http://www.w3.org/2000/svg" width="1191" height="1684"><rect width="1191" height="1684" fill="white"/><g fill="black" font-size="18" font-family="sans-serif"><text x="90" y="185">SECTOR 1: BIKINI</text><text x="90" y="220">1   Sensual Visions                  6a+                 CS</text><text x="90" y="252">3   Trikini                                6c+/7a             CS</text><text x="90" y="650">Source evidence continues below.</text></g></svg>`);
const fact=(subject:string,field:string,value:string,pages:number[],y:number):ReviewFact=>({key:`${subject}/${field}`,field,value,
  factSha256:hash,citation:{sourceDocumentId:sourceId,pageId:id(pages[0]!),pageNumber:pages[0]!,sourceText:value,imageUrl:image,locator:{},evidenceSha256:hash},
  sourceLocations:pages.map(page=>({pageId:id(page),pageNumber:page,boxes:[{x:.05,y,width:.9,height:.018}],order:[y,.05]})),
  decision:'pending',approval:null,reviewerUserId:null,removed:false,verificationNote:null,uncertain:false,ready:true});
const subject=(key:string,name:string,rowNumber:number,pages:number[],y:number)=>({key,name,rowNumber,kind:'boulder_problem',section:'BIKINI',ready:true,waitingReason:null,
  facts:[fact(key,'name',name,pages,y),fact(key,'grade',rowNumber===2?'6c+/7a':'6a+',pages,y)]});
const data:FactWorkspace={sourceId,documentId:sourceId,runId,displayName:'Source review fixture.pdf',status:'ready_for_review',activity:'',processing:false,pendingFacts:8,nextCheckAt:null,
  reviewRevision:hash,columns:[{letter:'a',field:'$subject'},{letter:'b',field:'name'},{letter:'c',field:'grade'}],
  subjects:[subject('sensual','Sensual Visions',1,[2],.118),subject('trikini','Trikini',2,[2],.138),subject('crossing','Across pages',3,[3,4],.2),subject('last','Last row',4,[5],.2)],
  pages:[1,2,3,4,5].map(page=>({id:id(page),pageNumber:page,width:1191,height:1684,textHeight:18,text:'Retained source text',imageUrl:image,sourceUrl:null})),versions:[],deliveries:[]};
ingestApi.sourceFacts=async()=>structuredClone(data);
ingestApi.factDecisions=async(_source,input)=>{
  (window as unknown as {submitted:unknown}).submitted=input;
  for(const decision of input.decisions){const target=data.subjects.find(row=>row.key===decision.subjectKey)?.facts.find(item=>item.field===decision.field);
    if(target)target.decision=decision.decision;}
  return {decisionIds:[id(99)],feedbackId:id(98),deliveryIds:[]};
};
createRoot(document.getElementById('root')!).render(<ConfigProvider theme={{algorithm:theme.darkAlgorithm}}><App>
  <FactReviewScreen sourceId={sourceId} access={{view:true,review:true,submit:true,operate:true,configure:true}} onBack={()=>{}}/>
</App></ConfigProvider>);
