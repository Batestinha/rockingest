import {z} from 'zod';
import {UuidSchema, Sha256Schema, GeoJsonPointSchema, IsoDateTimeSchema} from './common.js';
import {ApprovedFactValueSchema, ApprovedFactCitationSchema, RockingestApprovalSealSchema} from './approved-facts.js';

const Key=z.string().min(1).max(240);
const Text=z.string().min(1).max(2000);
const Position=z.tuple([z.number().finite().min(-180).max(180),z.number().finite().min(-90).max(90)]);
const Ring=z.array(Position).min(4).max(8192).refine(points=>points[0]![0]===points.at(-1)![0]&&points[0]![1]===points.at(-1)![1], 'Polygon rings must close');
export const SpatialPolygonV1Schema=z.object({type:z.literal('Polygon'),coordinates:z.array(Ring).min(1).max(32)}).strict();
export const SpatialGeometryV1Schema=z.union([GeoJsonPointSchema,
  z.object({type:z.literal('LineString'),coordinates:z.array(Position).min(2).max(8192)}).strict(),SpatialPolygonV1Schema]);
export const SpatialSubjectKindSchema=z.enum(['region','area','crag','sector','wall','boulder','low_cliff','cliff','place','problem','route','pitch','parking']);
export const SpatialLocationRoleSchema=z.enum(['subject_position','area_reference','entrance','parking','trailhead','approach','boundary','unknown']);
export const SourceSpatialObservationV1Schema=z.object({
  schemaVersion:z.literal(1),contract:z.literal('source.spatial-observation.v1'),
  subject:z.object({sourceSubjectId:Key,kind:SpatialSubjectKindSchema,parentSourceSubjectId:Key.nullable()}).strict(),
  role:SpatialLocationRoleSchema,
  raw:z.object({basis:z.enum(['printed_coordinates','map_link','source_geometry','relative_description']),
    coordinateText:z.string().max(16000).nullable(),geometryText:z.string().max(16000).nullable(),
    precisionText:z.string().max(2000).nullable(),uncertaintyText:z.string().max(2000).nullable(),
    extentText:z.string().max(16000).nullable(),relativeLocation:z.string().max(16000).nullable(),
    crs:Key.nullable(),datum:Key.nullable(),
    axisOrder:z.enum(['longitude_latitude','latitude_longitude','easting_northing','northing_easting']).nullable()}).strict(),
  normalized:z.object({crs:z.literal('EPSG:4326'),geometry:SpatialGeometryV1Schema}).strict().nullable(),
  sourcePrecision:z.object({value:z.number().finite().nonnegative(),unit:z.enum(['metre','degree','decimal_places']),description:Text.nullable()}).strict().nullable(),
  positionalUncertainty:z.object({horizontalMetres:z.number().finite().nonnegative(),confidenceLevel:z.number().positive().max(1).nullable(),method:Text}).strict().nullable(),
  extent:SpatialPolygonV1Schema.nullable(),
  normalization:z.object({recipeVersion:Key,software:Key,softwareVersion:Key,operation:Text,
    grids:z.array(Key).max(32),warnings:z.array(Text).max(32)}).strict().nullable(),
  unknownReasons:z.object({crs:Text.nullable(),datum:Text.nullable(),axisOrder:Text.nullable(),
    sourcePrecision:Text.nullable(),positionalUncertainty:Text.nullable(),normalization:Text.nullable(),extent:Text.nullable()}).strict(),
}).strict().superRefine((value,ctx)=>{
  for(const key of ['crs','datum','axisOrder'] as const) if(value.raw[key]===null&&!value.unknownReasons[key])
    ctx.addIssue({code:'custom',path:['unknownReasons',key],message:'Unknown source reference information needs a reason'});
  for(const key of ['sourcePrecision','positionalUncertainty','extent'] as const) if(value[key]===null&&!value.unknownReasons[key])
    ctx.addIssue({code:'custom',path:['unknownReasons',key],message:'Unknown measurement or extent needs a reason'});
  if(value.normalized===null){
    if(!value.unknownReasons.normalization||value.normalization!==null||value.extent!==null)
      ctx.addIssue({code:'custom',message:'Unnormalized observations need a reason and cannot assert a geographic extent or transformation'});
  }else if(!value.normalization||!value.raw.crs||!value.raw.axisOrder){
    ctx.addIssue({code:'custom',message:'Normalized geography requires a known source CRS, axis order and derivation'});
  }
});
export type SourceSpatialObservationV1=z.infer<typeof SourceSpatialObservationV1Schema>;

export const SourceSubjectRelationV1Schema=z.object({schemaVersion:z.literal(1),contract:z.literal('source.subject-relation.v1'),
  relation:z.enum(['parent','climb_reference']),targetSourceSubjectId:Key}).strict();
export const ClimbingDisciplineFactV1Schema=z.object({disciplines:z.array(z.enum(['bouldering','sport','trad','multipitch','ice','mixed'])).min(1).max(6)}).strict();

export const FactProducerSchema=z.enum(['CLIMBING_INGEST','ROCKDEV']);
export const FactReferenceV1Schema=z.object({sourceSystem:FactProducerSchema,sourceId:UuidSchema,
  observationId:Key,revisionId:UuidSchema}).strict();
export const ReviewedFactRevisionV1Schema=z.object({
  sourceSubjectId:Key,subjectKind:Key,observationId:Key,revisionId:UuidSchema,
  revision:z.number().int().positive().safe(),previousRevisionId:UuidSchema.nullable(),
  sourceVersionId:UuidSchema,operation:z.enum(['upsert','retract']),field:Key,
  value:ApprovedFactValueSchema,retractionReason:Text.nullable(),
  visibility:z.enum(['PUBLIC','MEMBERS','PRIVATE']),uncertain:z.boolean(),verificationNote:Text.nullable(),
  derivation:z.object({origin:z.enum(['SOURCE','FIELD','SCANNER','CATALOG']),recipe:Key,
    inputs:z.array(FactReferenceV1Schema).max(100),scannerDerived:z.boolean()}).strict(),
  factSha256:Sha256Schema,citation:ApprovedFactCitationSchema,
  approval:z.object({id:UuidSchema,actorUserId:UuidSchema,documentId:UuidSchema,
    factSha256:Sha256Schema,evidenceSha256:Sha256Schema,kind:z.enum(['fact_decision','topo_export','field_review','system_derivation'])}).strict(),
}).strict().superRefine((fact,ctx)=>{
  if((fact.revision===1)!==(fact.previousRevisionId===null)||fact.previousRevisionId===fact.revisionId)
    ctx.addIssue({code:'custom',message:'Revisions must identify their immediate predecessor; initial revisions have none'});
  if(fact.operation==='retract'?(fact.value!==null||!fact.retractionReason):fact.retractionReason!==null)
    ctx.addIssue({code:'custom',message:'Retractions carry a reason and null value; upserts carry no retraction reason'});
  if(fact.approval.factSha256!==fact.factSha256||fact.approval.evidenceSha256!==fact.citation.evidenceSha256)
    ctx.addIssue({code:'custom',message:'Approval must bind the exact fact and cited evidence'});
  if(fact.derivation.origin==='SCANNER'&&!fact.derivation.scannerDerived)
    ctx.addIssue({code:'custom',message:'Scanner-derived facts must retain their lineage'});
  if(fact.operation==='upsert'&&fact.field==='spatial_observation'){
    const spatial=SourceSpatialObservationV1Schema.safeParse(fact.value);
    if(!spatial.success)for(const issue of spatial.error.issues)ctx.addIssue({...issue,path:['value',...issue.path]});
    else if(spatial.data.subject.sourceSubjectId!==fact.sourceSubjectId||spatial.data.subject.kind!==fact.subjectKind)
      ctx.addIssue({code:'custom',message:'Spatial observation must belong to the reviewed subject'});
  }
  for(const [field,schema] of [['subject_relation',SourceSubjectRelationV1Schema],['climbing_discipline',ClimbingDisciplineFactV1Schema]] as const){
    if(fact.operation==='upsert'&&fact.field===field){const parsed=schema.safeParse(fact.value);
      if(!parsed.success)for(const issue of parsed.error.issues)ctx.addIssue({...issue,path:['value',...issue.path]});}
  }
});
export type ReviewedFactRevisionV1=z.infer<typeof ReviewedFactRevisionV1Schema>;
export function reviewedFactHashInput(fact:ReviewedFactRevisionV1):Omit<ReviewedFactRevisionV1,'factSha256'|'approval'>{
  const {factSha256:_hash,approval:_approval,...unsigned}=fact;return unsigned;
}
const EnvelopeFields={sourceId:UuidSchema,sourceDocumentId:UuidSchema,ingestionRunId:UuidSchema,sourceSha256:Sha256Schema,
  idempotencyKey:UuidSchema,submittedByUserId:UuidSchema,facts:z.array(ReviewedFactRevisionV1Schema).min(1).max(500)};
function uniqueFacts(value:{facts:ReviewedFactRevisionV1[];submittedByUserId:string},ctx:z.RefinementCtx){
  if(new Set(value.facts.map(f=>f.revisionId)).size!==value.facts.length)
    ctx.addIssue({code:'custom',message:'Deliver each revision once'});
  if(value.facts.some(f=>f.approval.actorUserId!==value.submittedByUserId))
    ctx.addIssue({code:'custom',message:'Delivery must bind the approving actor'});
}
export const ApprovedFactsEnvelopeV2Schema=z.object({schemaVersion:z.literal(2),contract:z.literal('rockingest.approved-facts.v2'),
  sourceSystem:z.literal('CLIMBING_INGEST'),...EnvelopeFields}).strict().superRefine(uniqueFacts);
export const ApprovedFactsDeliveryV2Schema=z.object({schemaVersion:z.literal(2),contract:z.literal('catalog.approved-delivery.v2'),
  authorizationId:UuidSchema,payload:ApprovedFactsEnvelopeV2Schema}).strict();
export const RockdevReviewedFactsV1Schema=z.object({schemaVersion:z.literal(1),contract:z.literal('rockdev.reviewed-facts.v1'),
  sourceSystem:z.literal('ROCKDEV'),...EnvelopeFields}).strict().superRefine(uniqueFacts);
export const ReviewedFactsDeliveryV1Schema=z.object({schemaVersion:z.literal(1),contract:z.literal('catalog.reviewed-delivery.v1'),
  authorizationId:UuidSchema,payload:RockdevReviewedFactsV1Schema}).strict();
export type ApprovedFactsEnvelopeV2=z.infer<typeof ApprovedFactsEnvelopeV2Schema>;
export type RockdevReviewedFactsV1=z.infer<typeof RockdevReviewedFactsV1Schema>;
export type ReviewedFactsEnvelope=ApprovedFactsEnvelopeV2|RockdevReviewedFactsV1;
export const RockingestApprovalSealV2Schema=RockingestApprovalSealSchema.extend({schemaVersion:z.literal(2),contract:z.literal('rockingest.approval-seal.v2')});
export const ApprovedDeliveryReceiptV2Schema=z.object({schemaVersion:z.literal(2),contract:z.literal('catalog.approved-delivery.receipt.v2'),
  id:UuidSchema,payloadSha256:Sha256Schema,idempotencyKey:UuidSchema,receivedAt:IsoDateTimeSchema,
  revisionIds:z.array(UuidSchema).min(1).max(500),through:z.number().int().nonnegative().safe()}).strict();
export const SpatialFactFeedQueryV1Schema=z.object({
  after:z.coerce.number().int().nonnegative().safe().default(0),
  through:z.coerce.number().int().nonnegative().safe().optional(),
  limit:z.coerce.number().int().min(1).max(500).default(100),
  bbox:z.string().max(160).optional(),sourceSystem:FactProducerSchema.optional(),
}).strict().superRefine((q,ctx)=>{
  if(q.through!==undefined&&q.after>q.through)ctx.addIssue({code:'custom',message:'Cursor exceeds snapshot watermark'});
  if(q.bbox){const n=q.bbox.split(',').map(Number);if(n.length!==4||!n.every(Number.isFinite)||n[0]!< -180||n[2]!>180||n[1]!< -90||n[3]!>90||n[0]!>=n[2]!||n[1]!>=n[3]!)ctx.addIssue({code:'custom',message:'bbox must be west,south,east,north in longitude/latitude'});}
});
export const SpatialFactFeedItemV1Schema=z.object({sequence:z.number().int().positive().safe(),
  sourceSystem:FactProducerSchema,sourceId:UuidSchema,receivedAt:IsoDateTimeSchema,
  observationId:Key,revisionId:UuidSchema,unavailable:z.boolean(),fact:ReviewedFactRevisionV1Schema.nullable()}).strict()
  .refine(item=>item.unavailable===(item.fact===null),'Visibility withdrawal must not expose the fact');
export const SpatialFactFeedV1Schema=z.object({schemaVersion:z.literal(1),contract:z.literal('catalog.spatial-facts.v1'),
  through:z.number().int().nonnegative().safe(),nextAfter:z.number().int().nonnegative().safe(),hasMore:z.boolean(),
  items:z.array(SpatialFactFeedItemV1Schema).max(500)}).strict();
