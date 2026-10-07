import { z } from 'zod';

const Hash = z.string().regex(/^[a-f0-9]{64}$/u);
const Id = z.string().uuid();
const JsonObject = z.record(z.unknown());

export const TopoSourceUnitSchema = z.object({
  key:Hash,pageId:Id,pageNumber:z.number().int().positive(),
  kind:z.enum(['route_row','place_heading','text_region','image_region','image_label']),
  rawText:z.string(),locator:JsonObject,
  columns:z.array(z.object({columnIndex:z.number().int().nonnegative(),header:z.string(),rawValue:z.string(),
    domPath:z.string().optional()}).strict()).optional(),
  fieldHints:JsonObject.optional()
}).strict();

const TopoCitationSchema=z.object({sourceUnitKey:Hash,pageId:Id,sourceText:z.string(),locator:JsonObject}).strict();
export const TopoRecordSchema=z.object({
  key:Hash,kind:z.enum(['area','sector','sport_route','boulder_problem','multipitch_route',
    'access_note','safety_note','image_label']),sourceUnitKey:Hash,fields:JsonObject,
  citations:z.record(TopoCitationSchema),extraction:z.enum(['deterministic','codex','human'])
}).strict();

export const TopoVerificationReceiptSchema=z.object({
  schemaVersion:z.literal(1),inventorySha256:Hash,recordsSha256:Hash,checkedAt:z.string().datetime(),
  counts:z.object({units:z.number().int().nonnegative(),routeRows:z.number().int().nonnegative(),
    records:z.number().int().nonnegative(),verifiedRoutes:z.number().int().nonnegative()}).strict(),
  issues:z.array(z.object({code:z.string().min(1),pageId:Id.optional(),sourceUnitKey:Hash.optional(),
    recordKey:Hash.optional(),field:z.string().optional(),message:z.string().min(1)}).strict()),
  ready:z.boolean()
}).strict();

const TopoExportBaseSchema=z.object({
  schemaVersion:z.literal('rockingest.topo-export.v1'),revisionId:Id,
  source:z.object({documentId:Id,sha256:Hash,evidenceSha256:Hash}).strict(),
  run:z.object({id:Id,sha256:Hash}).strict(),
  inventory:z.object({sha256:Hash,units:z.array(TopoSourceUnitSchema)}).strict(),
  records:z.array(TopoRecordSchema),recordsSha256:Hash,
  verification:TopoVerificationReceiptSchema,
  review:z.object({status:z.enum(['pending','approved']),reviewSetSha256:Hash}).strict()
}).strict();
function validateExport(artifact:Omit<z.infer<typeof TopoExportBaseSchema>,'schemaVersion'>,ctx:z.RefinementCtx) {
  const receipt=artifact.verification;
  if(receipt.inventorySha256!==artifact.inventory.sha256||receipt.recordsSha256!==artifact.recordsSha256)
    ctx.addIssue({code:'custom',message:'Verification receipt hashes do not match the exported inventory and records'});
  if(receipt.counts.units!==artifact.inventory.units.length||receipt.counts.records!==artifact.records.length||
    receipt.counts.routeRows!==artifact.inventory.units.filter(unit=>unit.kind==='route_row').length||
    receipt.counts.verifiedRoutes>receipt.counts.routeRows)
    ctx.addIssue({code:'custom',message:'Verification receipt counts do not match the exported data'});
  if(receipt.ready!==(receipt.issues.length===0))
    ctx.addIssue({code:'custom',message:'Verification readiness contradicts its issues'});
}
const TopoExportV1Schema=TopoExportBaseSchema.superRefine(validateExport);

const TopoExportV2BaseSchema=TopoExportBaseSchema.extend({
  schemaVersion:z.literal('rockingest.topo-export.v2'),
  independentReceipt:z.object({schemaVersion:z.literal(1),jobId:Id,sourceEvidenceSha256:Hash,
    sourceSha256:Hash,runSha256:Hash,inventorySha256:Hash,recordsSha256:Hash,censusSha256:Hash,
    confirmedEmptyPageIds:z.array(Id).optional(),
    resolvedIssueHashes:z.array(Hash).optional(),
    issues:z.array(z.object({code:z.string(),pageId:Id.optional(),sourceUnitKey:Hash.optional(),
      recordKey:Hash.optional(),field:z.string().optional(),message:z.string()}).strict())}).strict(),
  imageAssessments:z.array(z.object({pageId:Id,imageSha256:Hash,regionKey:z.string(),
    decision:z.enum(['cited_labels','no_route_labels','unresolved','unlinked_labels']),labels:z.array(z.string()),
    sourcePassId:Id.nullable(),humanCorrectionId:Id.optional(),sourceAssetSha256:Hash.optional()}).strict())
});
function validateIndependent(artifact:z.infer<typeof TopoExportV2BaseSchema>,ctx:z.RefinementCtx){
  validateExport(artifact,ctx);
  if(artifact.independentReceipt.sourceEvidenceSha256!==artifact.source.evidenceSha256||
    artifact.independentReceipt.sourceSha256!==artifact.source.sha256||
    artifact.independentReceipt.runSha256!==artifact.run.sha256||
    artifact.independentReceipt.inventorySha256!==artifact.inventory.sha256||
    artifact.independentReceipt.recordsSha256!==artifact.recordsSha256||
    artifact.independentReceipt.issues.length>0&&artifact.verification.ready)
    ctx.addIssue({code:'custom',message:'Independent receipt does not support export readiness'});
  const regionKeys=new Set<string>();
  for(const assessment of artifact.imageAssessments) {
    const key=`${assessment.pageId}:${assessment.regionKey}`;
    if(regionKeys.has(key)||assessment.decision==='unresolved'&&artifact.verification.ready||
      assessment.decision==='no_route_labels'&&assessment.labels.length>0||
      assessment.decision==='cited_labels'&&assessment.labels.length===0||
      assessment.decision==='unlinked_labels'&&(
        !assessment.labels.length||!assessment.sourceAssetSha256||
        !assessment.humanCorrectionId&&!assessment.sourcePassId||
        assessment.labels.some(label=>!label.trim()))||
      assessment.decision!=='unlinked_labels'&&Boolean(assessment.sourceAssetSha256))
      ctx.addIssue({code:'custom',message:'Image assessments contradict export readiness or repeat a region'});
    regionKeys.add(key);
  }
}
export const TopoExportV2Schema=TopoExportV2BaseSchema.superRefine(validateIndependent);
export const TopoExportV3Schema=TopoExportV2BaseSchema.extend({
  schemaVersion:z.literal('rockingest.topo-export.v3'),
  independentReceipt:TopoExportV2BaseSchema.shape.independentReceipt.extend({
    recipe:z.literal('web-semantic-review-v1'),contextSha256:Hash,
    context:z.array(z.object({key:Hash,sourceUnitKey:Hash,pageId:Id,
      kind:z.enum(['description','history','narrative']),heading:z.string(),text:z.string(),verified:z.boolean()}).strict())
  }).strict()
}).superRefine((artifact,ctx)=>{
  validateIndependent({...artifact,schemaVersion:'rockingest.topo-export.v2'},ctx);
  const units=new Map(artifact.inventory.units.map(unit=>[unit.key,unit])),seen=new Set<string>();
  for(const passage of artifact.independentReceipt.context){
    const unit=units.get(passage.sourceUnitKey);
    if(!unit||unit.kind!=='text_region'||unit.pageId!==passage.pageId||unit.rawText!==passage.text||
      seen.has(passage.sourceUnitKey)||artifact.verification.ready&&!passage.verified)
      ctx.addIssue({code:'custom',message:'Web context must cite a unique retained text region and support export readiness'});
    seen.add(passage.sourceUnitKey);
  }
});

export const TopoExportArtifactSchema=z.union([TopoExportV1Schema,TopoExportV2Schema,TopoExportV3Schema]);

export type TopoExportArtifact=z.infer<typeof TopoExportArtifactSchema>;
