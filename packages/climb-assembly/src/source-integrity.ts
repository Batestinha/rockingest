import {sourcePlaceTree,type SourceSubjectFacts} from '@batestinha/rockexplorer/source-place-tree';
import {sourceSubjectPlace,type SourceSubjectFact} from '@batestinha/rockexplorer/source-subject';
import type {CurrentSourceFact} from './source-record.js';

/** These retired producer rules scattered unknown rocks and then published the
 * nearest sector as evidence. Keep the signed history, but do not use those
 * automatic guesses to establish a location or a relationship. */
export function unsupportedSourceGuess({fact}:CurrentSourceFact):boolean{
  // Legacy export rows carry no approval or derivation: nothing automatic guessed them.
  if(fact.approval?.kind!=='system_derivation')return false;
  if(fact.derivation?.recipe?.split('/')[0]!=='source-sketch-georeference-v1'||fact.field!=='spatial_observation')return false;
  const operation=(fact.value as {normalization?:{operation?:string}}|null)?.normalization?.operation??'';
  return ['its own place','its place within the sector is not known','the boulders the guide locates beside it',
    'the map the guide links to, which places others in this sector'].some(text=>operation.includes(text));
}

/** Choose a more specific asserted parent only when all other candidates are
 * its ancestors. Page order, delivery order and geographic proximity convey no
 * relationship authority. Conflicting branches remain unresolved. */
const plainName=(text:string)=>text.normalize('NFD').replace(/\p{M}/gu,'').toLocaleLowerCase().replace(/[^\p{L}\p{N}]+/gu,'');
const HEADING_SPLIT=/\s*[&,;]\s*|\s+\be\b\s+|\s+\band\b\s+/iu;

/** Sector headings that only join other sectors' names, each with the sectors it names, per source.
 * A guide prints "ÉDEN, CANAL & ARCA" over three sectors' pages: a rock filed under the heading
 * and under Arca is in Arca, the heading standing over it. */
export function sectorHeadings(subjects:readonly SourceSubjectFacts[]):Map<string,Set<string>>{
  const sectors=new Map<string,{source:string;subject:string;name:string}>();
  for(const subject of subjects){
    const place=sourceSubjectPlace(subject.facts);
    if(place.subjectKind==='sector')sectors.set(subject.sourceId+':'+subject.subjectId,{source:subject.sourceId,subject:subject.subjectId,name:place.name});
  }
  const byName=new Map<string,Set<string>>();
  for(const [key,sector] of sectors){const name=sector.source+':'+plainName(sector.name);byName.set(name,(byName.get(name)??new Set()).add(key));}
  const over=new Map<string,Set<string>>();
  for(const [key,sector] of sectors){
    const pieces=sector.name.split(HEADING_SPLIT).filter(Boolean);
    if(pieces.length<2)continue;
    const parts=pieces.map(piece=>new Set([...byName.get(sector.source+':'+plainName(piece))??[]].filter(other=>other!==key)));
    if(parts.every(found=>found.size))over.set(key,new Set(parts.flatMap(found=>[...found])));
  }
  return over;
}

export function resolveSourceParents(subjects:readonly SourceSubjectFacts[],mergedParents:ReadonlySet<SourceSubjectFact>=new Set()):SourceSubjectFacts[]{
  const edges=new Map<string,Set<string>>(),key=(source:string,subject:string)=>source+':'+subject;
  for(const subject of subjects){
    // Contracting permanent identities removes only edges between those
    // identities. Their other facts still establish the surviving subject.
    const active=subject.facts.filter(f=>f.operation==='upsert'&&!mergedParents.has(f));
    const explicit=active.filter(f=>f.field==='subject_relation'&&(f.value as {relation?:string})?.relation==='parent')
      .map(f=>(f.value as {targetSourceSubjectId:string}).targetSourceSubjectId);
    const embedded=active.filter(f=>f.field==='spatial_observation').map(f=>(f.value as {subject?:{parentSourceSubjectId?:string}})?.subject?.parentSourceSubjectId);
    edges.set(key(subject.sourceId,subject.subjectId),new Set((explicit.length?explicit:embedded).filter((p):p is string=>Boolean(p))));
  }
  // A heading stands over the sectors it names: from each of them, the heading is reachable as an ancestor.
  const above=new Map<string,Set<string>>();
  for(const [heading,parts] of sectorHeadings(subjects))for(const part of parts)above.set(part,(above.get(part)??new Set()).add(heading.split(':').slice(1).join(':')));
  const reaches=(source:string,from:string,target:string)=>{
    const seen=new Set<string>(),pending=[from];
    while(pending.length){const at=pending.pop()!;if(at===target)return true;if(seen.has(at))continue;seen.add(at);
      for(const parent of edges.get(key(source,at))??[])pending.push(parent);
      for(const heading of above.get(key(source,at))??[])pending.push(heading);}
    return false;
  };
  return subjects.map(subject=>{
    const candidates=[...edges.get(key(subject.sourceId,subject.subjectId))!];
    const winners=candidates.filter(candidate=>!reaches(subject.sourceId,candidate,subject.subjectId)&&
      candidates.every(other=>other===candidate||reaches(subject.sourceId,candidate,other)&&!reaches(subject.sourceId,other,candidate)));
    const parent=winners.length===1?winners[0]:null;
    // The subject keeps the kind its source stated, even when its only remaining
    // facts were relations: a boulder with no evidence left is an unlocated
    // boulder, not a generic place and not its stale previous projection.
    const subjectKind=sourceSubjectPlace(subject.facts).subjectKind??'place';
    const facts=subject.facts.filter(f=>!(f.field==='subject_relation'&&(f.value as {relation?:string})?.relation==='parent')).map(f=>
      f.field==='spatial_observation'&&f.operation==='upsert'?{...f,value:{...(f.value as object),subject:{
        ...(f.value as {subject:object}).subject,parentSourceSubjectId:null}}}:f);
    facts.push({sequence:Math.max(0,...facts.map(f=>f.sequence))+1,operation:'upsert',subjectKind,field:'subject_relation',
      value:{relation:'parent',targetSourceSubjectId:parent}});
    return {...subject,facts};
  });
}

