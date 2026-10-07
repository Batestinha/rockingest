import { z } from "zod";
import { CatalogProposalEnvelopeV2Schema, CATALOG_PROPOSAL_V2_CONTRACT,
  type CatalogProposalChangeV2, type CatalogProposalEnvelopeV2,
  type CatalogEntityReferenceV2 } from "./rockdb-contract/catalog-v2.js";
import { evidenceHash } from "./evidenceReviewStore.js";
import { validateFactGroups, type FactGroup } from "./sourceBatchGroups.js";

export interface SourceFact {
  id: string;
  entityType: string;
  payload: unknown;
  citations: unknown;
  sourcePageIds?: string[];
  requiredParentFactIds?: string[];
}
export interface CatalogParentSelection {
  factId: string;
  catalogEntityId: string;
  catalogVersion: number;
}
export interface CatalogTargetSelection {
  factId: string;
  catalogEntityId: string;
  baseCatalogVersion: number;
}
const Id = z.string().uuid();
const ParentSelection = z.object({ factId: Id, catalogEntityId: Id,
  catalogVersion: z.number().int().positive() }).strict();
const TargetSelection = z.object({ factId: Id, catalogEntityId: Id,
  baseCatalogVersion: z.number().int().positive() }).strict();
export const GroupConfigurationSchema = z.object({ id: Id, memberIds: z.array(Id).min(1).max(80),
  parents: z.array(ParentSelection).max(80).default([]),
  targets: z.array(TargetSelection).max(80).default([]) }).strict();
export type GroupConfiguration = z.input<typeof GroupConfigurationSchema>;

function fields(fact: SourceFact): Record<string, unknown> {
  const payload = fact.payload as Record<string, unknown> | null;
  if (!payload || typeof payload !== "object") throw new Error(`Fact ${fact.id} has no payload`);
  const selected = payload.selectedValues;
  return selected && typeof selected === "object" && !Array.isArray(selected)
    ? selected as Record<string, unknown> : payload;
}
function field(value: unknown): unknown {
  return value && typeof value === "object" && !Array.isArray(value) && "value" in value
    ? (value as {value: unknown}).value : value;
}
function string(value: unknown): string | undefined {
  const unwrapped = field(value);
  return typeof unwrapped === "string" && unwrapped.trim() ? unwrapped.trim() : undefined;
}
function number(value: unknown): number | undefined {
  const unwrapped = field(value);
  return typeof unwrapped === "number" && Number.isFinite(unwrapped) ? unwrapped : undefined;
}
function factName(fact: SourceFact): string | undefined { return string(fields(fact).name); }
function parentKinds(kind: string): string[] {
  switch (kind) {
    case "area": return ["area"];
    case "crag": return ["area"];
    case "sector": return ["crag"];
    case "wall": return ["sector"];
    case "boulder": return ["area", "crag", "sector"];
    case "sport_route": case "multipitch_route": return ["crag", "sector", "wall"];
    case "boulder_problem": return ["boulder"];
    case "pitch": return ["multipitch_route"];
    default: return [];
  }
}
function parentName(fact: SourceFact): string | undefined {
  const data = fields(fact);
  switch (fact.entityType) {
    case "area": return string(data.parentName);
    case "crag": return string(data.areaName);
    case "sector": return string(data.cragName);
    case "wall": return string(data.sectorName);
    case "pitch": return string(data.routeName);
    default: return undefined;
  }
}
export function inferLocalParent(fact: SourceFact, all: readonly SourceFact[]): string | undefined {
  const kinds = parentKinds(fact.entityType), named = parentName(fact)?.toLocaleLowerCase();
  if (!kinds.length) return undefined;
  if(fact.entityType==="area"&&!named)return undefined;
  const possible = all.filter(other => other.id !== fact.id && kinds.includes(other.entityType)
    && (!named || factName(other)?.toLocaleLowerCase() === named));
  return possible.length === 1 ? possible[0]!.id : undefined;
}
export function defaultSourceGroups(facts: readonly SourceFact[]): GroupConfiguration[] {
  const owner = new Map(facts.map(fact => [fact.id, fact.id]));
  const find = (id: string): string => { const parent = owner.get(id)!;
    if (parent === id) return id; const root = find(parent); owner.set(id, root); return root; };
  for (const fact of facts) {
    const parent = inferLocalParent(fact, facts);
    if (parent) owner.set(find(fact.id), find(parent));
  }
  const groups = new Map<string, string[]>();
  for (const fact of facts) { const key = find(fact.id); groups.set(key, [...(groups.get(key) ?? []), fact.id]); }
  return [...groups.values()].map(memberIds => ({ id: memberIds.slice().sort()[0]!, memberIds, parents: [], targets: [] }));
}
export function sourceGroupBlockers(facts: readonly SourceFact[], groups: readonly GroupConfiguration[]): string[] {
  const errors = validateFactGroups(facts.map(fact => ({ id: fact.id, payload: {
    requiredParents: [...(fact.requiredParentFactIds ?? []), inferLocalParent(fact, facts)].filter(Boolean)
      .map(localRef => ({kind:"SOURCE",localRef}))
  } })), groups as readonly FactGroup[]);
  const identities = new Set<string>();
  const targetIds = new Set<string>();
  for (const group of groups) {
    const selections = new Map<string, CatalogParentSelection>();
    for (const selected of group.parents??[]) {
      if (selections.has(selected.factId) || !group.memberIds.includes(selected.factId)) errors.push("invalid_parent_selection");
      selections.set(selected.factId, selected);
    }
    const targets=new Map<string,CatalogTargetSelection>();
    for(const selected of group.targets??[]){
      if(targets.has(selected.factId)||!group.memberIds.includes(selected.factId))errors.push("invalid_target_selection");
      if(targetIds.has(selected.catalogEntityId))errors.push("duplicate_catalog_target");
      targetIds.add(selected.catalogEntityId);
      targets.set(selected.factId,selected);
    }
    if (group.memberIds.length > 80) errors.push("proposal_change_limit");
    const members = facts.filter(fact => group.memberIds.includes(fact.id));
    const changes:CatalogProposalChangeV2[]=[];
    for (const fact of members) {
      try {
        const projected = change(fact, members, selections.get(fact.id),targets.get(fact.id));
        changes.push(projected);
        const {localRef: _localRef,visibility: _visibility,
          targetCatalogEntityId: _targetCatalogEntityId,baseCatalogVersion: _baseCatalogVersion,
          ...meaning} = projected;
        // Repeated printed climbs can legitimately share a name, grade and
        // parent. Their distinct source citations keep them separate; an
        // identical citation and projection remains a duplicate.
        const identity = evidenceHash([meaning,
          ["boulder_problem","sport_route","multipitch_route"].includes(fact.entityType)
            ? {citations:fact.citations,sourcePageIds:fact.sourcePageIds??[]} : null]);
        if (identities.has(identity)) errors.push("duplicate_logical_fact");
        identities.add(identity);
      }
      catch (error) { errors.push(error instanceof Error ? error.message : "invalid_fact"); }
    }
    if(changes.length===members.length&&members.length){
      const contract=CatalogProposalEnvelopeV2Schema.safeParse({schemaVersion:2,
        contract:CATALOG_PROPOSAL_V2_CONTRACT,sourceSystem:"CLIMBING_INGEST",
        sourceRecordId:`group:${group.id}`,sourceVersion:"review:1",idempotencyKey:`group:${group.id}`,
        submittedByUserId:"00000000-0000-4000-8000-000000000001",changes,
        provenance:[{kind:"SOURCE_DOCUMENT",reference:"source-document:00000000-0000-4000-8000-000000000002"}]});
      if(!contract.success)for(const issue of contract.error.issues)errors.push(issue.message);
    }
  }
  return [...new Set(errors)];
}
function parentReference(fact: SourceFact, all: readonly SourceFact[], selected: CatalogParentSelection | undefined): CatalogEntityReferenceV2 | undefined {
  const explicit=(fact.requiredParentFactIds??[]).filter(id=>all.some(other=>other.id===id));
  if(explicit.length>1)throw new Error(`Fact ${fact.id} has multiple required parent facts`);
  const inferred=inferLocalParent(fact, all);
  if(explicit[0]&&inferred&&explicit[0]!==inferred)
    throw new Error(`Fact ${fact.id} has conflicting parent evidence`);
  const local=explicit[0]??inferred;
  if (local && selected) throw new Error(`Fact ${fact.id} has conflicting source and Catalog parents`);
  if (local) return { kind: "SOURCE", localRef: `fact:${local}` };
  if (selected) return { kind: "CATALOG", catalogEntityId: selected.catalogEntityId, catalogVersion: selected.catalogVersion };
  return undefined;
}
function change(fact: SourceFact, all: readonly SourceFact[], selected: CatalogParentSelection | undefined,
  target: CatalogTargetSelection | undefined): CatalogProposalChangeV2 {
  const data = fields(fact), name = factName(fact);
  if (!name && !["pitch","boulder_problem","sport_route","multipitch_route"].includes(fact.entityType))
    throw new Error(`Fact ${fact.id} is missing a name`);
  const common = { localRef: `fact:${fact.id}`, visibility: "MEMBERS" as const,
    ...(target?{targetCatalogEntityId:target.catalogEntityId,baseCatalogVersion:target.baseCatalogVersion}:{}) };
  const parent = parentReference(fact, all, selected);
  const grade = string(data.grade), gradeSystem = string(data.gradeSystem) ??
    (fact.entityType === "boulder_problem" ? "font_boulder" : "french_sport");
  const graded = grade ? { gradeValue: grade, gradeSystem } : {};
  const aliases=Array.isArray(data.aliases)?data.aliases.map(string).filter((value):value is string=>!!value):[];
  const description = string(data.description) ?? string(data.notes);
  const lengthMetres = number(data.lengthMeters);
  switch (fact.entityType) {
    case "area":
      if(parentName(fact)&&!parent)throw new Error(`Fact ${fact.id} needs its reviewed parent area`);
      return { ...common, entityKind: "PLACE", placeKind: "AREA", name: name!, aliases, ...(parent ? {parent} : {}) };
    case "crag": case "sector": case "wall":
      if (!parent) throw new Error(`Fact ${fact.id} needs a reviewed parent place`);
      return { ...common, entityKind: "PLACE", placeKind: fact.entityType.toUpperCase() as "CRAG"|"SECTOR"|"WALL",
        name: name!, aliases, parent };
    case "boulder":
      if (!parent) throw new Error(`Fact ${fact.id} needs a reviewed parent place`);
      return { ...common, entityKind: "PLACE", placeKind: "BOULDER", name: name!, aliases, parent };
    case "boulder_problem":
      if (!parent) throw new Error(`Fact ${fact.id} needs a reviewed boulder`);
      return { ...common, ...graded, entityKind: "PROBLEM", name: name??"", boulder: parent,
        ...(description ? {description} : {}) };
    case "sport_route": case "multipitch_route":
      if (!parent) throw new Error(`Fact ${fact.id} needs a reviewed crag, sector or wall`);
      return { ...common, ...graded, entityKind: "ROUTE", routeType: fact.entityType === "sport_route" ? "SPORT" : "MULTIPITCH",
        name: name??"", place: parent, ...(description ? {description} : {}), ...(lengthMetres ? {lengthMetres} : {}) };
    case "pitch":
      if (!parent) throw new Error(`Fact ${fact.id} needs a reviewed multipitch route`);
      return { ...common, ...graded, entityKind: "PITCH", pitchNumber: number(data.pitchNumber) ?? 0, route: parent,
        ...(name ? {name} : {}), ...(description ? {description} : {}), ...(lengthMetres ? {lengthMetres} : {}) };
    default: throw new Error(`Fact ${fact.id} (${fact.entityType}) has no commissioned Catalog group contract`);
  }
}

export function sealSourceGroup(input: { cycleId: string; group: GroupConfiguration; facts: readonly SourceFact[];
  sourceDocumentId: string; sourceSha256: string; evidenceRevision: string; actorUserId: string }): CatalogProposalEnvelopeV2 {
  const parsedGroup = GroupConfigurationSchema.parse(input.group);
  const errors = sourceGroupBlockers(input.facts, [parsedGroup]);
  if (errors.length) throw new Error(`Incomplete fact group: ${errors.join(", ")}`);
  const selected = new Map(parsedGroup.parents.map(parent => [parent.factId, parent]));
  const targets = new Map(parsedGroup.targets.map(target => [target.factId,target]));
  const changes = input.facts.map(fact => change(fact, input.facts, selected.get(fact.id),targets.get(fact.id)));
  const provenance: CatalogProposalEnvelopeV2["provenance"] = [{kind:"SOURCE_DOCUMENT",reference:`sha256:${input.sourceSha256}`,
    citation:JSON.stringify({sourceDocumentId:input.sourceDocumentId,cycleId:input.cycleId})}];
  for (const fact of input.facts) provenance.push({kind:"FIELD_OBSERVATION",reference:`fact:${fact.id}`,
    citation:JSON.stringify({sourcePageIds:fact.sourcePageIds??[],citationsSha256:evidenceHash(fact.citations),
      evidenceRevision:input.evidenceRevision})});
  const sealed = {schemaVersion:2,contract:CATALOG_PROPOSAL_V2_CONTRACT,sourceSystem:"CLIMBING_INGEST",
    sourceRecordId:`cycle:${input.cycleId}/group:${parsedGroup.id}`,sourceVersion:`evidence:${input.evidenceRevision}`,
    idempotencyKey:`source-group:${input.cycleId}:${parsedGroup.id}`,submittedByUserId:input.actorUserId,
    changes,provenance};
  return CatalogProposalEnvelopeV2Schema.parse(sealed);
}
