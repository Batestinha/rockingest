import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import test from "node:test";
import { defaultSourceGroups, sealSourceGroup, sourceGroupBlockers, type SourceFact } from "./sourceGroupPublication.js";

const areaId=randomUUID(),cragId=randomUUID(),routeId=randomUUID();
const field=(value:string)=>({value,citation:{sourcePageId:randomUUID()}});
const facts:SourceFact[]=[
  {id:areaId,entityType:"area",payload:{entityType:"area",name:field("Bay")},citations:["page 1"]},
  {id:cragId,entityType:"crag",payload:{entityType:"crag",name:field("Cliff"),areaName:field("Bay")},citations:["page 2"]},
  {id:routeId,entityType:"sport_route",payload:{entityType:"sport_route",name:field("Ridge"),grade:field("6a")},citations:["page 3"]}
];

test("cross-page parent chain seals as one Catalog proposal with source-copy provenance",()=>{
  const groups=defaultSourceGroups(facts);
  assert.equal(groups.length,1);
  assert.deepEqual(sourceGroupBlockers(facts,groups),[]);
  const sourceDocumentId=randomUUID(),cycleId=randomUUID(),actorUserId=randomUUID();
  const envelope=sealSourceGroup({cycleId,group:groups[0]!,facts,sourceDocumentId,
    sourceSha256:"a".repeat(64),evidenceRevision:"b".repeat(64),actorUserId});
  assert.equal(envelope.changes.length,3);
  assert.deepEqual(envelope.changes[1],{localRef:`fact:${cragId}`,visibility:"MEMBERS",entityKind:"PLACE",
    placeKind:"CRAG",name:"Cliff",aliases:[],parent:{kind:"SOURCE",localRef:`fact:${areaId}`}});
  assert.equal(envelope.changes[2]?.entityKind,"ROUTE");
  if(envelope.changes[2]?.entityKind==="ROUTE")assert.deepEqual(envelope.changes[2].place,
    {kind:"SOURCE",localRef:`fact:${cragId}`});
  assert.equal(envelope.submittedByUserId,actorUserId);
  assert.equal(envelope.provenance[0]?.reference,"sha256:"+"a".repeat(64));
  assert.equal(JSON.parse(envelope.provenance[0]!.citation!).sourceDocumentId,sourceDocumentId);
});

test("split parent, duplicate fact and unsupported fact cannot seal",()=>{
  const groups=defaultSourceGroups(facts);
  assert.ok(sourceGroupBlockers(facts,[{id:randomUUID(),memberIds:[areaId,cragId],parents:[]},
    {id:randomUUID(),memberIds:[routeId],parents:[]}]).includes("split_parent_reference"));
  assert.ok(sourceGroupBlockers(facts,[{...groups[0]!,memberIds:[areaId,cragId,routeId,routeId]}]).includes("duplicate_fact"));
  const unsupported:SourceFact={id:randomUUID(),entityType:"topo_image",payload:{name:field("Topo")},citations:[]};
  assert.match(sourceGroupBlockers([unsupported],[{id:unsupported.id,memberIds:[unsupported.id],parents:[]}]).join(" "),
    /no commissioned Catalog group contract/u);
  const duplicate={...facts[0]!,id:randomUUID()};
  assert.ok(sourceGroupBlockers([facts[0]!,duplicate],[{id:randomUUID(),memberIds:[areaId,duplicate.id],parents:[]}])
    .includes("duplicate_logical_fact"));
  assert.ok(sourceGroupBlockers([facts[0]!,duplicate],[
    {id:randomUUID(),memberIds:[areaId],parents:[]},
    {id:randomUUID(),memberIds:[duplicate.id],parents:[]}
  ]).includes("duplicate_logical_fact"));
});

test("an external parent requires its exact Catalog version",()=>{
  const route={...facts[2]!,id:randomUUID()};
  const group={id:route.id,memberIds:[route.id],parents:[{factId:route.id,catalogEntityId:randomUUID(),catalogVersion:7}]};
  assert.deepEqual(sourceGroupBlockers([route],[group]),[]);
  const envelope=sealSourceGroup({cycleId:randomUUID(),group,facts:[route],sourceDocumentId:randomUUID(),
    sourceSha256:"c".repeat(64),evidenceRevision:"d".repeat(64),actorUserId:randomUUID()});
  if(envelope.changes[0]?.entityKind==="ROUTE")assert.deepEqual(envelope.changes[0].place,
    {kind:"CATALOG",catalogEntityId:group.parents[0]!.catalogEntityId,catalogVersion:7});
  assert.match(sourceGroupBlockers([route],[{...group,parents:[]}]).join(" "),/needs a reviewed/u);
});

test("unnamed source climbs retain an empty name in their sealed proposals",()=>{
  for(const entityType of ["sport_route","boulder_problem"] as const){
    const fact:SourceFact={id:randomUUID(),entityType,payload:{entityType,name:field(""),grade:field("6a")},citations:["page 4"]};
    const group={id:fact.id,memberIds:[fact.id],parents:[{factId:fact.id,catalogEntityId:randomUUID(),catalogVersion:2}]};
    assert.deepEqual(sourceGroupBlockers([fact],[group]),[]);
    const envelope=sealSourceGroup({cycleId:randomUUID(),group,facts:[fact],sourceDocumentId:randomUUID(),
      sourceSha256:"a".repeat(64),evidenceRevision:"b".repeat(64),actorUserId:randomUUID()});
    const change=envelope.changes[0];
    assert.ok(change?.entityKind==="ROUTE"||change?.entityKind==="PROBLEM");
    assert.equal(change.name,"");
  }
  const unnamedPlace:SourceFact={id:randomUUID(),entityType:"area",payload:{entityType:"area",name:field("")},citations:[]};
  assert.match(sourceGroupBlockers([unnamedPlace],[{id:unnamedPlace.id,memberIds:[unnamedPlace.id],parents:[]}]).join(" "),
    /missing a name/u);
  const first:SourceFact={id:randomUUID(),entityType:"sport_route",payload:{entityType:"sport_route",grade:field("6a")},
    citations:["page 4 row 1"]};
  const second:SourceFact={...first,id:randomUUID(),citations:["page 4 row 2"]};
  const parent={catalogEntityId:randomUUID(),catalogVersion:2};
  const repeatedGroup={id:randomUUID(),memberIds:[first.id,second.id],parents:[
    {factId:first.id,...parent},{factId:second.id,...parent}]};
  assert.deepEqual(sourceGroupBlockers([first,second],[repeatedGroup]),[]);
  assert.ok(sourceGroupBlockers([first,{...second,citations:first.citations}],[repeatedGroup])
    .includes("duplicate_logical_fact"));
});

test("a later cycle can propose an exact versioned Catalog update without duplicating its target",()=>{
  const area=facts[0]!,targetId=randomUUID();
  const group={id:area.id,memberIds:[area.id],parents:[],targets:[{factId:area.id,catalogEntityId:targetId,baseCatalogVersion:4}]};
  const envelope=sealSourceGroup({cycleId:randomUUID(),group,facts:[area],sourceDocumentId:randomUUID(),
    sourceSha256:"e".repeat(64),evidenceRevision:"f".repeat(64),actorUserId:randomUUID()});
  assert.equal(envelope.changes[0]?.targetCatalogEntityId,targetId);
  assert.equal(envelope.changes[0]?.baseCatalogVersion,4);
  assert.ok(sourceGroupBlockers([area],[{...group,targets:[...group.targets,...group.targets]}])
    .includes("invalid_target_selection"));
});
