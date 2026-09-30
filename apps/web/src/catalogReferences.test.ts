import { describe, expect, it } from "vitest";
import { CatalogSearchResultSchema, type ReviewProposal, type SourceDetail } from "./api.js";
import { catalogReferenceMatches, currentSourceCopyReceipt, proposalBelongsToSource, sourceAllowsCatalogReview, sourceAllowsProposalStamp } from "./catalogReferences.js";

const id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",other="bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb";
const hash="a".repeat(64),now="2026-09-28T00:00:00Z";
const base={id,name:"Existing fact",ancestors:[],visibility:"MEMBERS",version:7,updatedAt:now,rank:1};
describe("RockDB reference selection",()=>{
  it("decodes current owner place, route and pitch results and keeps exact versions",()=>{
    const place=CatalogSearchResultSchema.parse({...base,entityKind:"PLACE",placeKind:"BOULDER",
      characteristics:[{key:"TIDE_DEPENDENT",valueSchemaVersion:1,resolution:"DIRECT",value:{}}]});
    expect(place.version).toBe(7);expect(catalogReferenceMatches("boulder_problem","parent",place)).toBe(true);
    expect(catalogReferenceMatches("boulder_problem","parent",{...place,placeKind:"CRAG"})).toBe(false);
    const route=CatalogSearchResultSchema.parse({...base,entityKind:"ROUTE",routeType:"MULTIPITCH",lengthMetres:120,characteristics:[]});
    expect(catalogReferenceMatches("pitch","parent",route)).toBe(true);
    expect(catalogReferenceMatches("sport_route","target",route)).toBe(false);
    expect(catalogReferenceMatches("pitch","parent",{...route,routeType:"SPORT"})).toBe(false);
    const pitch=CatalogSearchResultSchema.parse({...base,entityKind:"PITCH",pitchNumber:3,lengthMetres:30});
    expect(catalogReferenceMatches("pitch","target",pitch)).toBe(true);
  });
  it("rejects incompatible identity, kind, version and owner characteristics",()=>{
    for(const malformed of [{...base,entityKind:"PLACE"},{...base,entityKind:"ROUTE"},
      {...base,entityKind:"PROBLEM",version:0},{...base,entityKind:"PROBLEM",submittedByUserId:id},
      {...base,entityKind:"PROBLEM",characteristics:[{key:"LANDING",valueSchemaVersion:1,resolution:"DIRECT",value:{stars:9}}]},
      {...base,entityKind:"PLACE",placeKind:"AREA",characteristics:[{key:"TIDE_DEPENDENT",valueSchemaVersion:1,resolution:"DIRECT",value:{maximumUsableHeightMetres:2}}]}])
      expect(CatalogSearchResultSchema.safeParse(malformed).success).toBe(false);
  });
});

describe("source-bound Catalog review",()=>{
  const page="cccccccc-cccc-4ccc-8ccc-cccccccccccc",cycle="dddddddd-dddd-4ddd-8ddd-dddddddddddd";
  const detail={source:{documentId:id,currentDocumentId:id,kind:"web"},copyReady:true,revision:hash,
    cycle:{id:cycle,state:"active",runStatus:"completed"},currentCycleId:cycle,retired:null,purgeReceipt:null,
    pages:[{id:page,pageNumber:1,facts:[{id:other,entityType:"area"}],unresolvedFacts:[]}]} as unknown as SourceDetail;
  const proposal={candidateId:other,candidate:{id:other,entityType:"area",sourceDocumentId:id,
    sourceDocument:{id},sourcePageId:page,sourcePage:{id:page,pageNumber:1}}} as unknown as ReviewProposal;
  it("excludes older candidates, foreign documents and mismatched page bindings",()=>{
    expect(proposalBelongsToSource(detail,proposal)).toBe(true);
    for(const candidate of [{...proposal.candidate,id:page},{...proposal.candidate,sourceDocumentId:page},
      {...proposal.candidate,sourceDocument:{id:page}},{...proposal.candidate,sourcePage:{id:page,pageNumber:2}},
      {...proposal.candidate,sourcePageId:null},{...proposal.candidate,entityType:"crag"}])
      expect(proposalBelongsToSource(detail,{...proposal,candidate} as ReviewProposal)).toBe(false);
    expect(proposalBelongsToSource({...detail,pages:[]},proposal)).toBe(false);
  });
  it("blocks review mutations on processing, suspended, historical, unverified or purged sources",()=>{
    expect(sourceAllowsCatalogReview(detail)).toBe(true);
    for(const changed of [{...detail,copyReady:false},{...detail,revision:null},{...detail,currentCycleId:other},
      {...detail,cycle:{...detail.cycle!,state:"suspended"}},{...detail,cycle:{...detail.cycle!,runStatus:"processing"}},
      {...detail,readiness:{processing:true}},{...detail,source:{...detail.source,currentDocumentId:other}},
      {...detail,retired:{}},{...detail,purgeReceipt:{}},{...detail,batches:[{}]}])
      expect(sourceAllowsCatalogReview(changed as SourceDetail)).toBe(false);
  });
  it("allows individual stamps while other reviews or the RockDB source copy remain pending",()=>{
    const prepared={...detail,source:{...detail.source,snapshotStatus:"completed"},copyReady:false,
      readiness:{processing:true},batches:[{}]} as unknown as SourceDetail;
    expect(sourceAllowsProposalStamp(prepared)).toBe(true);
    expect(sourceAllowsCatalogReview(prepared)).toBe(false);
    for(const changed of [{...prepared,revision:null},{...prepared,currentCycleId:other},
      {...prepared,cycle:{...prepared.cycle!,state:"suspended"}},
      {...prepared,cycle:{...prepared.cycle!,runStatus:"processing"}},
      {...prepared,source:{...prepared.source,currentDocumentId:other}},
      {...prepared,source:{...prepared.source,snapshotStatus:"partial"}},
      {...prepared,retired:{}},{...prepared,purgeReceipt:{}}])
      expect(sourceAllowsProposalStamp(changed as SourceDetail)).toBe(false);
  });
});
describe("source-copy receipt presentation",()=>{
  const receipt={contract:"topomare.rockdb.source-copy.v1",sourceDocumentId:id,sha256:hash,sizeBytes:807838,
    objectKey:`source-copies/objects/${hash}`,verifiedAt:now,receiptSha256:"b".repeat(64)};
  const detail={source:{documentId:id},copyReady:true,timeline:[
    {kind:"input_captured",details:{sha256:hash}},{kind:"source_copied",details:receipt}]} as unknown as SourceDetail;
  it("shows only the receipt bound to the selected source document and original hash",()=>{
    expect(currentSourceCopyReceipt(detail)).toEqual(receipt);
    for(const changed of [{...detail,copyReady:false},{...detail,source:{...detail.source,documentId:other}},
      {...detail,timeline:[{...detail.timeline[0]!,details:{sha256:"c".repeat(64)}},detail.timeline[1]!]},
      {...detail,timeline:[detail.timeline[0]!,{...detail.timeline[1]!,details:{...receipt,objectKey:"another-source"}}]}])
      expect(currentSourceCopyReceipt(changed)).toBeNull();
  });
});
