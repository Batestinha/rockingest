import assert from 'node:assert/strict';
import test from 'node:test';
import { TopoExportArtifactSchema } from './topoExport.js';

const hash='a'.repeat(64);
const documentId='00000000-0000-4000-8000-000000000001';
const pageId='00000000-0000-4000-8000-000000000002';
const runId='00000000-0000-4000-8000-000000000003';
const revisionId='00000000-0000-4000-8000-000000000004';

const unit={key:hash,pageId,pageNumber:1,kind:'route_row',rawText:'A | 6a',
  locator:{tableKey:'table-1',rowIndex:0},columns:[{columnIndex:0,header:'Route Name',rawValue:'A'},
    {columnIndex:1,header:'Grade',rawValue:'6a'}]};
const record={key:hash,kind:'sport_route',sourceUnitKey:hash,fields:{name:'A',grade:'6a'},
  citations:{name:{sourceUnitKey:hash,pageId,sourceText:'A | 6a',locator:unit.locator},
    grade:{sourceUnitKey:hash,pageId,sourceText:'A | 6a',locator:unit.locator}},extraction:'deterministic'};
const artifact={schemaVersion:'rockingest.topo-export.v1',revisionId,
  source:{documentId,sha256:hash,evidenceSha256:hash},run:{id:runId,sha256:hash},
  inventory:{sha256:hash,units:[unit]},records:[record],recordsSha256:hash,
  verification:{schemaVersion:1,inventorySha256:hash,recordsSha256:hash,checkedAt:'2026-09-26T00:00:00.000Z',
    counts:{units:1,routeRows:1,records:1,verifiedRoutes:1},issues:[],ready:true},
  review:{status:'approved',reviewSetSha256:hash}};

test('topo export contract rejects malformed run hashes and contradictory verification',()=>{
  assert.equal(TopoExportArtifactSchema.safeParse(artifact).success,true);
  assert.equal(TopoExportArtifactSchema.safeParse({...artifact,run:{id:runId,sha256:'missing'}}).success,false);
  assert.equal(TopoExportArtifactSchema.safeParse({...artifact,verification:{...artifact.verification,
    counts:{...artifact.verification.counts,routeRows:2}}}).success,false);
  assert.equal(TopoExportArtifactSchema.safeParse({...artifact,verification:{...artifact.verification,
    issues:[{code:'missing_row',message:'A source row is missing'}]}}).success,false);
  assert.equal(TopoExportArtifactSchema.safeParse({...artifact,records:[{...record,kind:'invented_route'}]}).success,false);
});

test('v2 keeps the source-only receipt and image assessment bound to the exported source',()=>{
  const v2={...artifact,schemaVersion:'rockingest.topo-export.v2',independentReceipt:{schemaVersion:1,
    jobId:'00000000-0000-4000-8000-000000000005',sourceEvidenceSha256:hash,
    sourceSha256:hash,runSha256:hash,inventorySha256:hash,recordsSha256:hash,censusSha256:hash,
    issues:[]},imageAssessments:[{pageId,imageSha256:hash,regionKey:'page',
      decision:'no_route_labels',labels:[],sourcePassId:'00000000-0000-4000-8000-000000000006'}]};
  assert.equal(TopoExportArtifactSchema.safeParse(v2).success,true);
  assert.equal(TopoExportArtifactSchema.safeParse({...v2,independentReceipt:{...v2.independentReceipt,
    sourceSha256:'b'.repeat(64)}}).success,false);
  assert.equal(TopoExportArtifactSchema.safeParse({...v2,independentReceipt:{...v2.independentReceipt,
    issues:[{code:'missing_row',message:'Printed row absent'}]}}).success,false);
  assert.equal(TopoExportArtifactSchema.safeParse({...v2,imageAssessments:[{
    ...v2.imageAssessments[0],decision:'unresolved'}]}).success,false);
  assert.equal(TopoExportArtifactSchema.safeParse({...v2,imageAssessments:[{
    ...v2.imageAssessments[0],humanCorrectionId:'00000000-0000-4000-8000-000000000007'}]}).success,true);
  assert.equal(TopoExportArtifactSchema.safeParse({...v2,imageAssessments:[{
    ...v2.imageAssessments[0],sourcePassId:null,
    humanCorrectionId:'00000000-0000-4000-8000-000000000007'}]}).success,true);
  const unlinked={...v2.imageAssessments[0],decision:'unlinked_labels',labels:['3','7C','7C'],
    sourceAssetSha256:hash,humanCorrectionId:'00000000-0000-4000-8000-000000000007'};
  assert.equal(TopoExportArtifactSchema.safeParse({...v2,imageAssessments:[unlinked]}).success,true);
  assert.equal(TopoExportArtifactSchema.safeParse({...v2,imageAssessments:[
    {...unlinked,humanCorrectionId:undefined}]}).success,true);
  assert.equal(TopoExportArtifactSchema.safeParse({...v2,imageAssessments:[
    {...unlinked,humanCorrectionId:undefined,sourcePassId:null}]}).success,false);
  assert.equal(TopoExportArtifactSchema.safeParse({...v2,imageAssessments:[
    {...unlinked,sourceAssetSha256:undefined}]}).success,false);
  assert.equal(TopoExportArtifactSchema.safeParse({...v2,imageAssessments:[
    {...unlinked,labels:[]}]}).success,false);
});

test('v3 context retains exact source text and cannot claim unverified or foreign passages',()=>{
  const prose={key:'b'.repeat(64),pageId,pageNumber:1,kind:'text_region',rawText:'An account of the early climbers.',locator:{sectionKey:'history'}};
  const passage={key:'c'.repeat(64),sourceUnitKey:prose.key,pageId,kind:'history',heading:'History',text:prose.rawText,verified:true};
  const v3={...artifact,schemaVersion:'rockingest.topo-export.v3',inventory:{...artifact.inventory,units:[unit,prose]},
    verification:{...artifact.verification,counts:{...artifact.verification.counts,units:2}},independentReceipt:{schemaVersion:1,
      jobId:'00000000-0000-4000-8000-000000000005',sourceEvidenceSha256:hash,sourceSha256:hash,runSha256:hash,inventorySha256:hash,
      recordsSha256:hash,censusSha256:hash,issues:[],recipe:'web-semantic-review-v1',contextSha256:hash,context:[passage]},imageAssessments:[]};
  assert.equal(TopoExportArtifactSchema.safeParse(v3).success,true);
  for(const changed of [{text:'An invented warning.'},{pageId:documentId},{sourceUnitKey:hash},{verified:false}])
    assert.equal(TopoExportArtifactSchema.safeParse({...v3,independentReceipt:{...v3.independentReceipt,context:[{...passage,...changed}]}}).success,false);
  assert.equal(TopoExportArtifactSchema.safeParse({...v3,independentReceipt:{...v3.independentReceipt,context:[passage,passage]}}).success,false);
});
