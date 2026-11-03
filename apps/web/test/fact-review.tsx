import {createRoot} from 'react-dom/client';
import {App,ConfigProvider,Layout,theme} from 'antd';
import type {FactWorkspace,ReviewFact} from '@topomare/rockingest-core';
import {FactReviewScreen} from '../src/UnattendedWorkspace.js';
import {ingestApi} from '../src/api.js';
import {initializePreferences,publishPreferences} from '../src/workspace-preferences.js';
import '../src/unattended.css';
import '../src/antd-react19.js';
const query=new URLSearchParams(location.search);
initializePreferences();
publishPreferences({language:'en',theme:query.get('theme')==='light'?'light':'dark'});

const id=(n:number)=>`00000000-0000-4000-8000-${String(n).padStart(12,'0')}`;
const hash='a'.repeat(64),sourceId=id(90),runId=id(91);
const image='data:image/svg+xml,'+encodeURIComponent(`<svg xmlns="http://www.w3.org/2000/svg" width="1191" height="1684"><rect width="1191" height="1684" fill="white"/><g fill="black" font-size="18" font-family="sans-serif"><text x="90" y="185">SECTOR 1: BIKINI</text><text x="90" y="220">1   Sensual Visions                  6a+                 CS</text><text x="90" y="252">3   Trikini                                6c+/7a             CS</text><text x="90" y="650">Source evidence continues below.</text></g></svg>`);
const fact=(subject:string,field:string,value:string,pages:number[],y:number):ReviewFact=>({key:`${subject}/${field}`,field,value,
  factSha256:hash,citation:{sourceDocumentId:sourceId,pageId:id(pages[0]!),pageNumber:pages[0]!,sourceText:value,imageUrl:image,locator:{},evidenceSha256:hash},
  sourceLocations:pages.map(page=>({pageId:id(page),pageNumber:page,boxes:[{x:.05,y,width:.9,height:.018}],order:[y,.05]})),
  decision:'pending',approval:null,reviewerUserId:null,removed:false,verificationNote:null,uncertain:false,ready:true});
const subject=(key:string,name:string,rowNumber:number,pages:number[],y:number)=>({key,name,rowNumber,kind:'boulder_problem',section:'BIKINI',ready:true,waitingReason:null,
  facts:[fact(key,'name',name,pages,y),fact(key,'grade',rowNumber===2?'6c+/7a':'6a+',pages,y)]});
let data:FactWorkspace={sourceId,documentId:sourceId,runId,displayName:'Source review fixture.pdf',status:'ready_for_review',activity:'',processing:false,pendingFacts:8,nextCheckAt:null,
  reviewRevision:hash,columns:[{letter:'a',field:'$subject'},{letter:'b',field:'name'},{letter:'c',field:'grade'}],
  subjects:[subject('sensual','Sensual Visions',1,[2],.118),subject('trikini','Trikini',2,[2],.138),subject('crossing','Across pages',3,[3,4],.2),subject('last','Last row',4,[5],.2)],
  pages:[1,2,3,4,5].map(page=>({id:id(page),pageNumber:page,width:1191,height:1684,textHeight:18,text:'Retained source text',imageUrl:image,sourceUrl:null})),versions:[],deliveries:[]};
if(query.get('fixture')==='places'){
  const place=(key:string,name:string,kind:string,rowNumber:number,parentKey:string|null,facts:ReviewFact[])=>({key,name,rowNumber,kind,section:'BIKINI',parentKey,sourceLabel:'',ready:true,waitingReason:null,facts});
  data.subjects=[place('g','Boulder G','boulder',1,null,[fact('g','name','Boulder G',[2],.1),fact('g','source_label','G',[2],.1),fact('g','map_position','Marked G on the map',[2],.1),fact('g','subject_relation','Bikini',[2],.1)]),
    place('r','Ritual Inicial','problem',2,'g',[fact('r','name','Ritual Inicial',[2],.12),fact('r','grade','6b',[2],.12),fact('r','description','Left traverse on the middle of the face, over the pool of water',[2],.12),fact('r','source_label','1',[2],.12),fact('r','subject_relation','Boulder G',[2],.12)]),
    place('f','Foice','problem',3,'g',[fact('f','name','Foice',[2],.14),fact('f','grade','6b+',[2],.14),{...fact('f','source_label','2?',[2],.14),uncertain:true}]),
    place('e','Boulder E','boulder',4,null,[fact('e','name','Boulder E',[2],.2),fact('e','subject_relation','Bikini',[2],.2)])] as never;
}
if(query.get('fixture')==='long'){
  data.columns!.push({field:'text',letter:'d'},{field:'heading',letter:'e'},{field:'kind',letter:'f'});
  data.subjects.unshift({key:'access',name:'Unnamed subject',rowNumber:1,kind:'access_note',section:'Source · Page 1',ready:true,waitingReason:null,
    facts:[fact('access','heading','ACESSO:',[1],.6),fact('access','text','From Cascais, follow the coast road. '+('Keep to the marked path and use the signed entrance. '.repeat(20)),[1],.6),fact('access','kind','access_note',[1],.6)]});
  for(let index=0;index<5;index++)data.subjects.splice(1+index,0,subject(`sector${index}`,`Sector ${index+1}`,index+2,[1],.1+index*.08));
  data.subjects.forEach((row,index)=>row.rowNumber=index+1);
  data.pages.push({...data.pages[0]!,id:id(6),pageNumber:6});
  data.pages[0]!.presentation={version:'review-page-presentation-v1',rotation:90,textHeight:10,regions:[]};
}
if(query.get('fixture')==='legend'){
  // A guidebook: page 1 is a symbol legend that route facts cite as supporting evidence.
  const support=(item:ReviewFact,pages:string[])=>{item.reviewPageIds=pages;
    // A supporting page also locates the passage that supports the fact (the legend line).
    if(pages.length>1)item.sourceLocations=[...item.sourceLocations??[],{pageId:id(1),pageNumber:1,boxes:[{x:.05,y:.2,width:.9,height:.018}],order:[.2,.05]}];
    return item;};
  data.subjects=[{key:'legend',name:'Ethics and style',rowNumber:1,kind:'area',section:'general',parentKey:null,ready:true,waitingReason:null,facts:[support(fact('legend','description','Green line: sport route',[1],.2),[id(1)])]},
    ...['Route 1','Route 2'].map((name,index)=>({key:`route${index}`,name,rowNumber:index+2,kind:'route',section:'sector',parentKey:null,ready:true,waitingReason:null,
      facts:[support(fact(`route${index}`,'grade',index?'6b':'6a',[2],.118+index*.02),[id(2)]),support(fact(`route${index}`,'protection','Sport (green line)',[2],.118+index*.02),[id(2),id(1)])]}))] as typeof data.subjects;
  data.reviewGroups=[{key:id(1),title:'38 · ethics',pageIds:[id(1)],order:1},{key:id(2),title:'601 · sector',pageIds:[id(2)],order:2}];
}
if(query.get('fixture')==='repeat'){
  // The same grade extracted again from a later page: one review item covers both copies.
  const copy=fact('sensual','grade','6a+',[3],.3);copy.key='sensual/grade-copy';data.subjects[0]!.facts.push(copy);
}
if(query.get('fixture')==='many'){
  // An aggregated page like Cabo's "welcome": far more subjects than one batch.
  for(let index=0;index<80;index++)data.subjects.splice(2+index,0,subject(`many${index}`,`Problem ${index+3}`,index+3,[2],.15+index*.008));
  data.subjects.forEach((row,index)=>row.rowNumber=index+1);
}
if(query.get('fixture')==='web'){
  data={...data,displayName:'Cabo source fixture',pages:data.pages.map(page=>page.pageNumber===2?{...page,text:'',sourceUrl:'https://www.cabodaroca.pt/sectores/bikini'}:page)};
  for(const row of data.subjects.filter(subject=>subject.facts.some(item=>item.citation.pageNumber===2))){
    const quote=`${row.rowNumber} | BIKINI | ${row.name} | ${row.facts.find(item=>item.field==='grade')?.value} | Retained HTML source passage`;
    for(const item of row.facts){item.citation={...item.citation,sourceText:quote,imageUrl:null,locator:{kind:'normalized_html_text',sectionHeading:'SECTOR 1: BIKINI',
      blockKey:`route-${row.rowNumber}`,normalizedHtmlDomPath:`main > table > tr:nth-of-type(${row.rowNumber})`}};item.sourceLocations=item.sourceLocations?.map(location=>({...location,boxes:[]}));}
  }
}
if(query.get('fixture')==='topo'){
  const geometry={type:'polyline',points:[{x:.3,y:.8},{x:.35,y:.5},{x:.4,y:.2}]};
  const topo=fact('trikini','topo_line','Printed line 3',[2],.2);
  topo.value={type:'topo_feature',featureId:id(120),kind:'route_line',label:'3',meaning:'Printed line 3',imageSha256:hash,geometry,subjectKeys:['trikini'],featureKeys:[]};
  topo.citation.locator={featureGeometry:geometry,region:{x:.29,y:.19,width:.12,height:.62}};
  topo.sourceLocations=[{pageId:id(2),pageNumber:2,boxes:[{x:.29,y:.19,width:.12,height:.62}],order:[.19,.29]}];
  const uncertain=fact('trikini','height','Conflicting source readings',[2],.3);
  uncertain.value={type:'source_alternatives',value:null,alternatives:[{value:'12 m',evidence:['a']},{value:'15 m',evidence:['b']}],explanation:'Two source editions give different heights.'};
  uncertain.uncertain=true;
  const printed=fact('trikini','access','3 minutes from the parking',[2],.4);
  printed.supportingCitations=[{...printed.citation,locator:{evidenceKind:'visual',featureGeometry:{type:'box',points:[{x:.1,y:.35},{x:.9,y:.5}]},region:{x:.1,y:.35,width:.8,height:.15}}}];
  printed.sourceLocations=[{pageId:id(2),pageNumber:2,boxes:[{x:.1,y:.35,width:.3,height:.03}],order:[.35,.1]}];
  const drawn=fact('trikini','hazard','A paraphrased warning',[2],.6);
  drawn.citation.locator={evidenceKind:'visual',region:{x:.1,y:.6,width:.5,height:.1}};
  drawn.sourceLocations=[{pageId:id(2),pageNumber:2,boxes:[{x:.1,y:.6,width:.5,height:.1}],order:[.6,.1],approximate:true}];
  data.subjects[1]!.facts.push(topo,uncertain,printed,drawn);data.columns!.push({field:'topo_line',letter:'d'},{field:'height',letter:'e'},{field:'access',letter:'f'},{field:'hazard',letter:'g'});
}
(window as unknown as {reviewFixture:FactWorkspace}).reviewFixture=data;
ingestApi.sourceFacts=async()=>structuredClone(data);
ingestApi.factDecisions=async(_source,input)=>{
  (window as unknown as {submitted:unknown}).submitted=input;
  for(const decision of input.decisions){const target=data.subjects.find(row=>row.key===decision.subjectKey)?.facts.find(item=>item.field===decision.field);
    if(target)target.decision=decision.decision;}
  return {decisionIds:[id(99)],feedbackId:id(98),deliveryIds:[]};
};
createRoot(document.getElementById('root')!).render(<ConfigProvider theme={{algorithm:query.get('theme')==='light'?theme.defaultAlgorithm:theme.darkAlgorithm}}><App>
  <Layout className="app-shell review-shell"><Layout.Content className="workspace-content"><FactReviewScreen sourceId={sourceId} access={{view:true,review:true,submit:true,operate:true,configure:true}} onBack={()=>{}}/></Layout.Content></Layout>
</App></ConfigProvider>);
