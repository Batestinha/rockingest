import {z} from 'zod';

export const ApprovedFactValueSchema=z.unknown().superRefine((value,ctx)=>{
  let count=0;
  const valid=(item:unknown,depth:number):boolean=>{
    if(depth>20||++count>10000)return false;
    if(item===null||typeof item==='boolean')return true;
    if(typeof item==='string')return item.length<=100000;
    if(typeof item==='number')return Number.isFinite(item)&&Math.abs(item)<=Number.MAX_SAFE_INTEGER;
    if(Array.isArray(item))return item.length<=1000&&item.every(child=>valid(child,depth+1));
    if(typeof item==='object')return Object.keys(item).length<=500&&Object.entries(item).every(([key,child])=>key.length<=240&&valid(child,depth+1));
    return false;
  };
  if(!valid(value,0))ctx.addIssue({code:'custom',message:'Fact value must be bounded JSON.'});
});

const Hash=z.string().regex(/^[a-f0-9]{64}$/u),Id=z.string().uuid();
export const ApprovedFactCitationSchema=z.object({sourceDocumentId:Id,pageId:Id,pageNumber:z.number().int(),sourceText:z.string().max(16000),imageUrl:z.string().nullable(),
  locator:z.record(z.unknown()),evidenceSha256:Hash}).strict();
export const ApprovedFactsEnvelopeSchema=z.object({schemaVersion:z.literal(1),contract:z.literal('rockingest.approved-facts.v1'),
  sourceSystem:z.literal('CLIMBING_INGEST'),sourceId:Id,sourceDocumentId:Id,ingestionRunId:Id,sourceSha256:Hash,
  idempotencyKey:Id,submittedByUserId:Id,facts:z.array(z.object({subjectKey:z.string(),subjectKind:z.string(),field:z.string(),value:ApprovedFactValueSchema,removed:z.boolean(),
    uncertain:z.boolean(),verificationNote:z.string().nullable(),
    factSha256:Hash,citation:ApprovedFactCitationSchema,approval:z.object({id:Id,actorUserId:Id,documentId:Id,
      factSha256:Hash,evidenceSha256:Hash,kind:z.enum(['fact_decision','topo_export'])}).strict()}).strict()).min(1).max(500)}).strict();
export const ApprovedFactsDeliverySchema=z.object({schemaVersion:z.literal(1),contract:z.literal('catalog.approved-delivery.v1'),
  authorizationId:Id,payload:ApprovedFactsEnvelopeSchema}).strict();
export const ApprovedDeliveryAuthorizationSchema=z.object({schemaVersion:z.literal(1),contract:z.literal('platform.approved-delivery.v1'),
  id:Id,payloadSha256:Hash,idempotencyKey:Id,approvingUserId:Id,destination:z.literal('rockdb'),applicationKey:z.literal('climbing-ingest')}).strict();
export type ApprovedFactsEnvelope=z.infer<typeof ApprovedFactsEnvelopeSchema>;
export const RockingestApprovalSealSchema=z.object({schemaVersion:z.literal(1),contract:z.literal('rockingest.approval-seal.v1'),
  idempotencyKey:Id,payloadSha256:Hash,authorizationId:Id,sourceDocumentId:Id,sourceSha256:Hash,approvingUserId:Id,
  factCount:z.number().int().positive().max(500),sources:z.array(z.object({sourceDocumentId:Id,sha256:Hash}).strict()).min(1).max(1001),
  generatedAt:z.string().datetime({offset:true}),expiresAt:z.string().datetime({offset:true}),evidenceSha256:Hash}).strict();
export type RockingestApprovalSeal=z.infer<typeof RockingestApprovalSealSchema>;

export const ApprovedSourceFactDispositionSchema=z.object({requestId:Id,factSha256s:z.array(Hash).min(1).max(500),
  disposition:z.enum(['LINKED','DECLINED']),proposalId:Id.optional(),note:z.string().trim().max(2000).default('')}).strict()
  .superRefine((value,ctx)=>{if((value.disposition==='LINKED')!==Boolean(value.proposalId))
    ctx.addIssue({code:'custom',message:'Linking facts requires a publication proposal.'});
    if(new Set(value.factSha256s).size!==value.factSha256s.length)ctx.addIssue({code:'custom',message:'Select each fact once.'});});
export const ApprovedSourceDeliverySummarySchema=z.object({id:Id,sourceDocumentId:Id,receivedAt:z.string().datetime({offset:true}),
  factCount:z.number().int().nonnegative(),pendingCount:z.number().int().nonnegative(),approvingUserId:Id,payloadSha256:Hash}).strict();
export const ApprovedSourceDeliveryPageSchema=z.object({items:z.array(ApprovedSourceDeliverySummarySchema),total:z.number().int().nonnegative(),
  limit:z.number().int(),offset:z.number().int()}).strict();
export const ApprovedSourceDeliveryDetailSchema=z.object({id:Id,payload:ApprovedFactsEnvelopeSchema,receivedAt:z.string().datetime({offset:true}),
  dispositions:z.array(z.object({factSha256:Hash,disposition:z.enum(['LINKED','DECLINED']),proposalId:Id.nullable(),
    curatorUserId:Id,note:z.string(),createdAt:z.string().datetime({offset:true})}).strict())}).strict();
export type ApprovedSourceFactDisposition=z.infer<typeof ApprovedSourceFactDispositionSchema>;
