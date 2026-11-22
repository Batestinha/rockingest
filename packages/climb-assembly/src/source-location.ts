import type {ClimbingRecord} from '@batestinha/rockexplorer/climbing/model';
import type {CurrentSourceFact} from './source-record.js';
import {sourceScalarFacts} from './source-record.js';
import {unsupportedSourceGuess} from './source-integrity.js';

/** A qualified source statement remains qualified in the shared language.
 * This adapter never chooses a competing reading or upgrades it to a point. */
function whereabouts(value:unknown):string|undefined{
  if(typeof value==='string')return value.trim()||undefined;
  if(!value||typeof value!=='object')return undefined;
  const statement=value as {type?:unknown;value?:unknown;alternatives?:unknown;explanation?:unknown};
  if(statement.type!=='source_alternatives'||typeof statement.value!=='string'||!statement.value.trim()||
    !Array.isArray(statement.alternatives)||statement.alternatives.length||
    typeof statement.explanation!=='string'||!statement.explanation.trim())return undefined;
  return statement.value.trim()+'\n'+statement.explanation.trim();
}

/** Printed numbers and filler such as ?? identify source entries, not names. */
export function sourceClimbName(rows:readonly CurrentSourceFact[]):string{
  const name=sourceScalarFacts(rows).filter(f=>f.operation==='upsert'&&['name','source_name'].includes(f.field)&&typeof f.value==='string')
    .at(-1)?.value;
  const text=typeof name==='string'?name.trim():'';
  return /^(?:\?+|x{3,}|proj\.?|s\.?\s*n\.?|sem nome|unnamed(?: (?:problem|climb|route|pitch))?)$/iu.test(text)?'':text;
}

/** User rule 2026-11-22 (e7 in the user's stead, from 032a79's screenshots): a climb inherits a source whereabouts only
 * from its own rock (boulder or cliff) or its sector, never from an area or region, whose text describes that place, not
 * where the climb is (Diedrito showed AREA Casa da Pirolita's "stretching from the southern Espinhaço region down to Baía
 * das Caixas"). A rock inherits only from its sector. Area and region whereabouts stay on their own records. */
const INHERITS_FROM:ReadonlySet<string>=new Set(['BOULDER','CLIFF','SECTOR']);

/** A containing place is whereabouts, not the climb's own coordinates.
 * No geometry is copied from a sector/area/region and no missing parent is invented. */
export function sourceLocationHint(branch:readonly {kind:string;rows:readonly CurrentSourceFact[]}[]):NonNullable<ClimbingRecord['climb']>['locationHint']{
  const evidenceIds=new Set<string>();
  const names:string[]=[];
  for(const [index,subject] of branch.entries()){
    const rows=subject.rows.filter(r=>r.fact.operation==='upsert'&&!unsupportedSourceGuess(r));
    const description=rows.filter(r=>['location_description','whereabouts','source_whereabouts'].includes(r.fact.field))
      .map(row=>({row,text:whereabouts(row.fact.value)})).filter(item=>item.text&&item.text.length<=4000).at(-1);
    if(description&&(index===0||INHERITS_FROM.has(subject.kind))){
      for(const row of rows)evidenceIds.add(row.fact.revisionId);
      return {description:description.text!,evidenceIds:[...evidenceIds]};
    }
    for(const row of rows)if(['subject_relation','spatial_observation'].includes(row.fact.field))evidenceIds.add(row.fact.revisionId);
    if(index&&['SECTOR','AREA','REGION'].includes(subject.kind)){
      const named=rows.filter(r=>['name','source_name'].includes(r.fact.field)&&typeof r.fact.value==='string'&&r.fact.value.trim()).at(-1);
      if(named){names.push(String(named.fact.value).trim());evidenceIds.add(named.fact.revisionId);}
    }
  }
  return names.length?{description:names.join(' → ').slice(0,4000),evidenceIds:[...evidenceIds]}:undefined;
}
