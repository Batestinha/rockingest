import {z} from 'zod';
import {FactValueSchema} from './processing.js';
import {ReviewedFactRevisionV1Schema} from './rockdb-reviewed/spatial-observations.js';

/*
 * Human review of climb import proposals (user decision 2026-11-19). A person reviews one climb as
 * Rockingest would import it; the Raw Facts behind it are its evidence. The engine owns assembly and
 * decisions (engine/rockingest_engine/climb_proposals.py, climb_proposal_review.py).
 */
const Uuid=z.string().uuid();
const Sha=z.string().regex(/^[a-f0-9]{64}$/u);
const RecordId=z.string().min(1).max(240);

/** What Platform signs when a person approves proposals: their fact decisions plus the reviewed records. */
export const ClimbProposalApprovalEnvelopeV1Schema=z.object({schemaVersion:z.literal(2),
  contract:z.literal('rockingest.climb-proposal-approval.v1'),sourceSystem:z.literal('CLIMBING_INGEST'),
  sourceId:Uuid,sourceDocumentId:Uuid,ingestionRunId:Uuid,sourceSha256:Sha,idempotencyKey:Uuid,submittedByUserId:Uuid,
  facts:z.array(ReviewedFactRevisionV1Schema).max(500),
  proposals:z.array(z.object({proposalId:Uuid,climbId:RecordId,reviewSha256:Sha,
    records:z.array(z.object({id:RecordId,reviewSha256:Sha}).strict()).max(4096)}).strict()).min(1).max(50)}).strict()
  .superRefine((value,ctx)=>{
    if(new Set(value.facts.map(f=>f.revisionId)).size!==value.facts.length)ctx.addIssue({code:'custom',message:'Approve each revision once'});
    if(value.facts.some(f=>f.approval.actorUserId!==value.submittedByUserId))ctx.addIssue({code:'custom',message:'Approval must bind the approving person'});
    if(new Set(value.proposals.map(p=>p.proposalId)).size!==value.proposals.length)ctx.addIssue({code:'custom',message:'Decide each proposal once'});
  });
export type ClimbProposalApprovalEnvelopeV1=z.infer<typeof ClimbProposalApprovalEnvelopeV1Schema>;

export const ClimbProposalDecisionInputSchema=z.object({requestId:Uuid,runId:Uuid,decision:z.enum(['approved','sent_back']),
  proposals:z.array(z.object({proposalId:Uuid,reviewSha256:Sha}).strict()).min(1).max(50),
  feedback:z.object({prompt:z.string().trim().min(1).max(4000)}).strict().optional()}).strict()
  .refine(value=>value.decision!=='sent_back'||Boolean(value.feedback),{message:'Say what needs correcting',path:['feedback']});
export type ClimbProposalDecisionInput=z.infer<typeof ClimbProposalDecisionInputSchema>;

export const ClimbProposalEditInputSchema=z.object({requestId:Uuid,reviewSha256:Sha,
  edits:z.array(z.object({factId:Uuid,value:FactValueSchema,note:z.string().max(2000).optional()}).strict()).min(1).max(50)}).strict();
export type ClimbProposalEditInput=z.infer<typeof ClimbProposalEditInputSchema>;

export const ClimbProposalStateSchema=z.enum(['awaiting_review','approved','sent_back','superseded']);
const ClimbSummarySchema=z.object({id:RecordId,subjectId:z.string(),name:z.string().nullable().optional(),kind:z.string().nullable().optional(),
  grade:z.unknown().optional()}).strict();
const UpdateSchema=z.object({revision:z.number().int(),operation:z.string()}).strict().nullable();

export const ClimbProposalOpenFactSchema=z.object({factId:Uuid,revisionId:Uuid,observationId:Uuid,subjectId:z.string(),
  subjectKind:z.string(),field:z.string(),value:z.unknown(),doubtful:z.boolean(),uncertain:z.boolean(),
  verificationNote:z.string().nullable(),pageId:Uuid.nullable(),recordIds:z.array(RecordId)}).strict();
export type ClimbProposalOpenFact=z.infer<typeof ClimbProposalOpenFactSchema>;

export const ClimbProposalRecordSummarySchema=z.object({id:RecordId,kind:z.string().nullable(),name:z.string().nullable(),
  reference:z.boolean(),reviewSha256:Sha.nullable(),unreviewed:z.boolean()}).strict();

export const ClimbProposalListSchema=z.object({sourceId:Uuid,runId:Uuid,mode:z.enum(['source','doubts']).nullable(),
  sectors:z.array(z.object({id:z.string().nullable(),name:z.string().nullable(),awaiting:z.number().int().nonnegative(),
    approved:z.number().int().nonnegative(),sentBack:z.number().int().nonnegative()}).strict()),
  items:z.array(z.object({id:Uuid,climbId:RecordId,sectorId:z.string().nullable(),sectorName:z.string().nullable(),reviewSha256:Sha,
    state:ClimbProposalStateSchema,updatedAt:z.string(),climb:ClimbSummarySchema,openFacts:z.number().int().nonnegative(),
    unreviewedRecords:z.number().int().nonnegative(),update:UpdateSchema}).strict()),
  total:z.number().int().nonnegative(),offset:z.number().int().nonnegative()}).strict();
export type ClimbProposalList=z.infer<typeof ClimbProposalListSchema>;

/** A record as the proposal would import it: the RockSuite record fields, kept as the engine sends them. */
export const ClimbProposalRecordSchema=z.object({id:RecordId,fields:z.record(z.unknown()),referenceRevision:z.number().int().optional(),
  evidenceIds:z.array(z.string()).optional()}).passthrough();
export type ClimbProposalRecord=z.infer<typeof ClimbProposalRecordSchema>;

export const ClimbProposalEvidenceSchema=z.object({revisionId:Uuid,factId:Uuid,field:z.string(),value:z.unknown(),
  subjectName:z.string(),reviewerEdit:z.boolean(),uncertain:z.boolean(),verificationNote:z.string().nullable(),
  pageId:Uuid,pageNumber:z.number().int(),pageTitle:z.string().nullable(),imageUrl:z.string().nullable(),
  approval:z.enum(['human','automatic','open'])}).strict();
export type ClimbProposalEvidence=z.infer<typeof ClimbProposalEvidenceSchema>;

export const ClimbProposalDetailSchema=z.object({
  proposal:z.object({id:Uuid,sourceId:Uuid,runId:Uuid,climbId:RecordId,sectorId:z.string().nullable(),state:ClimbProposalStateSchema,
    reviewSha256:Sha,updatedAt:z.string(),climb:ClimbSummarySchema,
    sector:z.object({id:z.string().nullable(),name:z.string().nullable()}).strict(),
    records:z.array(ClimbProposalRecordSummarySchema),openFacts:z.array(ClimbProposalOpenFactSchema),
    unreviewedRecordIds:z.array(RecordId),update:UpdateSchema,
    changes:z.array(z.object({recordId:RecordId,field:z.string(),before:z.unknown(),after:z.unknown()}).strict()),
    moreChanges:z.boolean(),omissions:z.array(z.unknown()),
    feedbackIds:z.array(Uuid).optional(),sentBackWith:z.string().optional(),returnedWith:z.array(z.string()).optional()}).strict(),
  records:z.array(ClimbProposalRecordSchema).nullable(),
  evidence:z.array(ClimbProposalEvidenceSchema)}).strict();
export type ClimbProposalDetail=z.infer<typeof ClimbProposalDetailSchema>;

export const ClimbProposalDecisionReceiptSchema=z.object({requestId:Uuid,decisionIds:z.array(Uuid),proposalIds:z.array(Uuid)}).strict();
export const ClimbProposalEditReceiptSchema=z.object({proposalId:Uuid,state:z.enum(['reassembling','unchanged']),
  edited:z.array(z.object({factId:Uuid,replacedFactId:Uuid,field:z.string()}).strict())}).strict();
