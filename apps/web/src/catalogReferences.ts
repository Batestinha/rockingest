import { z } from "zod";
import type { ReviewProposal, SourceDetail } from "./api.js";

// Read projection pinned to RockDB 2d2f9910's catalog.ts/catalog-v3.ts.
// Reference selection consumes Catalog identity/version; it never authors characteristics.
const Stars=z.union([z.literal(1),z.literal(2),z.literal(3)]);
const StarValue=z.object({stars:Stars}).strict();
const TideValue=z.object({maximumUsableHeightMetres:z.number().finite().positive().max(20).optional(),
  referenceStation:z.string().trim().min(1).max(240).optional(),datum:z.literal("CHART_DATUM").optional()
}).strict().refine(value=>(value.maximumUsableHeightMetres!==undefined)===(value.referenceStation!==undefined)&&
  (value.maximumUsableHeightMetres!==undefined)===(value.datum!==undefined));
const Direct={valueSchemaVersion:z.literal(1),resolution:z.literal("DIRECT")};
export const CatalogReferenceCharacteristicSchema=z.discriminatedUnion("key",[
  z.object({key:z.literal("LANDING"),...Direct,value:StarValue}).strict(),
  z.object({key:z.literal("HIGHBALL"),...Direct,value:z.object({heightMetres:z.number().finite().positive().max(100).optional()}).strict()}).strict(),
  z.object({key:z.literal("TIDE_DEPENDENT"),...Direct,value:TideValue}).strict(),
  z.object({key:z.literal("APPROACH_DISTANCE"),valueSchemaVersion:z.literal(1),resolution:z.literal("DERIVED"),
    value:z.object({stars:Stars,distanceMetres:z.number().finite().positive().max(100_000)}).strict()}).strict(),
  z.object({key:z.literal("APPROACH_STEEPNESS"),...Direct,value:StarValue}).strict(),
  z.object({key:z.literal("APPROACH_SAFETY"),...Direct,value:StarValue}).strict()
]);

const Hash=z.string().regex(/^[a-f0-9]{64}$/u);
export const SourceCopyReceiptSchema=z.object({contract:z.literal("topomare.rockdb.source-copy.v1"),
  sourceDocumentId:z.string().uuid(),sha256:Hash,sizeBytes:z.number().int().nonnegative(),objectKey:z.string(),
  verifiedAt:z.string().datetime({offset:true}),receiptSha256:Hash}).strict()
  .refine(receipt=>receipt.objectKey===`source-copies/objects/${receipt.sha256}`);
export function currentSourceCopyReceipt(detail:SourceDetail){
  if(!detail.copyReady)return null;
  const captured=detail.timeline.find(event=>event.kind==="input_captured");
  const hash=captured?.details&&typeof captured.details==="object"&&"sha256" in captured.details
    ?captured.details.sha256:undefined;
  for(const event of detail.timeline){
    if(event.kind!=="source_copied")continue;
    const parsed=SourceCopyReceiptSchema.safeParse(event.details);
    if(parsed.success&&parsed.data.sourceDocumentId===detail.source.documentId&&parsed.data.sha256===hash)return parsed.data;
  }
  return null;
}

export function proposalBelongsToSource(detail:SourceDetail,proposal:ReviewProposal):boolean {
  if(proposal.candidateId!==proposal.candidate.id||proposal.candidate.sourceDocumentId!==detail.source.documentId||
    proposal.candidate.sourceDocument.id!==detail.source.documentId)return false;
  return detail.pages.some(page=>page.id===proposal.candidate.sourcePageId&&
    proposal.candidate.sourcePage?.id===page.id&&proposal.candidate.sourcePage.pageNumber===page.pageNumber&&
    [...page.facts,...page.unresolvedFacts].some(fact=>fact.id===proposal.candidateId&&fact.entityType===proposal.candidate.entityType));
}

export function sourceAllowsCatalogReview(detail:SourceDetail):boolean {
  return !detail.retired&&!detail.purgeReceipt&&!detail.batches?.length&&detail.copyReady&&Boolean(detail.revision)&&
    detail.cycle?.id===detail.currentCycleId&&detail.cycle?.state==="active"&&detail.cycle.runStatus==="completed"&&
    !detail.readiness?.processing&&(detail.source.kind!=="web"||detail.source.documentId===detail.source.currentDocumentId);
}

export type ReferencePurpose="parent"|"target";
/** A human stamp is local to Rockingest; the RockDB copy gates submission. */
export function sourceAllowsProposalStamp(detail:SourceDetail):boolean {
  return !detail.retired&&!detail.purgeReceipt&&Boolean(detail.revision)&&
    detail.cycle?.id===detail.currentCycleId&&detail.cycle?.state==="active"&&detail.cycle.runStatus==="completed"&&
    (detail.source.kind!=="web"||detail.source.documentId===detail.source.currentDocumentId&&detail.source.snapshotStatus==="completed");
}
export function catalogReferenceSearchKind(entityType:string,purpose:ReferencePurpose):"PLACE"|"PROBLEM"|"ROUTE"|"PITCH" {
  if(purpose==="parent")return entityType==="pitch"?"ROUTE":"PLACE";
  if(entityType==="boulder_problem")return "PROBLEM";
  if(entityType==="sport_route"||entityType==="multipitch_route")return "ROUTE";
  return entityType==="pitch"?"PITCH":"PLACE";
}
export function catalogReferenceMatches(entityType:string,purpose:ReferencePurpose,
  result:{entityKind:string;placeKind?:string|undefined;routeType?:string|undefined}):boolean {
  if(result.entityKind!==catalogReferenceSearchKind(entityType,purpose))return false;
  if(purpose==="parent"){
    const kinds:Record<string,string[]>={area:["REGION","AREA"],crag:["AREA"],sector:["CRAG"],wall:["SECTOR"],
      boulder:["AREA","CRAG","SECTOR"],boulder_problem:["BOULDER"],sport_route:["CRAG","SECTOR","WALL"],multipitch_route:["CRAG","SECTOR","WALL"]};
    return entityType==="pitch"?result.routeType==="MULTIPITCH":(kinds[entityType]??[]).includes(result.placeKind??"");
  }
  const places:Record<string,string>={area:"AREA",crag:"CRAG",sector:"SECTOR",wall:"WALL",boulder:"BOULDER"};
  if(places[entityType])return result.placeKind===places[entityType];
  if(entityType==="sport_route"||entityType==="multipitch_route")return result.routeType===(entityType==="sport_route"?"SPORT":"MULTIPITCH");
  return true;
}
