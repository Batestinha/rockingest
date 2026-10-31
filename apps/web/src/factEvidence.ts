import type {FactEvidenceDetail,FactWorkspace,ReviewFact} from '@topomare/rockingest-core';

/** Citations and highlight locations loaded for the subjects of reviewed pages. */
export type EvidenceCache={key:string;subjects:Set<string>;facts:Map<string,Pick<ReviewFact,'citation'|'supportingCitations'|'sourceLocations'>>};
export const emptyEvidence=(key='')=>({key,subjects:new Set<string>(),facts:new Map()}) as EvidenceCache;

/** A large source's summary carries no highlight locations; overlay those loaded so far. */
export function withEvidence(workspace:FactWorkspace,evidence:EvidenceCache):FactWorkspace{
  if(!evidence.facts.size)return workspace;
  return {...workspace,subjects:workspace.subjects.map(subject=>subject.facts.some(fact=>evidence.facts.has(fact.key))?
    {...subject,facts:subject.facts.map(fact=>{const loaded=evidence.facts.get(fact.key);return loaded?{...fact,...loaded}:fact;})}:subject)};
}

/** Add one detail response; facts outside the summary (another edition) are ignored by the overlay. */
export function addEvidence(cache:EvidenceCache,detail:FactEvidenceDetail,requested:string[]):EvidenceCache{
  const next={key:cache.key,subjects:new Set([...cache.subjects,...requested]),facts:new Map(cache.facts)};
  for(const subject of detail.subjects)for(const fact of subject.facts)next.facts.set(fact.key,{citation:fact.citation,
    ...(fact.supportingCitations?{supportingCitations:fact.supportingCitations}:{}),...(fact.sourceLocations?{sourceLocations:fact.sourceLocations}:{})});
  return next;
}

/** Subject keys per request, keeping each URL well under common 8 KB limits. */
export function evidenceChunks(keys:string[],size=120):string[][]{
  const chunks:string[][]=[];
  for(let index=0;index<keys.length;index+=size)chunks.push(keys.slice(index,index+size));
  return chunks;
}

/** Refresh no more often than every 15 s, nor so often that a slow source keeps the engine busy. */
export const pollDelay=(lastLoadMs:number)=>Math.max(15000,4*lastLoadMs);
