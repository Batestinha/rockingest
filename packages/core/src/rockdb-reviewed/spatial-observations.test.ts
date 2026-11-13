import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import {SourceSpatialObservationV1Schema,SpatialSubjectKindSchema,ReviewedFactRevisionV1Schema} from './spatial-observations.js';

test('the review facade accepts every spatial subject kind emitted by the engine contract',()=>{
  const contract=JSON.parse(readFileSync(new URL('../../../../engine/rockingest_engine/contracts/source.spatial-observation.v1.schema.json',import.meta.url),'utf8'));
  assert.deepEqual(SpatialSubjectKindSchema.options,contract.properties.subject.properties.kind.enum);
});

const id='11111111-1111-4111-8111-111111111111',hash='a'.repeat(64);
const observation=(kind:string)=>({
  schemaVersion:1,contract:'source.spatial-observation.v1',
  subject:{sourceSubjectId:id,kind,parentSourceSubjectId:null},role:'subject_position',
  raw:{basis:'printed_coordinates',coordinateText:'38.78, -9.49',geometryText:null,precisionText:null,
    uncertaintyText:null,extentText:null,relativeLocation:null,crs:'EPSG:4326',datum:'WGS84',axisOrder:'latitude_longitude'},
  normalized:{crs:'EPSG:4326',geometry:{type:'Point',coordinates:[-9.49,38.78]}},
  sourcePrecision:null,positionalUncertainty:null,extent:null,
  normalization:{recipeVersion:'printed-coordinates-v1',software:'rockingest',softwareVersion:'1',operation:'Axis order conversion',grids:[],warnings:[]},
  unknownReasons:{crs:null,datum:null,axisOrder:null,sourcePrecision:'Not stated',positionalUncertainty:'Not stated',normalization:null,extent:'Not stated'},
});
const fact=(kind:string)=>({
  sourceSubjectId:id,subjectKind:kind,observationId:id,revisionId:id,revision:1,previousRevisionId:null,
  sourceVersionId:id,operation:'upsert',field:'spatial_observation',value:observation(kind),retractionReason:null,
  visibility:'MEMBERS',uncertain:false,verificationNote:null,
  derivation:{origin:'SOURCE',recipe:'printed-coordinates-v1',inputs:[],scannerDerived:false},factSha256:hash,
  citation:{sourceDocumentId:id,pageId:id,pageNumber:1,sourceText:'38.78, -9.49',imageUrl:null,locator:{},evidenceSha256:hash},
  approval:{id,actorUserId:id,documentId:id,factSha256:hash,evidenceSha256:hash,kind:'fact_decision'},
});

for(const kind of ['cliff','low_cliff','parking'])test(`reviewed ${kind} coordinates preserve their subject binding`,()=>{
  assert.equal(SourceSpatialObservationV1Schema.parse(observation(kind)).subject.kind,kind);
  assert.equal(ReviewedFactRevisionV1Schema.parse(fact(kind)).subjectKind,kind);
  assert.equal(ReviewedFactRevisionV1Schema.safeParse({...fact(kind),subjectKind:'boulder'}).success,false);
});

test('unrecognized spatial subject kinds remain invalid',()=>{
  assert.equal(SourceSpatialObservationV1Schema.safeParse(observation('invented_kind')).success,false);
});
