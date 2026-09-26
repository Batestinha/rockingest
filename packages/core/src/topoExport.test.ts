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
