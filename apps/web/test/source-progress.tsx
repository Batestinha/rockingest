import {createRoot} from 'react-dom/client';
import {App,ConfigProvider,theme} from 'antd';
import {SourceOverviewV2Schema} from '@topomare/rockingest-core';
import {SourcesHome} from '../src/UnattendedWorkspace.js';
import {ingestApi} from '../src/api.js';
import {initializePreferences,publishPreferences} from '../src/workspace-preferences.js';
import '../src/unattended.css';
initializePreferences();publishPreferences({language:'en',theme:'dark'});
const id=(n:number)=>`00000000-0000-4000-8000-${String(n).padStart(12,'0')}`;
const now=new Date().toISOString();
const progress={capture:{state:'complete',pages:121,totalPages:121,discoveredPages:121,bytesReceived:null},
  extraction:{completed:27,total:121},verification:{completed:5,total:121},presentation:{completed:0,total:121},
  facts:{ready:6,awaitingVerification:2721,reviewed:0,pagesReviewable:121,pagesReviewed:3},automatedComplete:false,activity:'Waiting for an extraction slot',
  lastProgressAt:'2026-10-07T17:10:00Z',remaining:[{stage:'Pages to extract',count:94},{stage:'Page checks',count:116}],issues:[]};
const base={documentId:null,sourceKind:'web',sourceUrl:'https://cabodaroca.pt',parentSourceId:null,originPageUrl:null,
  status:'ready_for_review',activity:'Queued for processing',pendingFacts:2727,processing:true,nextCheckAt:'2026-11-06T16:11:31Z',lastApprovedAt:null,progress};
const data=SourceOverviewV2Schema.parse({schemaVersion:2,observedAt:now,host:{state:'paused',observedAt:now},total:2,pollAfterMs:15000,items:[
  {...base,sourceId:id(1),displayName:'Cabo da Roca',progress:{...progress,linkedSources:{total:2,complete:0},
    sourceImages:{saved:112,currentPage:28,savedOnCurrentPage:9,lastSavedAt:now}}},
  {...base,sourceId:id(2),sourceKind:'file',displayName:'Baia do Mexilhoeiro 2020.pdf',sourceUrl:null,nextCheckAt:null,status:'processing',
    progress:{...progress,capture:{...progress.capture,pages:20,totalPages:20,bytesReceived:5000000},extraction:{completed:0,total:20},facts:{ready:0,awaitingVerification:0,reviewed:0}}},
  {...base,sourceId:id(3),sourceKind:'file',displayName:'d3d205_ae244c6dbe2d418199167422b57d0e10.pdf',parentSourceId:id(1),nextCheckAt:null,status:'processing',
    progress:{...progress,capture:{state:'failed',pages:null,totalPages:null,discoveredPages:null,bytesReceived:9000000},extraction:{completed:0,total:null},
      facts:{ready:0,awaitingVerification:0,reviewed:0},issues:[{kind:'defect',stage:'Preparation',code:'pdf_unsupported_text_layer',message:'Source preparation failed',count:1,retryAt:null}]}},
  {...base,sourceId:id(4),sourceKind:'file',displayName:'Provider-blocked linked topo.pdf',parentSourceId:id(1),nextCheckAt:null,status:'processing',
    progress:{...progress,facts:{ready:0,awaitingVerification:5,reviewed:0},issues:[{kind:'external',stage:'Source verification',code:'agent_auth_unavailable',message:'Provider authentication is unavailable for this task',count:1,retryAt:null}]}}
]});
if(new URLSearchParams(location.search).has('rechecks')){
  const row=data.items[0]!;
  const timing={startedAt:now,elapsedSeconds:30,activeSeconds:20,activeCoverage:'recorded' as const};
  row.progress.details={stages:[],current:[],fullyProcessedPages:121,verificationAttempts:2,correctionAttempts:0,totalTiming:timing,reviewTiming:timing};
  row.progress.automatedComplete=true;row.processing=false;row.progress.linkedSources={total:0,complete:0};
  data.items=[row];data.total=1;
  localStorage.setItem('rockingest.sources.tab','ready_for_review');
}
ingestApi.sourceCategories=async()=>({items:[]});
ingestApi.sourcesOverview=async()=>structuredClone(data);
ingestApi.removeSource=async(sourceId,input)=>{
  data.items=data.items.filter(row=>row.sourceId!==sourceId);data.total=data.items.length;
  return {id:input.requestId,sourceId};
};
createRoot(document.getElementById('root')!).render(<ConfigProvider theme={{algorithm:theme.darkAlgorithm}}><App><div className="workspace-content">
  <SourcesHome access={{view:true,review:true,submit:true,operate:true,configure:true}} onOpen={()=>{}}/>
</div></App></ConfigProvider>);
